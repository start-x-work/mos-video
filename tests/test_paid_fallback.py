"""有料アダプタのフォールバック割り込み（05 §3）の構造検証。"""

from __future__ import annotations

from pathlib import Path

from hp.costs import Approval, Ledger
from hp.models import Status
from hp.paid.base import ImageProvider
from hp.pipeline import process_video
from hp.util import now_local
from tests.conftest import StubTTSAdapter, add_images, make_plan_dict, make_test_image, write_plan

# 台帳は now でスタンプするため、月照会も実行時の月に合わせる（月跨ぎでの誤失敗を防ぐ）。
MONTH = now_local().strftime("%Y-%m")


class FakeImageProvider(ImageProvider):
    provider_name = "gemini_image"

    def __init__(self, model: str):
        self.model = model
        self.calls: list[str] = []

    def generate_image(self, prompt: str, out_path: Path, approval: Approval) -> Path:
        assert approval.token, "承認トークンなしで呼ばれた"
        self.calls.append(prompt)
        return make_test_image(out_path, 1080, 1920)


def test_disabled_adapter_never_charges(project, config, fake_rclone):
    """既定(enabled:false)では有料経路に一切入らない。"""
    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1])  # cut02/03欠落→reuse_prevで¥0継続

    result = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert result.status == Status.DELIVERED, result.error
    ledger = Ledger(config.path("data"))
    assert ledger.month_paid_total_jpy(MONTH) == 0
    assert ledger.month_blocked_count(MONTH) == 0  # そもそもcharge自体が走らない
    assert not any("有料" in w for w in result.warnings)


def test_enabled_stub_falls_back_to_zero_cost(project, config, fake_rclone):
    """enabledでもスタブ未実装なら警告して¥0フォールバック継続・計上なし。"""
    config.paid_adapters.gemini_image.enabled = True
    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1])

    result = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert result.status == Status.DELIVERED, result.error
    assert any("スタブ未実装" in w for w in result.warnings)
    assert Ledger(config.path("data")).month_paid_total_jpy(MONTH) == 0


def test_enabled_provider_generates_and_charges(project, config, fake_rclone, monkeypatch):
    """enabled＋実プロバイダなら欠落カットが生成され、単価×qtyが確定計上される。"""
    monkeypatch.setattr("hp.pipeline.GeminiImageProvider", FakeImageProvider)
    config.paid_adapters.gemini_image.enabled = True
    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    vid = plan_dict["video_id"]
    add_images(project, vid, [1])  # cut02/03を有料生成させる

    result = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert result.status == Status.DELIVERED, result.error

    ledger = Ledger(config.path("data"))
    paid = ledger.month_paid_total_jpy(MONTH)
    assert paid == round(0.034 * 150) * 2 or 9 <= paid <= 11  # ¥5.1×2枚
    assert (config.path("work") / vid / "paid" / "cut02.png").exists()

    # 再実行してもキャッシュ再利用で追加計上なし（冪等）
    result2 = process_video(plan_path, config, tts_adapter=StubTTSAdapter(), force=True)
    assert result2.status == Status.DELIVERED, result2.error
    assert Ledger(config.path("data")).month_paid_total_jpy(MONTH) == paid


def test_enabled_over_budget_blocked_and_zero_fallback(project, config, fake_rclone, monkeypatch):
    """予算超過はpaid_blockedを記録し、¥0フォールバックで納品は完了する。"""
    monkeypatch.setattr("hp.pipeline.GeminiImageProvider", FakeImageProvider)
    config.paid_adapters.gemini_image.enabled = True
    config.budget.monthly_budget_jpy = 1  # ¥1 → 即拒否
    plan_dict = make_plan_dict(formats=["tiktok"])
    plan_path = write_plan(project, plan_dict)
    add_images(project, plan_dict["video_id"], [1])

    result = process_video(plan_path, config, tts_adapter=StubTTSAdapter())
    assert result.status == Status.DELIVERED, result.error
    assert any("予算ガードにより拒否" in w for w in result.warnings)

    ledger = Ledger(config.path("data"))
    assert ledger.month_paid_total_jpy(MONTH) == 0
    assert ledger.month_blocked_count(MONTH) >= 1  # 拒否理由が台帳に残る（FR-11）
