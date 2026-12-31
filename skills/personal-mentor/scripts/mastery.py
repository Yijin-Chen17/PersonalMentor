"""Derive scoped learning evidence without persisting a second set of grades."""

import re


TYPES = ("memory", "concept", "procedure", "design")
TARGETS = {"A": ("define", "verify")}
TARGETS["B"] = TARGETS["A"] + ("diagnose", "modify")
TARGETS["C"] = TARGETS["B"] + ("build",)
ACTIONS = TARGETS["C"] + ("recall", "explain", "design", "steer")
CHALLENGES = ("basic", "routine", "complex", "novel")
LINKS = ("transfer", "retest")


def task(fact):
    """A change of channel is not a new task."""
    return fact["event"].split(":", 1)[1]


def validate_performance(key, fact):
    p = fact["performance"]
    required = {"skill", "type", "action", "context", "challenge"}
    if not isinstance(p, dict) or not required <= p.keys() <= required.union(LINKS):
        raise ValueError(f"{key}: invalid performance fields")
    if fact["kind"] not in ("independent", "assisted", "miss"):
        raise ValueError(f"{key}: performance requires observed user activity")
    for name in ("skill", "context") + LINKS:
        if name not in p:
            continue
        if not isinstance(p[name], str) or not re.fullmatch(r"[\w-]{1,64}", p[name]):
            raise ValueError(f"{key}: invalid {name}")
    if p["type"] not in TYPES or p["action"] not in ACTIONS or p["challenge"] not in CHALLENGES:
        raise ValueError(f"{key}: invalid type, action or challenge")
    if "transfer" in p and fact["kind"] != "independent":
        raise ValueError(f"{key}: transfer requires independent adaptation")


def unlink(facts, changed, updates):
    """Retract links to corrected observations without discarding later work."""
    unlinked = []
    for key, fact in facts.items():
        p = fact.get("performance", {})
        drop = {name for name in LINKS if p.get(name) in changed}
        if drop and key not in updates:
            facts[key] = dict(fact, performance={k: v for k, v in p.items() if k not in drop})
            unlinked.append(key)
    return sorted(unlinked)


def validate_observations(facts):
    """Allow many contributions in one task, but only one result per action."""
    types = {}
    seen = set()
    prior = {}
    for key, fact in facts.items():
        p = fact.get("performance")
        if not p:
            continue
        scope = p["skill"], p["action"]
        if types.setdefault(scope, p["type"]) != p["type"]:
            raise ValueError(f"{key}: keep a consistent knowledge type for this skill and action")
        token = scope, task(fact)
        if token in seen:
            raise ValueError(f"{key}: duplicate task and action, update the original fact")
        seen.add(token)
        for link in LINKS:
            if link not in p:
                continue
            old = prior.get(p[link])
            if (not old or old["kind"] != "independent" or old["date"] > fact["date"]
                    or (old["performance"]["skill"], old["performance"]["action"]) != scope):
                raise ValueError(f"{key}: {link} needs earlier independent evidence for this action")
            if link == "transfer" and old["performance"]["context"] == p["context"]:
                raise ValueError(f"{key}: transfer needs a different context")
            if link == "retest" and old["date"] == fact["date"]:
                raise ValueError(f"{key}: retest needs a later date")
        prior[key] = fact


def summarize(rows):
    """Rows share a skill/action and are in observation order, oldest first."""
    independent = []
    open_errors = {}
    level, support = 0, []
    transfer, review = [], []
    retention = "untested"
    # Older profiles may link different contexts or challenge levels. Keep
    # those observations, but do not infer retention from an unequal test.
    scopes = {key: (f["performance"]["context"], f["performance"]["challenge"])
              for key, f in rows}
    for key, fact in rows:
        p = fact["performance"]
        ctx, kind = p["context"], fact["kind"]
        difficulty = CHALLENGES.index(p["challenge"])
        comparable = scopes.get(p.get("retest")) == scopes[key]
        if comparable:
            review = [p["retest"], key]
            retention = "verified" if kind == "independent" else "review"
        unresolved = open_errors.get(ctx)
        if kind == "miss" or (kind == "assisted" and "retest" in p):
            if not unresolved or difficulty >= unresolved[0]:
                open_errors[ctx] = (difficulty, key)
        if kind == "miss":
            continue
        score, refs = 1, [key]
        if kind == "independent":
            if unresolved and difficulty >= unresolved[0]:
                del open_errors[ctx]
            score = 1 if difficulty == 0 else 2
            if "transfer" in p:
                transfer = [p["transfer"], key]
                if difficulty >= 2:
                    score, refs = difficulty + 1, transfer
            independent.append(key)
        if score >= level:
            level, support = score, refs
    return {
        "type": rows[0][1]["performance"]["type"],
        "level": f"L{level}" if level else None,
        "evidence": support,
        "independent": independent,
        "transfer": transfer,
        "retention": retention,
        "review_evidence": review,
        "recheck": [ref for _, ref in open_errors.values()],
    }


def progress(data, skill, context=None, target=None, require=None):
    required = TARGETS[target] if target else require
    if bool(required) != bool(context):
        raise ValueError("Use --context together with --target or --require")
    groups = {}
    for key, fact in data["facts"].items():
        p = fact.get("performance")
        if p and p["skill"] == skill:
            groups.setdefault(p["action"], []).append((key, fact))
    actions = {name: summarize(sorted(rows, key=lambda pair: pair[1]["date"]))
               for name, rows in groups.items()}
    result = {"revision": data["revision"], "skill": skill, "actions": actions}
    if required:
        # Check coverage of the current mission only. The tutor still verifies
        # the actual acceptance criteria against the referenced observations.
        evidence, pending, recheck = {}, [], {}
        for name in required:
            action = actions.get(name, {})
            for field, dest in (("independent", evidence), ("recheck", recheck)):
                ids = [k for k in action.get(field, [])
                       if data["facts"][k]["performance"]["context"] == context]
                if ids:
                    dest[name] = ids
            if name not in evidence:
                pending.append(name)
        result["goal"] = {"context": context, "target": target, "required": list(required),
                          "evidence": evidence, "pending": pending, "recheck": recheck,
                          "covered": not (pending or recheck)}
    return result
