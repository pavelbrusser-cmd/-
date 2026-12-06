"""A bounded, independently recalculated publication scenario (schema 6).

Diagnostics are retained separately. Hidden moves, rejected alternatives and
unassessed work never contribute to the displayed sum or its free windows.
"""
from collections import Counter
from .optimization_plan import build_plan


def publication(events, *, first, policy, sources_complete, actions=None):
    def evaluate(selected):
        return build_plan(events, first=first, policy=policy,
                          sources_complete=sources_complete, actions=selected,
                          selected_only=True)

    empty = evaluate([])
    if not sources_complete:
        return dict(mode="incomplete", plan=empty)
    candidates = (build_plan(events, first=first, policy=policy, savings_only=True)["actions"]
                  if actions is None else list(actions))
    duplicates = {k for k, n in Counter(a.get("event_id") for a in candidates).items() if n > 1}
    candidates = [a for a in candidates if a.get("kind") != "move" and a.get("event_id") not in duplicates]
    selected, result, unknown = [], empty, bool(duplicates)
    # Evaluate each candidate against the actual calendar, never against moves
    # that will not be published. Then recalculate every greedy addition.
    for _ in range(3):
        choices = []
        for raw in candidates:
            trial = evaluate([*selected, raw])
            rows = trial["actions"]
            if len(rows) != len(selected)+1 or trial["net_minutes"] is None:
                unknown = True
                continue
            if not all(a["week_net_minutes"] is not None and a["week_net_minutes"] > 0 for a in rows):
                continue
            last = rows[-1]
            choices.append(((last["date"] != first.isoformat(), -last["week_net_minutes"],
                             last["date"], last["event_id"]), raw, trial))
        if not choices:
            break
        _, chosen, result = min(choices, key=lambda x: x[0])
        selected.append(chosen)
        candidates = [a for a in candidates if a["event_id"] != chosen["event_id"]]
    # Generic unquantified suggestions are not evidence of a zero opportunity.
    if not selected:
        diagnostic = build_plan(events, first=first, policy=policy, savings_only=True)
        unknown = unknown or diagnostic["unassessed_actions"] > 0 or diagnostic["net_minutes"] is None
    return dict(mode="positive" if selected else "incomplete" if unknown else "none", plan=result)


def disposition(report):
    if report.get("schema", 0) < 6 or report.get("notice_kind"):
        return "legacy"
    return report["publication"]["mode"]
