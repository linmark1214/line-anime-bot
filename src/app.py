"""FastAPI 入口：提供 LINE Webhook、健康檢查與暫存改圖圖片下載端點。"""

import logging
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request, Response
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.webhook import WebhookParser

from src.config import Settings, get_settings
from src.gemini_service import GeminiAnimeConverter
from src.line_handler import LineBotService, SdkLineMessagingClient
from src.state import ImageStore, SessionStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def _resolve_public_base_url(request: Request, settings: Settings) -> str:
    """決定提供給 LINE ImageMessage 的公開 HTTPS 基礎網址。"""
    configured = settings.normalized_public_base_url
    if configured:
        return configured

    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    forwarded_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
    if forwarded_host:
        proto = forwarded_proto or "https"
        return f"{proto}://{forwarded_host}".rstrip("/")

    base = str(request.base_url).rstrip("/")
    # 若在反向代理後收到 http 但非本機位址，優先使用 https 以符合 LINE 圖片規格要求
    if base.startswith("http://") and not (
        base.startswith("http://localhost") or base.startswith("http://127.0.0.1")
    ):
        base = "https://" + base[len("http://") :]
    return base


def create_app(
    settings: Optional[Settings] = None,
    converter: Optional[GeminiAnimeConverter] = None,
    line_service: Optional[LineBotService] = None,
    session_store: Optional[SessionStore] = None,
    image_store: Optional[ImageStore] = None,
) -> FastAPI:
    """建立並組裝 FastAPI 應用程式（支援依賴注入以便測試）。"""
    cfg = settings or get_settings()
    sessions = session_store or SessionStore()
    images = image_store or ImageStore(ttl_seconds=cfg.image_cache_ttl_seconds)

    if line_service is None:
        cfg_converter = converter or GeminiAnimeConverter(
            api_key=cfg.gemini_api_key or "dummy-key-until-runtime",
            model=cfg.gemini_image_model,
            image_size=cfg.gemini_image_size,
            usd_to_twd=cfg.usd_to_twd,
        )
        line_client = SdkLineMessagingClient(cfg.line_channel_access_token)
        service = LineBotService(
            line_client=line_client,
            converter=cfg_converter,
            session_store=sessions,
            image_store=images,
            pending_ttl_seconds=cfg.pending_ttl_seconds,
            allow_push_fallback=cfg.allow_push_fallback,
        )
    else:
        service = line_service

    application = FastAPI(
        title="LINE 家庭群組 AI 動漫風改圖機器人",
        version="0.1.0",
    )
    application.state.settings = cfg
    application.state.image_store = images
    application.state.session_store = sessions
    application.state.line_service = service

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "model": cfg.gemini_image_model,
        }

    @application.get("/images/{token}_preview.jpg")
    async def get_preview_image(token: str) -> Response:
        data = images.get(token, preview=True)
        if data is None:
            raise HTTPException(status_code=404, detail="圖片不存在或已過期")
        return Response(
            content=data,
            media_type="image/jpeg",
            headers={"Cache-Control": f"private, max-age={cfg.image_cache_ttl_seconds}"},
        )

    @application.get("/images/{token}.jpg")
    async def get_full_image(token: str) -> Response:
        data = images.get(token, preview=False)
        if data is None:
            raise HTTPException(status_code=404, detail="圖片不存在或已過期")
        return Response(
            content=data,
            media_type="image/jpeg",
            headers={"Cache-Control": f"private, max-age={cfg.image_cache_ttl_seconds}"},
        )

    @application.post("/callback")
    async def callback(
        request: Request,
        background_tasks: BackgroundTasks,
        x_line_signature: Optional[str] = Header(default=None),
    ) -> dict[str, str]:
        cfg.require_line_credentials()
        if not x_line_signature:
            raise HTTPException(status_code=400, detail="缺少 X-Line-Signature 標頭")

        body_bytes = await request.body()
        body_text = body_bytes.decode("utf-8")

        parser = WebhookParser(cfg.line_channel_secret)
        try:
            events = parser.parse(body_text, x_line_signature)
        except InvalidSignatureError as exc:
            logger.warning("LINE Webhook 簽章驗證失敗")
            raise HTTPException(status_code=400, detail="Invalid signature") from exc

        base_url = _resolve_public_base_url(request, cfg)
        for event in events:
            background_tasks.add_task(service.handle_event, event, base_url)

        return {"status": "ok"}

    return application


app = create_app()
