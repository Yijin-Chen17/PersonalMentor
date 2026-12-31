"""Suggest spaced retrieval from dated observations without storing a queue."""

import argparse
from datetime import date, timedelta
from itertools import groupby
import json
import sys

sys.dont_write_bytecode = True

import learner_profile as profile
import mastery
import portable
import storage


# Adapted from DeepTutor's INTERVAL_SEQUENCES (514d192). Observations have
# day precision, so immediate practice is handled by teaching, not scheduling.
INTERVALS = {
    "memory": (1, 3, 7, 14, 30, 60),
    "concept": (3, 7, 14, 30),
    "procedure": (3, 7, 14),
    "design": (14, 28),
}
MODES = {"memory": "recall", "concept": "predict", "procedure": "practice", "design": "redesign"}


def replay(rows, today):
    """Project one skill/action/context. Keep the hardest demonstrated task."""
    levels = [mastery.CHALLENGES.index(f["performance"]["challenge"])
              for _, f in rows if f["kind"] == "independent"]
    if not levels:
        return None
    challenge = mastery.CHALLENGES[max(levels)]
    rows = [(k, f) for k, f in rows if f["performance"]["challenge"] == challenge]
    p = rows[0][1]["performance"]
    intervals = INTERVALS[p["type"]]
    anchors = set()
    stage = failures = 0
    error = None
    for stamp, batch in groupby(sorted(rows, key=lambda x: x[1]["date"]),
                                key=lambda x: x[1]["date"]):
        day = date.fromisoformat(stamp)
        independent, mistakes = [], []
        passed = False
        for key, fact in batch:
            link = fact["performance"].get("retest")
            if fact["kind"] == "independent":
                independent.append(key)
                if link in anchors:
                    passed = True
            elif fact["kind"] == "miss" or (fact["kind"] == "assisted" and link in anchors):
                mistakes.append(key)
        if not anchors:
            if not independent:
                continue
            interval = intervals[0]
        elif mistakes:
            # A same-day repair is useful, but cannot show durable recovery.
            stage, interval = 0, 1
            failures += 1
            error = mistakes[-1]
        elif independent:
            if passed and not failures and day >= due:
                stage = min(stage + 1, len(intervals) - 1)
            failures, error = 0, None
            interval = intervals[stage]
        else:
            continue
        if independent:
            anchor = independent[-1]
            anchors.update(independent)
        due = day + timedelta(days=interval)

    state = "upcoming" if today < due else "due"
    mode = MODES[p["type"]]
    if failures >= 2:
        state, mode = "paused", "diagnose"
    return dict(skill=p["skill"], context=p["context"], action=p["action"], type=p["type"],
                challenge=challenge, anchor=anchor, error=error, failures=failures,
                interval_days=interval, due=due.isoformat(), state=state, mode=mode)


def select(data, today, *, skill=None, context=None, actions=None, exclude=(),
           auto=False, overview=False, limit=3):
    groups, seen_today, existing = {}, set(), set()
    reviewed = False
    stamp = today.isoformat()
    for key, fact in data["facts"].items():
        p = fact.get("performance")
        if not p or date.fromisoformat(fact["date"]) > today:
            continue
        if fact["date"] == stamp:
            seen_today.add(p["skill"])
            if "retest" in p and mastery.same_retest_scope(p, data["facts"][p["retest"]]["performance"]):
                reviewed = True
        if p["skill"] in exclude or (skill and skill != p["skill"]):
            continue
        if actions and p["action"] not in actions:
            continue
        scope = p["skill"], p["action"], p["context"]
        groups.setdefault(scope, []).append((key, fact))
        if context == p["context"]:
            existing.add(scope[:2])

    items = []
    for scope, rows in groups.items():
        transfer = context is not None and context != scope[2]
        # Existing work in the requested setting takes precedence over a
        # second probe sourced from a different project.
        if transfer and scope[:2] in existing:
            continue
        item = replay(rows, today)
        if not item:
            continue
        if transfer:
            if item["failures"]:
                continue
            item.update(mode="transfer", target_context=context)
        if not overview and (item["state"] != "due" or item["skill"] in seen_today):
            continue
        if auto and reviewed:
            continue
        items.append(item)

    def priority(item):
        late = (today - date.fromisoformat(item["due"])).days / item["interval_days"]
        return (item["state"] != "due", not item["failures"], item["mode"] == "transfer",
                -late, item["skill"], item["action"], item["context"])

    items.sort(key=priority)
    if not overview:
        picked = {}
        for item in items:
            picked.setdefault(item["skill"], item)
        items = list(picked.values())[:1 if auto else limit]
    return dict(revision=data["revision"], date=today.isoformat(), items=items)


def run():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--skill", help="Exact skill ID")
    cli.add_argument("--context", help="Prefer this context, probe transfer if new")
    cli.add_argument("--exclude", action="append", default=[], help="Skip a skill ID")
    goals = cli.add_mutually_exclusive_group()
    goals.add_argument("--target", choices=mastery.TARGETS)
    goals.add_argument("--require", nargs="+", choices=mastery.ACTIONS)
    modes = cli.add_mutually_exclusive_group()
    modes.add_argument("--auto", action="store_true", help="One relevant suggestion during learning")
    modes.add_argument("--all", action="store_true", help="Inspect all states including pauses")
    modes.add_argument("--limit", type=int, choices=range(1, 11), help="Requested batch size")
    args = cli.parse_args()
    actions = mastery.TARGETS.get(args.target, args.require)
    if args.auto and not (args.skill and args.context and actions):
        cli.error("--auto needs --skill, --context and either --target or --require")
    if args.context and not args.skill:
        cli.error("--context needs --skill")
    root = profile.data_root()
    with storage.lock(root):
        data = profile.load(root / "learner.json")
    return select(data, date.today(), skill=args.skill, context=args.context, actions=actions,
                  exclude=args.exclude, auto=args.auto, overview=args.all, limit=args.limit or 3)


if __name__ == "__main__":
    portable.utf8_stdio()
    try:
        print(json.dumps(run(), ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, storage.sqlite3.Error) as exc:
        sys.exit(f"review: {exc}")
