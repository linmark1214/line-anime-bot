"""LINE 家庭群組 AI 動漫改圖機器人整合與單元測試（全 Mock，無需外部網路或真實金鑰）。"""

import asyncio
import base64
import hashlib
import hmac
from io import BytesIO
import json
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from linebot.v3.messaging import ImageMessage, TextMessage
from linebot.v3.webhook import WebhookParser
from PIL import Image
import pytest

from src.app import create_app
from src.config import Settings
from src.gemini_service import (
    ConversionResult,
    GeminiAnimeConverter,
    ImageGenerationError,
    encode_line_images,
    estimate_cost_usd,
    prepare_input_image,
)
from src.line_handler import LineBotService
from src.state import ImageStore, SessionStore
from src.styles import parse_text_command


TEST_CHANNEL_SECRET = "test_channel_secret_123456"
TEST_PUBLIC_URL = "https://example.trycloudflare.com"


def _make_jpeg_bytes(width: int = 800, height: int = 600, color: tuple[int, int, int] = (120, 180, 220)) -> bytes:
    img = Image.new("RGB", (width, height), color=color)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _sign_line_body(body_str: str, secret: str = TEST_CHANNEL_SECRET) -> str:
    mac = hmac.new(secret.encode("utf-8"), body_str.encode("utf-8"), hashlib.sha256).digest()
    return base64.b64encode(mac).decode("utf-8")


def _parse_single_event(payload: dict[str, Any]) -> Any:
    body = json.dumps(payload)
    sig = _sign_line_body(body)
    parser = WebhookParser(TEST_CHANNEL_SECRET)
    events = parser.parse(body, sig)
    return events[0]


def _make_text_payload(
    text: str,
    user_id: str = "U_MOM",
    group_id: str | None = "G_FAMILY",
    reply_token: str = "reply_token_1",
) -> dict[str, Any]:
    source = (
        {"type": "group", "groupId": group_id, "userId": user_id}
        if group_id
        else {"type": "user", "userId": user_id}
    )
    return {
        "destination": "U_BOT",
        "events": [
            {
                "type": "message",
                "message": {
                    "type": "text",
                    "id": "msg_txt_1",
                    "text": text,
                    "quoteToken": "quote_txt_1",
                },
                "webhookEventId": "01J00000000000000000000001",
                "deliveryContext": {"isRedelivery": False},
                "timestamp": 1700000000000,
                "source": source,
                "replyToken": reply_token,
                "mode": "active",
            }
        ],
    }


def _make_image_payload(
    message_id: str = "msg_img_1",
    user_id: str = "U_MOM",
    group_id: str | None = "G_FAMILY",
    reply_token: str = "reply_token_2",
) -> dict[str, Any]:
    source = (
        {"type": "group", "groupId": group_id, "userId": user_id}
        if group_id
        else {"type": "user", "userId": user_id}
    )
    return {
        "destination": "U_BOT",
        "events": [
            {
                "type": "message",
                "message": {
                    "type": "image",
                    "id": message_id,
                    "quoteToken": "quote_img_1",
                    "contentProvider": {"type": "line"},
                },
                "webhookEventId": "01J00000000000000000000002",
                "deliveryContext": {"isRedelivery": False},
                "timestamp": 1700000001000,
                "source": source,
                "replyToken": reply_token,
                "mode": "active",
            }
        ],
    }


class FakeLineClient:
    """記錄 LINE API 呼叫的替身物件。"""

    def __init__(self, image_bytes: bytes | None = None, fail_reply: bool = False) -> None:
        self.image_bytes = image_bytes or _make_jpeg_bytes(400, 300)
        self.fail_reply = fail_reply
        self.replies: list[tuple[str, list[Any]]] = []
        self.pushes: list[tuple[str, list[Any]]] = []
        self.loading_calls: list[str] = []
        self.downloaded_ids: list[str] = []

    def download_image(self, message_id: str) -> bytes:
        self.downloaded_ids.append(message_id)
        return self.image_bytes

    def reply_messages(self, reply_token: str, messages: list[Any]) -> None:
        if self.fail_reply:
            raise RuntimeError("reply_token expired")
        self.replies.append((reply_token, messages))

    def push_messages(self, to_id: str, messages: list[Any]) -> None:
        self.pushes.append((to_id, messages))

    def show_loading(self, chat_id: str) -> None:
        self.loading_calls.append(chat_id)


class FakeConverter:
    """模擬 Gemini 改圖結果，記錄收到的畫風與補充指令。"""

    def __init__(self, raise_error: ImageGenerationError | None = None) -> None:
        self.raise_error = raise_error
        self.calls: list[tuple[str, str]] = []

    async def convert(
        self, image_bytes: bytes, style_key: str, extra_prompt: str = ""
    ) -> ConversionResult:
        self.calls.append((style_key, extra_prompt))
        if self.raise_error is not None:
            raise self.raise_error
        cost_usd = 0.0345
        return ConversionResult(
            full_jpeg=_make_jpeg_bytes(1024, 1024),
            preview_jpeg=_make_jpeg_bytes(320, 320),
            cost_usd=cost_usd,
            cost_twd=cost_usd * 32.5,
            input_tokens=560,
            output_tokens=1120,
        )


class FakeClock:
    """可手動推進時間的測試時鐘。"""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _build_test_harness(
    clock: FakeClock | None = None,
    pending_ttl_seconds: int = 180,
    fail_reply: bool = False,
    allow_push_fallback: bool = True,
    converter_error: ImageGenerationError | None = None,
):
    clk = clock or FakeClock()
    sessions = SessionStore(clock=clk)
    images = ImageStore(ttl_seconds=1800, clock=clk)
    line_client = FakeLineClient(fail_reply=fail_reply)
    converter = FakeConverter(raise_error=converter_error)
    service = LineBotService(
        line_client=line_client,
        converter=converter,
        session_store=sessions,
        image_store=images,
        pending_ttl_seconds=pending_ttl_seconds,
        allow_push_fallback=allow_push_fallback,
    )
    settings = Settings(
        line_channel_access_token="dummy_token",
        line_channel_secret=TEST_CHANNEL_SECRET,
        gemini_api_key="dummy_gemini_key",
        gemini_image_model="gemini-nano-banana-2.1",
        public_base_url=TEST_PUBLIC_URL,
    )
    app = create_app(
        settings=settings,
        line_service=service,
        session_store=sessions,
        image_store=images,
    )
    return app, service, line_client, converter, images, sessions


def test_health_endpoint() -> None:
    app, *_ = _build_test_harness()
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "model": "gemini-nano-banana-2.1"}


def test_image_store_and_routes() -> None:
    clock = FakeClock()
    app, _, _, _, images, _ = _build_test_harness(clock=clock)
    client = TestClient(app)

    full = _make_jpeg_bytes(600, 600, (10, 20, 30))
    preview = _make_jpeg_bytes(240, 240, (40, 50, 60))
    token = images.save(full, preview)

    r_full = client.get(f"/images/{token}.jpg")
    assert r_full.status_code == 200
    assert r_full.headers["content-type"] == "image/jpeg"
    assert r_full.content == full

    r_prev = client.get(f"/images/{token}_preview.jpg")
    assert r_prev.status_code == 200
    assert r_prev.content == preview

    assert client.get("/images/nonexistent.jpg").status_code == 404

    clock.advance(1801)
    assert client.get(f"/images/{token}.jpg").status_code == 404


def test_style_command_parsing() -> None:
    # 必須有 !（或全形 ！ ）才喚醒；沒加前綴一律視為普通聊天忽略
    for ignored in ("動漫化", "吉卜力", "粉彩繪本", "說明", "取消", "改圖", "今天晚餐吃什麼", "!"):
        assert parse_text_command(ignored).kind == "none"

    cmd_default = parse_text_command("!改圖")
    assert cmd_default.kind == "style" and cmd_default.style_key == "pastel_manga" and cmd_default.extra_prompt == ""

    cmd_fullwidth = parse_text_command("！改圖")
    assert cmd_fullwidth.kind == "style" and cmd_fullwidth.style_key == "pastel_manga"

    cmd_anime = parse_text_command("!改圖 動漫化")
    assert cmd_anime.kind == "style" and cmd_anime.style_key == "anime"

    cmd_q = parse_text_command("!改圖 Q版")
    assert cmd_q.kind == "style" and cmd_q.style_key == "chibi"

    cmd_3d = parse_text_command("!改圖 3D")
    assert cmd_3d.kind == "style" and cmd_3d.style_key == "pixar"

    for kw in ("粉彩繪本", "少女漫畫", "繪本風"):
        cmd_pastel = parse_text_command(f"!改圖 {kw}")
        assert cmd_pastel.kind == "style" and cmd_pastel.style_key == "pastel_manga"

    # !改圖 直接接補充指示時，套用預設畫風並保留額外要求
    cmd_default_extra = parse_text_command("!改圖 背景改成櫻花")
    assert cmd_default_extra.kind == "style"
    assert cmd_default_extra.style_key == "pastel_manga"
    assert cmd_default_extra.extra_prompt == "背景改成櫻花"

    cmd_colon = parse_text_command("!改圖 吉卜力：加上夕陽")
    assert cmd_colon.kind == "style"
    assert cmd_colon.style_key == "ghibli"
    assert cmd_colon.extra_prompt == "加上夕陽"

    assert parse_text_command("!說明").kind == "help"
    assert parse_text_command("！取消").kind == "cancel"
    assert parse_text_command("!未知指令").kind == "none"


def test_group_flow_ignores_unarmed_photo() -> None:
    _, service, line_client, converter, _, _ = _build_test_harness()
    img_event = _parse_single_event(_make_image_payload(user_id="U_DAD", group_id="G_FAMILY"))
    asyncio.run(service.handle_event(img_event, TEST_PUBLIC_URL))

    assert line_client.downloaded_ids == []
    assert line_client.loading_calls == []
    assert converter.calls == []
    assert line_client.replies == []
    assert line_client.pushes == []


def test_group_flow_arm_convert_and_consume() -> None:
    app, service, line_client, converter, _, _ = _build_test_harness()
    client = TestClient(app)

    # 1. 輸入喚醒指令「!改圖 吉卜力」
    txt_event = _parse_single_event(_make_text_payload("!改圖 吉卜力", user_id="U_MOM", group_id="G_FAMILY", reply_token="rt_1"))
    asyncio.run(service.handle_event(txt_event, TEST_PUBLIC_URL))

    assert len(line_client.replies) == 1
    wake_msg = line_client.replies[0][1][0]
    assert isinstance(wake_msg, TextMessage)
    assert "吉卜力" in wake_msg.text
    assert wake_msg.quick_reply is not None
    assert wake_msg.quick_reply.items[0].action.text.startswith("!改圖 ")

    # 2. 接著上傳照片，應觸發改圖並回傳 ImageMessage，且完成後不再附帶 Quick Reply 狀態欄
    img_event = _parse_single_event(_make_image_payload(user_id="U_MOM", group_id="G_FAMILY", reply_token="rt_2"))
    asyncio.run(service.handle_event(img_event, TEST_PUBLIC_URL))

    assert converter.calls == [("ghibli", "")]
    assert len(line_client.replies) == 2
    reply_token, messages = line_client.replies[1]
    assert reply_token == "rt_2"
    assert len(messages) == 2
    assert isinstance(messages[0], ImageMessage)
    assert isinstance(messages[1], TextMessage)
    assert "吉卜力" in messages[1].text
    assert "NT$" in messages[1].text
    assert "休眠" in messages[1].text
    assert messages[0].quick_reply is None
    assert messages[1].quick_reply is None
    assert messages[0].original_content_url.startswith(f"{TEST_PUBLIC_URL}/images/")
    assert messages[0].preview_image_url.endswith("_preview.jpg")

    # 確認該 URL 真的能透過 FastAPI 下載到圖片
    path = messages[0].original_content_url.replace(TEST_PUBLIC_URL, "")
    assert client.get(path).status_code == 200

    # 3. 同一人再傳第二張日常照片，應恢復休眠完全忽略（不下載、不改圖、不回覆）
    img_event_2 = _parse_single_event(_make_image_payload(message_id="msg_img_2", user_id="U_MOM", group_id="G_FAMILY", reply_token="rt_3"))
    asyncio.run(service.handle_event(img_event_2, TEST_PUBLIC_URL))
    assert line_client.downloaded_ids == ["msg_img_1"]
    assert len(converter.calls) == 1
    assert len(line_client.replies) == 2


def test_group_flow_isolates_different_users() -> None:
    _, service, line_client, converter, _, _ = _build_test_harness()

    # 媽媽打 !改圖 動漫化
    txt_mom = _parse_single_event(_make_text_payload("!改圖 動漫化", user_id="U_MOM", group_id="G_FAMILY"))
    asyncio.run(service.handle_event(txt_mom, TEST_PUBLIC_URL))

    # 爸爸此時傳照片不應該吃掉媽媽的改圖預約，且不該被下載
    img_dad = _parse_single_event(_make_image_payload(message_id="msg_dad", user_id="U_DAD", group_id="G_FAMILY"))
    asyncio.run(service.handle_event(img_dad, TEST_PUBLIC_URL))
    assert line_client.downloaded_ids == []
    assert converter.calls == []

    # 媽媽隨後傳照片依然成功改圖
    img_mom = _parse_single_event(_make_image_payload(message_id="msg_mom", user_id="U_MOM", group_id="G_FAMILY"))
    asyncio.run(service.handle_event(img_mom, TEST_PUBLIC_URL))
    assert converter.calls == [("anime", "")]
    assert len(line_client.replies) == 2


def test_group_flow_ttl_expiration_and_cancel() -> None:
    clock = FakeClock()
    _, service, line_client, converter, _, _ = _build_test_harness(clock=clock, pending_ttl_seconds=180)

    # 逾時測試
    txt_event = _parse_single_event(_make_text_payload("!改圖 新海誠風", user_id="U_SIS", group_id="G_FAMILY"))
    asyncio.run(service.handle_event(txt_event, TEST_PUBLIC_URL))
    clock.advance(200)

    img_event = _parse_single_event(_make_image_payload(user_id="U_SIS", group_id="G_FAMILY"))
    asyncio.run(service.handle_event(img_event, TEST_PUBLIC_URL))
    assert converter.calls == []

    # 取消指令測試：取消後不附帶 Quick Reply 狀態欄
    txt_event_2 = _parse_single_event(_make_text_payload("!改圖 3D", user_id="U_SIS", group_id="G_FAMILY", reply_token="rt_a"))
    asyncio.run(service.handle_event(txt_event_2, TEST_PUBLIC_URL))
    cancel_event = _parse_single_event(_make_text_payload("!取消", user_id="U_SIS", group_id="G_FAMILY", reply_token="rt_b"))
    asyncio.run(service.handle_event(cancel_event, TEST_PUBLIC_URL))
    assert "取消" in line_client.replies[-1][1][0].text
    assert line_client.replies[-1][1][0].quick_reply is None

    img_event_2 = _parse_single_event(_make_image_payload(user_id="U_SIS", group_id="G_FAMILY"))
    asyncio.run(service.handle_event(img_event_2, TEST_PUBLIC_URL))
    assert converter.calls == []


def test_dm_flow_requires_wake_and_sleeps_after_image() -> None:
    _, service, line_client, converter, _, _ = _build_test_harness()

    # 私訊未先打 !改圖 直接傳聊天或圖片：應完全靜默忽略（不下載、不顯示載入、不回覆）
    dm_chat = _parse_single_event(_make_text_payload("哈囉早安", user_id="U_MOM", group_id=None, reply_token="rt_dm_0"))
    asyncio.run(service.handle_event(dm_chat, TEST_PUBLIC_URL))
    dm_img_0 = _parse_single_event(_make_image_payload(message_id="msg_dm_0", user_id="U_MOM", group_id=None, reply_token="rt_dm_0b"))
    asyncio.run(service.handle_event(dm_img_0, TEST_PUBLIC_URL))
    assert line_client.replies == []
    assert line_client.downloaded_ids == []
    assert line_client.loading_calls == []
    assert converter.calls == []

    # 私訊先打 !改圖 喚醒，再傳圖應使用預設粉彩繪本並於完成後收起 Quick Reply
    dm_wake = _parse_single_event(_make_text_payload("!改圖", user_id="U_MOM", group_id=None, reply_token="rt_dm_wake"))
    asyncio.run(service.handle_event(dm_wake, TEST_PUBLIC_URL))
    assert line_client.replies[0][1][0].quick_reply is not None

    dm_img_1 = _parse_single_event(_make_image_payload(message_id="msg_dm_1", user_id="U_MOM", group_id=None, reply_token="rt_dm_1"))
    asyncio.run(service.handle_event(dm_img_1, TEST_PUBLIC_URL))
    assert converter.calls == [("pastel_manga", "")]
    assert line_client.loading_calls == ["U_MOM"]
    assert len(line_client.replies[1][1]) == 2
    assert isinstance(line_client.replies[1][1][0], ImageMessage)
    assert isinstance(line_client.replies[1][1][1], TextMessage)
    assert "粉彩繪本" in line_client.replies[1][1][1].text
    assert "NT$" in line_client.replies[1][1][1].text
    assert line_client.replies[1][1][0].quick_reply is None
    assert line_client.replies[1][1][1].quick_reply is None

    # 畫完已自動休眠：緊接著再傳一張圖不該觸發
    dm_img_sleep = _parse_single_event(_make_image_payload(message_id="msg_dm_sleep", user_id="U_MOM", group_id=None, reply_token="rt_dm_sleep"))
    asyncio.run(service.handle_event(dm_img_sleep, TEST_PUBLIC_URL))
    assert len(converter.calls) == 1

    # 重新輸入「!改圖 韓漫」後再傳圖
    dm_switch = _parse_single_event(_make_text_payload("!改圖 韓漫", user_id="U_MOM", group_id=None, reply_token="rt_dm_2"))
    asyncio.run(service.handle_event(dm_switch, TEST_PUBLIC_URL))
    dm_img_2 = _parse_single_event(_make_image_payload(message_id="msg_dm_2", user_id="U_MOM", group_id=None, reply_token="rt_dm_3"))
    asyncio.run(service.handle_event(dm_img_2, TEST_PUBLIC_URL))

    assert converter.calls == [("pastel_manga", ""), ("manhwa", "")]


def test_webhook_invalid_signature_returns_400() -> None:
    app, *_ = _build_test_harness()
    client = TestClient(app)

    payload = json.dumps(_make_text_payload("!改圖"))
    resp = client.post(
        "/callback",
        content=payload,
        headers={"X-Line-Signature": "wrong-signature", "Content-Type": "application/json"},
    )
    assert resp.status_code == 400


def test_webhook_valid_signature_dispatches_background() -> None:
    app, _, line_client, *_ = _build_test_harness()
    client = TestClient(app)

    body = json.dumps(_make_text_payload("!改圖 動漫化", user_id="U_BRO", group_id="G_FAMILY"))
    sig = _sign_line_body(body)
    resp = client.post(
        "/callback",
        content=body,
        headers={"X-Line-Signature": sig, "Content-Type": "application/json"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    # FastAPI TestClient 會同步執行完 BackgroundTasks，因此可直接驗證結果
    assert len(line_client.replies) == 1
    assert "日系動漫" in line_client.replies[0][1][0].text


def test_gemini_empty_image_handled_gracefully() -> None:
    # 驗證 GeminiAnimeConverter 本身在 output_image=None 時會拋出 ImageGenerationError
    fake_genai_client = SimpleNamespace(
        interactions=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(output_image=None, output_text="safety blocked")
        )
    )
    conv = GeminiAnimeConverter(api_key="dummy", client=fake_genai_client)
    with pytest.raises(ImageGenerationError):
        conv.convert_sync(_make_jpeg_bytes(), "anime")

    # 驗證 LineBotService 會妥善回覆友善繁中提示，且不附帶 Quick Reply
    _, service, line_client, *_ = _build_test_harness(
        converter_error=ImageGenerationError("這張照片可能剛好觸發 AI 安全過濾，請換一張試試看")
    )
    dm_wake = _parse_single_event(_make_text_payload("!改圖", user_id="U_MOM", group_id=None, reply_token="rt_w"))
    asyncio.run(service.handle_event(dm_wake, TEST_PUBLIC_URL))
    dm_img = _parse_single_event(_make_image_payload(user_id="U_MOM", group_id=None, reply_token="rt_err"))
    asyncio.run(service.handle_event(dm_img, TEST_PUBLIC_URL))
    assert len(line_client.replies) == 2
    assert isinstance(line_client.replies[1][1][0], TextMessage)
    assert "安全過濾" in line_client.replies[1][1][0].text
    assert line_client.replies[1][1][0].quick_reply is None


def test_image_preprocess_and_postprocess() -> None:
    # 建立超大 3000x2000 圖片，確認前處理縮至 <= 1600
    huge = _make_jpeg_bytes(3000, 2000)
    prepared, mime = prepare_input_image(huge, max_side=1600)
    assert mime == "image/jpeg"
    with Image.open(BytesIO(prepared)) as img:
        assert max(img.size) == 1600

    full_jpeg, preview_jpeg = encode_line_images(prepared)
    with Image.open(BytesIO(preview_jpeg)) as prev_img:
        assert max(prev_img.size) <= 480
    assert len(full_jpeg) > 0


def test_reply_fallback_to_push_when_reply_fails() -> None:
    _, service, line_client, converter, _, _ = _build_test_harness(
        fail_reply=True, allow_push_fallback=True
    )
    dm_wake = _parse_single_event(_make_text_payload("!改圖", user_id="U_MOM", group_id=None, reply_token="rt_w"))
    asyncio.run(service.handle_event(dm_wake, TEST_PUBLIC_URL))
    dm_img = _parse_single_event(_make_image_payload(user_id="U_MOM", group_id=None, reply_token="rt_expired"))
    asyncio.run(service.handle_event(dm_img, TEST_PUBLIC_URL))

    assert converter.calls == [("pastel_manga", "")]
    assert line_client.replies == []
    assert len(line_client.pushes) == 1
    to_id, messages = line_client.pushes[0]
    assert to_id == "U_MOM"
    assert len(messages) == 2
    assert isinstance(messages[0], ImageMessage)
    assert isinstance(messages[1], TextMessage)
    assert "NT$" in messages[1].text
    assert messages[1].quick_reply is None


def test_cost_estimation_with_usage_and_fallback() -> None:
    usage = SimpleNamespace(
        total_input_tokens=560,
        total_thought_tokens=100,
        total_output_tokens=1140,
        output_tokens_by_modality=[
            SimpleNamespace(modality="image", tokens=1120),
            SimpleNamespace(modality="text", tokens=20),
        ],
    )
    cost_usd, in_tok, out_tok = estimate_cost_usd("gemini-nano-banana-2.1", "1K", usage=usage)
    expected = (560 / 1_000_000) * 1.50 + (120 / 1_000_000) * 7.50 + (1120 / 1_000_000) * 30.00
    assert cost_usd == pytest.approx(expected)
    assert in_tok == 560
    assert out_tok == 1140

    nb_fallback_usd, _, _ = estimate_cost_usd("gemini-nano-banana-2.1", "1K", usage=None)
    assert nb_fallback_usd == pytest.approx(0.03444)

    pro_fallback_usd, _, _ = estimate_cost_usd("gemini-3-pro-image", "1K", usage=None)
    assert pro_fallback_usd == pytest.approx(0.13512)


def test_gemini_429_returns_friendly_quota_error() -> None:
    def _raise_429(**kwargs: Any) -> None:
        raise RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded")

    fake_genai_client = SimpleNamespace(interactions=SimpleNamespace(create=_raise_429))
    conv = GeminiAnimeConverter(api_key="dummy", client=fake_genai_client)
    with pytest.raises(ImageGenerationError) as exc_info:
        conv.convert_sync(_make_jpeg_bytes(), "anime")
    msg = str(exc_info.value)
    assert "429" in msg
    assert "計費" in msg

    # 同時驗證預設 http_options（timeout + retry_options）可正常初始化 genai.Client
    real_init_conv = GeminiAnimeConverter(api_key="dummy_key_only_for_init")
    assert real_init_conv is not None


def test_image_conversion_timeout_releases_job_lock() -> None:
    class SlowConverter:
        async def convert(
            self, image_bytes: bytes, style_key: str, extra_prompt: str = ""
        ) -> ConversionResult:
            await asyncio.sleep(0.2)
            return ConversionResult(
                full_jpeg=_make_jpeg_bytes(64, 64),
                preview_jpeg=_make_jpeg_bytes(32, 32),
                cost_usd=0.0345,
                cost_twd=0.0345 * 32.5,
            )

    clk = FakeClock()
    sessions = SessionStore(clock=clk)
    images = ImageStore(ttl_seconds=1800, clock=clk)
    line_client = FakeLineClient()
    service = LineBotService(
        line_client=line_client,
        converter=SlowConverter(),
        session_store=sessions,
        image_store=images,
        conversion_timeout_seconds=0.05,
    )

    dm_wake_1 = _parse_single_event(_make_text_payload("!改圖", user_id="U_MOM", group_id=None, reply_token="rt_w_1"))
    asyncio.run(service.handle_event(dm_wake_1, TEST_PUBLIC_URL))
    dm_img_1 = _parse_single_event(
        _make_image_payload(user_id="U_MOM", group_id=None, reply_token="rt_to_1")
    )
    asyncio.run(service.handle_event(dm_img_1, TEST_PUBLIC_URL))
    assert len(line_client.replies) == 2
    assert "逾時" in line_client.replies[1][1][0].text

    # 確認鎖定已被釋放：改為快速轉換器並重新 !改圖 喚醒後，下一次傳圖不會被誤擋
    service._converter = FakeConverter()
    dm_wake_2 = _parse_single_event(_make_text_payload("!改圖", user_id="U_MOM", group_id=None, reply_token="rt_w_2"))
    asyncio.run(service.handle_event(dm_wake_2, TEST_PUBLIC_URL))
    dm_img_2 = _parse_single_event(
        _make_image_payload(user_id="U_MOM", group_id=None, reply_token="rt_to_2")
    )
    asyncio.run(service.handle_event(dm_img_2, TEST_PUBLIC_URL))
    assert len(line_client.replies) == 4
    assert isinstance(line_client.replies[3][1][0], ImageMessage)
