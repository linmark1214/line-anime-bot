"""Gemini Nano Banana 2.1 圖生圖改圖服務、成本估算與 Pillow 影像處理。"""

import asyncio
import base64
from dataclasses import dataclass
from io import BytesIO
import logging
import time
from typing import Any, Optional

from google import genai
from PIL import Image, ImageOps

from src.styles import build_prompt

logger = logging.getLogger(__name__)


class ImageGenerationError(Exception):
    """對使用者友善的圖片轉換失敗例外。"""


@dataclass(frozen=True)
class ModelPricing:
    """Gemini 影像模型官方計價參數（單位：USD）。"""

    input_per_m: float
    text_output_per_m: float
    image_output_per_m: float
    fallback_per_image: dict[str, float]


MODEL_PRICING: dict[str, ModelPricing] = {
    "gemini-nano-banana-2.1": ModelPricing(
        input_per_m=1.50,
        text_output_per_m=7.50,
        image_output_per_m=30.00,
        fallback_per_image={"1K": 0.0336, "2K": 0.0504, "4K": 0.1134},
    ),
    "gemini-3.1-flash-lite-image": ModelPricing(
        input_per_m=0.25,
        text_output_per_m=1.50,
        image_output_per_m=30.00,
        fallback_per_image={"1K": 0.0336},
    ),
    "gemini-3.1-flash-image": ModelPricing(
        input_per_m=0.50,
        text_output_per_m=3.00,
        image_output_per_m=60.00,
        fallback_per_image={"512": 0.045, "1K": 0.067, "2K": 0.101, "4K": 0.151},
    ),
    "gemini-3-pro-image": ModelPricing(
        input_per_m=2.00,
        text_output_per_m=12.00,
        image_output_per_m=120.00,
        fallback_per_image={"1K": 0.134, "2K": 0.134, "4K": 0.24},
    ),
}

DEFAULT_PRICING_MODEL = "gemini-nano-banana-2.1"


@dataclass(frozen=True)
class ConversionResult:
    """單張照片改圖結果與預估 API 花費。"""

    full_jpeg: bytes
    preview_jpeg: bytes
    cost_usd: float
    cost_twd: float
    input_tokens: int = 0
    output_tokens: int = 0


def estimate_cost_usd(
    model: str, image_size: str, usage: Any = None
) -> tuple[float, int, int]:
    """依 Interactions API usage 與官方定價估算單張美元花費，回傳 (cost_usd, input_tokens, output_tokens)。"""
    pricing = MODEL_PRICING.get(model, MODEL_PRICING[DEFAULT_PRICING_MODEL])
    size_key = image_size.upper().strip()
    fallback_image_usd = pricing.fallback_per_image.get(
        size_key,
        pricing.fallback_per_image.get("1K", next(iter(pricing.fallback_per_image.values()))),
    )

    if usage is None:
        estimated_input_usd = (560 / 1_000_000) * pricing.input_per_m
        return estimated_input_usd + fallback_image_usd, 0, 0

    input_tokens = int(
        getattr(usage, "total_input_tokens", None)
        or getattr(usage, "initial_input_tokens", None)
        or 0
    )
    thought_tokens = int(getattr(usage, "total_thought_tokens", None) or 0)
    total_output_tokens = int(getattr(usage, "total_output_tokens", None) or 0)

    image_output_tokens = 0
    text_output_tokens = 0
    modality_list = getattr(usage, "output_tokens_by_modality", None) or []
    for entry in modality_list:
        modality = str(getattr(entry, "modality", "") or "").lower()
        tokens = int(getattr(entry, "tokens", None) or 0)
        if modality == "image":
            image_output_tokens += tokens
        else:
            text_output_tokens += tokens

    # 若未回傳 modality 拆分，將 total_output_tokens 計為圖片輸出 tokens
    if image_output_tokens == 0 and text_output_tokens == 0 and total_output_tokens > 0:
        image_output_tokens = total_output_tokens

    input_cost = (input_tokens / 1_000_000) * pricing.input_per_m
    text_thought_cost = ((text_output_tokens + thought_tokens) / 1_000_000) * pricing.text_output_per_m
    image_cost = (image_output_tokens / 1_000_000) * pricing.image_output_per_m
    if image_cost <= 0:
        image_cost = fallback_image_usd

    output_tokens = total_output_tokens or (image_output_tokens + text_output_tokens)
    return input_cost + text_thought_cost + image_cost, input_tokens, output_tokens


def prepare_input_image(raw_bytes: bytes, max_side: int = 1600) -> tuple[bytes, str]:
    """修正手機直拍 EXIF 旋轉、等比例縮放過大照片並轉為標準 JPEG。"""
    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            transposed = ImageOps.exif_transpose(img)
            rgb = transposed.convert("RGB")
            width, height = rgb.size
            longest = max(width, height)
            if longest > max_side:
                scale = max_side / float(longest)
                new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
                rgb = rgb.resize(new_size, Image.Resampling.LANCZOS)

            buf = BytesIO()
            rgb.save(buf, format="JPEG", quality=90, optimize=True)
            return buf.getvalue(), "image/jpeg"
    except Exception as exc:
        raise ImageGenerationError("這張照片格式似乎無法讀取，請換一張常見的 JPG 或 PNG 照片試試看！") from exc


def encode_line_images(raw_output_bytes: bytes) -> tuple[bytes, bytes]:
    """將 Gemini 輸出轉為 LINE 專用原圖 JPEG（<10MB）與縮圖預覽 JPEG（<1MB）。"""
    try:
        with Image.open(BytesIO(raw_output_bytes)) as img:
            rgb = img.convert("RGB")

            full_buf = BytesIO()
            rgb.save(full_buf, format="JPEG", quality=90, optimize=True)

            preview = rgb.copy()
            preview.thumbnail((480, 480), Image.Resampling.LANCZOS)
            preview_buf = BytesIO()
            preview.save(preview_buf, format="JPEG", quality=80, optimize=True)

            return full_buf.getvalue(), preview_buf.getvalue()
    except Exception as exc:
        raise ImageGenerationError("圖片後處理時發生異常，請再試一次！") from exc


class GeminiAnimeConverter:
    """封裝 Google GenAI Interactions API 進行照片動漫風格轉換。"""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-nano-banana-2.1",
        image_size: str = "1K",
        usd_to_twd: float = 32.5,
        client: Optional[Any] = None,
    ) -> None:
        self._model = model
        self._image_size = image_size
        self._usd_to_twd = usd_to_twd
        if client is not None:
            self._client = client
        else:
            # 禁用長睡重試並設定合理逾時，避免 429 時背景執行緒卡死數分鐘
            self._client = genai.Client(
                api_key=api_key,
                http_options={
                    "timeout": 45000,
                    "retry_options": {"attempts": 1},
                },
            )

    def convert_sync(self, image_bytes: bytes, style_key: str, extra_prompt: str = "") -> ConversionResult:
        """同步執行照片風格轉換，回傳含預估花費的 ConversionResult。"""
        started = time.monotonic()
        prepared_bytes, mime_type = prepare_input_image(image_bytes)
        prompt = build_prompt(style_key, extra_prompt)
        logger.info("開始呼叫 Gemini 繪圖模型=%s 畫風=%s 尺寸=%s", self._model, style_key, self._image_size)

        try:
            interaction = self._client.interactions.create(
                model=self._model,
                input=[
                    {"type": "text", "text": prompt},
                    {
                        "type": "image",
                        "data": base64.b64encode(prepared_bytes).decode("utf-8"),
                        "mime_type": mime_type,
                    },
                ],
                response_format={
                    "type": "image",
                    "image_size": self._image_size,
                },
                store=False,
            )
        except Exception as exc:
            err_text = str(exc)
            status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
            if status_code == 429 or "429" in err_text or "RESOURCE_EXHAUSTED" in err_text:
                logger.error("Gemini API 429 / 額度限制: %s", exc)
                raise ImageGenerationError(
                    "AI 繪圖目前觸發額度限制（429），請確認 Google AI Studio 專案已啟用計費／試用金，或稍等幾秒再試 🙏"
                ) from exc
            logger.exception("呼叫 Gemini Interactions API 失敗: %s", exc)
            raise ImageGenerationError(
                "AI 繪圖服務目前忙碌或連線異常，請稍等一下再試一次 🙏"
            ) from exc

        output_image = getattr(interaction, "output_image", None)
        image_data = getattr(output_image, "data", None) if output_image is not None else None
        if not image_data:
            output_text = getattr(interaction, "output_text", None)
            logger.warning("Gemini 未回傳圖片內容，output_text=%s", output_text)
            raise ImageGenerationError(
                "這張照片可能剛好觸發 AI 安全過濾或無法轉換，請換一張光線清楚的照片再試試看 🎨"
            )

        try:
            raw_output = base64.b64decode(image_data)
        except Exception as exc:
            logger.exception("解碼 Gemini 圖片 base64 失敗: %s", exc)
            raise ImageGenerationError("AI 回傳的圖片資料無法解碼，請再試一次！") from exc

        full_jpeg, preview_jpeg = encode_line_images(raw_output)
        usage = getattr(interaction, "usage", None)
        cost_usd, input_tokens, output_tokens = estimate_cost_usd(
            self._model, self._image_size, usage=usage
        )
        cost_twd = cost_usd * self._usd_to_twd
        elapsed = time.monotonic() - started
        logger.info(
            "Gemini 繪圖完成：耗時=%.2fs 預估花費=NT$%.2f (US$%.4f)",
            elapsed,
            cost_twd,
            cost_usd,
        )
        return ConversionResult(
            full_jpeg=full_jpeg,
            preview_jpeg=preview_jpeg,
            cost_usd=cost_usd,
            cost_twd=cost_twd,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    async def convert(self, image_bytes: bytes, style_key: str, extra_prompt: str = "") -> ConversionResult:
        """於背景執行緒執行同步 Gemini 轉換，避免阻塞 FastAPI 事件迴圈。"""
        return await asyncio.to_thread(self.convert_sync, image_bytes, style_key, extra_prompt)
