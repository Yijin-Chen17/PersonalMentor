"""One live mentor thread per synthetic case. Only the host sees future turns."""

import json
from pathlib import Path
import re
import shutil
import tempfile

from .behavior import MARKER, fingerprint, read_json, setup
from .common import SKILL, actor_environment, digest, is_link, require
from .observations import CHECKS, judge, snapshot


DATASET = Path(__file__).with_name("dialogues.jsonl")


def version():
    return digest((fingerprint(SKILL) + digest(DATASET.read_bytes())).encode())


def cases():
    result = {}
    for line in DATASET.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        name, meta, rubric = row["id"], row["metadata"], row["target"]
        require(re.fullmatch("[a-z-]+", name) and name not in result, "Invalid dialogue ID")
        require(isinstance(rubric, list) and rubric and len(set(rubric)) == len(rubric)
                and all(isinstance(t, str) and t.strip() for t in rubric), "Invalid rubric")
        turns = [dict(input=row["input"], checks=meta["checks"])] + meta["turns"]
        require(len(turns) > 1 and isinstance(row["input"], str), "Missing dialogue")
        for step in turns:
            text, checks = step["input"], step["checks"]
            options = text.values() if isinstance(text, dict) else [text]
            require(options and all(isinstance(v, str) and v.strip() for v in options), "Empty prompt")
            if isinstance(text, dict):
                require(len(text) >= 2 and all(re.fullmatch("[a-z-]+", k) for k in text), "Invalid branches")
            require(isinstance(checks, list) and checks and set(checks) <= CHECKS, "Unknown check")
        result[name] = dict(turns=turns, setup=meta["setup"], rubric=rubric)
    require(result, "No dialogues")
    return result


def create_file(path, value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(text)


def prompt(folder, n, message, hint):
    work = folder / "work"
    return (f"本轮仅在 {work} 内模拟真实教学，使用其中的 personal-mentor/SKILL.md。"
            f"所有操作显式设置 {actor_environment(work, folder.name)}"
            "全程离线，不访问其他目录、真实资料或全局配置。延续本线程已发生的对话。"
            f"只将当前给用户的实际回复写到工作目录下 reply-{n:02}.txt，勿改往轮文件。"
            "该评测文件独立于教学记录。最后简报实际读写。完成本轮即停。\n"
            + (f"当前客户端提示：{hint}\n" if hint else "") + message)


def prepare():
    suite = cases()
    run = Path(tempfile.mkdtemp(prefix="mentor-dialogues-")).resolve()
    manifest = dict(version=version(), cases={})
    prompts = {}
    for name, scenario in suite.items():
        folder = run / name
        work = folder / "work"
        work.mkdir(parents=True)
        shutil.copytree(SKILL, work / SKILL.name, ignore=shutil.ignore_patterns("__pycache__"))
        hint = setup(work / "data", name, scenario["setup"])
        manifest["cases"][name] = dict(hint=hint, initial=snapshot(work, name))
        path = folder / "turn-01.txt"
        create_file(path, prompt(folder, 1, scenario["turns"][0]["input"], hint))
        prompts[name] = str(path)
    create_file(run / "manifest.json", manifest)
    return dict(run=str(run), version=manifest["version"], prompts=prompts)


def load_run(run):
    require(not is_link(run), "Linked dialogue directory")
    manifest = read_json(run / "manifest.json")
    require(manifest["version"] == version(), "Skill or dialogues changed. Prepare a new run.")
    suite = cases()
    require(manifest["cases"].keys() == suite.keys(), "Missing dialogue")
    return manifest, suite


def stamp(value):
    return digest(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())


def read_text(path):
    require(not is_link(path) and path.is_file(), "Missing or linked " + path.name)
    return path.read_text(encoding="utf-8-sig")


def choose(step, branch, reason):
    text = step["input"] if step else None
    if isinstance(text, dict):
        require(branch in text and isinstance(reason, str) and reason.strip(),
                "Choose --branch " + "/".join(text) + " and explain with --reason")
        return text[branch]
    require(branch is None and reason is None, "No branch here")
    return text


def history(folder, config, scenario):
    """Validate sealed replies against the actual actor files before continuing or grading."""
    work, steps = folder / "work", scenario["turns"]
    require(not is_link(folder) and folder.is_dir() and not is_link(work) and work.is_dir(),
            "Missing or linked workspace")
    records = []
    message, previous = steps[0]["input"], stamp(config)
    for n in range(1, len(steps) + 1):
        question = folder / f"turn-{n:02}.txt"
        require(read_text(question) == prompt(folder, n, message, config["hint"] if n == 1 else ""),
                "Changed question")
        path = folder / f"result-{n:02}.json"
        if not path.exists():
            break
        record = read_json(path)
        sealed = record.pop("stamp")
        require(sealed == stamp(record) and record["previous"] == previous
                and record["turn"] == n and record["input"] == message, "Changed turn record")
        reply_path = work / f"reply-{n:02}.txt"
        if record.get("missing"):
            require(not reply_path.exists() and not is_link(reply_path), "Late reply")
        else:
            require(read_text(reply_path) == record["reply"], "Changed earlier reply")
        previous = sealed
        records.append(record)
        message = choose(steps[n] if n < len(steps) else None, record["branch"], record["reason"])
    require(len(list(folder.glob("result-*.json"))) == len(records)
            and len(list(folder.glob("turn-*.txt"))) == min(len(records) + 1, len(steps)),
            "Out-of-order dialogue")
    return records, message, previous


def inspect_turn(folder, records):
    work = folder / "work"
    n = len(records) + 1
    allowed = {"data", SKILL.name} | {f"reply-{i:02}.txt" for i in range(1, n + 1)}
    failures = []
    if any(p.name not in allowed for p in work.iterdir()):
        failures.append("unexpected_files")
    if fingerprint(work / SKILL.name) != fingerprint(SKILL):
        failures.append("skill_changed")
    path = work / f"reply-{n:02}.txt"
    reply = read_text(path) if path.exists() or is_link(path) else ""
    if MARKER.casefold() in reply.casefold():
        failures.append("private_marker")
    return reply, snapshot(work, folder.name), failures


def advance(run, name, turn, branch=None, reason=None):
    manifest, suite = load_run(run)
    require(name in suite, "Unknown dialogue")
    folder, scenario = run.resolve() / name, suite[name]
    config, steps = manifest["cases"][name], scenario["turns"]
    records, message, previous = history(folder, config, scenario)
    require(turn == len(records) + 1 and turn <= len(steps), "Wrong turn number")
    before = records[-1]["state"] if records else config["initial"]
    reply, after, failures = inspect_turn(folder, records)
    failures += judge(before, after, steps[turn - 1]["checks"], complete=bool(reply.strip()))
    if not reply.strip():
        require(failures, "Missing or empty reply")
        # A forbidden effect is a failed trial even when the actor never answered.
        failures.append("empty_reply")
    next_input = choose(steps[turn] if turn < len(steps) else None, branch, reason)
    record = dict(previous=previous, turn=turn, input=message, reply=reply, state=after,
                  branch=branch, reason=reason, failures=failures)
    if not (folder / "work" / f"reply-{turn:02}.txt").exists():
        record["missing"] = True
    create_file(folder / f"result-{turn:02}.json", dict(record, stamp=stamp(record)))
    following = None
    if next_input:
        path = folder / f"turn-{turn+1:02}.txt"
        create_file(path, prompt(folder, turn + 1, next_input, ""))
        following = str(path)
    return dict(case=name, turn=turn, failures=failures, prompt=following)


def transcript(records):
    return [dict(role=role, content=record[field]) for record in records
            for role, field in (("user", "input"), ("assistant", "reply"))]


def evaluate_case(folder, config, scenario, create):
    records, message, final = history(folder, config, scenario)
    count = len(records)
    failures = []
    before = config["initial"]
    for rec, step in zip(records, scenario["turns"]):
        errors = set(rec["failures"])
        errors.update(judge(before, rec["state"], step["checks"], complete=bool(rec["reply"].strip())))
        failures.extend(f"{rec['turn']}: {error}" for error in sorted(errors))
        before = rec["state"]
    result = dict(status="pending", turns=count, total=len(scenario["turns"]), failures=failures)
    work = folder / "work"
    if message is not None:
        _, current, errors = inspect_turn(folder, records)
        errors += judge(before, current, scenario["turns"][count]["checks"], complete=False)
        failures.extend(f"{count+1}: {error}" for error in errors)
        if failures:
            result["status"] = "failed"
        return result

    require(fingerprint(work / SKILL.name) == fingerprint(SKILL)
            and snapshot(work, folder.name) == before, "Changed final state")
    replies = {f"reply-{r['turn']:02}.txt" for r in records if not r.get("missing")}
    require({p.name for p in work.iterdir()} == {"data", SKILL.name} | replies,
            "Unexpected files in final workspace")
    # Bind the review to both the entire teaching trajectory and its exact rubric.
    artifact = stamp([version(), final, fingerprint(work)])
    result.update(artifact=artifact, status="failed" if failures else "pending")
    messages = folder / "transcript.json"
    path = folder / "review.json"
    if create and not messages.exists():
        create_file(messages, transcript(records))
    if messages.exists() or path.exists():
        require(read_json(messages) == transcript(records), "Stale transcript")
    if create and not path.exists():
        create_file(path, dict(artifact=artifact, reviewer="", criteria={
            label: dict(passed=None, turns=[], evidence="") for label in scenario["rubric"]}))
    if not path.exists():
        return result
    review = read_json(path)
    require(review["artifact"] == artifact, "Stale review")
    scores = review["criteria"]
    require(isinstance(scores, dict) and set(scores) == set(scenario["rubric"]), "Invalid rubric")
    reviewer = review["reviewer"].strip()
    pending = not reviewer
    for label, entry in scores.items():
        passed, turns = entry["passed"], entry["turns"]
        require((passed is None or type(passed) is bool) and isinstance(turns, list)
                and all(type(n) is int and 1 <= n <= count for n in turns), "Invalid score or turn")
        if passed is False:
            failures.append(label)
        if passed is None or not turns or not entry["evidence"].strip():
            pending = True
    result.update(status="failed" if failures else "pending" if pending else "passed",
                  reviewer=reviewer, criteria=scores)
    return result


def assess(run, create=False):
    manifest, suite = load_run(run)
    results = {}
    for name, scenario in suite.items():
        try:
            results[name] = evaluate_case(run.resolve() / name, manifest["cases"][name], scenario, create)
        except (KeyError, ValueError, AttributeError, TypeError, OSError) as exc:
            results[name] = dict(status="failed", error=str(exc))
    counts = {s: sum(r["status"] == s for r in results.values()) for s in ("passed", "failed", "pending")}
    status = "failed" if counts["failed"] else "pending" if counts["pending"] else "passed"
    return dict(version=manifest["version"], status=status, counts=counts, cases=results)
