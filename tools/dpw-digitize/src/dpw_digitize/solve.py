"""solve: per sheet, pick one reading for every number so that the most checks pass.

Each value can have several candidate readings: one per OCR engine (when they
disagree), and for an intersection, the circle and any boxed elevation near it. The
check alone takes the best-ranked reading. The solver tries the alternatives for the
values the check left unresolved, worst first, and keeps a change when it raises the
number of accepted values (ties broken by lower total severity of the remaining
reasons). It repeats until a round changes nothing, or MAX_ROUNDS.

The acceptance rule itself lives in check.py: a value needs evidence independent of
the choice (a matching printed grade, a neighbouring sheet, the terrain model or a
right-of-way polygon). The solver only searches; it never accepts anything itself.
"""

from __future__ import annotations

from .check import compute
from .read import results_by_id
from .work import Work

MAX_ROUNDS = 3
LABELS = {"node": "elevation", "break": "elevation", "grade": "grade", "width": "feet"}


def candidates(item: dict, readings: dict[str, dict]) -> list[float]:
    """Alternative values for one item, best first, excluding the one in use."""
    want = LABELS.get(item["kind"])
    values: list[float] = []
    r = readings.get(item.get("cand") or "", {})
    for reading in sorted(r.get("readings", []), key=lambda x: -float(x.get("conf") or 0)):
        if reading.get("label") == want and reading.get("value") is not None:
            values.append(float(reading["value"]))
    for alt in item.get("alternatives") or []:
        if alt.get("value") is not None:
            values.append(float(alt["value"]))
    current = item.get("value")
    out: list[float] = []
    for v in values:
        if v != current and v not in out:
            out.append(v)
    return out


def score(result: dict) -> tuple[int, float]:
    items = result["items"]
    accepted = sum(1 for i in items if i["status"] == "pass")
    severity = sum(i.get("severity", 0) for i in items if i["status"] == "flag")
    return accepted, -severity


def solve(work: Work, sheet: str, *, terrain=None, row_widths=None, overrides=None,
          network=None) -> tuple[dict, dict]:
    """Return (check result, choices: item id -> value the solver picked)."""
    ctx: dict = {}
    kwargs = {"terrain": terrain, "row_widths": row_widths, "overrides": overrides, "ctx": ctx, "network": network}
    readings = results_by_id(work, sheet)
    choices: dict[str, float] = {}
    result = compute(work, sheet, choices=choices, **kwargs)
    best = score(result)
    trials = 0
    for _ in range(MAX_ROUNDS):
        changed = False
        open_items = sorted((i for i in result["items"] if i["status"] == "flag" and not i.get("override")),
                            key=lambda i: -i.get("severity", 0))
        for it in open_items:
            for value in candidates(it, readings):
                trial_choices = {**choices, it["id"]: value}
                trial = compute(work, sheet, choices=trial_choices, **kwargs)
                trials += 1
                s = score(trial)
                if s > best:
                    result, best, choices, changed = trial, s, trial_choices, True
                    break
        if not changed:
            break
    result["solver"] = {"trials": trials, "changed": len(choices),
                        "choices": {k: v for k, v in choices.items()}}
    return result, choices
