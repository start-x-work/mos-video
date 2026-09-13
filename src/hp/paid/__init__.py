"""有料アダプタ（デフォルト無効・FR-17）。

すべてのアダプタは BudgetGuard.charge() の承認トークンなしでは動作しない。
将来「画像のみAPI化」へ切り替える際は config.yaml の paid_adapters.*.enabled を
true にするだけで、match/motion から ImageProvider / I2VProvider 経由で呼ばれる。
"""

from hp.paid.base import I2VProvider, ImageProvider

__all__ = ["ImageProvider", "I2VProvider"]
