"""Measure real CLI responses. Timings include process startup but exclude tokenization."""

from datetime import date, timedelta
import json
from pathlib import Path
import platform
import statistics
import tempfile
from time import perf_counter
from unittest.mock import patch

from .common import SKILL, command, require, write


def counter(enabled):
    if not enabled:
        return None
    try:
        import tiktoken
        # tiktoken normally downloads its vocabulary on a cache miss.
        with patch("tiktoken.load.read_file", side_effect=OSError("no cached vocabulary")):
            encoding = tiktoken.get_encoding("o200k_base")
    except (ImportError, AttributeError, OSError, ValueError) as exc:
        raise ValueError("Install tiktoken and pre-cache o200k_base before --tokens. See docs/evaluation.md") from exc
    return lambda text: len(encoding.encode_ordinary(text))


def fixture(root, count):
    """Generate a dated stock of observations, not count separate transactions."""
    root.mkdir()
    with (root / "learner.json").open("w", encoding="utf-8") as out:
        out.write('{"revision":1,"views":{},"facts":{')
        for i in range(count):
            scope = i % 40
            day = date(2020, 1, 1) + timedelta(days=(1826 * i // count))
            skill = "请求顺序" if scope == 0 else f"能力{scope}"
            row = dict(date=day.isoformat(), kind="assisted" if i % 7 == 2 else "independent",
                       topic="上传" if scope < 4 else f"练习{scope}", event=f"project:task-{i}",
                       text=f"解释{skill}的测试结果，样例 {i}",
                       performance=dict(skill=skill, type="concept", action="explain",
                                        context=f"情境{scope}", challenge="routine"))
            if i:
                out.write(",")
            out.write(f'"obs-{i}":')
            json.dump(row, out, ensure_ascii=False)
        out.write("}}")
    write(root / "NOTES.md", "一次只问一个问题")
    write(root / "topics/上传/MISSION.md", "定位上传过程中迟到的结果")
    write(root / "topics/上传/NOTES.md", "先预测回调时序")
    write(root / "learning-records/0001-old.md", "请求顺序旧稿\nStatus: superseded by LR-0002")
    write(root / "learning-records/0002-new.md", "跨项目经验，关注迟到的响应。")


def measure(text, count):
    return dict(chars=len(text), bytes=len(text.encode()), tokens=count(text) if count else None)


def benchmark(records=1000, repeats=3, tokens=False):
    require(1 <= records <= 1000000 and 1 <= repeats <= 100, "Invalid benchmark size")
    count = counter(tokens)
    responses = {}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "data"
        fixture(root, records)
        size = (root / "learner.json").stat().st_size
        queries = [("core",), ("task", "上传"), ("search", "请求顺序"),
                   ("growth", "请求顺序"), ("source", "fact/obs-0")]
        for query in queries:
            name = query[0]
            warm = command(root, "memory", *query)
            data = json.loads(warm)
            require(len(warm) <= 2400 and data["total"], f"Missing or oversized {name} response")
            if name == "search":
                require(data["items"][0].get("skill") == "请求顺序" and "0001-old" not in warm,
                        "Failed to retrieve the relevant active evidence")
            if name == "growth":
                require(data["items"][0]["attempts"] == (records + 39) // 40, "Lost history")
            if name == "source":
                require(json.loads(data["text"])["event"] == "project:task-0", "Wrong evidence")
            if name == "core":
                require(data["items"][0]["source"] == "NOTES.md", "Lost preference")
            if name == "task":
                require(data["items"][0]["kind"] == "mission", "Lost mission")
            samples = []
            for _ in range(repeats):
                start = perf_counter()
                actual = command(root, "memory", *query)
                samples.append(round((perf_counter() - start) * 1000, 2))
                require(actual == warm, f"Unstable {name} response")
            responses[name] = dict(**measure(warm, count), median_ms=round(statistics.median(samples), 2),
                                   samples_ms=samples)
            if name == "task":
                unchanged = command(root, "memory", *query, "--since", data["tag"])
                require(json.loads(unchanged).get("unchanged") and len(unchanged) < len(warm),
                        "Unchanged task was repeated")
                responses["task_cached"] = measure(unchanged, count)
    package = {n: measure((SKILL / n).read_text(encoding="utf-8"), count)
               for n in ("SKILL.md", "references/memory.md")}
    return dict(status="passed", records=records, profile_bytes=size, repeats=repeats, warmups=1,
                encoding="o200k_base" if count else None, python=platform.python_version(),
                platform=platform.system(), machine=platform.machine(), responses=responses, package=package)
