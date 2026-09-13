"""ログ・subprocess・ファイル操作の共通ユーティリティ（NFR-03）。"""

from __future__ import annotations

import json
import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

_LOGGER_CACHE: dict[str, logging.Logger] = {}


def get_logger(logs_dir: Path, date_str: str | None = None) -> logging.Logger:
    """logs/{date}.log に構造化ログを書き出すロガーを返す。"""
    date_str = date_str or datetime.now().strftime("%Y%m%d")
    name = f"hp.{date_str}"
    if name in _LOGGER_CACHE:
        return _LOGGER_CACHE[name]

    logs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        fh = logging.FileHandler(logs_dir / f"{date_str}.log", encoding="utf-8")
        fh.setFormatter(
            logging.Formatter("%(asctime)s\t%(levelname)s\t%(message)s")
        )
        logger.addHandler(fh)
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        logger.addHandler(sh)
    _LOGGER_CACHE[name] = logger
    return logger


def log_step(
    logger: logging.Logger,
    video_id: str,
    step: str,
    result: str,
    duration_sec: float | None = None,
    detail: str = "",
) -> None:
    payload = {
        "video_id": video_id,
        "step": step,
        "result": result,
        "duration_sec": round(duration_sec, 3) if duration_sec is not None else None,
        "detail": detail,
    }
    logger.info(json.dumps(payload, ensure_ascii=False))


class SubprocessError(RuntimeError):
    def __init__(self, cmd: list[str], returncode: int, stderr: str):
        self.cmd = cmd
        self.returncode = returncode
        self.stderr = stderr
        tail = "\n".join(stderr.strip().splitlines()[-50:])
        super().__init__(
            f"コマンド失敗 (code={returncode}): {' '.join(cmd)}\n--- stderr(末尾50行) ---\n{tail}"
        )


def run_cmd(
    cmd: list[str],
    logger: logging.Logger | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess:
    """subprocessを実行し、失敗時は全文コマンド＋stderr末尾50行を例外に含める。"""
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if proc.returncode != 0:
        if logger:
            logger.error(
                json.dumps(
                    {"cmd": cmd, "returncode": proc.returncode, "stderr_tail": proc.stderr[-4000:]},
                    ensure_ascii=False,
                )
            )
        raise SubprocessError(cmd, proc.returncode, proc.stderr)
    return proc


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict) -> None:
    ensure_dir(path.parent)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def now_local(tz_name: str = "Asia/Tokyo") -> datetime:
    return datetime.now(ZoneInfo(tz_name))


def now_iso(tz_name: str = "Asia/Tokyo") -> str:
    return now_local(tz_name).isoformat(timespec="seconds")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def compute_windows(durations: list[float]) -> list[tuple[float, float]]:
    """各要素の長さリストから、連結タイムライン上の(start,end)区間リストを作る。"""
    windows: list[tuple[float, float]] = []
    cursor = 0.0
    for d in durations:
        windows.append((cursor, cursor + d))
        cursor += d
    return windows


def probe_audio_duration(path: Path) -> float:
    """ffprobeで音声/動画の長さ(秒)を取得する。"""
    proc = run_cmd(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
    )
    return float(proc.stdout.strip())
