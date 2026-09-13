from __future__ import annotations

import pytest

from hp import formats


def test_default_presets_cover_requested_platforms():
    for key in ("tiktok", "instagram_reels", "youtube_shorts"):
        fmt = formats.FORMAT_PRESETS[key]
        assert (fmt.width, fmt.height) == (1080, 1920)
        assert fmt.orientation == "vertical"


def test_horizontal_and_feed_presets_exist():
    yt = formats.FORMAT_PRESETS["youtube_horizontal"]
    assert (yt.width, yt.height) == (1920, 1080)
    feed = formats.FORMAT_PRESETS["instagram_feed_4x5"]
    assert (feed.width, feed.height) == (1080, 1350)
    sq = formats.FORMAT_PRESETS["instagram_feed_square"]
    assert (sq.width, sq.height) == (1080, 1080)


def test_resolve_alias_vertical():
    presets = formats.resolve_formats(["vertical"])
    keys = [p.key for p in presets]
    assert keys == ["tiktok", "instagram_reels", "youtube_shorts"]


def test_resolve_all_dedupes_and_keeps_order():
    presets = formats.resolve_formats(["tiktok", "all", "tiktok"])
    keys = [p.key for p in presets]
    assert keys[0] == "tiktok"
    assert len(keys) == len(set(keys))
    assert set(keys) == set(formats.FORMAT_PRESETS.keys())


def test_resolve_unknown_raises():
    with pytest.raises(ValueError, match="未知のフォーマット"):
        formats.resolve_formats(["instagram"])


def test_overrides_apply():
    presets = formats.resolve_formats(
        ["tiktok"], overrides={"tiktok": {"subtitle_margin_v": 999}}
    )
    assert presets[0].subtitle_margin_v == 999
    # レジストリ本体は不変
    assert formats.FORMAT_PRESETS["tiktok"].subtitle_margin_v != 999


def test_load_from_yaml_replaces_registry(tmp_path):
    yaml_text = """
formats:
  myplatform:
    label: "My Platform"
    width: 720
    height: 1280
    orientation: vertical
    subtitle_margin_v: 100
"""
    f = tmp_path / "formats.yaml"
    f.write_text(yaml_text, encoding="utf-8")
    saved_presets = formats.FORMAT_PRESETS
    saved_aliases = formats._ALIAS_GROUPS
    try:
        formats.load_from_file(f)
        assert list(formats.FORMAT_PRESETS.keys()) == ["myplatform"]
        assert formats.resolve_formats(["vertical"])[0].key == "myplatform"
    finally:
        formats.FORMAT_PRESETS = saved_presets
        formats._ALIAS_GROUPS = saved_aliases
