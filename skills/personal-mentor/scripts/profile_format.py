"""Versioned profile extensions. Leave the legacy learner.json contract intact."""

import json
import re

import mastery
import storage
from storage import CORE, META, check, digest, encode


VERSION = 1


def token(value):
    return digest(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())


def marker(key):
    return token(["entry", key])


def sources(fact):
    """Write the first marker. Also recognize older unscoped task erasures."""
    task = mastery.task(fact)
    performance = fact.get("performance", {})
    action = performance.get("action")
    previous = token(["source", task, action])
    role = "feedback" if fact["kind"] == "feedback" else "observation"
    return [token(["source", task, role, performance.get("skill"), action]), previous]


def binding(facts, key, teaching):
    # Never attach feedback to a changed result after a legacy writer edits it.
    fact = {k: v for k, v in facts[key].items() if k != "teaching"}
    return token([fact, teaching, facts.get(teaching.get("result"))])


def unpack(files):
    data = (storage.decode(files[CORE]) if CORE in files
            else {"revision": 0, "facts": {}, "views": {}})
    check(isinstance(data, dict) and set(data) == {"revision", "facts", "views"}
          and type(data["revision"]) is int and data["revision"] >= 0
          and all(isinstance(data[k], dict) for k in ("facts", "views"))
          and all(isinstance(v, dict) for v in data["facts"].values())
          and not data["views"].keys() & data["facts"].keys(),
          "Unexpected learner file format")
    meta = storage.decode(files[META]) if META in files else {}
    if META in files:
        check(isinstance(meta, dict) and type(meta.get("version")) is int and meta["version"] == VERSION,
              "Unsupported learning data version. Use a compatible reader.")
        check(set(meta) == {"version", "revision", "teaching", "removed", "extensions"}
              and type(meta["revision"]) is int and 0 <= meta["revision"] <= data["revision"]
              and isinstance(meta["teaching"], dict) and isinstance(meta["extensions"], dict)
              and isinstance(meta["removed"], list)
              and all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in meta["removed"]),
              "Invalid profile metadata or missing learner.json")
    facts = data["facts"]
    detached = []
    for key, link in meta.get("teaching", {}).items():
        check(isinstance(link, dict) and set(link) == {"binding", "value"}
              and isinstance(link["value"], dict), "Invalid teaching extension")
        if key in facts and link["binding"] == binding(facts, key, link["value"]):
            if "teaching" not in facts[key]:
                facts[key]["teaching"] = link["value"]
        else:
            check(meta["revision"] < data["revision"], "Inconsistent teaching extension")
            detached.append(key)
    removed = set(meta.get("removed", []))
    if removed:
        check(not any(marker(k) in removed for group in (facts, data["views"]) for k in group),
              "A legacy writer restored a removed ID. Reconcile before continuing.")
    return data, meta, detached


def pack(data, meta, removed=()):
    core = dict(data, facts={})
    info = dict(version=VERSION, revision=data["revision"], teaching={},
                removed=sorted(set(meta.get("removed", ())).union(removed)),
                extensions=meta.get("extensions", {}))
    for key, fact in data["facts"].items():
        row = dict(fact)
        t = row.pop("teaching", None)
        if t is not None:
            info["teaching"][key] = dict(value=t, binding=binding(data["facts"], key, t))
        core["facts"][key] = row
    files = {META: encode(info)}
    if data["revision"] or data["facts"] or data["views"]:
        files[CORE] = encode(core)
    return files


def current(root):
    files = {}
    for name in (CORE, META):
        raw = storage.read(root, name)
        if raw is not None:
            files[name] = raw
    return files


def protect(meta, old, updated, erased=()):
    removed = set(meta.get("removed", ())).union(erased)
    if not removed:
        return
    for name in ("facts", "views"):
        for k, row in updated[name].items():
            if row == old[name].get(k):
                continue
            check(marker(k) not in removed and
                  (name == "views" or removed.isdisjoint(sources(row))),
                  f"{k}: A forgotten entry or event cannot be replayed. Check the event ID.")
