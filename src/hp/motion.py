"""Ken Burns（zoompan）クリップ生成・フックI2V差し替え（FR-06, FR-07）。

すべてのフォーマット（縦型9:16／横型16:9／正方形1:1）に対応するため、
出力寸法は呼び出し側から渡される FormatPreset に従う。
"""

from __future__ import annotations

from pathlib import Path

from hp.formats import FormatPreset
from hp.models import Motion
from hp.util import run_cmd

_ENCODE_ARGS = ["-c:v", "libx264", "-pix_fmt", "yuv420p"]


def _motion_exprs(motion: Motion, zoom_max: float, frames: int) -> tuple[str, str, str]:
    frames = max(frames, 1)
    step = (zoom_max - 1.0) / frames

    if motion == Motion.ZOOM_IN:
        z = f"min(zoom+{step:.6f},{zoom_max})"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif motion == Motion.ZOOM_OUT:
        z = f"if(eq(on,0),{zoom_max},max(zoom-{step:.6f},1.0))"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif motion in (Motion.PAN_LR, Motion.PAN_RL):
        pan_zoom = min(zoom_max, 1.15)
        z = f"{pan_zoom:.6f}"
        denom = max(frames - 1, 1)
        if motion == Motion.PAN_LR:
            x = f"(iw-iw/zoom)*on/{denom}"
        else:
            x = f"(iw-iw/zoom)*(1-on/{denom})"
        y = "ih/2-(ih/zoom/2)"
    else:
        raise ValueError(f"未対応のmotionです: {motion}")
    return z, x, y


def build_kenburns_clip(
    image_path: Path,
    out_path: Path,
    motion: Motion,
    duration_sec: float,
    fmt: FormatPreset,
    fps: int,
    zoom_max: float,
) -> Path:
    """静止画にKen Burnsを適用し、fmt.width x fmt.height の無音動画を生成する。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    frames = max(1, round(duration_sec * fps))
    pre_w = max(fmt.width, round(fmt.width * fmt.source_scale_factor))
    pre_h = max(fmt.height, round(fmt.height * fmt.source_scale_factor))
    z_expr, x_expr, y_expr = _motion_exprs(motion, zoom_max, frames)

    vf = (
        f"scale={pre_w}:{pre_h}:force_original_aspect_ratio=increase,"
        f"crop={pre_w}:{pre_h},"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={frames}:"
        f"s={fmt.width}x{fmt.height}:fps={fps}"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-loop",
        "1",
        "-i",
        str(image_path),
        "-vf",
        vf,
        "-frames:v",
        str(frames),
        *_ENCODE_ARGS,
        str(out_path),
    ]
    run_cmd(cmd)
    return out_path


def build_hook_clip(
    hook_path: Path,
    out_path: Path,
    duration_sec: float,
    fmt: FormatPreset,
    fps: int,
) -> Path:
    """{video_id}_hook.mp4 を fmt の中央クロップ・尺合わせでcut01用クリップにする（FR-07）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    vf = (
        f"scale={fmt.width}:{fmt.height}:force_original_aspect_ratio=increase,"
        f"crop={fmt.width}:{fmt.height},"
        f"tpad=stop_mode=clone:stop_duration=30,"
        f"fps={fps},setsar=1"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(hook_path),
        "-vf",
        vf,
        "-t",
        f"{duration_sec:.3f}",
        "-an",
        *_ENCODE_ARGS,
        str(out_path),
    ]
    run_cmd(cmd)
    return out_path
