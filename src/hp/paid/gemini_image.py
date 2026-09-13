"""Gemini画像API アダプタ（スタブ・FR-17）。

enabled:false が初期値。有効化しても BudgetGuard の承認トークンなしでは呼べない。
実API接続は「画像のみAPI化」切替時に実装する（このスタブは構造の接合点のみ提供）。
"""

from __future__ import annotations

from pathlib import Path

from hp.costs import Approval
from hp.paid.base import ImageProvider


class GeminiImageProvider(ImageProvider):
    provider_name = "gemini_image"

    def __init__(self, model: str):
        self.model = model

    def generate_image(self, prompt: str, out_path: Path, approval: Approval) -> Path:
        if not approval or not approval.token:
            raise PermissionError("BudgetGuardの承認トークンなしで有料アダプタは呼び出せません")
        raise NotImplementedError(
            "GeminiImageProvider はスタブです。切替条件成立時（06 §切替条件）に実装してください。"
        )
