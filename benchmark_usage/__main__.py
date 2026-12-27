import argparse
import json
import sqlite3
import sys
import os
from pathlib import Path
from .storage import discover
from .account import measure


def run(args=None):
    p = argparse.ArgumentParser(
        prog="benchmark-usage",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="""Measure your own generation session from inside the coding agent. When the
user's reporting prompt begins with [BENCHMARK_REPORT], run this command
in the same session to exclude the reporting prompt and all later work.

  benchmark-usage --auto --require-report --output usage.json

If the marker hasn't been saved yet, wait briefly and retry. For an unmarked
reporting prompt, replace --require-report with --before-current-prompt only
if the latest saved user message is the reporting request. If automatic
selection is ambiguous, replace --auto with --harness NAME --session ID
(claude, codex, opencode or pi) or --session-file PATH for your exact transcript.
Never guess by recency. Attach the new usage.json unchanged, including any
warnings. Keep transcripts and audit files private.""",
    )
    g = p.add_mutually_exclusive_group()
    g.add_argument("--auto", action="store_true")
    g.add_argument("--harness", choices=["codex", "claude", "opencode", "pi"])
    p.add_argument("--session")
    for k in ["root", "cwd", "session-file", "audit", "output"]:
        p.add_argument("--" + k, type=Path)
    p.add_argument(
        "--pricing", type=Path, default=Path(__file__).with_name("prices.json")
    )
    p.add_argument("--resume-file", action="append", type=Path, default=[])
    p.add_argument("--model", action="append")
    p.add_argument("--require-report", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--parent-includes-agents", action="store_true")
    for side in ["start", "end"]:
        g = p.add_mutually_exclusive_group()
        g.add_argument("--" + side + "-id")
        g.add_argument("--" + side + "-time")
    g.add_argument("--before-current-prompt", action="store_true")
    g.add_argument("--through-session-end", action="store_true")
    p.add_argument("--print-pricing", action="store_true", help="Print the pricing table and exit")
    a = p.parse_args(args)
    if a.print_pricing:
        print(a.pricing.read_text())
        return
    name, sessions = discover(a)
    for f in a.resume_file:
        b = argparse.Namespace(**vars(a))
        b.harness, b.session_file, b.cwd, b.session = name, f, None, None
        sessions.extend(discover(b)[1])
    result, log = measure(name, sessions, a, json.loads(a.pricing.read_bytes()))

    def save(path, data):
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as f:
            f.write(data + "\n")

    data = json.dumps(result, indent=2, allow_nan=False)
    if a.audit:
        save(a.audit, json.dumps(log, indent=2))
    if a.output:
        save(a.output, data)
    else:
        print(data)
    return result


def main():
    try:
        run()
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        IndexError,
        sqlite3.Error,
        ArithmeticError,
    ) as exc:
        reason = (
            str(exc)
            if type(exc) is ValueError
            and str(exc)
            in (
                "unknown or ambiguous boundary",
                "ambiguous start",
                "report marker not recorded yet",
                "empty or reversed boundary",
                "no separate reporting prompt",
                "ambiguous or missing session",
                "specify harness with root",
                "timezone required",
                "fork cannot be resumed",
            )
            else "destination exists"
            if isinstance(exc, FileExistsError)
            else "unreadable or unsupported data"
        )
        sys.exit(
            "benchmark-usage: "
            + reason
            + ". Check --harness, --session-file, boundaries and output paths."
        )


if __name__ == "__main__":
    main()
