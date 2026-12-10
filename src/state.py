"""記憶體內狀態管理：群組待命改圖、個人預設畫風、併發鎖與暫存成品圖片。"""

from dataclasses import dataclass
import secrets
import threading
import time
from typing import Callable, Optional

from src.styles import DEFAULT_STYLE_KEY


@dataclass
class PendingRequest:
    """群組使用者輸入關鍵字後的待命改圖請求。"""

    style_key: str
    extra_prompt: str
    expires_at: float


class SessionStore:
    """管理群組待命狀態、私訊偏好畫風與防重複併發鎖。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._group_pending: dict[tuple[str, str], PendingRequest] = {}
        self._dm_styles: dict[str, str] = {}
        self._dm_extra_prompts: dict[str, str] = {}
        self._active_jobs: set[tuple[str, str]] = set()

    def arm_group_request(
        self,
        chat_id: str,
        user_id: str,
        style_key: str,
        extra_prompt: str,
        ttl_seconds: int,
    ) -> None:
        """設定某位群組成員的待命改圖請求。"""
        expires_at = self._clock() + max(1, ttl_seconds)
        with self._lock:
            self._purge_expired_locked()
            self._group_pending[(chat_id, user_id)] = PendingRequest(
                style_key=style_key,
                extra_prompt=extra_prompt,
                expires_at=expires_at,
            )

    def consume_group_request(self, chat_id: str, user_id: str) -> Optional[PendingRequest]:
        """取出並移除群組成員的待命請求；若未設定或已過期則回傳 None。"""
        now = self._clock()
        with self._lock:
            self._purge_expired_locked(now)
            req = self._group_pending.pop((chat_id, user_id), None)
            if req is None or req.expires_at < now:
                return None
            return req

    def cancel_group_request(self, chat_id: str, user_id: str) -> bool:
        """取消群組成員的待命請求，若有待命項目則回傳 True。"""
        with self._lock:
            self._purge_expired_locked()
            return self._group_pending.pop((chat_id, user_id), None) is not None

    def set_user_style(self, user_id: str, style_key: str, extra_prompt: str = "") -> None:
        """設定私訊使用者的預設畫風與一次性補充指示。"""
        with self._lock:
            self._dm_styles[user_id] = style_key
            if extra_prompt:
                self._dm_extra_prompts[user_id] = extra_prompt
            else:
                self._dm_extra_prompts.pop(user_id, None)

    def get_user_style(self, user_id: str) -> str:
        """取得私訊使用者目前的預設畫風。"""
        with self._lock:
            return self._dm_styles.get(user_id, DEFAULT_STYLE_KEY)

    def consume_user_dm_request(self, user_id: str) -> tuple[str, str]:
        """取得私訊使用者的畫風與一次性補充指示（補充指示用過即清除）。"""
        with self._lock:
            style_key = self._dm_styles.get(user_id, DEFAULT_STYLE_KEY)
            extra = self._dm_extra_prompts.pop(user_id, "")
            return style_key, extra

    def try_acquire_job(self, chat_id: str, user_id: str) -> bool:
        """嘗試鎖定改圖作業，避免同一使用者連傳造成重複運算。"""
        key = (chat_id, user_id)
        with self._lock:
            if key in self._active_jobs:
                return False
            self._active_jobs.add(key)
            return True

    def release_job(self, chat_id: str, user_id: str) -> None:
        """釋放改圖作業鎖定。"""
        with self._lock:
            self._active_jobs.discard((chat_id, user_id))

    def _purge_expired_locked(self, now: Optional[float] = None) -> None:
        current = self._clock() if now is None else now
        expired_keys = [
            key for key, req in self._group_pending.items() if req.expires_at < current
        ]
        for key in expired_keys:
            del self._group_pending[key]


@dataclass
class StoredImage:
    """暫存在記憶體中等待 LINE 伺服器抓取的成品圖片。"""

    full_jpeg: bytes
    preview_jpeg: bytes
    expires_at: float


class ImageStore:
    """執行緒安全的暫存圖片倉庫（供 LINE ImageMessage HTTPS 網址讀取）。"""

    def __init__(
        self,
        ttl_seconds: int = 1800,
        max_items: int = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_seconds = max(1, ttl_seconds)
        self._max_items = max(1, max_items)
        self._clock = clock
        self._lock = threading.Lock()
        self._items: dict[str, StoredImage] = {}

    def save(self, full_jpeg: bytes, preview_jpeg: bytes) -> str:
        """儲存原圖與預覽圖並回傳隨機 token。"""
        now = self._clock()
        token = secrets.token_urlsafe(24)
        with self._lock:
            self._purge_expired_locked(now)
            # 若超過上限，移除最舊的一筆以控制雲端免費方案記憶體用量
            while len(self._items) >= self._max_items:
                oldest_key = next(iter(self._items))
                del self._items[oldest_key]
            self._items[token] = StoredImage(
                full_jpeg=full_jpeg,
                preview_jpeg=preview_jpeg,
                expires_at=now + self._ttl_seconds,
            )
        return token

    def get(self, token: str, preview: bool = False) -> Optional[bytes]:
        """依 token 取得 JPEG bytes；若不存在或過期則回傳 None。"""
        now = self._clock()
        with self._lock:
            self._purge_expired_locked(now)
            item = self._items.get(token)
            if item is None:
                return None
            return item.preview_jpeg if preview else item.full_jpeg

    def _purge_expired_locked(self, now: float) -> None:
        expired = [k for k, v in self._items.items() if v.expires_at < now]
        for k in expired:
            del self._items[k]
