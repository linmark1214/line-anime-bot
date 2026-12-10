"""應用程式環境變數設定與驗證。"""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """從環境變數或 `.env` 載入設定。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    line_channel_access_token: str = ""
    line_channel_secret: str = ""
    gemini_api_key: str = ""
    gemini_image_model: str = "gemini-nano-banana-2.1"
    gemini_image_size: str = "1K"
    usd_to_twd: float = 32.5
    public_base_url: str = ""
    pending_ttl_seconds: int = 180
    image_cache_ttl_seconds: int = 1800
    allow_push_fallback: bool = True
    port: int = 8000

    @property
    def normalized_public_base_url(self) -> str:
        """回傳去除結尾斜線的公開 HTTPS 基礎網址。"""
        return self.public_base_url.strip().rstrip("/")

    def require_line_credentials(self) -> None:
        """確認 LINE Messaging API 金鑰已設定。"""
        if not self.line_channel_access_token.strip() or not self.line_channel_secret.strip():
            raise RuntimeError(
                "尚未設定 LINE_CHANNEL_ACCESS_TOKEN 或 LINE_CHANNEL_SECRET，請檢查 .env 或環境變數。"
            )

    def require_gemini_key(self) -> None:
        """確認 Gemini API 金鑰已設定。"""
        if not self.gemini_api_key.strip():
            raise RuntimeError("尚未設定 GEMINI_API_KEY，請檢查 .env 或環境變數。")


@lru_cache
def get_settings() -> Settings:
    """取得快取的 Settings 實例。"""
    return Settings()
