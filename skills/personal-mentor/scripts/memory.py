"""Bounded, read-only learning context. The optional index contains only external vocabulary."""

import argparse
from datetime import date
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True

import learner_profile as profile
import learning_path
import mastery
import portable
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
    latest = sorted(((k, f) for k, f in learner["facts"].items() if f["kind"] == "self"),
                    key=lambda pair: pair[1]["date"])
    seen = set()
    for key, f in reversed(latest):
        if (f["topic"], f["text"]) not in seen:
            seen.add((f["topic"], f["text"]))
            yield dict(source="fact/" + key, kind="self", topic=f["topic"], date=f["date"], text=f["text"])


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
    relevant = {(f["performance"]["skill"], f["performance"]["action"])
                for f in learner["facts"].values() if "performance" in f and f["topic"] == topic}
    for (skill, action), rows in mastery.groups(learner, skills | {k for k, _ in relevant}).items():
        if skill in skills or (skill, action) in relevant:
            yield summary(skill, action, rows)
    archived_views, closed = archived_entries(learner)
    for key, view in learner["views"].items():
        if view["topic"] == topic and view["kind"] == "active" and key not in archived_views:
            yield dict(source="view/" + key, kind="active", text=view["text"], date=view["date"])
    for key in reversed(learner["facts"]):
        f = learner["facts"][key]
        if f["topic"] == topic and "performance" not in f and key not in closed:
            yield dict(source="fact/" + key, kind=f["kind"], date=f["date"], text=f["text"])


def archived_entries(learner):
    """Index resolutions by evidence instead of scanning every view per active issue."""
    index, archived, misses = {}, set(), set()
    for key, view in learner["views"].items():
        if view["kind"] != "resolved":
            continue
        archived.add(key)
        refs = frozenset(view["refs"])
        for ref in refs:
            index.setdefault((view["topic"], ref), []).append((view["date"], refs))
            if learner["facts"][ref]["kind"] == "miss":
                misses.add(ref)
    if index:
        for key, view in learner["views"].items():
            if view["kind"] == "active":
                possible = index.get((view["topic"], view["refs"][0]), ())
                if any(when >= view["date"] and refs.issuperset(view["refs"]) for when, refs in possible):
                    archived.add(key)
    return archived, misses


def files(root):
    """Only visit long-term notes and topic headers. Never walk assets, backups or transcripts."""
    records, topics = root / "learning-records", root / "topics"
    check(not portable.is_link(records) and not portable.is_link(topics), "Unsafe learning directory")
    if records.is_dir():
        for path in sorted(records.glob("*.md")):
            if not path.name.startswith("."):
                yield path.relative_to(root).as_posix(), "record"
    if topics.is_dir():
        for folder in sorted(topics.iterdir()):
            if folder.name.startswith("."):
                continue
            check(not portable.is_link(folder), "Unsafe topic")
            if folder.is_dir():
                for leaf, kind in (("MISSION.md", "mission"), ("NOTES.md", "notes")):
                    yield f"topics/{folder.name}/{leaf}", kind


def candidates(root, learner, archived, terms, archived_views, closed):
    """Keep individual observations separate until after ranking."""
    facts = learner["facts"]
    for key, view in learner["views"].items():
        done = key in archived_views
        if done == archived:
            yield (dict(source="view/" + key, kind=view["kind"], topic=view["topic"], date=view["date"],
                        text=view["text"], archived="resolved" if done else None),
                   view["topic"] + " " + view["text"])
    for key, f in facts.items():
        if (key in closed) != archived:
            continue
        if "performance" in f and not archived:
            p = f["performance"]
            # A bare ID avoids constructing a report for every non-matching fact.
            yield key, " ".join((p["skill"], p["action"], f["topic"], p["context"], f["text"]))
        else:
            row = dict(source="fact/" + key, kind=f["kind"], topic=f["topic"], date=f["date"], text=f["text"])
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
        row = note(name, text, kind)
        row.update(date=dated(text), text=excerpt(text, terms), archived=state)
        if kind == "record":
            markers = set(re.findall(r"\b(?:chat|quiz|project|material|feedback):[\w.-]+", text))
            if len(markers) == 1:
                row["event"] = markers.pop()
            row["_body"] = storage.digest(text.strip().encode())
        yield row, name.split("/")[1] + " " + text


def resolve_records(matches, learner, archived, closed):
    """Bind an explicit event to its own ID, never the newest ID in the same skill."""
    wanted = {row["event"] for _, _, row in matches if "event" in row}
    if not wanted:
        return
    links = {}
    for key, f in learner["facts"].items():
        event = f["event"]
        if event in wanted:
            links[event] = None if event in links or (key in closed) != archived else "fact/" + key
    for _, _, row in matches:
        ref = links.get(row.get("event"))
        if ref:
            row["related"] = ref


class Query:
    def __init__(self, text):
        self.text = vectors.normalize(text).strip()
        self.terms = set(vectors.terms(self.text))
        # Match Latin identifiers at word boundaries, including next to Chinese.
        word = r"[^\W_\u3400-\u9fff]"
        left = f"(?<!{word})" if re.match(word, self.text) else ""
        right = f"(?!{word})" if re.match(word, self.text[-1:]) else ""
        self.boundary = re.compile(left + re.escape(self.text) + right) if left or right else None
        self.han = bool(re.fullmatch(r"[\u3400-\u9fff]{1,16}", self.text))

    def match(self, text, similarity):
        if not self.text:
            return 1, "archive"
        normal = vectors.normalize(text)
        if self.text in normal and (not self.boundary or self.boundary.search(normal)):
            return 3 + max(0, similarity), "phrase"
        if self.han:
            # Short Han queries already consist of exact adjacent pairs.
            hits = sum(term in normal for term in self.terms)
        else:
            hits = len(self.terms.intersection(vectors.terms(normal)))
        if hits:
            return hits / len(self.terms) + max(0, similarity), "keyword"
        if similarity >= 0.65:
            return similarity, "semantic"
        return 0, None


def search(root, learner, args):
    query = Query(" ".join(args.query))
    archived = args.command == "archive"
    check(query.terms or (archived and not query.text), "Enter a search term")
    archived_views, closed = archived_entries(learner)
    rows = candidates(root, learner, archived, query.terms, archived_views, closed)
    semantic = None
    if args.semantic and query.text:
        rows = list(rows)
        semantic = vectors.similarities(root, query.text, (text for _, text in rows))

    today = date.today()
    matches, best = [], {}
    for i, (row, text) in enumerate(rows):
        score, match = query.match(text, semantic[i] if semantic is not None else 0)
        if not match:
            continue
        performance = isinstance(row, str)
        entry = learner["facts"][row] if performance else row
        if entry["kind"] in ("self", "material"):
            score *= 0.85
        elif performance and entry["kind"] == "independent":
            score *= 1.1
        when = entry.get("date") or ""
        if when and entry["kind"] not in ("mission", "self", "notes"):
            days = max(0, (today - date.fromisoformat(when)).days)
            score *= 0.5 + 0.5 * 2 ** (-days / 180)
        if performance:
            p = entry["performance"]
            scope = p["skill"], p["action"]
            if scope not in best or (score, when) >= best[scope][:2]:
                best[scope] = (score, when, row, match)
        else:
            row["match"] = match
            matches.append((score, when, row))

    # Aggregate only scopes that matched. Keep source and date tied to the hit.
    if best:
        history = mastery.groups(learner, {skill for skill, _ in best})
        for scope, (score, when, key, match) in best.items():
            row = summary(*scope, history[scope])
            if when != row["date"]:
                row.update(latest_date=row["date"], date=when)
            row.update(source="fact/" + key, topic=learner["facts"][key]["topic"], match=match)
            matches.append((score, when, row))
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    resolve_records(matches, learner, archived, closed)
    merged, seen = {}, set()
    for _, _, row in matches:
        if row["kind"] == "record":
            signature = row.pop("_body")
        elif row["source"].startswith("fact/") and row["kind"] != "performance":
            signature = (row["kind"], row["topic"], row["text"])
        else:
            signature = row["source"]
        if signature in seen:
            continue
        seen.add(signature)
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
    for (name, action), rows in mastery.groups(learner, {skill}).items():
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
        if cmd == "source":
            parser.add_argument("name", type=storage.relative_name)
        if cmd == "growth":
            parser.add_argument("name")
    sub.add_parser("index").add_argument("model", type=Path, help="Local fastText .vec file")
    args = cli.parse_args()
    root = profile.data_root()
    if args.command == "index":
        return vectors.build(root, args.model)
    check(1 <= args.limit <= 100, "Limit must be 1 to 100")
    with storage.lock(root):
        if args.command == "source" and not args.name.startswith(("fact/", "view/")):
            return packet(args, source(root, None, args.name))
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
    portable.utf8_stdio()
    try:
        print(compact(main()))
    except (OSError, ValueError, TypeError, KeyError, RecursionError, storage.sqlite3.Error) as exc:
        sys.exit(f"memory: {exc}")
