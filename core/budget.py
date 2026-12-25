"""Cost Budget Guardrails berbasis estimasi `core/cost_pricing.py`.

Menghitung estimasi biaya USD hari ini (UTC) dari `routing_events`, memberi
peringatan dini di ambang `budget_soft_warn_pct`, dan mengaktifkan downgrade
ke model lokal Ollama saat `budget_hard_stop=True` dan batas harian tercapai.
"""

from dataclasses import asdict, dataclass

from core.cost_pricing import estimate_cost_usd
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.settings import SettingsStore
from infra.tenant import current_tenant_id


@dataclass
class BudgetStatus:
    daily_spend_usd: float
    daily_budget_usd: float | None
    utilization_pct: float | None
    soft_warning: bool
    hard_stopped: bool
    per_role_usd: dict[str, float]
    turns_today: int
    unknown_model_turns: int

    def to_dict(self) -> dict:
        return asdict(self)


class CostBudgetGuard:
    """Evaluasi pemakaian estimasi biaya harian terhadap batas konfigurasi."""

    def __init__(self, db: DatabaseManager, config: AppConfig):
        self.db = db
        self.config = config

    async def check_today(self, tenant_id: str | None = None) -> BudgetStatus:
        tid = current_tenant_id(tenant_id)
        rows = await self.db.fetchall(
            """SELECT role, model_chosen, tokens_in, tokens_out
               FROM routing_events
               WHERE date(created_at) = date('now')
                 AND tokens_in IS NOT NULL AND tokens_out IS NOT NULL
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))""",
            (tid, tid),
        )
        total_spend = 0.0
        per_role: dict[str, float] = {}
        unknown_turns = 0
        for r in rows:
            est = estimate_cost_usd(r["model_chosen"], r["tokens_in"] or 0, r["tokens_out"] or 0)
            if est is None:
                unknown_turns += 1
                continue
            total_spend += est
            role = r["role"] or "unknown"
            per_role[role] = round(per_role.get(role, 0.0) + est, 6)

        total_spend = round(total_spend, 6)
        cfg = await SettingsStore(self.db, tenant_id=tid).get_budget_config(self.config)
        budget = cfg["daily_budget_usd"]
        soft_warn_pct = cfg["budget_soft_warn_pct"]
        hard_stop_enabled = cfg["budget_hard_stop"]
        util_pct: float | None = None
        soft_warning = False
        hard_stopped = False
        if budget is not None and budget > 0:
            util_pct = round(min(999.0, total_spend / budget * 100.0), 1)
            soft_warning = total_spend >= budget * soft_warn_pct
            hard_stopped = bool(hard_stop_enabled and total_spend >= budget)

        return BudgetStatus(
            daily_spend_usd=total_spend,
            daily_budget_usd=budget,
            utilization_pct=util_pct,
            soft_warning=soft_warning,
            hard_stopped=hard_stopped,
            per_role_usd=per_role,
            turns_today=len(rows),
            unknown_model_turns=unknown_turns,
        )
