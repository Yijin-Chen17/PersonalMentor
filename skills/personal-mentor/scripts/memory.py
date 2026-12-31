"""Bounded, read-only learning context. The optional index contains only external vocabulary."""

import argparse
from collections import defaultdict
from datetime import date
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True

import learner_profile as profile
import learning_path
import mastery
import storage
import teaching
import vectors
from storage import check


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def packet(args, rows, **info):
    """Bound the serialized response, including metadata. Offsets count rows or source characters."""
    raw = isinstance(rows, str)
    check(768 <= args.budget <= 32000 and 0 <= args.offset <= len(rows), "Invalid budget or offset")
    result = dict(layer=args.command, **info)
    tag = storage.digest(compact([result, rows, args.offset, args.budget, args.limit]).encode())
    if args.since == tag:
        return dict(unchanged=True, tag=tag)
    result.update(tag=tag, total=len(rows), offset=args.offset, next=None)
    # Reserve room for a continuation offset and the longest field label.
    room = args.budget - len(compact(result)) - 40
    if raw:
        low, high = 0, min(len(rows) - args.offset, room)
        while low < high:
            mid = (low + high + 1) // 2
            if len(compact(rows[args.offset:args.offset + mid])) <= room:
                low = mid
            else:
                high = mid - 1
        result["text"] = rows[args.offset:args.offset + low]
        end = args.offset + low
    else:
        result["items"] = []
        end = args.offset
        for row in rows[args.offset:args.offset + args.limit]:
            size = len(compact(row)) + 1
            if size > room:
                if not result["items"]:
                    short = dict(source=row.get("source"), truncated=True)
                    if len(compact(short)) > room:
                        short = dict(truncated=True, increase_budget=True)
                    result["items"].append(short)
                    end += 1
                break
            result["items"].append(row)
            end += 1
            room -= size
    if end < len(rows):
        result["next"] = end
    check(len(compact(result)) <= args.budget, "Increase context budget")
    return result


def dated(text):
    match = re.search(r"(?mi)^\s*(?:date|日期)\s*[:：]\s*(\d{4}-\d\d-\d\d)\b", text)
    if match:
        try:
            return date.fromisoformat(match[1]).isoformat()
        except ValueError:
            pass
    return None


def status(text):
    match = re.search(r"(?im)^[ \t]*(?:status|状态)[ \t]*[:：][ \t]*(.+?)[ \t]*$", text)
    if match:
        value = match[1].strip().casefold()
        if value in ("completed", "resolved", "archived", "已完成", "已解决", "已归档"):
            return value
        if re.fullmatch(r"superseded by lr-\d+", value):
            return value
    return None


def excerpt(text, terms=(), length=240):
    line = " ".join(text.split())
    folded = vectors.normalize(line)
    positions = [folded.find(t) for t in terms if t in folded]
    start = max(0, min(positions, default=0) - 45)
    return ("…" if start else "") + line[start:start + length] + ("…" if start + length < len(line) else "")


def doc(root, name):
    raw = storage.read(root, name)
    return raw.decode() if raw is not None else ""


def note(name, text, kind):
    row = dict(source=name, kind=kind, text=excerpt(text), archived=status(text))
    if len(" ".join(text.split())) > 240:
        row.update(truncated=True, digest=storage.digest(text.encode()))
    return row


def core(root, learner):
    notes = doc(root, "NOTES.md")
    if notes:
        yield note("NOTES.md", notes, "preferences")
    latest = sorted(learner["facts"].items(), key=lambda pair: pair[1]["date"])
    seen = set()
    for key, f in reversed(latest):
        if f["kind"] == "self" and (f["topic"], f["text"]) not in seen:
            seen.add((f["topic"], f["text"]))
            yield dict(source="fact/" + key, kind="self", topic=f["topic"], date=f["date"], text=f["text"])


def groups(learner):
    result = defaultdict(list)
    for key, f in learner["facts"].items():
        p = f.get("performance")
        if p:
            result[p["skill"], p["action"]].append((key, f))
    for rows in result.values():
        rows.sort(key=lambda pair: pair[1]["date"])
    return result


def summary(skill, action, rows):
    state = mastery.summarize(rows)
    key, last = rows[-1]
    return dict(source="fact/" + key, kind="performance", skill=skill, action=action,
                first=rows[0][1]["date"], date=last["date"], latest=last["kind"],
                attempts=len(rows), independent=len(state["independent"]), level=state["level"],
                retention=state["retention"], evidence=state["evidence"], recheck=state["recheck"][:3],
                contexts=len({f["performance"]["context"] for _, f in rows}))


def task(root, learner, args):
    topic = args.topic
    base = f"topics/{topic}/"
    check("/" not in topic and storage.managed(base + "NOTES.md"), "Invalid topic")
    names = [(base + "MISSION.md", "mission")]
    if args.checkpoint:
        check("/" not in args.checkpoint, "Invalid checkpoint")
        names.append((base + "checkpoints/" + args.checkpoint + ".md", "checkpoint"))
    names.append((base + "NOTES.md", "notes"))
    for name, kind in names:
        text = doc(root, name)
        if text:
            yield note(name, text, kind)
    skills = set()
    path = base + "PATH.json"
    raw = storage.read(root, path)
    if raw is not None:
        plan = learning_path.parse(raw)
        route, _ = learning_path.recommend(plan, learner)
        step = next((s for s in plan["steps"] if s["id"] == route["next"]), None)
        if step:
            skills.add(step["skill"])
            yield dict(source=path, kind="route", next=step["id"], task=step["task"],
                       skill=step["skill"], context=step["context"],
                       state=route["status"][step["id"]]["state"])
        else:
            yield dict(source=path, kind="route", state="verify_goal" if plan["steps"] else "empty")
    if args.domain or args.situation or args.type:
        advice = teaching.reflect(learner, args.domain, args.situation, args.type)
        for field in ("caution", "reuse"):
            if advice[field]:
                yield dict(source="fact/" + advice[field]["refs"][0], **advice[field])
    for (skill, action), rows in groups(learner).items():
        if skill in skills or any(f["topic"] == topic for _, f in rows):
            yield summary(skill, action, rows)
    for key, view in learner["views"].items():
        if view["topic"] == topic and view["kind"] == "active" and not resolved(view, learner):
            yield dict(source="view/" + key, kind="active", text=view["text"], date=view["date"])
    closed = resolved_misses(learner)
    for key, f in reversed(list(learner["facts"].items())):
        if f["topic"] == topic and "performance" not in f and key not in closed:
            yield dict(source="fact/" + key, kind=f["kind"], date=f["date"], text=f["text"])


def resolved_misses(learner):
    return {k for v in learner["views"].values() if v["kind"] == "resolved"
            for k in v["refs"] if learner["facts"][k]["kind"] == "miss"}


def resolved(view, learner):
    return any(v["kind"] == "resolved" and v["topic"] == view["topic"]
               and v["date"] >= view["date"] and set(view["refs"]) <= set(v["refs"])
               for v in learner["views"].values())


def files(root):
    """Only visit long-term notes and topic headers. Never walk assets, backups or transcripts."""
    records, topics = root / "learning-records", root / "topics"
    check(not records.is_symlink() and not topics.is_symlink(), "Unsafe learning directory")
    if records.is_dir():
        for path in sorted(records.glob("*.md")):
            if not path.name.startswith("."):
                yield str(path.relative_to(root)), "record"
    if topics.is_dir():
        for folder in sorted(topics.iterdir()):
            if folder.name.startswith("."):
                continue
            check(not folder.is_symlink(), "Unsafe topic")
            if folder.is_dir():
                for leaf, kind in (("MISSION.md", "mission"), ("NOTES.md", "notes")):
                    yield f"topics/{folder.name}/{leaf}", kind


def candidates(root, learner, archived, terms):
    """Yield display data separately from searchable material."""
    facts = learner["facts"]
    closed = resolved_misses(learner)
    for key, view in learner["views"].items():
        done = view["kind"] == "resolved" or (view["kind"] == "active" and resolved(view, learner))
        if done == archived:
            yield (dict(source="view/" + key, kind=view["kind"], topic=view["topic"], date=view["date"],
                        text=view["text"], archived="resolved" if done else None),
                   view["topic"] + " " + view["text"])
    # Map explicit event markers to their display row. One project task can
    # demonstrate multiple actions, so never fold an ambiguous reference.
    events = defaultdict(list)
    if not archived:
        for (skill, action), rows in groups(learner).items():
            # The complete history still determines level and recheck status.
            visible = [(k, f) for k, f in rows if k not in closed]
            if visible:
                details = [(k, " ".join([f["topic"], f["performance"]["context"], f["text"]]))
                           for k, f in reversed(visible)]
                key, _ = max(details, key=lambda item: len(terms.intersection(vectors.terms(item[1]))))
                row = summary(skill, action, rows)
                row.update(source="fact/" + key, topic=facts[key]["topic"])
                for _, f in visible:
                    events[f["event"]].append(row)
                yield row, " ".join([skill, action] + [text for _, text in details])
    seen = set()
    for key, f in reversed(sorted(facts.items(), key=lambda pair: pair[1]["date"])):
        if (key in closed) != archived or ("performance" in f and not archived):
            continue
        fingerprint = (f["kind"], f["topic"], f["text"])
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        row = dict(source="fact/" + key, kind=f["kind"], topic=f["topic"], date=f["date"], text=f["text"])
        events[f["event"]].append(row)
        yield row, f["topic"] + " " + f["text"] + " " + f.get("teaching", {}).get("method", "")
    completed = set()
    for name, kind in files(root):
        text = doc(root, name)
        folder = name.rpartition("/")[0]
        state = status(text)
        if kind == "mission" and state:
            completed.add(folder)
        if kind == "notes" and folder in completed:
            state = state or "archived"
        if not text or bool(state) != archived:
            continue
        signature = (kind, text.strip()) if kind == "record" else name
        if signature in seen:
            continue
        seen.add(signature)
        row = note(name, text, kind)
        row.update(date=dated(text), text=excerpt(text, terms), archived=state)
        if kind == "record":
            markers = set(re.findall(r"\b(?:chat|quiz|project|material|feedback):[\w.-]+", text))
            if len(markers) == 1:
                related = events.get(markers.pop(), [])
                if len(related) == 1:
                    row["related"] = related[0]["source"]
        yield row, name.split("/")[1] + " " + text


def search(root, learner, args):
    query = vectors.normalize(" ".join(args.query)).strip()
    terms = set(vectors.terms(query))
    archived = args.command == "archive"
    check(terms or (archived and not query), "Enter a search term")
    rows = list(candidates(root, learner, archived, terms))
    semantic = None
    if args.semantic and query:
        semantic = vectors.similarities(root, query, (text for _, text in rows))
    today = date.today()
    matches = []
    for i, (row, text) in enumerate(rows):
        normal = vectors.normalize(text)
        overlap = len(terms.intersection(vectors.terms(normal))) / max(1, len(terms))
        exact = query in normal
        similarity = semantic[i] if semantic is not None else 0
        if not exact and not overlap and similarity < 0.65:
            continue
        score = 2 * exact + overlap + max(0, similarity)
        if row["kind"] in ("self", "material"):
            score *= 0.85
        elif row["kind"] == "performance" and row["independent"]:
            score *= 1.1
        when = row.get("date")
        if when and row["kind"] not in ("mission", "self", "notes"):
            days = max(0, (today - date.fromisoformat(when)).days)
            score *= 0.5 + 0.5 * 2 ** (-days / 180)
        row["match"] = "phrase" if exact and query else ("keyword" if overlap else
                                                       "semantic" if query else "archive")
        matches.append((score, when or "", row))
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    # Multiple accounts of one observation should occupy one result slot.
    merged = {}
    for _, _, row in matches:
        identity = row.get("related", row["source"])
        if identity not in merged:
            merged[identity] = row
        elif row["source"] != identity:
            refs = merged[identity].setdefault("records", [])
            if len(refs) < 3:
                refs.append(row["source"])
    mode = "hybrid" if semantic is not None else "fallback" if args.semantic else "keyword"
    return packet(args, list(merged.values()), retrieval=mode)


def growth(learner, skill):
    history = []
    for (name, action), rows in groups(learner).items():
        if name != skill:
            continue
        yield summary(skill, action, rows)
        for key, f in rows:
            p = f["performance"]
            history.append(dict(source="fact/" + key, date=f["date"], action=action,
                                context=p["context"], challenge=p["challenge"], kind=f["kind"],
                                links={k: p[k] for k in mastery.LINKS if k in p}))
    yield from sorted(history, key=lambda item: item["date"])


def source(root, learner, name):
    prefix, _, key = name.partition("/")
    if prefix in ("fact", "view"):
        row = learner[prefix + "s"].get(key)
        check(row is not None, "Unknown evidence")
        return compact(row)
    check(storage.managed(name) and (name.endswith(".md") or re.fullmatch(r"topics/[^/]+/PATH.json", name)),
          "Unknown memory source")
    raw = storage.read(root, name)
    check(raw is not None, "Missing memory source")
    return raw.decode()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    for cmd in ("core", "task", "search", "archive", "growth", "source"):
        parser = sub.add_parser(cmd)
        parser.add_argument("--budget", type=int, default=2400)
        parser.add_argument("--limit", type=int, default=8)
        parser.add_argument("--offset", type=int, default=0)
        parser.add_argument("--since", help="Tag of the same page already in context")
        if cmd in ("search", "archive"):
            parser.add_argument("query", nargs="+" if cmd == "search" else "*")
            parser.add_argument("--semantic", action="store_true")
        if cmd == "task":
            parser.add_argument("topic")
            parser.add_argument("--checkpoint")
            parser.add_argument("--domain")
            parser.add_argument("--situation")
            parser.add_argument("--type", choices=mastery.TYPES)
        if cmd in ("growth", "source"):
            parser.add_argument("name")
    sub.add_parser("index").add_argument("model", type=Path, help="Local fastText .vec file")
    args = cli.parse_args()
    root = profile.data_root()
    if args.command == "index":
        return vectors.build(root, args.model)
    check(1 <= args.limit <= 100, "Limit must be 1 to 100")
    with storage.lock(root):
        learner = profile.load(root / storage.CORE)
        if args.command == "core":
            return packet(args, list(core(root, learner)))
        if args.command == "task":
            return packet(args, list(task(root, learner, args)))
        if args.command == "growth":
            return packet(args, list(growth(learner, args.name)))
        if args.command == "source":
            return packet(args, source(root, learner, args.name))
        return search(root, learner, args)


if __name__ == "__main__":
    try:
        print(compact(main()))
    except (OSError, ValueError, TypeError, KeyError, RecursionError, storage.sqlite3.Error) as exc:
        sys.exit(f"memory: {exc}")
