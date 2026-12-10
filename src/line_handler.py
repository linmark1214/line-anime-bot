"""LINE Messaging API v3 事件處理與訊息回覆邏輯。"""

import asyncio
import logging
from typing import Any, Optional, Protocol

from linebot.v3.messaging import (
    ApiClient,
    Configuration,
    ImageMessage,
    MessageAction,
    MessagingApi,
    MessagingApiBlob,
    PushMessageRequest,
    QuickReply,
    QuickReplyItem,
    ReplyMessageRequest,
    ShowLoadingAnimationRequest,
    TextMessage,
)
from linebot.v3.webhooks import (
    ImageMessageContent,
    JoinEvent,
    MessageEvent,
    TextMessageContent,
)

from src.gemini_service import ConversionResult, ImageGenerationError
from src.state import ImageStore, SessionStore
from src.styles import (
    STYLE_ORDER,
    STYLE_PRESETS,
    format_help_message,
    get_style_preset,
    parse_text_command,
)

logger = logging.getLogger(__name__)

# LINE Developers Console 按下 Verify 時送出的測試 token，不能真的拿來 reply
_DUMMY_REPLY_TOKENS = frozenset(
    {
        "00000000000000000000000000000000",
        "ffffffffffffffffffffffffffffffff",
    }
)


class ImageConverterProtocol(Protocol):
    """影像風格轉換器介面（便於單元測試替換）。"""

    async def convert(
        self, image_bytes: bytes, style_key: str, extra_prompt: str = ""
    ) -> ConversionResult: ...


class LineMessagingClientProtocol(Protocol):
    """LINE Messaging API 操作介面（便於單元測試替換）。"""

    def download_image(self, message_id: str) -> bytes: ...
    def reply_messages(self, reply_token: str, messages: list[Any]) -> None: ...
    def push_messages(self, to_id: str, messages: list[Any]) -> None: ...
    def show_loading(self, chat_id: str) -> None: ...


class SdkLineMessagingClient:
    """使用官方 line-bot-sdk v3 實作 LINE 傳訊與下載圖片。"""

    def __init__(self, channel_access_token: str) -> None:
        self._config = Configuration(access_token=channel_access_token)

    def download_image(self, message_id: str) -> bytes:
        with ApiClient(self._config) as api_client:
            blob_api = MessagingApiBlob(api_client)
            content = blob_api.get_message_content(message_id)
            return bytes(content)

    def reply_messages(self, reply_token: str, messages: list[Any]) -> None:
        with ApiClient(self._config) as api_client:
            messaging_api = MessagingApi(api_client)
            messaging_api.reply_message(
                ReplyMessageRequest(reply_token=reply_token, messages=messages)
            )

    def push_messages(self, to_id: str, messages: list[Any]) -> None:
        with ApiClient(self._config) as api_client:
            messaging_api = MessagingApi(api_client)
            messaging_api.push_message(
                PushMessageRequest(to=to_id, messages=messages)
            )

    def show_loading(self, chat_id: str) -> None:
        with ApiClient(self._config) as api_client:
            messaging_api = MessagingApi(api_client)
            messaging_api.show_loading_animation(
                ShowLoadingAnimationRequest(chat_id=chat_id, loading_seconds=60)
            )


def build_style_quick_reply() -> QuickReply:
    """建立喚醒時給家人點擊切換畫風的快速回覆按鈕（點選即送出 !改圖 <畫風>）。"""
    items = [
        QuickReplyItem(
            action=MessageAction(
                label=STYLE_PRESETS[key].display_name,
                text=f"!改圖 {STYLE_PRESETS[key].display_name}",
            )
        )
        for key in STYLE_ORDER
    ]
    return QuickReply(items=items)


def _extract_source_ids(event: Any) -> tuple[bool, str, str]:
    """回傳 (is_group, chat_id, user_id)。"""
    source = getattr(event, "source", None)
    source_type = getattr(source, "type", "user")
    user_id = getattr(source, "user_id", "") or ""
    if source_type == "group":
        chat_id = getattr(source, "group_id", "") or user_id
        return True, chat_id, user_id
    if source_type == "room":
        chat_id = getattr(source, "room_id", "") or user_id
        return True, chat_id, user_id
    return False, user_id, user_id


class LineBotService:
    """協調 LINE 事件分派、嚴格 !改圖 喚醒與休眠隱私控制、Gemini 改圖與圖片回覆。"""

    def __init__(
        self,
        line_client: LineMessagingClientProtocol,
        converter: ImageConverterProtocol,
        session_store: SessionStore,
        image_store: ImageStore,
        pending_ttl_seconds: int = 180,
        allow_push_fallback: bool = True,
        conversion_timeout_seconds: float = 50.0,
    ) -> None:
        self._line = line_client
        self._converter = converter
        self._sessions = session_store
        self._images = image_store
        self._pending_ttl = pending_ttl_seconds
        self._allow_push_fallback = allow_push_fallback
        self._conversion_timeout = conversion_timeout_seconds

    async def handle_event(self, event: Any, base_url: str) -> None:
        """處理單一 LINE Webhook 事件（非喚醒指令皆靜默丟棄且不記 log）。"""
        reply_token = getattr(event, "reply_token", None)
        if reply_token in _DUMMY_REPLY_TOKENS:
            return

        if isinstance(event, JoinEvent):
            logger.info("收到 LINE JoinEvent，已準備回覆群組歡迎訊息")
            await self._handle_join(event)
            return

        if not isinstance(event, MessageEvent):
            return

        if isinstance(event.message, TextMessageContent):
            await self._handle_text_message(event)
        elif isinstance(event.message, ImageMessageContent):
            await self._handle_image_message(event, base_url)

    async def _handle_join(self, event: JoinEvent) -> None:
        reply_token = getattr(event, "reply_token", None)
        if not reply_token:
            return
        welcome = (
            "大家好！平時我會保持休眠不打擾大家 💤\n"
            "想改圖時請輸入 `!改圖`，再傳照片就會幫大家畫好傳回來！（輸入 `!說明` 可看所有畫風）"
        )
        await self._reply_text(reply_token, welcome, with_quick_reply=False)

    async def _handle_text_message(self, event: MessageEvent) -> None:
        text = event.message.text or ""
        cmd = parse_text_command(text)
        if cmd.kind == "none":
            # 平常聊天文字完全忽略，不寫入日誌、不回覆、不觸發任何 API
            return

        is_group, chat_id, user_id = _extract_source_ids(event)
        reply_token = event.reply_token
        mode = "group" if is_group else "dm"
        logger.info(
            "收到喚醒指令: mode=%s chat_id=%s cmd=%s style=%s",
            mode,
            chat_id,
            cmd.kind,
            cmd.style_key if cmd.kind == "style" else "-",
        )

        if cmd.kind == "help":
            await self._reply_text(
                reply_token,
                format_help_message(is_group=is_group),
                with_quick_reply=True,
            )
            return

        if cmd.kind == "cancel":
            if user_id and self._sessions.cancel_group_request(chat_id, user_id):
                await self._reply_text(
                    reply_token,
                    "已取消本次改圖，切回休眠狀態 💤",
                    with_quick_reply=False,
                )
            return

        if cmd.kind == "style":
            preset = get_style_preset(cmd.style_key)
            extra_note = f"\n✨ 額外要求：{cmd.extra_prompt}" if cmd.extra_prompt else ""
            if not user_id:
                await self._reply_text(
                    reply_token,
                    "請先確認已將我加為好友，才能記住您的改圖預約喔！",
                    with_quick_reply=False,
                )
                return

            self._sessions.arm_group_request(
                chat_id=chat_id,
                user_id=user_id,
                style_key=preset.key,
                extra_prompt=cmd.extra_prompt,
                ttl_seconds=self._pending_ttl,
            )
            ttl_min = max(1, round(self._pending_ttl / 60))
            msg = (
                f"已喚醒【{preset.display_name}】改圖 🎨{extra_note}\n"
                f"請在 {ttl_min} 分鐘內上傳 1 張照片！\n"
                "（點下方按鈕可換畫風，完成後自動休眠；輸入 !取消 可關閉）"
            )
            await self._reply_text(reply_token, msg, with_quick_reply=True)

    async def _handle_image_message(self, event: MessageEvent, base_url: str) -> None:
        is_group, chat_id, user_id = _extract_source_ids(event)
        if not user_id:
            return

        pending = self._sessions.consume_group_request(chat_id, user_id)
        if pending is None:
            # 未先輸入 !改圖 喚醒時一律靜默忽略：不寫日誌、不下載圖片、不回覆、不打擾隱私
            return

        reply_token = event.reply_token
        mode = "group" if is_group else "dm"
        style_key = pending.style_key
        extra_prompt = pending.extra_prompt
        logger.info("收到已預約圖片訊息: mode=%s chat_id=%s message_id=%s", mode, chat_id, event.message.id)

        if not is_group:
            # 僅在已喚醒進入改圖時顯示載入中動畫
            try:
                await asyncio.to_thread(self._line.show_loading, user_id)
            except Exception:
                logger.debug("顯示私訊載入動畫失敗，略過不影響改圖", exc_info=True)

        if not self._sessions.try_acquire_job(chat_id, user_id):
            logger.info("使用者已有進行中改圖任務，略過重複請求: chat_id=%s user_id=%s", chat_id, user_id)
            await self._reply_text(
                reply_token,
                "上一張照片還在繪製中，請稍等幾秒再試喔 ⏳",
                with_quick_reply=False,
            )
            return

        try:
            logger.info("開始下載 LINE 圖片: message_id=%s", event.message.id)
            raw_bytes = await asyncio.to_thread(self._line.download_image, event.message.id)
            logger.info("LINE 圖片下載完成（%d bytes），準備呼叫 Gemini（style=%s）", len(raw_bytes), style_key)
            try:
                result = await asyncio.wait_for(
                    self._converter.convert(raw_bytes, style_key, extra_prompt),
                    timeout=self._conversion_timeout,
                )
            except asyncio.TimeoutError as exc:
                logger.warning("Gemini 改圖等待逾時（>%.1fs）: chat_id=%s", self._conversion_timeout, chat_id)
                raise ImageGenerationError("AI 繪圖等待逾時，請稍後再輸入 !改圖 重試 ⏳") from exc

            token = self._images.save(result.full_jpeg, result.preview_jpeg)

            clean_base = base_url.rstrip("/")
            original_url = f"{clean_base}/images/{token}.jpg"
            preview_url = f"{clean_base}/images/{token}_preview.jpg"

            preset = get_style_preset(style_key)
            image_msg = ImageMessage(
                original_content_url=original_url,
                preview_image_url=preview_url,
            )
            cost_msg = TextMessage(
                text=(
                    f"🎨 【{preset.display_name}】完成！\n"
                    f"💰 本次生圖預估花費：約 NT$ {result.cost_twd:.2f} 元（US$ {result.cost_usd:.4f}）\n"
                    "💤 已自動切回休眠狀態（下次需要請再輸入 !改圖）"
                )
            )
            logger.info(
                "改圖完成（畫風=%s 預估=NT$%.2f），準備回傳 LINE 圖片網址: %s",
                preset.display_name,
                result.cost_twd,
                original_url,
            )
            await self._send_with_fallback(reply_token, chat_id, [image_msg, cost_msg])

        except ImageGenerationError as exc:
            await self._send_with_fallback(
                reply_token,
                chat_id,
                [TextMessage(text=str(exc))],
            )
        except Exception as exc:
            logger.exception("處理圖片改圖時發生未預期錯誤: %s", exc)
            await self._send_with_fallback(
                reply_token,
                chat_id,
                [TextMessage(text="哎呀，改圖過程出了點小狀況，請稍後再輸入 !改圖 重試 🙏")],
            )
        finally:
            self._sessions.release_job(chat_id, user_id)

    async def _reply_text(
        self, reply_token: Optional[str], text: str, with_quick_reply: bool
    ) -> None:
        if not reply_token:
            return
        quick_reply = build_style_quick_reply() if with_quick_reply else None
        msg = TextMessage(text=text, quick_reply=quick_reply)
        try:
            await asyncio.to_thread(self._line.reply_messages, reply_token, [msg])
        except Exception:
            logger.exception("回覆文字訊息失敗")

    async def _send_with_fallback(
        self, reply_token: Optional[str], chat_id: str, messages: list[Any]
    ) -> None:
        if reply_token:
            try:
                await asyncio.to_thread(self._line.reply_messages, reply_token, messages)
                logger.info("已透過 reply_message 成功回覆訊息（chat_id=%s）", chat_id)
                return
            except Exception as exc:
                logger.warning("reply_message 失敗（可能 reply_token 已逾時）: %s", exc)

        if self._allow_push_fallback and chat_id:
            try:
                await asyncio.to_thread(self._line.push_messages, chat_id, messages)
                logger.info("已透過 push_message 補發訊息成功（chat_id=%s）", chat_id)
            except Exception:
                logger.exception("push_message 補發訊息也失敗")
