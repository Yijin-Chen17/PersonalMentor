"""Derive scoped teaching suggestions from learner feedback, never skill edits."""

from collections import defaultdict

import mastery


def validate(key, fact):
    t = fact["teaching"]
    required = {"method", "experience", "efficiency"}
    optional = {"domain", "situation", "type", "result"}
    if (fact["kind"] != "feedback" or not isinstance(t, dict)
            or not required <= t.keys() <= required | optional):
        raise ValueError(f"{key}: expected teaching feedback with method, experience and efficiency")
    for name in ("domain", "situation", "method", "result"):
        if name in t and not (isinstance(t[name], str) and t[name].strip()
                              and t[name].isprintable() and len(t[name]) <= 64):
            raise ValueError(f"{key}: invalid teaching {name}")
    if "type" in t and t["type"] not in mastery.TYPES:
        raise ValueError(f"{key}: invalid knowledge type")
    if (t["experience"] not in ("positive", "negative", "unknown")
            or t["efficiency"] not in ("better", "worse", "unknown")):
        raise ValueError(f"{key}: invalid teaching signals")


def validate_links(facts):
    seen = set()
    for key, fact in facts.items():
        t = fact.get("teaching")
        if not t:
            continue
        token = mastery.task(fact), t["method"]
        if token in seen:
            raise ValueError(f"{key}: update the existing observation for this task and method")
        seen.add(token)
        if "result" in t:
            result = facts.get(t["result"])
            if (not result or result["kind"] not in ("independent", "assisted", "miss")
                    or mastery.task(result) != token[0] or result["topic"] != fact["topic"]
                    or ("type" in t and "performance" in result
                        and t["type"] != result["performance"]["type"])):
                raise ValueError(f"{key}: link an observed result from the same task, topic and type")


def unlink(facts, changed, updates):
    """Keep the reported feedback, withdraw inferences tied to corrected results."""
    dropped = []
    for key, fact in facts.items():
        if key not in updates and fact.get("teaching", {}).get("result") in changed:
            facts[key] = {k: v for k, v in fact.items() if k != "teaching"}
            dropped.append(key)
    return dropped


def signal(t, outcome):
    positive = t["experience"] == "positive" or t["efficiency"] == "better"
    negative = t["experience"] == "negative" or t["efficiency"] == "worse"
    if negative:
        return "mixed" if positive else "change"
    if outcome == "miss":
        return "mixed"
    if positive:
        return "try"
    return "unknown"


def decide(rows, facts, scope):
    """Use the latest comparable observations, with no composite score."""
    observations, refs = [], []
    for key, fact in reversed(rows):
        t = fact["teaching"]
        outcome = facts[t["result"]]["kind"] if "result" in t else None
        direction = signal(t, outcome)
        if direction == "unknown":
            continue
        refs.append(key)
        if outcome:
            refs.append(t["result"])
        observations.append((direction, fact["topic"], t["experience"], outcome))
        if len(observations) == 2:
            break
    if not observations:
        return None
    first = observations[0][0]
    status = {"mixed": "check", "try": "trial", "change": "adjust"}[first]
    varied = scope.get("domain") or scope.get("situation") or len({o[1] for o in observations}) > 1
    if len(observations) == 2 and varied and observations[1][0] == first:
        if first == "change":
            status = "retire"
        elif first == "try" and any(o[2] == "positive" or o[3] == "independent"
                                    for o in observations):
            status = "reuse"
    return dict(kind="strategy", scope=scope, status=status, refs=refs)


def reflect(data, domain=None, situation=None, knowledge=None, stage=(), show_all=False):
    facts = data["facts"]
    requested = dict(domain=domain, situation=situation, type=knowledge)
    groups = defaultdict(list)
    stage_refs = defaultdict(list)
    tasks = set(stage)
    for key, fact in sorted(facts.items(), key=lambda pair: pair[1]["date"]):
        if mastery.task(fact) in tasks and fact["kind"] in ("feedback", "miss", "assisted", "independent"):
            stage_refs[fact["kind"]].append(key)
        t = fact.get("teaching")
        if not t:
            continue
        scope = tuple((k, t[k]) for k in requested if k in t)
        if all(requested[k] == v or (show_all and not requested[k]) for k, v in scope):
            groups[(t["method"], scope)].append((key, fact))

    ranked = []
    for (method, scope), rows in groups.items():
        suggestion = decide(rows, facts, dict(scope))
        if suggestion:
            s = suggestion["scope"]
            # A newer observation with unknown signals cannot refresh old guidance.
            latest = facts[suggestion["refs"][0]]["date"]
            priority = ("situation" in s, "domain" in s, "type" in s, latest)
            ranked.append((priority, dict(suggestion, method=method)))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    # A more specific counterexample must also suppress the general version
    # of that method. Keep adjustments separate from a usable alternative.
    visible = {}
    for _, suggestion in ranked:
        visible.setdefault(suggestion["method"], suggestion)
    result = {"revision": data["revision"]}
    if stage:
        result["stage"] = dict(stage_refs)
    if show_all:
        result["strategies"] = [item for _, item in ranked]
    else:
        result["reuse"] = next((s for s in visible.values() if s["status"] == "reuse"), None)
        result["caution"] = next((s for s in visible.values()
                                  if s["status"] in ("check", "adjust", "retire")), None)
    return result
