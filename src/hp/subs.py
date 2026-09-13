"""timings→SRT/ASS/字幕オーバーレイPNG生成（FR-05）。カット内2行以内・全角N字/行で分割する。

焼き込みは PIL で字幕PNGを生成し ffmpeg の overlay で合成する方式を用いる。
理由: Homebrew等のffmpegは libass 無しでビルドされることがあり（`subtitles`
フィルタが 'No such filter' になる）、libass依存だとユーザー環境で字幕が焼けない。
overlay は全ffmpegビルドに存在するため、どの環境でも動作する。
参照用に SRT / ASS も併産する。
"""

from __future__ import annotations

import platform as _platform
from dataclasses import dataclass
from pathlib import Path

from hp.config import SubtitleConfig
from hp.formats import FormatPreset


@dataclass
class ResolvedSubtitleStyle:
    """cut → plan → config の順で解決済みのテロップ演出。"""
    font: str = "gothic"          # gothic | mincho | handwriting
    position: str = "bottom"      # bottom | center | top
    color: str = "#ffffff"        # 文字色 #rrggbb
    box: bool = True              # 半透明の背景帯を出すか
    size_scale: float = 1.0       # 既定サイズ比


@dataclass
class SubtitleCue:
    index: int
    start_sec: float
    end_sec: float
    lines: list[str]
    style: ResolvedSubtitleStyle | None = None


def wrap_text(text: str, max_chars_per_line: int, max_lines: int | None = None) -> list[str]:
    """文字数ベースで折り返す（日本語は分かち書きせず文字単位）。

    max_lines指定時はその行数に切り詰める（従来互換）。Noneなら全行を返す
    （長文はbuild_cuesが複数キューへ時分割する）。
    """
    text = text.strip()
    if not text:
        return []
    lines = [
        text[i : i + max_chars_per_line] for i in range(0, len(text), max_chars_per_line)
    ]
    if max_lines is not None:
        lines = lines[:max_lines]
    return lines


def _block_bounds(
    blocks: list[list[str]],
    start: float,
    end: float,
    word_ends: list[float],
) -> list[tuple[float, float]]:
    """複数ブロックをカット窓内に時分割する。境界は文字数比で置き、
    WordBoundary（絶対秒）があれば最寄りの単語末尾へスナップする（FR-05）。"""
    n = len(blocks)
    if n == 1:
        return [(start, end)]
    total_chars = sum(len(line) for b in blocks for line in b) or 1
    bounds: list[tuple[float, float]] = []
    cursor = start
    cum = 0
    # 最低表示時間。窓がブロック数に対して短すぎる場合は均等割りまで縮め、
    # 下限クランプが end を追い越して start>end の逆転キューを生むのを防ぐ。
    min_dur = min(0.3, max(0.0, (end - start) / n))
    for k, block in enumerate(blocks):
        if k == n - 1:
            bounds.append((cursor, end))
            break
        cum += sum(len(line) for line in block)
        target = start + (end - start) * (cum / total_chars)
        candidates = [t for t in word_ends if cursor < t < end]
        if candidates:
            target = min(candidates, key=lambda t: abs(t - target))
        # 各キューに最低表示時間を確保しつつ単調増加を維持
        target = max(cursor + min_dur, min(target, end - min_dur * (n - 1 - k)))
        bounds.append((cursor, target))
        cursor = target
    return bounds


def build_cues(
    subtitle_texts: list[str],
    windows: list[tuple[float, float]],
    max_chars_per_line: int,
    max_lines: int,
    word_ends_per_cut: list[list[float]] | None = None,
    styles_per_cut: list[ResolvedSubtitleStyle] | None = None,
) -> list[SubtitleCue]:
    """カットごとの字幕キューを作る。max_lines×max_charsに収まらない長文は
    複数キューへ時分割し、境界はWordBoundaryにスナップする（FR-05）。
    styles_per_cut を渡すと各キューにそのカットの解決済みスタイルを付与する。"""
    cues: list[SubtitleCue] = []
    index = 1
    for i, (text, (start, end)) in enumerate(zip(subtitle_texts, windows)):
        lines = wrap_text(text, max_chars_per_line)
        if not lines:
            continue
        blocks = [lines[j : j + max_lines] for j in range(0, len(lines), max_lines)]
        word_ends = (
            word_ends_per_cut[i]
            if word_ends_per_cut is not None and i < len(word_ends_per_cut)
            else []
        )
        style = (
            styles_per_cut[i]
            if styles_per_cut is not None and i < len(styles_per_cut)
            else None
        )
        for (bs, be), block in zip(_block_bounds(blocks, start, end, word_ends), blocks):
            cues.append(SubtitleCue(index=index, start_sec=bs, end_sec=be,
                                    lines=block, style=style))
            index += 1
    return cues


def _format_srt_time(sec: float) -> str:
    sec = max(0.0, sec)
    hours = int(sec // 3600)
    minutes = int((sec % 3600) // 60)
    seconds = int(sec % 60)
    millis = int(round((sec - int(sec)) * 1000))
    if millis == 1000:
        millis = 0
        seconds += 1
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def write_srt(cues: list[SubtitleCue], out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    blocks = []
    for cue in cues:
        blocks.append(
            f"{cue.index}\n"
            f"{_format_srt_time(cue.start_sec)} --> {_format_srt_time(cue.end_sec)}\n"
            f"{chr(10).join(cue.lines)}\n"
        )
    out_path.write_text("\n".join(blocks), encoding="utf-8")
    return out_path


def _format_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    hours = int(sec // 3600)
    minutes = int((sec % 3600) // 60)
    seconds = sec % 60
    return f"{hours}:{minutes:02d}:{seconds:05.2f}"


def write_ass(
    cues: list[SubtitleCue],
    out_path: Path,
    fmt: FormatPreset,
    style: SubtitleConfig,
) -> Path:
    """フォーマット実寸のPlayResでASSを生成する（白文字・半透明黒帯・下部中央）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    font_px = max(24, round(min(fmt.width, fmt.height) * style.font_px_ratio))
    margin_v = fmt.subtitle_margin_v if fmt.subtitle_margin_v is not None else style.margin_v

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {fmt.width}\n"
        f"PlayResY: {fmt.height}\n"
        "ScaledBorderAndShadow: yes\n"
        "WrapStyle: 2\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{style.font_name},{font_px},{style.primary_colour},&H000000FF,"
        f"&H00000000,{style.back_colour},0,0,0,0,100,100,0,0,"
        f"{style.border_style},0,0,2,40,40,{margin_v},1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events = []
    for cue in cues:
        text = "\\N".join(cue.lines)
        events.append(
            f"Dialogue: 0,{_format_ass_time(cue.start_sec)},{_format_ass_time(cue.end_sec)},"
            f"Default,,0,0,0,,{text}"
        )
    out_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out_path


# ── 字幕オーバーレイPNG生成（libass非依存の焼き込み経路）───────────────

@dataclass
class SubtitleImage:
    path: Path
    start_sec: float
    end_sec: float


# CJKフォント探索順（assets/fonts → OS標準）。最初に見つかったものを使う。
_MAC_FONT_CANDIDATES = [
    "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴ ProN W3.otf",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
]
_LINUX_FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf",
    "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",  # Debian/Ubuntu fonts-wqy-microhei
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
]


_FONT_SEARCH_BASES = [
    "/System/Library/Fonts", "/System/Library/Fonts/Supplemental", "/Library/Fonts",
    "/usr/share/fonts", "/usr/local/share/fonts",
    str(Path.home() / "Library/Fonts"),
]

# フォントファミリ別の探索パターン（macOS/Linux両対応・上ほど優先）。
# 見つからなければ gothic（＝汎用CJK）にフォールバックする。
_FAMILY_PATTERNS = {
    "gothic": ("ヒラギノ角ゴ*", "Hiragino*Sans*", "PingFang*", "*NotoSansCJK*",
               "*NotoSansJP*", "*noto*sans*cjk*", "YuGo*", "*ipag*", "*wqy*",
               "*DroidSans*Fallback*", "*Unicode*"),
    "mincho": ("ヒラギノ明朝*", "Hiragino*Mincho*", "*NotoSerifCJK*", "*NotoSerifJP*",
               "*noto*serif*cjk*", "YuMin*", "*ipam*", "Songti*", "STSong*"),
    "handwriting": ("Klee*", "クレー*", "*Yuppy*", "Hannari*", "はんなり*",
                    "ヒラギノ丸ゴ*", "Hiragino*Maru*", "*NotoSansJP*Light*", "Kaiti*", "STKaiti*"),
}


def find_font_family(fonts_dir: Path, family: str = "gothic") -> str | None:
    """指定ファミリ（gothic/mincho/handwriting）のCJKフォントを探す。

    優先順: assets/fonts の該当ファミリ名を含むファイル → OS標準のファミリフォント
    → gothic汎用フォント。見つからなければ None。
    """
    family = family if family in _FAMILY_PATTERNS else "gothic"
    # assets/fonts にファミリ名を含むファイルがあれば最優先
    if fonts_dir.exists():
        for f in sorted(fonts_dir.glob("*")):
            if f.suffix.lower() in (".ttf", ".otf", ".ttc") and family in f.stem.lower():
                return str(f)
    # OS標準からファミリ別に探索。同名パターン内では Regular 相当を優先し、
    # Bold/Black/Heavy 等の太字ウェイトは後回しにする（既定テロップは常用ウェイト）。
    def _weight_rank(p: Path) -> tuple:
        low = p.stem.lower()
        heavy = any(w in low for w in ("bold", "black", "heavy", "extrabold"))
        light = any(w in low for w in ("light", "thin"))
        regular = "regular" in low or not (heavy or light)
        return (0 if regular else 1 if light else 2, str(p))

    for pat in _FAMILY_PATTERNS[family]:
        for base in _FONT_SEARCH_BASES:
            base_p = Path(base)
            if not base_p.exists():
                continue
            hits = [h for h in base_p.rglob(pat)
                    if h.suffix.lower() in (".ttf", ".otf", ".ttc")]
            if hits:
                return str(sorted(hits, key=_weight_rank)[0])
    # ファミリ別が無ければ汎用CJK（gothic）へフォールバック
    if family != "gothic":
        return find_font_family(fonts_dir, "gothic")
    return None


def find_cjk_font(fonts_dir: Path) -> str | None:
    """後方互換: 汎用CJKフォント（gothic）を探す。"""
    if fonts_dir.exists():
        for ext in ("*.otf", "*.ttf", "*.ttc"):
            for f in sorted(fonts_dir.glob(ext)):
                return str(f)
    for path in _MAC_FONT_CANDIDATES + _LINUX_FONT_CANDIDATES:
        if Path(path).exists():
            return path
    return find_font_family(fonts_dir, "gothic")


def _load_font(font_path: str, size: int):
    from PIL import ImageFont

    # .ttc（フォントコレクション）は index=0 を使う
    try:
        return ImageFont.truetype(font_path, size=size)
    except OSError:
        return ImageFont.truetype(font_path, size=size, index=0)


def _ass_colour_to_rgba(colour: str, default: tuple) -> tuple:
    """ASSの &HAABBGGRR 形式（AAは透明度・00=不透明）を PIL RGBA に変換。"""
    try:
        h = colour.replace("&H", "").replace("&", "").rjust(8, "0")
        aa, bb, gg, rr = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16)
        return (rr, gg, bb, 255 - aa)  # ASSのAAは透明度なので反転
    except (ValueError, IndexError):
        return default


def _hex_to_rgb(hex_str: str, default=(255, 255, 255)) -> tuple:
    try:
        h = hex_str.lstrip("#")
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except (ValueError, IndexError):
        return default


def render_cue_images(
    cues: list[SubtitleCue],
    fmt: FormatPreset,
    style: SubtitleConfig,
    out_dir: Path,
    font_path: str,
    fonts_dir: Path | None = None,
) -> list[SubtitleImage]:
    """各字幕キューを、出力実寸の透過PNGに描画する。

    各キューの style（ResolvedSubtitleStyle）に従い、フォントファミリ・位置・色・
    背景帯の有無・サイズ比を反映する。styleが無ければ従来の下部中央・白文字・帯あり。
    余白演出（box=false）では文字に薄い縁取りを付けて視認性を確保する。
    """
    from PIL import Image, ImageDraw

    out_dir.mkdir(parents=True, exist_ok=True)
    base_px = max(24, round(min(fmt.width, fmt.height) * style.font_px_ratio))
    margin_v = fmt.subtitle_margin_v if fmt.subtitle_margin_v is not None else style.margin_v
    box_rgba = _ass_colour_to_rgba(style.back_colour, (0, 0, 0, 160))
    fdir = fonts_dir if fonts_dir is not None else Path("assets/fonts")

    # フォントは (ファミリ, サイズ) 単位でキャッシュ
    font_cache: dict[tuple, object] = {}

    def get_font(family: str, size: int):
        key = (family, size)
        if key not in font_cache:
            path = find_font_family(fdir, family) or font_path
            font_cache[key] = _load_font(path, size)
        return font_cache[key]

    images: list[SubtitleImage] = []
    for cue in cues:
        cs = cue.style or ResolvedSubtitleStyle()
        font_px = max(20, round(base_px * cs.size_scale))
        font = get_font(cs.font, font_px)
        text_rgb = _hex_to_rgb(cs.color, (255, 255, 255))
        line_gap = round(font_px * 0.25)
        pad_x, pad_y = round(font_px * 0.6), round(font_px * 0.4)

        img = Image.new("RGBA", (fmt.width, fmt.height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        sizes = []
        for line in cue.lines:
            bbox = draw.textbbox((0, 0), line, font=font)
            sizes.append((bbox[2] - bbox[0], bbox[3] - bbox[1]))
        block_h = sum(h for _, h in sizes) + line_gap * (len(cue.lines) - 1)
        block_w = max((w for w, _ in sizes), default=0)
        box_w = block_w + pad_x * 2
        box_h = block_h + pad_y * 2

        # 縦位置: bottom=下端からmargin_v / center=中央 / top=上端からmargin_v
        if cs.position == "center":
            box_y = (fmt.height - box_h) // 2
        elif cs.position == "top":
            box_y = margin_v
        else:
            box_y = fmt.height - margin_v - box_h
        box_x = (fmt.width - box_w) // 2

        if cs.box:
            radius = min(round(font_px * 0.3), box_h // 2)
            draw.rounded_rectangle(
                [box_x, box_y, box_x + box_w, box_y + box_h], radius=radius, fill=box_rgba
            )

        y = box_y + pad_y
        for line, (w, h) in zip(cue.lines, sizes):
            x = (fmt.width - w) // 2
            # 帯なし（余白演出）時は可読性のため薄い縁取りを付ける
            if not cs.box:
                draw.text((x, y), line, font=font, fill=(0, 0, 0, 150),
                          stroke_width=max(2, font_px // 20), stroke_fill=(0, 0, 0, 150))
            draw.text((x, y), line, font=font, fill=text_rgb + (255,))
            y += h + line_gap

        path = out_dir / f"cue_{cue.index:03d}.png"
        img.save(path)
        images.append(SubtitleImage(path=path, start_sec=cue.start_sec, end_sec=cue.end_sec))
    return images
