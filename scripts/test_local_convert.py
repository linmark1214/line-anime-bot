"""本機測試小工具：不需設定 LINE Bot 即可先用真實照片測試 Gemini 動漫改圖效果。"""

import argparse
from pathlib import Path
import sys

# 確保從專案根目錄或 scripts/ 直接執行時都能正確匯入 src
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import get_settings
from src.gemini_service import GeminiAnimeConverter
from src.styles import STYLE_ORDER, STYLE_PRESETS


def main() -> int:
    parser = argparse.ArgumentParser(
        description="本機測試 Gemini AI 動漫風照片改圖",
    )
    parser.add_argument("input_image", type=Path, help="要轉換的本地照片路徑（JPG/PNG）")
    parser.add_argument(
        "--style",
        default="anime",
        choices=STYLE_ORDER,
        help="畫風代碼（預設 anime）",
    )
    parser.add_argument(
        "--extra",
        default="",
        help="額外補充要求（例如：背景改成櫻花）",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="輸出成品 JPEG 路徑（預設 output/<原檔名>_<畫風>.jpg）",
    )
    args = parser.parse_args()

    if not args.input_image.is_file():
        print(f"找不到輸入圖片：{args.input_image}", file=sys.stderr)
        return 1

    settings = get_settings()
    settings.require_gemini_key()

    preset = STYLE_PRESETS[args.style]
    out_path = args.out or (
        PROJECT_ROOT / "output" / f"{args.input_image.stem}_{preset.key}.jpg"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)

    print(f"🎨 開始轉換：{args.input_image.name} -> 【{preset.display_name}】（模型：{settings.gemini_image_model}）")
    converter = GeminiAnimeConverter(
        api_key=settings.gemini_api_key,
        model=settings.gemini_image_model,
        image_size=settings.gemini_image_size,
        usd_to_twd=settings.usd_to_twd,
    )

    raw_bytes = args.input_image.read_bytes()
    result = converter.convert_sync(
        raw_bytes, style_key=preset.key, extra_prompt=args.extra
    )
    out_path.write_bytes(result.full_jpeg)
    print(f"✅ 轉換完成！成品已儲存至：{out_path}")
    print(f"💰 本次生圖預估花費：約 NT$ {result.cost_twd:.2f} 元（US$ {result.cost_usd:.4f}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
