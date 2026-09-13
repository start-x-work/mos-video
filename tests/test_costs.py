from __future__ import annotations

import pytest

from hp.costs import (
    BudgetGuard,
    BudgetRejection,
    Ledger,
    build_cost_report,
    record_video_assets,
    unit_price_usd,
)
from hp.util import now_local

# 台帳は now でスタンプするため、月照会も実行時の月に合わせる（月跨ぎでの誤失敗を防ぐ）。
MONTH = now_local().strftime("%Y-%m")
VID = "20260707_01_test-video"


def _ledger(config):
    return Ledger(config.path("data"))


def test_ledger_append_and_query(config):
    ledger = _ledger(config)
    ledger.append(video_id=VID, event="asset", unit="handoff.image", qty=3, jpy=0)
    ledger.append(video_id=VID, event="render", qty=1)
    assert ledger.has_event(VID, "render")
    assert not ledger.has_event(VID, "deliver")
    assert len(ledger.entries_for_video(VID)) == 2


def test_unit_price_lookup(config):
    assert unit_price_usd(config.unit_prices, "handoff.image") == 0.0
    assert unit_price_usd(config.unit_prices, "gemini_image.nano_banana_2_lite") == 0.034
    assert unit_price_usd(config.unit_prices, "nonexistent.unit") is None


def test_budget_guard_rejects_disabled_adapter(config):
    guard = BudgetGuard(config, _ledger(config))
    with pytest.raises(BudgetRejection, match="adapter_disabled"):
        guard.charge("gemini_image.nano_banana_2_lite", 1, VID, "gemini_image", MONTH)
    # paid_blockedイベントが台帳に残る
    assert _ledger(config).month_blocked_count(MONTH) == 1


def test_budget_guard_rejects_unknown_unit(config):
    config.paid_adapters.gemini_image.enabled = True
    guard = BudgetGuard(config, _ledger(config))
    with pytest.raises(BudgetRejection, match="unknown_unit"):
        guard.charge("gemini_image.no_such_model", 1, VID, "gemini_image", MONTH)


def test_budget_guard_rejects_over_budget(config):
    config.paid_adapters.gemini_image.enabled = True
    config.budget.monthly_budget_jpy = 10  # ¥10しかない
    guard = BudgetGuard(config, _ledger(config))
    with pytest.raises(BudgetRejection, match="budget_exceeded"):
        # 0.034 USD * 150 = ¥5.1/枚 → 3枚で¥15.3 > ¥10
        guard.charge("gemini_image.nano_banana_2_lite", 3, VID, "gemini_image", MONTH)


def test_budget_guard_approves_within_budget_and_commit(config):
    config.paid_adapters.gemini_image.enabled = True
    ledger = _ledger(config)
    guard = BudgetGuard(config, ledger)
    approval = guard.charge("gemini_image.nano_banana_2_lite", 1, VID, "gemini_image", MONTH)
    assert approval.token
    assert approval.estimated_jpy == pytest.approx(0.034 * 150)

    guard.commit(approval, VID, "gemini_image")
    assert ledger.month_paid_total_jpy(MONTH) == pytest.approx(5, abs=1)


def test_zero_cost_report(config):
    ledger = _ledger(config)
    record_video_assets(ledger, VID, new_images=4, hook_used=True)
    ledger.append(video_id=VID, event="render", qty=1)
    report = build_cost_report(config, ledger, VID, MONTH, ["tiktok", "youtube_shorts"])
    assert report.marginal_cost_jpy == 0
    assert report.budget_remaining_jpy == 5000
    assert report.formats_rendered == ["tiktok", "youtube_shorts"]
    units = {b.unit: b.qty for b in report.breakdown}
    assert units["handoff.image"] == 4
    assert units["handoff.i2v_clip"] == 1
