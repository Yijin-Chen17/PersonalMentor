"""Offline mentor evaluation. No command invokes a model or starts an SSH connection."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest

from . import behavior
from .benchmark import benchmark
from .common import ROOT, require

SCHEMA = 1


def regression():
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    outcome = unittest.TextTestRunner(stream=sys.stderr).run(suite)
    require(outcome.testsRun, "No tests discovered")
    return dict(status="passed" if outcome.wasSuccessful() and not outcome.skipped else "failed",
                total=outcome.testsRun, failed=len(outcome.failures), errors=len(outcome.errors),
                skipped=len(outcome.skipped))


def simulate():
    from .simulation import simulate as run
    return run()


def compare(current, baseline):
    report = behavior.read_json(baseline)
    require(type(report.get("schema")) is int and report["schema"] == SCHEMA, "Incompatible report schema")
    old = report["sections"]["benchmark"]
    keys = ("records", "profile_bytes", "repeats", "warmups", "encoding", "python", "platform", "machine")
    require(old.get("status") == "passed" and all(current[k] == old[k] for k in keys),
            "Use a passing baseline with matching size, runtime, repetitions and encoding")
    for section, output in (("responses", "delta"), ("package", "package_delta")):
        require(old[section].keys() == current[section].keys(), "Benchmark operations or files changed")
        current[output] = {
            name: {k: round(now[k] - old[section][name][k], 2)
                   for k in ("chars", "tokens", "median_ms") if now.get(k) is not None}
            for name, now in current[section].items()
        }


def run(args):
    cmd = args.command
    if cmd == "prepare":
        return behavior.prepare(), 0
    sections = {}
    jobs = []
    if cmd in ("test", "full"):
        jobs.append(("regression", regression))
    if cmd in ("simulate", "full"):
        jobs.append(("simulation", simulate))
    if cmd in ("bench", "full"):
        def measure():
            result = benchmark(args.records, args.repeats, args.tokens)
            if args.baseline:
                compare(result, args.baseline)
            return result
        jobs.append(("benchmark", measure))
    if cmd in ("review", "grade", "full"):
        if args.run:
            jobs.append(("behavior", lambda: behavior.assess(args.run, cmd == "review")))
        else:
            sections["behavior"] = dict(status="pending", reason="No trial directory")
    for name, execute in jobs:
        start = time.perf_counter()
        try:
            sections[name] = execute()
        except Exception as exc:
            # A failed section must never mask other results or look like a pass.
            sections[name] = dict(status="failed", error=f"{type(exc).__name__}: {exc}")
        sections[name]["seconds"] = round(time.perf_counter() - start, 3)
    statuses = {section["status"] for section in sections.values()}
    status = "failed" if "failed" in statuses else "pending" if "pending" in statuses else "passed"
    strict = cmd == "grade" or (cmd == "full" and args.require_behavior)
    code = 1 if status == "failed" else 2 if strict and status == "pending" else 0
    return dict(schema=SCHEMA, suite=behavior.version(), status=status, sections=sections), code


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("test", help="Run the full unittest suite")
    commands.add_parser("simulate", help="Replay five years and a three-device lifecycle")
    commands.add_parser("prepare", help="Create synthetic, separate workspaces for independent agents")
    for action in ("review", "grade"):
        parser = commands.add_parser(action, help="Create review forms" if action == "review" else "Check reviews")
        parser.add_argument("run", type=Path)
    for action in ("bench", "full"):
        parser = commands.add_parser(action, help="Measure CLI responses" if action == "bench" else "Run all layers")
        parser.add_argument("--records", type=int, default=1000)
        parser.add_argument("--repeats", type=int, default=3)
        parser.add_argument("--tokens", action="store_true", help="Require local tiktoken and cached o200k_base")
        parser.add_argument("--baseline", type=Path, help="Compare with an earlier JSON report")
        if action == "full":
            parser.add_argument("--run", type=Path, help="Include this reviewed trial directory")
            parser.add_argument("--require-behavior", action="store_true", help="Fail if any trial is missing")
    report, code = run(cli.parse_args())
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit(f"evals: {exc}")
