"""画像生成シート（03のP3相当）を plan.json から決定的に生成する。

P3はもともとLLMに変換させる想定だったが、必要な情報はすべて plan.json と
library_index.csv にあるため、パイプラインが直接生成する（タッチ1の手数削減・
LLM出力ゆらぎの排除）。LIB行は実際にライブラリを検索し、ヒット有無を表示する。
"""

from __future__ import annotations

from hp.config import Config
from hp.formats import resolve_formats
from hp.library import search as library_search
from hp.models import ImageSource, Plan

_SUFFIX_BY_ORIENTATION = {
    "vertical": ", 9:16 vertical composition, empty lower third, no text, no watermark",
    "horizontal": ", 16:9 horizontal composition, empty lower third, no text, no watermark",
    "square": ", 1:1 square composition, empty lower third, no text, no watermark",
    "feed": ", 4:5 portrait composition, empty lower third, no text, no watermark",
}


def _prompt_suffix(plan: Plan, config: Config) -> str:
    """出力フォーマット群の主方向（先頭フォーマット）に合わせた構図サフィックス。"""
    names = plan.effective_formats(config.video.default_formats)
    presets = resolve_formats(names, config.video.format_overrides)
    orientation = presets[0].orientation if presets else "vertical"
    return _SUFFIX_BY_ORIENTATION.get(orientation, _SUFFIX_BY_ORIENTATION["vertical"])


def build_sheet(plan: Plan, config: Config) -> str:
    """タッチ1でそのまま使える画像生成シートを返す。"""
    suffix = _prompt_suffix(plan, config)
    library_dir = config.path("library")
    lines = [f"=== {plan.video_id} 画像生成シート ==="]
    filenames: list[str] = []

    for cut in plan.cuts:
        tag = cut.image_source.value
        name = f"cut{cut.cut_no:02d}.png"
        if cut.image_source == ImageSource.LIB:
            hit = library_search(library_dir, cut.lib_query or "")
            if hit:
                lines.append(
                    f"[LIB]    cut{cut.cut_no:02d}: ライブラリ検索語「{cut.lib_query}」"
                    f"→ ヒット（{hit.filename}）。生成不要"
                )
            else:
                fallback = (cut.image_prompt or "(プロンプト未記載)") + suffix
                lines.append(
                    f"[LIB]    cut{cut.cut_no:02d}: ライブラリ検索語「{cut.lib_query}」"
                    f"→ 該当なし。[GEMINI]で生成: {fallback}"
                )
                filenames.append(name)
        elif cut.image_source == ImageSource.HOOK_I2V:
            lines.append(
                f"[HOOK]   cut{cut.cut_no:02d}: フック用の実写/I2V動画: "
                f"{cut.image_prompt}{suffix}"
            )
            lines.append(
                f"         → 実写クリップ or Gemini Flow等で作った動画を "
                f"{plan.video_id}_hook.mp4 として保存"
            )
            filenames.append(f"{plan.video_id}_hook.mp4")
        elif cut.image_source == ImageSource.OWN:
            ja = cut.image_prompt_ja or cut.image_prompt or "実写写真"
            lines.append(
                f"[実写]   cut{cut.cut_no:02d}: 自分で用意した写真をアップ ── {ja}"
            )
            filenames.append(name)
        else:  # GEMINI / GPT
            ja = f"（{cut.image_prompt_ja}）" if cut.image_prompt_ja else ""
            tool = "Gemini" if cut.image_source == ImageSource.GEMINI else "ChatGPT"
            lines.append(
                f"[{tool:<7}] cut{cut.cut_no:02d}{ja}: {cut.image_prompt}{suffix}"
            )
            filenames.append(name)
        # 効果音（ASMR等）の指定があれば併記
        if cut.sfx:
            lines.append(f"         🔊 効果音: 「{cut.sfx}」（assets/sfx/ に配置で自動ミックス）")

    lines.append("")
    lines.append("# 保存名一覧（inbox/images/" + plan.video_id + "/ へ投下）")
    lines.append(", ".join(filenames) if filenames else "（新規生成は不要です）")
    return "\n".join(lines) + "\n"
