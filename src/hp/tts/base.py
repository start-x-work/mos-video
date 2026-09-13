"""TTSAdapter抽象（02_architecture.md 準拠）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class WordTiming:
    text: str
    start_sec: float
    end_sec: float


@dataclass
class TTSResult:
    audio_path: Path
    duration_sec: float
    words: list[WordTiming] = field(default_factory=list)


class TTSAdapter(ABC):
    @abstractmethod
    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        """textを合成し out_path にmp3/wavを書き出し、実尺と単語タイミングを返す。"""
        raise NotImplementedError
