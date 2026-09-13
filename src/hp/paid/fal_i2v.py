"""fal.ai I2V アダプタ（スタブ・FR-17）。enabled:false 初期値・予算ガード必須通過。"""

from __future__ import annotations

from pathlib import Path

from hp.costs import Approval
from hp.paid.base import I2VProvider


class FalI2VProvider(I2VProvider):
    provider_name = "fal_i2v"

    def __init__(self, model: str):
        self.model = model

    def generate_clip(self, image_path: Path, prompt: str, out_path: Path,
                      approval: Approval) -> Path:
        if not approval or not approval.token:
            raise PermissionError("BudgetGuardの承認トークンなしで有料アダプタは呼び出せません")
        raise NotImplementedError(
            "FalI2VProvider はスタブです。切替条件成立時（06 §切替条件）に実装してください。"
        )
