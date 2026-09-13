"""日次バッチ生成（技術構成図L1 daily_generator.py）。

本日分の「サブスクUIに貼るプロンプト」を prompt_pack/ の正本テンプレートから
組み立てて出力する。LLM呼び出しは一切行わない（実装原則1・スコープ外2-2）——
生成するのは人間がタッチ1で貼り付ける指示文そのもの。

正本管理: プロンプトパックの正本は Content OS。このディレクトリのテンプレートを
改訂したらバージョン行（STYLE_PRESET vX.Y）を上げること（03 §正本管理ルール）。
"""

from __future__ import annotations

import json
from pathlib import Path

from hp.config import Config
from hp.util import ensure_dir, now_local

_MODEL_ADAPTERS = {
    "claude": "",
    "gpt": "有効なJSONのみを出力。マークダウン記法を使わない。\n\n",
    "gemini": "出力はコードブロックに入れず、素のJSONのみ。長い出力が途切れたら「続きをJSONの途中から出力」と指示されるまで待つ。\n\n",
}


def _pack_dir(config: Config) -> Path:
    return config.root / "prompt_pack"


def _load_template(config: Config, name: str) -> str:
    path = _pack_dir(config) / name
    if not path.exists():
        raise FileNotFoundError(
            f"プロンプトパックが見つかりません: {path}（正本はContent OS。配布物を配置してください）"
        )
    return path.read_text(encoding="utf-8")


_PLATFORM_ALGO_FILES = {
    "tiktok": ["algo_tiktok.txt"],
    "reels": ["algo_reels.txt"],
    "shorts": ["algo_shorts.txt"],
    "all": ["algo_tiktok.txt", "algo_reels.txt", "algo_shorts.txt"],
}

_WEEKDAYS_JA = ["月", "火", "水", "木", "金", "土", "日"]


def _load_platform_algo(config: Config, platform: str) -> str:
    """媒体別アルゴリズム攻略ルール（正本: prompt_pack/algo_*.txt）を結合して返す。"""
    files = _PLATFORM_ALGO_FILES.get(platform, _PLATFORM_ALGO_FILES["all"])
    blocks = [_load_template(config, f).strip() for f in files]
    if platform == "all":
        blocks.insert(0, "※本日は3媒体（TikTok/Reels/Shorts）へ同時展開する。"
                         "共通で通用する構成を基本に、媒体固有ルールは差分として考慮すること。")
    return "\n\n".join(blocks)


def _date_with_weekday(config: Config, date: str | None) -> str:
    dt = now_local(config.project.timezone)
    date_str = date or dt.strftime("%Y-%m-%d")
    weekday = _WEEKDAYS_JA[dt.weekday()]
    return f"{date_str}（{weekday}曜日）"


def build_p1_prompt(
    config: Config,
    n: int = 5,
    hero_n: int = 1,
    themes: str = "（ここに本日のテーマ or 200テーマリストからの抜粋を貼る）",
    date: str | None = None,
    platform: str = "all",
) -> str:
    """タッチ1の最初に貼る企画バッチプロンプト（P1）を組み立てる。

    platform: tiktok / reels / shorts / all — 媒体別の攻略ルールと
    当日（日付・曜日・トレンド確認指示）を埋め込む。
    """
    style = _load_template(config, "style_preset.txt").strip()
    template = _load_template(config, "p1_planning.txt")
    return (
        template.replace("{STYLE_PRESET}", style)
        .replace("{PLATFORM_ALGO}", _load_platform_algo(config, platform))
        .replace("{DATE}", _date_with_weekday(config, date))
        .replace("{N}", str(n))
        .replace("{HERO_N}", str(hero_n))
        .replace("{THEMES}", themes)
    )


def build_p2_prompt(
    config: Config,
    video_id: str,
    kikaku: str = "（ここにP1の出力から採用した企画を貼る）",
    formats: list[str] | None = None,
    model: str = "claude",
    platform: str = "all",
) -> str:
    """採用企画をplan JSONへ変換させるプロンプト（P2）を組み立てる。

    model: claude / gpt / gemini — 03のモデル別アダプタ差分を先頭に付与する。
    """
    style = _load_template(config, "style_preset.txt").strip()
    template = _load_template(config, "p2_plan_json.txt")
    fmt_list = formats or _PLATFORM_FORMATS.get(platform) or config.video.default_formats
    prompt = (
        template.replace("{STYLE_PRESET}", style)
        .replace("{PLATFORM_ALGO}", _load_platform_algo(config, platform))
        .replace("{KIKAKU}", kikaku)
        .replace("{VIDEO_ID}", video_id)
        .replace("{FORMATS_JSON}", json.dumps(fmt_list, ensure_ascii=False))
    )
    prefix = _MODEL_ADAPTERS.get(model, "")
    return prefix + prompt


_PLATFORM_FORMATS = {
    "tiktok": ["tiktok"],
    "reels": ["instagram_reels"],
    "shorts": ["youtube_shorts"],
    "all": ["tiktok", "instagram_reels", "youtube_shorts"],
}


def next_video_id_prefix(config: Config, date: str | None = None) -> str:
    """本日の連番から次のvideo_idプレフィックス（YYYYMMDD_NN_）を提案する。"""
    date = date or now_local(config.project.timezone).strftime("%Y%m%d")
    plans_dir = config.path("inbox_plans")
    existing = sorted(plans_dir.glob(f"{date}_*.json")) if plans_dir.exists() else []
    seqs = []
    for p in existing:
        parts = p.stem.split("_")
        if len(parts) >= 2 and parts[1].isdigit():
            seqs.append(int(parts[1]))
    return f"{date}_{(max(seqs) + 1 if seqs else 1):02d}_"


def write_daily_prompts(
    config: Config,
    n: int = 5,
    hero_n: int = 1,
    themes: str = "（ここに本日のテーマを貼る）",
    model: str = "claude",
    date: str | None = None,
    platform: str = "all",
) -> Path:
    """本日分のP1＋P2雛形を work/prompts/{date}/ に書き出し、ディレクトリを返す。"""
    date_compact = (date or now_local(config.project.timezone).strftime("%Y%m%d"))
    out_dir = ensure_dir(config.path("work") / "prompts" / date_compact)

    p1 = build_p1_prompt(config, n=n, hero_n=hero_n, themes=themes, platform=platform)
    (out_dir / "p1_planning.txt").write_text(p1, encoding="utf-8")

    prefix = next_video_id_prefix(config, date_compact)
    p2 = build_p2_prompt(
        config, video_id=f"{prefix}(slugを英数ハイフンで指定)", model=model,
        platform=platform,
    )
    (out_dir / "p2_plan_json.txt").write_text(p2, encoding="utf-8")
    return out_dir
