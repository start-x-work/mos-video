from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hp.config import load_config  # noqa: E402
from hp.tts.base import TTSAdapter, TTSResult, WordTiming  # noqa: E402
from hp.util import run_cmd  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]


class StubTTSAdapter(TTSAdapter):
    """ネットワーク不要のTTSスタブ。440Hzトーン1.2秒＋ダミーword timingsを返す。"""

    def __init__(self, duration_sec: float = 1.2):
        self.duration_sec = duration_sec

    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        run_cmd(
            [
                "ffmpeg", "-y",
                "-f", "lavfi",
                "-i", f"sine=frequency=440:duration={self.duration_sec}",
                "-ar", "24000", "-ac", "1", "-b:a", "48k",
                str(out_path),
            ]
        )
        words = [
            WordTiming(text=text[: max(1, len(text) // 2)], start_sec=0.0,
                       end_sec=self.duration_sec / 2),
            WordTiming(text=text[max(1, len(text) // 2):], start_sec=self.duration_sec / 2,
                       end_sec=self.duration_sec),
        ]
        return TTSResult(audio_path=out_path, duration_sec=self.duration_sec, words=words)


def make_plan_dict(video_id: str = "20260707_01_test-video", **overrides) -> dict:
    plan = {
        "schema_version": "1.0",
        "video_id": video_id,
        "title": "テスト動画",
        "hero": False,
        "hook_text": "テストのフック",
        "cuts": [
            {
                "cut_no": i,
                "line": f"これはカット{i}のナレーションです。",
                "subtitle": f"カット{i}の字幕",
                "image_source": "GEMINI",
                "image_prompt": f"test prompt {i}",
                "lib_query": "",
                "motion": "auto",
            }
            for i in range(1, 4)
        ],
        "bgm": "auto",
        "caption": {
            "ig": "IG用キャプション\nテストです。",
            "tiktok": "TikTok用キャプション",
        },
    }
    plan.update(overrides)
    return plan


def make_test_image(path: Path, width: int = 1080, height: int = 1920,
                    color: str = "0x336699") -> Path:
    """PILなしでffmpegによりテスト画像を生成する。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    run_cmd(
        [
            "ffmpeg", "-y",
            "-f", "lavfi",
            "-i", f"color=c={color}:s={width}x{height}:d=1",
            "-frames:v", "1",
            str(path),
        ]
    )
    return path


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """一時ディレクトリに最小プロジェクト構成を作る。"""
    for name in ("config.yaml", "unit_prices.yaml", "formats.yaml"):
        shutil.copy2(REPO_ROOT / name, tmp_path / name)
    for sub in (
        "inbox/plans", "inbox/images", "assets/bgm", "assets/fonts",
        "assets/library", "work", "outbox", "data", "logs",
    ):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)
    (tmp_path / "prompt_pack").mkdir(exist_ok=True)
    for f in (REPO_ROOT / "prompt_pack").glob("*.txt"):
        shutil.copy2(f, tmp_path / "prompt_pack" / f.name)
    return tmp_path


@pytest.fixture
def config(project: Path):
    return load_config(project)


@pytest.fixture
def fake_rclone(tmp_path_factory, monkeypatch) -> Path:
    """`rclone copy src dst` を `cp -r` で模倣するシムをPATH先頭に置く。"""
    bin_dir = tmp_path_factory.mktemp("fakebin")
    dest_root = tmp_path_factory.mktemp("fake_drive")
    shim = bin_dir / "rclone"
    shim.write_text(
        "#!/bin/bash\n"
        "# fake rclone: copy <src> <remote> => rsync to FAKE_DRIVE dir\n"
        'if [ "$1" != "copy" ]; then exit 1; fi\n'
        f'DEST="{dest_root}/$(echo "$3" | tr -d \':\')"\n'
        'if [ ! -e "$2" ]; then exit 0; fi\n'
        'mkdir -p "$DEST"\n'
        'cp -r "$2"/. "$DEST"/ 2>/dev/null || cp "$2" "$DEST"/\n',
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return dest_root


def write_plan(project: Path, plan: dict) -> Path:
    p = project / "inbox" / "plans" / f"{plan['video_id']}.json"
    p.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def add_images(project: Path, video_id: str, cut_nos: list[int]) -> None:
    for n in cut_nos:
        make_test_image(
            project / "inbox" / "images" / video_id / f"cut{n:02d}.png",
            color=f"0x{(n * 40) % 256:02x}66{(n * 90) % 256:02x}",
        )
