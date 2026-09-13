"""マルチフォーマット・レンダラ（技術構成図L3 render.py 相当、FR-08/FR-09）。

1ソース（カット割り・TTS・字幕キュー）から、要求された全フォーマット
（9:16縦型／16:9横型／1:1・4:5フィード）を同一タイムラインで書き出す。
フォーマット追加は formats.yaml へのプリセット追加のみで完結する。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from pathlib import Path

from hp.config import Config
from hp.formats import FormatPreset
from hp.match import MatchResult, cut_uses_hook
from hp.models import Cut, Plan
from hp.motion import build_hook_clip, build_kenburns_clip
from hp.subs import (
    ResolvedSubtitleStyle,
    SubtitleImage,
    build_cues,
    find_cjk_font,
    render_cue_images,
    write_ass,
    write_srt,
)
from hp.tts.base import TTSResult
from hp.util import compute_windows, ensure_dir, run_cmd

_BGM_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
_SFX_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}


def _resolve_subtitle_style(cut: Cut, plan: Plan, config: Config) -> ResolvedSubtitleStyle:
    """cut.subtitle_style → plan.subtitle_style → config既定 の順でスタイルを解決する。"""
    sc = config.subtitle
    cut_s = cut.subtitle_style
    plan_s = plan.subtitle_style

    def pick(attr, default):
        for src in (cut_s, plan_s):
            if src is not None:
                val = getattr(src, attr, None)
                if val is not None:
                    return val.value if hasattr(val, "value") else val
        return default

    return ResolvedSubtitleStyle(
        font=pick("font", sc.default_font),
        position=pick("position", sc.default_position),
        color=pick("color", sc.default_color),
        box=pick("box", sc.default_box),
        size_scale=pick("size_scale", 1.0),
    )


@dataclass
class TimelineCut:
    """レンダリング対象として確定した1カット（スキップ済みカットは含まれない）。"""

    cut_no: int
    image_path: Path | None  # Noneはhook差し替え時のみ許容
    subtitle: str
    motion_index: int
    tts: TTSResult
    duration_sec: float = 0.0
    use_hook: bool = False
    subtitle_style: ResolvedSubtitleStyle | None = None  # 解決済みテロップ演出
    sfx: str | None = None  # 効果音タグ/ファイル名（このカット頭で鳴らす）


@dataclass
class Timeline:
    cuts: list[TimelineCut] = field(default_factory=list)
    total_sec: float = 0.0


def build_timeline(
    plan: Plan,
    matched: MatchResult,
    tts_results: dict[int, TTSResult],
    config: Config,
) -> Timeline:
    """音声実尺＋前後パディングからカット長を確定する（FR-04）。

    カット長はフレーム境界に丸め、映像と音声のドリフトを防ぐ。
    画像もフック代替もないカットはタイムラインから除外（スキップ）される。
    """
    fps = config.video.fps
    pad = config.video.pad_before_sec + config.video.pad_after_sec
    timeline = Timeline()

    for i, mc in enumerate(matched.cuts):
        use_hook = cut_uses_hook(matched, mc.cut)
        if mc.image_path is None and not use_hook:
            continue  # FR-03: スキップ（reportにはmatch側のwarningsで記録済み）
        tts = tts_results.get(mc.cut.cut_no)
        if tts is None:
            continue
        raw_dur = tts.duration_sec + pad
        frames = max(1, round(raw_dur * fps))
        dur = frames / fps
        timeline.cuts.append(
            TimelineCut(
                cut_no=mc.cut.cut_no,
                image_path=mc.image_path,
                subtitle=mc.cut.resolved_subtitle(),
                motion_index=i,
                tts=tts,
                duration_sec=dur,
                use_hook=use_hook,
                subtitle_style=_resolve_subtitle_style(mc.cut, plan, config),
                sfx=mc.cut.sfx,
            )
        )
    timeline.total_sec = sum(c.duration_sec for c in timeline.cuts)
    return timeline


def pick_bgm(
    plan: Plan, bgm_dir: Path, rng: random.Random | None = None
) -> tuple[Path | None, str | None]:
    """BGMを選択する。戻り値は (パス, 警告メッセージ)。

    plan指定のファイルが無い場合は黙って無音にせず、警告つきでランダム選択に
    フォールバックする（FR-08: plan指定 or ランダム選択）。
    """
    files = (
        sorted(p for p in bgm_dir.iterdir() if p.suffix.lower() in _BGM_EXTS)
        if bgm_dir.exists()
        else []
    )
    if plan.bgm and plan.bgm != "auto":
        candidate = bgm_dir / plan.bgm
        if candidate.exists():
            return candidate, None
        fallback = (rng or random).choice(files) if files else None
        warn = (
            f"bgm '{plan.bgm}' が {bgm_dir.name}/ に見つかりません。"
            + (f"'{fallback.name}' で代替します" if fallback else "BGMなしで合成します")
        )
        return fallback, warn
    if not files:
        return None, None
    return (rng or random).choice(files), None


def find_sfx(tag: str, sfx_dir: Path) -> Path | None:
    """効果音タグ/ファイル名から assets/sfx/ 内のファイルを探す。

    完全一致 → タグを含むファイル名の部分一致、の順。見つからなければNone
    （＝そのカットは効果音なしで進む。BGMと同じく無ければ静かにスキップ）。
    """
    if not tag or not sfx_dir.exists():
        return None
    # 拡張子付き完全一致
    exact = sfx_dir / tag
    if exact.exists() and exact.suffix.lower() in _SFX_EXTS:
        return exact
    files = [p for p in sorted(sfx_dir.iterdir()) if p.suffix.lower() in _SFX_EXTS]
    key = tag.lower()
    for p in files:
        if p.stem.lower() == key:
            return p
    for p in files:
        if key in p.stem.lower() or p.stem.lower() in key:
            return p
    return None


def _build_narration_track(
    timeline: Timeline, config: Config, work_dir: Path
) -> tuple[Path, list[str]]:
    """カットごとに頭パディング＋末尾パディング済みwavを作り、連結する。

    カットに sfx 指定があり assets/sfx/ に対応ファイルがあれば、そのカット頭
    （頭パディング後）に効果音（ASMR等）をミックスする。戻り値は
    (連結wav, 使えなかったsfxの警告リスト)。
    """
    audio_dir = ensure_dir(work_dir / "audio")
    pad_before_ms = round(config.video.pad_before_sec * 1000)
    sfx_dir = config.path("assets_sfx")
    piece_paths: list[Path] = []
    warnings: list[str] = []
    for cut in timeline.cuts:
        piece = audio_dir / f"cut{cut.cut_no:02d}_padded.wav"
        run_cmd(
            [
                "ffmpeg", "-y",
                "-i", str(cut.tts.audio_path),
                "-af",
                f"adelay={pad_before_ms}:all=1,apad,"
                f"volume={config.audio.narration_gain_db}dB",
                "-t", f"{cut.duration_sec:.4f}",
                "-ar", "48000", "-ac", "2",
                str(piece),
            ]
        )
        # 効果音（ASMR）: あればカット頭にミックス
        if cut.sfx:
            sfx_path = find_sfx(cut.sfx, sfx_dir)
            if sfx_path is not None:
                mixed = audio_dir / f"cut{cut.cut_no:02d}_sfx.wav"
                run_cmd(
                    [
                        "ffmpeg", "-y",
                        "-i", str(piece), "-i", str(sfx_path),
                        "-filter_complex",
                        f"[1:a]volume={config.audio.sfx_gain_db}dB,"
                        f"adelay={pad_before_ms}:all=1,apad[sfx];"
                        f"[0:a][sfx]amix=inputs=2:duration=first:normalize=0[out]",
                        "-map", "[out]",
                        "-t", f"{cut.duration_sec:.4f}",
                        "-ar", "48000", "-ac", "2",
                        str(mixed),
                    ]
                )
                piece = mixed
            else:
                warnings.append(
                    f"cut{cut.cut_no:02d}: 効果音 '{cut.sfx}' が {sfx_dir.name}/ に"
                    "見つかりません（効果音なしで合成）"
                )
        piece_paths.append(piece)

    concat_list = audio_dir / "narration_concat.txt"
    concat_list.write_text(
        "".join(f"file '{p.name}'\n" for p in piece_paths), encoding="utf-8"
    )
    narration = audio_dir / "narration.wav"
    run_cmd(
        [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0",
            "-i", str(concat_list),
            "-c", "copy",
            str(narration),
        ],
        cwd=audio_dir,
    )
    return narration, warnings


def _build_video_track(
    timeline: Timeline,
    matched: MatchResult,
    fmt: FormatPreset,
    config: Config,
    work_dir: Path,
) -> Path:
    """フォーマット別にカットクリップ（Ken Burns / hook差し替え）を作って連結する。"""
    clips_dir = ensure_dir(work_dir / "clips" / fmt.key)
    clip_paths: list[Path] = []
    for cut in timeline.cuts:
        clip = clips_dir / f"cut{cut.cut_no:02d}.mp4"
        if cut.use_hook:
            build_hook_clip(
                hook_path=matched.hook_video_path,
                out_path=clip,
                duration_sec=cut.duration_sec,
                fmt=fmt,
                fps=config.video.fps,
            )
        else:
            plan_cut = next(mc.cut for mc in matched.cuts if mc.cut.cut_no == cut.cut_no)
            build_kenburns_clip(
                image_path=cut.image_path,
                out_path=clip,
                motion=plan_cut.resolved_motion(cut.motion_index),
                duration_sec=cut.duration_sec,
                fmt=fmt,
                fps=config.video.fps,
                zoom_max=config.video.kenburns_zoom_max,
            )
        clip_paths.append(clip)

    concat_list = clips_dir / "video_concat.txt"
    concat_list.write_text(
        "".join(f"file '{p.name}'\n" for p in clip_paths), encoding="utf-8"
    )
    silent_video = clips_dir / "video_all.mp4"
    run_cmd(
        [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0",
            "-i", str(concat_list),
            "-c", "copy",
            str(silent_video),
        ],
        cwd=clips_dir,
    )
    return silent_video


def _write_subtitles(
    timeline: Timeline, fmt: FormatPreset, config: Config, work_dir: Path
) -> list[SubtitleImage]:
    """字幕キューを算出し、SRT/ASS（参照用）＋オーバーレイPNG（焼き込み用）を生成する。"""
    windows = compute_windows([c.duration_sec for c in timeline.cuts])
    # WordBoundaryをタイムライン絶対秒へ変換（FR-05: 長文字幕の時分割スナップ用）
    word_ends_per_cut = [
        [
            window_start + config.video.pad_before_sec + w.end_sec
            for w in cut.tts.words
        ]
        for cut, (window_start, _) in zip(timeline.cuts, windows)
    ]
    cues = build_cues(
        [c.subtitle for c in timeline.cuts],
        windows,
        config.subtitle.max_chars_per_line,
        config.subtitle.max_lines,
        word_ends_per_cut=word_ends_per_cut,
        styles_per_cut=[c.subtitle_style for c in timeline.cuts],
    )
    subs_dir = ensure_dir(work_dir / "subs")
    write_srt(cues, subs_dir / f"subs_{fmt.key}.srt")
    write_ass(cues, subs_dir / f"subs_{fmt.key}.ass", fmt, config.subtitle)

    font_path = find_cjk_font(config.path("assets_fonts"))
    if font_path is None:
        raise RuntimeError(
            "字幕描画に使えるCJKフォントが見つかりません。"
            "assets/fonts/ に日本語フォント（Noto Sans CJK JP 等）を配置してください"
        )
    return render_cue_images(
        cues, fmt, config.subtitle, subs_dir / f"cues_{fmt.key}", font_path,
        fonts_dir=config.path("assets_fonts"),
    )


def render_format(
    plan: Plan,
    matched: MatchResult,
    timeline: Timeline,
    fmt: FormatPreset,
    config: Config,
    work_dir: Path,
    out_path: Path,
    narration_path: Path | None = None,
    bgm_path: Path | None = None,
) -> Path:
    """1フォーマットぶんの final.mp4 を生成する。"""
    if not timeline.cuts:
        raise RuntimeError(f"{plan.video_id}: レンダリング可能なカットがありません")

    ensure_dir(out_path.parent)
    silent_video = _build_video_track(timeline, matched, fmt, config, work_dir)
    if narration_path is None:
        narration_path, sfx_warnings = _build_narration_track(timeline, config, work_dir)
        # 効果音が見つからなかった等の警告を既存の警告チャネルへ集約（1回のみ）
        matched.warnings.extend(sfx_warnings)
    cue_images = _write_subtitles(timeline, fmt, config, work_dir)

    total = timeline.total_sec

    # 入力: 0=無音動画, 1=ナレーション, [2=BGM], 続いて字幕PNG群
    cmd = ["ffmpeg", "-y", "-i", str(silent_video), "-i", str(narration_path)]
    audio_inputs = 2
    if bgm_path is not None:
        cmd += ["-stream_loop", "-1", "-i", str(bgm_path)]
        audio_inputs = 3
    for img in cue_images:
        cmd += ["-i", str(img.path)]

    # 音声: BGMありなら amix、なければナレーションのみ
    parts = []
    if bgm_path is not None:
        fade_start = max(0.0, total - config.audio.bgm_fadeout_sec)
        parts.append(
            f"[2:a]volume={config.audio.bgm_gain_db}dB,atrim=0:{total:.4f},"
            f"afade=t=out:st={fade_start:.4f}:d={config.audio.bgm_fadeout_sec}[bgm];"
            f"[1:a][bgm]amix=inputs=2:duration=first:normalize=0[aout]"
        )

    # 字幕: 各PNGを表示区間だけ overlay で重ねる（libass非依存・全ffmpegで動作）
    vlabel = "0:v"
    for i, img in enumerate(cue_images):
        idx = audio_inputs + i
        out_label = f"v{i + 1}"
        parts.append(
            f"[{vlabel}][{idx}:v]overlay=0:0:"
            f"enable='between(t,{img.start_sec:.3f},{img.end_sec:.3f})'[{out_label}]"
        )
        vlabel = out_label

    cmd += ["-filter_complex", ";".join(parts)] if parts else []
    cmd += ["-map", f"[{vlabel}]"] if cue_images else ["-map", "0:v"]
    cmd += ["-map", "[aout]"] if bgm_path is not None else ["-map", "1:a"]
    cmd += [
        "-c:v", "libx264", "-preset", "medium", "-crf", str(config.video.crf),
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        "-t", f"{total:.4f}",
        str(out_path),
    ]
    run_cmd(cmd, cwd=work_dir)
    return out_path
