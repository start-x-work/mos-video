from __future__ import annotations

from hp.config import SubtitleConfig
from hp.formats import FORMAT_PRESETS
from hp.subs import build_cues, wrap_text, write_ass, write_srt


def test_wrap_text_two_lines():
    lines = wrap_text("あいうえおかきくけこさしすせそたちつてと", 13, 2)
    assert lines == ["あいうえおかきくけこさしす", "せそたちつてと"]


def test_wrap_text_returns_all_lines_without_max():
    text = "あ" * 40
    lines = wrap_text(text, 13)
    assert len(lines) == 4  # 13+13+13+1
    assert all(len(l) <= 13 for l in lines)


def test_build_cues_windows():
    cues = build_cues(["字幕1", "字幕2"], [(0.0, 2.0), (2.0, 4.5)], 13, 2)
    assert cues[0].start_sec == 0.0
    assert cues[1].end_sec == 4.5


def test_build_cues_splits_long_text_into_multiple_cues():
    """max_lines×max_charsを超える長文はカット窓内で時分割される（FR-05）。"""
    text = "あ" * 40  # 4行 → 2行×2キュー
    cues = build_cues([text], [(0.0, 6.0)], 13, 2)
    assert len(cues) == 2
    assert cues[0].start_sec == 0.0
    assert cues[1].end_sec == 6.0
    assert cues[0].end_sec == cues[1].start_sec  # 連続
    assert 0.3 <= cues[0].end_sec <= 5.7


def test_build_cues_snaps_to_word_boundaries():
    """分割境界はWordBoundary（単語末尾の絶対秒）へスナップする（FR-05）。"""
    text = "あ" * 40
    word_ends = [1.0, 2.2, 3.1, 4.4, 5.5]
    cues = build_cues([text], [(0.0, 6.0)], 13, 2, word_ends_per_cut=[word_ends])
    assert len(cues) == 2
    # 文字比の目標は3.9秒付近 → 最寄りの単語末尾4.4にスナップ
    assert cues[0].end_sec == 4.4


def test_write_srt(tmp_path):
    cues = build_cues(["テスト字幕"], [(0.0, 1.5)], 13, 2)
    p = write_srt(cues, tmp_path / "subs.srt")
    content = p.read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:01,500" in content
    assert "テスト字幕" in content


def test_write_ass_uses_format_dimensions(tmp_path):
    cues = build_cues(["テスト字幕"], [(0.0, 1.5)], 13, 2)
    fmt = FORMAT_PRESETS["youtube_horizontal"]
    p = write_ass(cues, tmp_path / "subs.ass", fmt, SubtitleConfig())
    content = p.read_text(encoding="utf-8")
    assert f"PlayResX: {fmt.width}" in content
    assert f"PlayResY: {fmt.height}" in content
    assert f",{fmt.subtitle_margin_v}," in content  # MarginV
    assert "テスト字幕" in content


def test_write_ass_margin_differs_per_format(tmp_path):
    cues = build_cues(["字幕"], [(0.0, 1.0)], 13, 2)
    style = SubtitleConfig()
    tiktok = write_ass(cues, tmp_path / "t.ass", FORMAT_PRESETS["tiktok"], style)
    reels = write_ass(cues, tmp_path / "r.ass", FORMAT_PRESETS["instagram_reels"], style)
    assert tiktok.read_text() != reels.read_text()


def test_find_cjk_font_prefers_assets(tmp_path):
    from hp.subs import find_cjk_font
    # assets/fontsにフォントがあればそれを優先
    (tmp_path / "MyFont.ttf").write_bytes(b"dummy")
    assert find_cjk_font(tmp_path).endswith("MyFont.ttf")


def test_find_cjk_font_falls_back_to_common_linux_fonts():
    """LinuxでNoto CJK未導入でも wqy-microhei 等の標準フォントを拾うこと。

    回帰: _LINUX_FONT_CANDIDATES が wqy-zenhei のみで、多くの環境にある
    wqy-microhei を見逃すと find_cjk_font が None → 全レンダが字幕エラーで失敗する。
    """
    from pathlib import Path

    from hp.subs import find_cjk_font

    wqy = Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc")
    droid = Path("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf")
    if not wqy.exists() and not droid.exists():
        import pytest

        pytest.skip("Linux CJKフォント未導入の環境")
    found = find_cjk_font(Path("assets/fonts"))
    assert found is not None
    assert Path(found).exists()


def test_render_cue_images_creates_pngs(tmp_path):
    from hp.subs import build_cues, render_cue_images, find_cjk_font
    from hp.formats import FORMAT_PRESETS
    from hp.config import SubtitleConfig

    font = find_cjk_font(tmp_path)  # システムフォントにフォールバック
    assert font, "テスト環境にCJKフォントが必要"
    cues = build_cues(["字幕テスト"], [(0.0, 2.0)], 13, 2)
    imgs = render_cue_images(cues, FORMAT_PRESETS["tiktok"], SubtitleConfig(),
                             tmp_path / "out", font)
    assert len(imgs) == 1
    assert imgs[0].path.exists()
    assert imgs[0].start_sec == 0.0 and imgs[0].end_sec == 2.0
    # PNGが実寸・RGBA
    from PIL import Image
    im = Image.open(imgs[0].path)
    assert im.size == (1080, 1920) and im.mode == "RGBA"
    # 帯の領域に不透明ピクセルがある（字幕が描かれている）
    assert im.getextrema()[3][1] > 0


def test_block_bounds_never_inverts_on_short_window():
    """回帰: 窓が短くブロック数が多いとき、start>endの逆転キューを作らないこと。

    最低表示時間(0.3s)の下限クランプがendを追い越すと、SRTは負の尺になり
    overlayの enable='between(t,start,end)' は一度も真にならず字幕が消える。
    """
    from hp.subs import build_cues

    # 0.5秒の窓に 3ブロック分（1行8文字×1行 → 24文字で3ブロック）の字幕
    cues = build_cues(["あ" * 24], [(0.0, 0.5)], max_chars_per_line=8, max_lines=1)

    assert len(cues) == 3
    prev_end = 0.0
    for cue in cues:
        assert cue.end_sec >= cue.start_sec, f"cue{cue.index} が逆転: {cue}"
        assert cue.start_sec >= prev_end - 1e-9, f"cue{cue.index} が前キューと重複"
        assert 0.0 <= cue.start_sec <= 0.5 and 0.0 <= cue.end_sec <= 0.5
        prev_end = cue.end_sec
