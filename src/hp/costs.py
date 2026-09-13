"""コスト台帳・予算ガード（05_cost_and_budget.md 準拠、FR-10/FR-11）。

- 機械用台帳: data/ledger.jsonl（追記のみ・削除禁止）
- 有料アダプタの唯一の入口: BudgetGuard.charge()
- 手渡し素材は unit "handoff.*" として ¥0 を qty 付きで計上する
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from pathlib import Path

from hp.config import Config
from hp.models import CostBreakdownItem, CostReport
from hp.util import ensure_dir, now_iso


class BudgetRejection(RuntimeError):
    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"予算ガード拒否 [{reason}] {detail}".strip())


@dataclass
class Approval:
    token: str
    unit: str
    qty: float
    estimated_jpy: float


class Ledger:
    def __init__(self, data_dir: Path, tz_name: str = "Asia/Tokyo"):
        self.path = ensure_dir(data_dir) / "ledger.jsonl"
        self.tz_name = tz_name

    def append(
        self,
        video_id: str,
        event: str,
        unit: str = "",
        qty: float = 0,
        usd: float = 0.0,
        jpy: float = 0,
        provider: str = "manual",
        note: str = "",
    ) -> dict:
        entry = {
            "ts": now_iso(self.tz_name),
            "video_id": video_id,
            "event": event,
            "unit": unit,
            "qty": qty,
            "usd": usd,
            "jpy": jpy,
            "provider": provider,
            "note": note,
        }
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out

    def entries_for_month(self, month: str) -> list[dict]:
        """month は 'YYYY-MM' 形式。"""
        return [e for e in self.entries() if e.get("ts", "").startswith(month)]

    def entries_for_video(self, video_id: str) -> list[dict]:
        return [e for e in self.entries() if e.get("video_id") == video_id]

    def has_event(self, video_id: str, event: str) -> bool:
        return any(e.get("event") == event for e in self.entries_for_video(video_id))

    def month_paid_total_jpy(self, month: str) -> float:
        return sum(
            e.get("jpy", 0)
            for e in self.entries_for_month(month)
            if e.get("event") in ("asset", "render") and e.get("jpy", 0) > 0
        )

    def month_blocked_count(self, month: str) -> int:
        return sum(1 for e in self.entries_for_month(month) if e.get("event") == "paid_blocked")


def unit_price_usd(unit_prices: dict, unit: str) -> float | None:
    """'gemini_image.nano_banana_2_lite' のようなドット区切りunitを解決する。"""
    node: object = unit_prices
    for part in unit.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    if isinstance(node, (int, float)):
        return float(node)
    return None


class BudgetGuard:
    """有料アダプタの唯一の入口（05 §3）。直接課金呼び出しはコードレビューで却下。"""

    def __init__(self, config: Config, ledger: Ledger):
        self.config = config
        self.ledger = ledger

    def _adapter_enabled(self, provider: str) -> bool:
        adapter = getattr(self.config.paid_adapters, provider, None)
        return bool(adapter and adapter.enabled)

    def charge(self, unit: str, qty: float, video_id: str, provider: str, month: str) -> Approval:
        # 1) アダプタ有効確認
        if not self._adapter_enabled(provider):
            self._block(video_id, unit, qty, provider, "adapter_disabled")
            raise BudgetRejection("adapter_disabled", f"provider={provider} は無効です（config参照）")

        # 2) 単価取得
        price = unit_price_usd(self.config.unit_prices, unit)
        if price is None:
            self._block(video_id, unit, qty, provider, "unknown_unit")
            raise BudgetRejection("unknown_unit", f"unit_prices.yaml に '{unit}' が未定義です")

        # 3) 当月有料合計＋今回見積
        estimated_jpy = price * qty * self.config.project.usd_jpy
        spent = self.ledger.month_paid_total_jpy(month)

        # 4) 予算超過判定
        budget = self.config.budget.monthly_budget_jpy
        if self.config.budget.block_when_exceeded and spent + estimated_jpy > budget:
            remaining = max(0, budget - spent)
            self._block(
                video_id, unit, qty, provider,
                f"budget_exceeded remaining=¥{remaining:.0f} estimate=¥{estimated_jpy:.0f}",
            )
            raise BudgetRejection(
                "budget_exceeded",
                f"残額 ¥{remaining:.0f} に対し見積 ¥{estimated_jpy:.0f}（月間予算 ¥{budget:.0f}）",
            )

        # 5) 承認トークン発行（アダプタはtoken必須）
        return Approval(token=secrets.token_hex(8), unit=unit, qty=qty, estimated_jpy=estimated_jpy)

    def commit(self, approval: Approval, video_id: str, provider: str, note: str = "") -> None:
        """API成功後の確定計上（6）。失敗時は呼ばないこと。"""
        usd = approval.estimated_jpy / self.config.project.usd_jpy
        self.ledger.append(
            video_id=video_id,
            event="asset",
            unit=approval.unit,
            qty=approval.qty,
            usd=round(usd, 6),
            jpy=round(approval.estimated_jpy),
            provider=provider,
            note=note,
        )

    def _block(self, video_id: str, unit: str, qty: float, provider: str, reason: str) -> None:
        self.ledger.append(
            video_id=video_id,
            event="paid_blocked",
            unit=unit,
            qty=qty,
            provider=provider,
            note=reason,
        )


def record_video_assets(
    ledger: Ledger,
    video_id: str,
    new_images: int,
    hook_used: bool,
) -> None:
    """手渡し素材の¥0計上（冪等：render済みなら呼び出し側でスキップ）。"""
    if new_images > 0:
        ledger.append(
            video_id=video_id, event="asset", unit="handoff.image",
            qty=new_images, usd=0.0, jpy=0, provider="manual",
        )
    if hook_used:
        ledger.append(
            video_id=video_id, event="asset", unit="handoff.i2v_clip",
            qty=1, usd=0.0, jpy=0, provider="manual",
        )


def build_cost_report(
    config: Config, ledger: Ledger, video_id: str, month: str,
    formats_rendered: list[str],
) -> CostReport:
    entries = [
        e for e in ledger.entries_for_video(video_id) if e.get("event") == "asset"
    ]
    by_unit: dict[str, dict] = {}
    for e in entries:
        u = by_unit.setdefault(e["unit"], {"qty": 0.0, "jpy": 0.0})
        u["qty"] += e.get("qty", 0)
        u["jpy"] += e.get("jpy", 0)

    breakdown = [
        CostBreakdownItem(unit=unit, qty=v["qty"], jpy=round(v["jpy"]))
        for unit, v in sorted(by_unit.items())
    ]
    marginal = sum(item.jpy for item in breakdown)

    amortized = None
    if config.budget.show_subscription_amortization:
        month_renders = sum(
            1 for e in ledger.entries_for_month(month) if e.get("event") == "render"
        )
        if month_renders > 0:
            amortized = round(config.budget.subscription_monthly_jpy / month_renders)

    remaining = round(config.budget.monthly_budget_jpy - ledger.month_paid_total_jpy(month))
    return CostReport(
        video_id=video_id,
        marginal_cost_jpy=marginal,
        breakdown=breakdown,
        formats_rendered=formats_rendered,
        amortized_jpy=amortized,
        budget_remaining_jpy=remaining,
    )
