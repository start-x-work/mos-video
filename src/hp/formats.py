"""SNS配信フォーマットのレジストリ。

正本は repo ルートの `formats.yaml`（technical構成図 L3「render.py —
マルチフォーマット・レンダラ」＝プリセット追加だけで新SNSに対応、を実現するファイル）。
`formats.yaml` が見つからない場合や個別呼び出しでの単体利用向けに、
モジュール内にも同内容の組み込みデフォルトを保持する。
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel

ORIENTATIONS = ("vertical", "horizontal", "square", "feed")


class FormatPreset(BaseModel):
    key: str
    label: str
    width: int
    height: int
    orientation: str
    safe_margin_top_px: int = 0
    safe_margin_bottom_px: int = 0
    safe_margin_right_px: int = 0
    safe_margin_left_px: int = 0
    # 未指定時は config.subtitle.margin_v にフォールバック（subs.write_ass参照）
    subtitle_margin_v: int | None = None
    recommended_duration_sec: tuple[int, int] = (15, 60)
    max_duration_sec: int = 600
    caption_field: str = "ig"
    source_scale_factor: float = 1.25

    @property
    def aspect_ratio(self) -> float:
        return self.width / self.height


def _builtin_presets() -> dict[str, FormatPreset]:
    return {
        "tiktok": FormatPreset(
            key="tiktok", label="TikTok", width=1080, height=1920, orientation="vertical",
            safe_margin_bottom_px=230, safe_margin_right_px=140, subtitle_margin_v=150,
            recommended_duration_sec=(15, 34), max_duration_sec=600, caption_field="tiktok",
        ),
        "instagram_reels": FormatPreset(
            key="instagram_reels", label="Instagram Reels", width=1080, height=1920,
            orientation="vertical", safe_margin_bottom_px=260, safe_margin_right_px=120,
            subtitle_margin_v=170, recommended_duration_sec=(15, 30), max_duration_sec=90,
            caption_field="ig",
        ),
        "youtube_shorts": FormatPreset(
            key="youtube_shorts", label="YouTube Shorts", width=1080, height=1920,
            orientation="vertical", safe_margin_bottom_px=200, safe_margin_right_px=130,
            subtitle_margin_v=150, recommended_duration_sec=(15, 60), max_duration_sec=180,
            caption_field="youtube",
        ),
        "youtube_horizontal": FormatPreset(
            key="youtube_horizontal", label="YouTube（横型）", width=1920, height=1080,
            orientation="horizontal", safe_margin_bottom_px=90, subtitle_margin_v=64,
            recommended_duration_sec=(20, 180), max_duration_sec=43200, caption_field="youtube",
            source_scale_factor=1.2,
        ),
        "facebook_horizontal": FormatPreset(
            key="facebook_horizontal", label="Facebook / X（横型）", width=1920, height=1080,
            orientation="horizontal", safe_margin_bottom_px=90, subtitle_margin_v=64,
            recommended_duration_sec=(15, 120), max_duration_sec=7200, caption_field="ig",
            source_scale_factor=1.2,
        ),
        "instagram_feed_4x5": FormatPreset(
            key="instagram_feed_4x5", label="Instagram / Facebook フィード（4:5）",
            width=1080, height=1350, orientation="feed", safe_margin_bottom_px=110,
            subtitle_margin_v=90, recommended_duration_sec=(15, 60), max_duration_sec=60,
            caption_field="ig", source_scale_factor=1.2,
        ),
        "instagram_feed_square": FormatPreset(
            key="instagram_feed_square", label="Instagram / Facebook フィード（正方形）",
            width=1080, height=1080, orientation="square", safe_margin_bottom_px=100,
            subtitle_margin_v=80, recommended_duration_sec=(15, 60), max_duration_sec=60,
            caption_field="ig", source_scale_factor=1.2,
        ),
    }


def _default_alias_groups(presets: dict[str, FormatPreset]) -> dict[str, list[str]]:
    return {
        "all": list(presets.keys()),
        "vertical": [k for k, v in presets.items() if v.orientation == "vertical"],
        "horizontal": [k for k, v in presets.items() if v.orientation == "horizontal"],
        "square": [k for k, v in presets.items() if v.orientation == "square"],
        "feed": [k for k, v in presets.items() if v.orientation in ("feed", "square")],
    }


FORMAT_PRESETS: dict[str, FormatPreset] = _builtin_presets()
_ALIAS_GROUPS: dict[str, list[str]] = _default_alias_groups(FORMAT_PRESETS)

DEFAULT_FORMATS: list[str] = ["tiktok", "instagram_reels", "youtube_shorts"]


def load_from_file(path: Path) -> None:
    """formats.yaml を読み込み、レジストリをその内容に置き換える(正本管理)。

    ファイルが存在しない場合は組み込みデフォルトのまま何もしない。
    """
    global FORMAT_PRESETS, _ALIAS_GROUPS
    if not path.exists():
        return
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    raw_formats = raw.get("formats") or {}
    if not raw_formats:
        return
    presets = {key: FormatPreset(key=key, **data) for key, data in raw_formats.items()}
    FORMAT_PRESETS = presets
    aliases = raw.get("aliases")
    _ALIAS_GROUPS = (
        {k: list(v) for k, v in aliases.items()} if aliases else _default_alias_groups(presets)
    )


def known_keys() -> list[str]:
    return list(FORMAT_PRESETS.keys()) + list(_ALIAS_GROUPS.keys())


def resolve_formats(
    names: list[str], overrides: dict[str, dict] | None = None
) -> list[FormatPreset]:
    """フォーマット名/エイリアスのリストをプリセットのリストに展開する。

    順序を保ちつつ重複を除去する。未知の名前は ValueError。
    """
    overrides = overrides or {}
    resolved: list[str] = []
    for name in names:
        if name in _ALIAS_GROUPS:
            for k in _ALIAS_GROUPS[name]:
                if k not in resolved:
                    resolved.append(k)
        elif name in FORMAT_PRESETS:
            if name not in resolved:
                resolved.append(name)
        else:
            raise ValueError(
                f"未知のフォーマット指定です: '{name}'（利用可能: {', '.join(known_keys())}）"
            )

    presets: list[FormatPreset] = []
    for key in resolved:
        base = FORMAT_PRESETS[key]
        if key in overrides:
            base = base.model_copy(update=overrides[key])
        presets.append(base)
    return presets
