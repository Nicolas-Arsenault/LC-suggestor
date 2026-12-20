"""Weekly plan (user decision 2026-12-19, from the "upgrade prompt"): 2 contests a week + upsolving.

A week runs Monday → Sunday. Per day, the plan lists:
- **weekly** contest on PlanConfig.contest_weekday (Saturday).
- **biweekly** contest the same day on biweekly weeks: every 14 days from the anchor. Anchor, in order:
  settings.biweekly_anchor, else the latest logged biweekly contest, else PlanConfig.biweekly_anchor.
- **virtual** contest on PlanConfig.virtual_weekday (Wednesday). On biweekly weeks it's dropped when
  settings.skip_virtual_on_biweekly is true (default): that week already has 2 contests.
- **upsolve** KnightConfig.upsolve_days (2) after each contest day: done once the contests logged for that day
  have no open question (contests.upsolve_status).
- **practice** on days with nothing else: "re-solves + your own practice".

Done ticks come from the contest log: a weekly/biweekly contest of that kind logged on the plan date or up to
contest_slack_days later; a virtual contest logged anywhere in the week.
Pure: everything comes in as arguments.
"""

from __future__ import annotations

from datetime import date, timedelta

from . import contests as contests_mod
from .config import KNIGHT, PLAN, KnightConfig, PlanConfig

DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def anchor(stored: str | None, logged: list[dict], cfg: PlanConfig = PLAN) -> tuple[date, str]:
    """(biweekly anchor date, source: you | log | default)."""
    if stored:
        return date.fromisoformat(stored), "you"
    bi = sorted(c["date"] for c in logged if c["kind"] == "biweekly")
    if bi:
        return date.fromisoformat(bi[-1]), "log"
    return cfg.biweekly_anchor, "default"


def is_biweekly(day: date, anchor_day: date) -> bool:
    return (day - anchor_day).days % 14 == 0


def _logged(logged: list[dict], kind: str, day: date, cfg: PlanConfig) -> list[dict]:
    last = day + timedelta(days=cfg.contest_slack_days)
    return [c for c in logged if c["kind"] == kind and day.isoformat() <= c["date"] <= last.isoformat()]


def week(day: date, today: date, logged: list[dict], solved_on: dict[str, str], stored: dict,
         cfg: PlanConfig = PLAN, knight: KnightConfig = KNIGHT) -> dict:
    """The plan for day's week:
    {start, end, anchor, anchor_source, contests_planned, days: [{date, name, today, items: [{kind, label, done}]}]}
    stored = settings (biweekly_anchor, skip_virtual_on_biweekly)."""
    start = day - timedelta(days=day.weekday())
    anchor_day, anchor_src = anchor(stored.get("biweekly_anchor"), logged, cfg)
    days = [start + timedelta(days=i) for i in range(7)]

    def contest_items(d: date) -> list[dict]:
        if d.weekday() != cfg.contest_weekday:
            return []
        kinds = ["weekly"] + (["biweekly"] if is_biweekly(d, anchor_day) else [])
        return [{"kind": k, "label": f"{k.capitalize()} contest", "done": bool(_logged(logged, k, d, cfg))}
                for k in kinds]

    contest_day = next(d for d in days if d.weekday() == cfg.contest_weekday)
    bi_week = is_biweekly(contest_day, anchor_day)
    week_iso = (start.isoformat(), days[-1].isoformat())
    out_days = []
    for d in days:
        items = contest_items(d)
        if d.weekday() == cfg.virtual_weekday and not (bi_week and stored.get("skip_virtual_on_biweekly", True)):
            done = any(c["kind"] == "virtual" and week_iso[0] <= c["date"] <= week_iso[1] for c in logged)
            items.append({"kind": "virtual", "label": "Virtual contest", "done": done})
        c_day = d - timedelta(days=knight.upsolve_days)
        if c_day.weekday() == cfg.contest_weekday:
            held = [c for k in ("weekly", "biweekly") for c in _logged(logged, k, c_day, cfg)]
            open_q = [q for c in held for q in c["questions"]
                      if not q["solved"] and not contests_mod.upsolve_status(c, q, solved_on)[0]]
            items.append({"kind": "upsolve", "label": f"Upsolve {DAY_NAMES[c_day.weekday()]}'s contest" +
                          ("s" if is_biweekly(c_day, anchor_day) else ""),
                          "done": bool(held) and not open_q})
        if not items:
            items.append({"kind": "practice", "label": "Re-solves + your practice", "done": False})
        out_days.append({"date": d.isoformat(), "name": DAY_NAMES[d.weekday()], "today": d == today, "items": items})
    return {"start": start.isoformat(), "end": days[-1].isoformat(), "anchor": anchor_day.isoformat(),
            "anchor_source": anchor_src, "biweekly_week": bi_week,
            "contests_planned": sum(1 for x in out_days for i in x["items"] if i["kind"] in ("weekly", "biweekly", "virtual")),
            "days": out_days}
