"""Derive scoped learning evidence without persisting a second set of grades."""

import re


TYPES = ("memory", "concept", "procedure", "design")
TARGETS = {"A": ("define", "verify")}
TARGETS["B"] = TARGETS["A"] + ("diagnose", "modify")
TARGETS["C"] = TARGETS["B"] + ("build",)
ACTIONS = TARGETS["C"] + ("recall", "explain", "design", "steer")
CHALLENGES = ("basic", "routine", "complex", "novel")
LINKS = ("transfer", "retest")
_ID = re.compile(r"[\w-]{1,64}")
_REQUIRED = {"skill", "type", "action", "context", "challenge"}
_FIELDS = _REQUIRED.union(LINKS)


def task(fact):
    """A change of channel is not a new task."""
    return fact["event"].split(":", 1)[1]


def validate_performance(key, fact):
    p = fact["performance"]
    if not isinstance(p, dict) or not _REQUIRED <= p.keys() <= _FIELDS:
        raise ValueError(f"{key}: invalid performance fields")
    if fact["kind"] not in ("independent", "assisted", "miss"):
        raise ValueError(f"{key}: performance requires observed user activity")
    for name in ("skill", "context") + LINKS:
        if name not in p:
            continue
        if not isinstance(p[name], str) or not _ID.fullmatch(p[name]):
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
    scopes = {}
    prior = {}
    for key, fact in facts.items():
        p = fact.get("performance")
        if not p:
            continue
        scope = p["skill"], p["action"]
        if scope not in scopes:
            scopes[scope] = p["type"], set()
        knowledge, tasks = scopes[scope]
        if knowledge != p["type"]:
            raise ValueError(f"{key}: keep a consistent knowledge type for this skill and action")
        token = task(fact)
        if token in tasks:
            raise ValueError(f"{key}: duplicate task and action, update the original fact")
        tasks.add(token)
        for link in LINKS:
            if link not in p:
                continue
            old = prior.get(p[link])
            if (not old or old["date"] > fact["date"]
                    or (old["performance"]["skill"], old["performance"]["action"]) != scope):
                raise ValueError(f"{key}: {link} needs earlier independent evidence for this action")
            if link == "transfer" and old["performance"]["context"] == p["context"]:
                raise ValueError(f"{key}: transfer needs a different context")
            if link == "retest" and old["date"] == fact["date"]:
                raise ValueError(f"{key}: retest needs a later date")
        if fact["kind"] == "independent":
            prior[key] = fact


def same_retest_scope(p, prior):
    """The profile already verifies skill, action, independence and chronological order."""
    return prior is not None and prior["context"] == p["context"] and prior["challenge"] == p["challenge"]


def summarize(rows):
    """Rows share a skill/action and are in observation order, oldest first."""
    independent = []
    open_errors = {}
    level, support = 0, []
    transfer, review = [], []
    review_gaps = {}
    # Older profiles may link different contexts or challenge levels. Keep
    # those observations, but do not infer retention from an unequal test.
    anchors = {}
    for key, fact in rows:
        p = fact["performance"]
        ctx, kind = p["context"], fact["kind"]
        difficulty = CHALLENGES.index(p["challenge"])
        retest = "retest" in p and same_retest_scope(p, anchors.get(p["retest"]))
        if retest:
            review = [p["retest"], key]
            # A later easy quiz or a success elsewhere cannot settle a failed retest.
            if ctx not in review_gaps or difficulty >= review_gaps[ctx][0]:
                review_gaps.pop(ctx, None)
                if kind != "independent":
                    review_gaps[ctx] = difficulty, review
        unresolved = open_errors.get(ctx)
        if kind == "miss" or (kind == "assisted" and retest):
            if not unresolved or difficulty >= unresolved[0]:
                open_errors[ctx] = (difficulty, key)
        if kind == "miss":
            continue
        score, refs = 1, [key]
        if kind == "independent":
            anchors[key] = p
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
    retention = "verified" if review else "untested"
    if review_gaps:
        retention = "review"
        _, review = next(reversed(review_gaps.values()))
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


def groups(data, skills=None):
    """Collect observations in stable date order, scanning the profile only once."""
    groups = {}
    for key, fact in data["facts"].items():
        p = fact.get("performance")
        if p and (skills is None or p["skill"] in skills):
            groups.setdefault((p["skill"], p["action"]), []).append((key, fact))
    for rows in groups.values():
        rows.sort(key=lambda pair: pair[1]["date"])
    return groups


def action_reports(data, skills):
    reports = {}
    for (skill, action), rows in groups(data, skills).items():
        reports.setdefault(skill, {})[action] = summarize(rows)
    return reports


def progress(data, skill, context=None, target=None, require=None, *, reports=None):
    required = TARGETS[target] if target else require
    if bool(required) != bool(context):
        raise ValueError("Use --context together with --target or --require")
    if reports is None:
        reports = action_reports(data, {skill})
    actions = reports.get(skill, {})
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
