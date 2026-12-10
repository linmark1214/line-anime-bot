"""畫風預設集與繁體中文指令解析。"""

from dataclasses import dataclass
from typing import Literal
import unicodedata


@dataclass(frozen=True)
class StylePreset:
    """單一 AI 改圖畫風定義。"""

    key: str
    display_name: str
    keywords: tuple[str, ...]
    short_desc: str
    prompt: str


DEFAULT_STYLE_KEY = "pastel_manga"

_COMMON_PRESERVATION_RULES = (
    "Faithfully preserve every person's facial features, likeness, age, gender, "
    "number of people, poses, expressions, hairstyles, outfits, and overall scene "
    "composition from the original photo. Only transform the visual rendering style. "
    "Do not add any text, captions, signatures, or watermarks."
)

STYLE_PRESETS: dict[str, StylePreset] = {
    "anime": StylePreset(
        key="anime",
        display_name="日系動漫",
        keywords=("動漫化", "轉動漫", "動漫", "日系動漫", "動漫風", "二次元"),
        short_desc="精緻日系動畫電影線條與柔和光影",
        prompt=(
            "Transform this photo into high-quality modern Japanese anime illustration style, "
            "featuring clean expressive line art, vibrant cel shading, soft rim lighting, "
            "and detailed anime eyes while keeping the original characters recognizable. "
            + _COMMON_PRESERVATION_RULES
        ),
    ),
    "ghibli": StylePreset(
        key="ghibli",
        display_name="吉卜力",
        keywords=("吉卜力", "吉卜力風", "宮崎駿", "手繪風"),
        short_desc="溫暖療癒的手繪水彩動畫感",
        prompt=(
            "Transform this photo into a warm nostalgic hand-drawn classic Japanese studio "
            "animation film style, with soft gouache and watercolor painted backgrounds, "
            "gentle natural sunlight, rich warm colors, and organic brushwork. "
            + _COMMON_PRESERVATION_RULES
        ),
    ),
    "chibi": StylePreset(
        key="chibi",
        display_name="Q版公仔",
        keywords=("q版", "q版公仔", "公仔", "盲盒", "可愛q版"),
        short_desc="圓潤可愛二頭身公仔與柔焦質感",
        prompt=(
            "Transform the subjects in this photo into adorable chibi-style cute anime "
            "collectible characters with slightly enlarged expressive heads, bright sparkling "
            "eyes, soft pastel lighting, and charming miniature aesthetic while keeping "
            "each person's outfit, hairstyle, and recognizable traits. "
            + _COMMON_PRESERVATION_RULES
        ),
    ),
    "manhwa": StylePreset(
        key="manhwa",
        display_name="韓漫風",
        keywords=("韓漫", "韓漫風", "條漫", "唯美漫畫"),
        short_desc="精緻唯美韓系彩色條漫質感",
        prompt=(
            "Transform this photo into polished modern Korean webtoon (manhwa) full-color "
            "digital illustration style, with sleek refined line work, luminous skin "
            "rendering, dramatic soft gradients, and glamorous editorial lighting. "
            + _COMMON_PRESERVATION_RULES
        ),
    ),
    "shinkai": StylePreset(
        key="shinkai",
        display_name="新海誠風",
        keywords=("新海誠", "新海誠風", "電影動漫", "光影動漫"),
        short_desc="通透湛藍天空與極致光影折射感",
        prompt=(
            "Transform this photo into a breathtaking Makoto Shinkai-inspired cinematic "
            "anime aesthetic, featuring luminous atmospheric scattering, vivid sky blues "
            "and golden lens-flare highlights, crisp reflections, and hyper-detailed scenery. "
            + _COMMON_PRESERVATION_RULES
        ),
    ),
    "pixar": StylePreset(
        key="pixar",
        display_name="3D 動畫",
        keywords=("3d", "3d動畫", "皮克斯", "皮克斯風"),
        short_desc="立體圓潤 3D 動畫電影質感",
        prompt=(
            "Transform this photo into a charming 3D animated feature film style, featuring "
            "stylized smooth facial geometry, expressive oversized eyes, rich subsurface "
            "scattering skin shading, detailed fabric textures, and warm cinematic studio lighting. "
            + _COMMON_PRESERVATION_RULES
        ),
    ),
    "pastel_manga": StylePreset(
        key="pastel_manga",
        display_name="粉彩繪本",
        keywords=("粉彩繪本", "少女漫畫", "繪本風", "繪本", "粉彩", "粉彩漫畫", "手繪繪本", "少女風", "改圖"),
        short_desc="細緻手繪墨線、柔嫩粉彩水彩與星光閃點",
        prompt=(
            "Transform this photo into a dreamy Japanese shojo manga and pastel storybook "
            "illustration style: render both characters and the entire background (architecture, "
            "foliage, flowers, furniture, and props) with delicate dark-brown hand-drawn ink "
            "outlines, bright high-key pastel watercolor and colored-pencil shading, soft creamy "
            "backlit glow, expressive large sparkling anime eyes, cute rounded storybook facial "
            "proportions with soft rosy blush and tiny hatch lines on the cheeks, and subtle "
            "floating white starlight sparkles in the air. "
            + _COMMON_PRESERVATION_RULES
        ),
    ),
}

STYLE_ORDER: tuple[str, ...] = (
    "pastel_manga",
    "anime",
    "ghibli",
    "chibi",
    "manhwa",
    "shinkai",
    "pixar",
)

HELP_KEYWORDS: frozenset[str] = frozenset(
    {"說明", "幫助", "畫風", "風格", "選單", "help", "menu", "?"}
)
CANCEL_KEYWORDS: frozenset[str] = frozenset({"取消", "cancel"})

# 依關鍵字長度由長到短排序，避免短關鍵字（如「動漫」）搶先匹配長關鍵字（「日系動漫」）
_KEYWORD_INDEX: list[tuple[str, str]] = sorted(
    [
        (kw.lower(), preset.key)
        for preset in STYLE_PRESETS.values()
        for kw in preset.keywords
    ],
    key=lambda item: len(item[0]),
    reverse=True,
)


@dataclass(frozen=True)
class ParsedCommand:
    """文字訊息解析結果。"""

    kind: Literal["style", "help", "cancel", "none"]
    style_key: str = DEFAULT_STYLE_KEY
    extra_prompt: str = ""


def _normalize_text(text: str) -> str:
    """將全形轉半形並去除前後空白。"""
    return unicodedata.normalize("NFKC", text).strip()


def parse_text_command(text: str) -> ParsedCommand:
    """解析使用者輸入的文字是否為以 `!` 開頭的喚醒指令。"""
    normalized = _normalize_text(text)
    if not normalized.startswith("!"):
        return ParsedCommand(kind="none")

    body = normalized[1:].strip()
    if not body:
        return ParsedCommand(kind="none")

    lowered = body.lower()

    if lowered in HELP_KEYWORDS:
        return ParsedCommand(kind="help")

    if lowered in CANCEL_KEYWORDS:
        return ParsedCommand(kind="cancel")

    if body.startswith("改圖"):
        after = body[len("改圖") :]
        if not after:
            return ParsedCommand(kind="style", style_key=DEFAULT_STYLE_KEY, extra_prompt="")

        if after[0] not in (" ", "\t", ":", ",", "\n"):
            return ParsedCommand(kind="none")

        rest = after.lstrip(" \t:,\n").strip()
        if not rest:
            return ParsedCommand(kind="style", style_key=DEFAULT_STYLE_KEY, extra_prompt="")

        rest_lower = rest.lower()
        for keyword, style_key in _KEYWORD_INDEX:
            if rest_lower == keyword:
                return ParsedCommand(kind="style", style_key=style_key, extra_prompt="")

            if rest_lower.startswith(keyword):
                tail = rest[len(keyword) :]
                if tail and tail[0] in (" ", "\t", ":", ",", "\n"):
                    extra = tail.lstrip(" \t:,\n").strip()
                    return ParsedCommand(kind="style", style_key=style_key, extra_prompt=extra)

        return ParsedCommand(kind="style", style_key=DEFAULT_STYLE_KEY, extra_prompt=rest)

    return ParsedCommand(kind="none")


def get_style_preset(style_key: str) -> StylePreset:
    """依 style_key 取得畫風，若不存在則回退預設畫風。"""
    return STYLE_PRESETS.get(style_key, STYLE_PRESETS[DEFAULT_STYLE_KEY])


def build_prompt(style_key: str, extra_prompt: str = "") -> str:
    """組合風格提示詞與使用者補充要求。"""
    preset = get_style_preset(style_key)
    cleaned_extra = extra_prompt.strip()
    if not cleaned_extra:
        return preset.prompt
    return (
        f"{preset.prompt}\n\n"
        f"Additional user request (apply naturally while preserving likeness): {cleaned_extra}"
    )


def format_help_message(is_group: bool = True) -> str:
    """產生親切、簡潔的繁體中文操作說明。"""
    style_lines = "\n".join(
        f"• {STYLE_PRESETS[k].display_name}（{STYLE_PRESETS[k].short_desc}）"
        for k in STYLE_ORDER
    )
    return (
        "🎨 家庭動漫改圖小幫手\n\n"
        "💤 平時機器人會保持完全休眠，不會已讀、記錄或打擾平常的聊天與照片。\n\n"
        "📌 使用方式（群組／私訊皆同）：\n"
        "1️⃣ 輸入 `!改圖` 喚醒機器人（也可指定畫風，例如：`!改圖 吉卜力` 或 `!改圖 背景改成櫻花`）\n"
        "2️⃣ 在 3 分鐘內上傳 1 張要改圖的照片，我就會畫好回傳！\n"
        "3️⃣ 畫完後機器人會自動切回休眠，底部按鈕也會收起。\n\n"
        "💡 其他指令：`!說明`（看說明）、`!取消`（取消本次預約）\n\n"
        f"✨ 支援畫風（目前預設：{STYLE_PRESETS[DEFAULT_STYLE_KEY].display_name}）：\n{style_lines}"
    )
