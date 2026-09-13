"""ImageProvider / I2VProvider インターフェース（02 §9 将来拡張の接合点）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from hp.costs import Approval


class ImageProvider(ABC):
    provider_name: str = ""

    @abstractmethod
    def generate_image(self, prompt: str, out_path: Path, approval: Approval) -> Path:
        """承認トークン必須。API成功後に呼び出し側が BudgetGuard.commit() する。"""
        raise NotImplementedError


class I2VProvider(ABC):
    provider_name: str = ""

    @abstractmethod
    def generate_clip(self, image_path: Path, prompt: str, out_path: Path,
                      approval: Approval) -> Path:
        raise NotImplementedError
