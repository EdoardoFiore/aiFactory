"""Run budget: hard limits on cost, LLM calls and wall time, plus global daily/monthly caps."""
from __future__ import annotations

import asyncio
import datetime as dt
import time
from typing import Any, Awaitable, Callable

from .config import limits_config
from .db import DB
from .events import EventBus


class BudgetExceeded(Exception):
    pass


def start_of_day() -> float:
    now = dt.datetime.now()
    return dt.datetime(now.year, now.month, now.day).timestamp()


def start_of_month() -> float:
    now = dt.datetime.now()
    return dt.datetime(now.year, now.month, 1).timestamp()


class RunBudget:
    def __init__(self, run_id: str, project_id: str | None, limits: dict[str, Any], db: DB, bus: EventBus,
                 ask_human: Callable[[str, str], Awaitable[dict]] | None = None):
        self.run_id = run_id
        self.project_id = project_id
        self.db = db
        self.bus = bus
        self.ask_human = ask_human
        self.max_usd = float(limits.get("max_usd", 5))
        self.warn_ratio = float(limits.get("warn_ratio", 0.8))
        self.pause_on_warn = bool(limits.get("pause_on_warn", False))
        self.max_calls = int(limits.get("max_llm_calls", 400))
        self.deadline = time.time() + float(limits.get("max_wall_minutes", 90)) * 60
        self.spent = 0.0
        self.calls = 0
        self._warned = False
        self._warn_gate: asyncio.Future | None = None

    def _check_hard(self, est: float) -> None:
        if time.time() > self.deadline:
            raise BudgetExceeded("run wall-time limit reached")
        if self.calls >= self.max_calls:
            raise BudgetExceeded(f"run LLM-call limit reached ({self.max_calls})")
        if self.spent + est > self.max_usd:
            raise BudgetExceeded(
                f"run budget ${self.max_usd:.2f} reached (spent ${self.spent:.4f}, next call ~${est:.4f})"
            )
        g = limits_config().get("global", {})
        if g.get("daily_usd") is not None:
            day = self.db.spend_since(start_of_day())
            if day + est > float(g["daily_usd"]):
                raise BudgetExceeded(f"daily budget ${g['daily_usd']} reached (today ${day:.2f})")
        if g.get("monthly_usd") is not None:
            month = self.db.spend_since(start_of_month())
            if month + est > float(g["monthly_usd"]):
                raise BudgetExceeded(f"monthly budget ${g['monthly_usd']} reached (month ${month:.2f})")
        if self.project_id and g.get("project_daily_usd") is not None:
            pday = self.db.spend_since(start_of_day(), self.project_id)
            if pday + est > float(g["project_daily_usd"]):
                raise BudgetExceeded(f"project daily budget ${g['project_daily_usd']} reached")

    async def gate(self, est_usd: float) -> None:
        """Called before every LLM call. Raises BudgetExceeded or waits for a human at the warn line."""
        self._check_hard(est_usd)
        if self.spent + est_usd >= self.warn_ratio * self.max_usd and not self._warned:
            self._warned = True
            self.bus.publish(self.run_id, "warning", None,
                             message=f"run reached {int(self.warn_ratio * 100)}% of ${self.max_usd:.2f}",
                             spent=self.spent)
            if self.pause_on_warn and self.ask_human:
                loop = asyncio.get_running_loop()
                self._warn_gate = loop.create_future()
                try:
                    decision = await self.ask_human(
                        "budget",
                        f"The run spent ${self.spent:.2f} of ${self.max_usd:.2f}. Approve to continue up to the limit.",
                    )
                    self._warn_gate.set_result(decision.get("decision") == "approve")
                except BaseException:
                    if not self._warn_gate.done():
                        self._warn_gate.set_result(False)
                    raise
        if self._warn_gate is not None:
            ok = await asyncio.shield(self._warn_gate)
            if not ok:
                raise BudgetExceeded("stopped at the warning line by a human")

    def record(self, cost: float) -> None:
        self.spent += cost
        self.calls += 1
