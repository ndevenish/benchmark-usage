import contextlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from benchmark_usage.__main__ import run

FIX = Path(__file__).parent / "fixtures"


class TestUsage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.raw = [
            json.loads(line) for line in (FIX / "codex.jsonl").read_text().splitlines()
        ]

    def file(self, records, name="session.jsonl"):
        path = self.tmp / name
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        return path

    def measure(self, f, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            return run(["--session-file", str(f), *args])

    def test_codex(self):
        audit = self.tmp / "audit"
        d = self.measure(FIX / "codex.jsonl", "--audit", str(audit))
        self.assertEqual(
            list(d["tokens"].values()), [60, 40, None, 100, 20, 10, 30, 130]
        )
        self.assertEqual(d["timing"]["tool_seconds"], 2)
        self.assertEqual(d["cost"]["api_equivalent"], 0.00061)
        self.assertNotIn("private", json.dumps(d))
        self.assertIn("private", audit.read_text())
        self.assertTrue(d["headline"]["complete"])

    def test_claude_stream(self):
        d = self.measure(FIX / "claude.jsonl")
        self.assertEqual(
            list(d["tokens"].values()), [3, 50, 10, 63, None, None, 20, 83]
        )
        self.assertEqual(d["activity"]["model_requests"], 1)
        self.assertEqual(d["cost"]["api_equivalent"], 0.0003705)

    def test_open(self):
        d = self.measure(FIX / "opencode.json")
        self.assertEqual(list(d["tokens"].values()), [10, 60, 0, 70, 20, 5, 25, 95])
        self.assertEqual(d["timing"]["tool_seconds"], 5)
        self.assertIsNone(d["cost"]["provider_reported"])
        self.assertEqual(d["cost"]["harness_reported"], 0.002)

    def test_continuations(self):
        raw = self.raw
        rows = raw[:7]
        for n, text in enumerate(["continue", "keep going", "revise"]):
            for event in [raw[7], raw[5], raw[6]]:
                e = json.loads(json.dumps(event))
                e["timestamp"] = "2026-06-01T00:00:%02dZ" % (
                    10 * n
                    + 10
                    + {"user_message": 0, "token_count": 2, "task_complete": 5}[
                        e["payload"]["type"]
                    ]
                )
                if "message" in e["payload"]:
                    e["payload"]["message"] = text
                if "info" in e["payload"]:
                    u = e["payload"]["info"]["total_token_usage"]
                    for k in u:
                        u[k] *= n + 2
                rows.append(e)
        d = self.measure(self.file(rows), "--through-session-end")
        self.assertEqual(d["headline"]["value"], 120)
        self.assertEqual(d["activity"]["manual_continuations"], 2)
        self.assertEqual(d["activity"]["other_followups"], 1)
        self.assertEqual(d["timing"]["active_seconds"], 20)
        self.assertEqual(d["timing"]["waiting_for_user_seconds"], 15)

    def test_reset(self):
        raw = self.raw
        rows = raw[:6] + [raw[5]]
        for n in [20, 5]:
            e = json.loads(json.dumps(raw[5]))
            for u in e["payload"]["info"].values():
                u.update(
                    output_tokens=n, total_tokens=100 + n, reasoning_output_tokens=1
                )
            rows.extend([{"type": "compacted"}, e])
        d = self.measure(self.file(rows + raw[6:] + [raw[5]]))
        self.assertEqual(d["headline"]["value"], 55)
        self.assertEqual(d["activity"]["model_requests"], 3)
        self.assertEqual(d["activity"]["context_compactions"], 2)

    def test_raw_mixed(self):
        raw = self.raw
        usage = raw[5]["payload"]["info"]["last_token_usage"]

        def response(key, model):
            return dict(
                type="token_usage_record",
                timestamp=raw[5]["timestamp"],
                payload=dict(response_id=key, model=model, usage=usage),
            )

        r = response("a", "gpt-5.4")
        p = self.file(
            raw[:5]
            + [r, r, raw[5], response("b", "unknown")]
            + raw[6:]
            + [response("c", "gpt-5.4")]
        )
        d = self.measure(p)
        self.assertEqual(d["headline"]["value"], 60)
        self.assertIsNone(d["cost"]["api_equivalent"])
        self.assertEqual(d["cost"]["partial_api_equivalent"], 0.00061)
        self.assertEqual(len(d["models"]), 2)
        self.assertEqual(self.measure(p, "--model", "gpt-5.4")["headline"]["value"], 30)

    def test_long(self):
        for u in self.raw[5]["payload"]["info"].values():
            u.update(input_tokens=300000, total_tokens=300030)
        self.assertEqual(
            self.measure(self.file(self.raw))["cost"]["api_equivalent"], 1.500495
        )

    def test_unknown(self):
        for u in self.raw[5]["payload"]["info"].values():
            del u["reasoning_output_tokens"]
        self.raw[0]["payload"]["cli_version"] = "future"
        d = self.measure(self.file(self.raw))
        self.assertEqual(d["headline"]["metric"], "reported_output_tokens")
        self.assertFalse(d["headline"]["complete"])
        self.assertIsNone(d["harness_version"])

    def test_boundaries(self):
        f = self.file(self.raw[:7])
        self.assertEqual(self.measure(f)["accounting"]["status"], "partial")
        with self.assertRaises(ValueError):
            self.measure(f, "--before-current-prompt")
        with f.open("a") as stream:
            stream.write('{"type":')
        self.assertIn(
            "invalid_record",
            self.measure(f, "--through-session-end")["accounting"]["warnings"],
        )
        with self.assertRaises(ValueError):
            self.measure(
                self.file(
                    self.raw
                    + [dict(self.raw[1], payload=dict(self.raw[1]["payload"], id="u2"))]
                )
            )
        self.file(self.raw, "second.jsonl")
        with self.assertRaises(ValueError):
            run(["--harness", "codex", "--root", str(self.tmp)])

    def test_resume(self):
        rows = [json.loads(x) for x in (FIX / "claude.jsonl").read_text().splitlines()]
        f = self.file(rows[:3])
        g = self.file(
            rows[:3] + [dict(rows[2], requestId="retry"), rows[-1]], "second.jsonl"
        )
        self.assertEqual(
            self.measure(f, "--resume-file", str(g))["headline"]["value"], 40
        )

    def test_fork(self):
        self.raw[0]["payload"]["forked_from_id"] = "other"
        self.raw.insert(1, dict(self.raw[5]))
        self.raw[6] = json.loads(json.dumps(self.raw[5 + 1]))
        u = self.raw[6]["payload"]["info"]["total_token_usage"]
        for k in u:
            u[k] *= 2
        self.assertEqual(self.measure(self.file(self.raw))["headline"]["value"], 30)

    def test_sqlite(self):
        path = self.tmp / "test.db"
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript(
            "PRAGMA journal_mode=WAL;CREATE TABLE session(id,parent_id);CREATE TABLE message(id,session_id,time_created,data);CREATE TABLE part(id,message_id,data);"
        )
        for n in range(3):
            db.execute("insert into session values(?,?)", (str(n), "0" if n else None))
            for j, e in enumerate(
                json.loads((FIX / "opencode.json").read_text())["messages"]
            ):
                key = str(n) + str(j)
                db.execute(
                    "insert into message values(?,?,?,?)",
                    (key, str(n), j, json.dumps(e["info"])),
                )
                for p in e["parts"]:
                    db.execute(
                        "insert into part values(?,?,?)", (key, key, json.dumps(p))
                    )
        db.commit()
        d = self.measure(path)
        self.assertEqual(d["headline"]["value"], 75)
        self.assertEqual(d["activity"]["subagents"], 2)
        self.assertEqual(
            self.measure(path, "--parent-includes-agents")["headline"]["value"], 25
        )

    def opencode2(self, sessions, older=()):
        """A version 2 database: id -> (columns, messages with their parts)."""
        path = self.tmp / "opencode.db"
        path.unlink(missing_ok=True)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        names = "input output reasoning cache_read cache_write".split()
        db.executescript(
            "CREATE TABLE session(id,parent_id);CREATE TABLE message(id,session_id,time_created,data);CREATE TABLE part(id,message_id,data);"
            "CREATE TABLE session_v2(id,parent_id,fork_session_id,directory,version,%s);"
            "CREATE TABLE session_message(id,session_id,type,seq,data);CREATE TABLE session_part(message_id,ordinal,data);"
            % ",".join("tokens_" + k for k in names)
        )
        for key in older:
            db.execute("insert into session values(?,null)", (key,))
        for key, (row, messages) in sessions.items():
            db.execute(
                "insert into session_v2 values(?,?,?,?,?,?,?,?,?,?)",
                (key, row.get("parent"), row.get("fork"), "/w", "2.6.7", *row["totals"]),
            )
            for n, (kind, at, data, *parts) in enumerate(messages):
                data = dict(data, time=dict(data.get("time", {}), created=at))
                db.execute(
                    "insert into session_message values(?,?,?,?,?)",
                    (f"{key}{n}", key, kind, n * 3, json.dumps(data)),
                )
                for j, p in enumerate(parts):
                    db.execute(
                        "insert into session_part values(?,?,?)",
                        (f"{key}{n}", j, json.dumps(p)),
                    )
        db.commit()
        return path

    @staticmethod
    def reply(at, finish="stop", **kw):
        return dict(
            model=dict(
                id="deepseek/deepseek-v4.1-flash", providerID="openrouter", variant="high"
            ),
            finish=finish,
            cost=0.001,
            time=dict(completed=at),
            tokens=dict(input=400, output=30, reasoning=20, cache=dict(read=600, write=0)),
            **kw,
        )

    def test_opencode2(self):
        t = 1798473330000
        tool = dict(
            type="tool",
            id="c",
            name="subagent",
            state=dict(status="completed", input=dict(prompt="x")),
            time=dict(created=t + 1500, ran=t + 2000, completed=t + 3000),
        )
        # Sending more work to it does not start another one.
        again = json.loads(json.dumps(dict(tool, id="d")))
        again["state"]["input"]["sessionID"] = "child"
        main = [
            ("user", t, dict(text="[BENCHMARK_START] go")),
            ("assistant", t + 1000, self.reply(t + 3000, "tool-calls"), tool, again),
            ("assistant", t + 3000, self.reply(t + 4000)),
            ("synthetic", t + 6000, dict(text="<background-result>")),
            ("assistant", t + 6000, self.reply(t + 7000)),
            ("idle", t + 7001, dict(outcome="succeeded")),
            ("compaction", t + 9000, dict(self.reply(None), status="completed")),
            ("idle", t + 9500, dict(outcome="succeeded")),
            ("user", t + 20000, dict(text="[BENCHMARK_REPORT]")),
            ("assistant", t + 20000, self.reply(t + 21000)),
        ]
        child = [
            ("user", t + 2000, dict(text="x")),
            ("assistant", t + 2000, self.reply(t + 6000)),
            ("idle", t + 6000, dict(outcome="succeeded")),
        ]
        # The totals of the main session include the request for a title.
        path = self.opencode2(
            dict(
                main=(dict(totals=[2100, 155, 100, 3000, 0]), main),
                child=(dict(parent="main", totals=[400, 30, 20, 600, 0]), child),
            ),
            older=["main"],
        )
        d = self.measure(path, "--harness", "opencode", "--session", "main")
        self.assertEqual(
            list(d["tokens"].values()), [2000, 3000, 0, 5000, 150, 100, 250, 5250]
        )
        self.assertEqual(d["accounting"]["status"], "complete")
        self.assertEqual(d["harness_version"], "2.6.7")
        self.assertEqual(d["model"], "deepseek-v4.1-flash")
        self.assertEqual(d["reasoning_effort"], "high")
        self.assertAlmostEqual(d["cost"]["harness_reported"], 0.005)
        self.assertEqual(d["timing"]["wall_seconds"], 7)
        self.assertEqual(d["timing"]["active_seconds"], 7)
        self.assertEqual(d["timing"]["tool_seconds"], 1)
        a = d["activity"]
        self.assertEqual(
            [a[k] for k in ("model_requests", "tool_calls", "context_compactions", "subagents")],
            [5, 2, 1, 1],
        )

    def test_opencode2_undo_and_refusal(self):
        t = 1798473330000
        messages = [
            ("user", t, dict(text="[BENCHMARK_START] go")),
            ("assistant", t, self.reply(t + 1000)),
            ("user", t + 5000, dict(text="continue")),
            (
                "assistant",
                t + 5000,
                dict(finish="error", error=dict(type="provider.quota"), time=dict(completed=t + 5500)),
            ),
            ("idle", t + 5500, dict(outcome="failed")),
            ("user", t + 9000, dict(text="[BENCHMARK_REPORT]")),
        ]
        for extra, status in ((0, "complete"), (2, "partial")):
            totals = [400 + 400 * extra, 30, 20, 600 + 600 * extra, 0]
            path = self.opencode2(dict(main=(dict(totals=totals), messages)))
            d = self.measure(path, "--harness", "opencode")
            self.assertEqual(d["accounting"]["status"], status)
            self.assertEqual(
                "removed_messages_not_counted" in d["accounting"]["warnings"], bool(extra)
            )
            self.assertEqual(d["activity"]["model_requests"], 1)
            self.assertEqual(d["timing"]["active_seconds"], 1.5)

    def test_opencode2_export(self):
        t = 1798473330000
        rows = [
            dict(id="a", type="user", text="[BENCHMARK_START]", time=dict(created=t)),
            dict(id="b", type="assistant", content=[], **self.reply(t + 1000)),
        ]
        info = dict(id="s", location=dict(directory="/w"), tokens=rows[1]["tokens"])
        path = self.tmp / "export.json"
        path.write_text(json.dumps(dict(info=info, messages=rows)))
        d = self.measure(path, "--cwd", "/w", "--through-session-end")
        self.assertEqual(d["headline"]["value"], 50)
        self.assertEqual(d["accounting"]["status"], "complete")

    def test_missing(self):
        d = self.measure(
            self.file([{"type": "session_meta", "payload": {}}, self.raw[1]])
        )
        self.assertEqual(d["accounting"]["status"], "unavailable")
        self.assertIsNone(d["headline"]["value"])

    def test_strict_marker_and_historical(self):
        self.raw[7]["payload"]["message"] = "report please"
        self.raw[7]["payload"]["id"] = "finish"
        path = self.file(self.raw)
        with self.assertRaisesRegex(ValueError, "report marker"):
            self.measure(path, "--require-report")
        for args in [
            ["--start-id", "u1", "--end-id", "finish"],
            [
                "--start-time",
                "2026-06-01T00:00:00Z",
                "--end-time",
                "2026-06-01T00:00:08Z",
            ],
            ["--before-current-prompt"],
        ]:
            self.assertEqual(self.measure(path, *args)["headline"]["value"], 30)

    def test_opencode_synthetic_and_missing_reasoning(self):
        data = json.loads((FIX / "opencode.json").read_text())
        data["messages"][0]["parts"].insert(
            0, dict(type="text", synthetic=True, text="[BENCHMARK_REPORT]")
        )
        del data["messages"][1]["info"]["tokens"]["reasoning"]
        path = self.tmp / "session.json"
        path.write_text(json.dumps(data))
        d = self.measure(path)
        self.assertEqual(d["tokens"]["total_processed"], 95)
        self.assertIsNone(d["tokens"]["output_total"])
        self.assertEqual(d["accounting"]["status"], "partial")

    def test_compaction_and_cost_state(self):
        rows = [json.loads(x) for x in (FIX / "claude.jsonl").read_text().splitlines()]
        rows.insert(1, dict(type="system", subtype="microcompact_boundary"))
        rows.insert(
            2,
            dict(
                type="user",
                isCompactSummary=True,
                message=dict(content="[BENCHMARK_REPORT]"),
            ),
        )
        rows.insert(
            -1, dict(type="cost-state", modelUsage={"m": dict(outputTokens=27)})
        )
        d = self.measure(self.file(rows), "--harness", "claude")
        self.assertEqual(d["headline"]["value"], 20)
        self.assertEqual(d["accounting"]["warnings"], ["cost_state_differs"])
        self.assertEqual(d["accounting"]["status"], "complete")
        self.assertTrue(d["headline"]["complete"])
        self.assertEqual(d["cost"]["benchmark_estimate"], 0.0003705)
        self.assertEqual(d["cost"]["api_equivalent"], 0.0003705)
        self.assertTrue(d["cost"]["complete"])
        rows[-1]["message"]["content"] = "unmarked"
        d = self.measure(self.file(rows), "--harness", "claude")
        self.assertIn("unconfirmed_end", d["accounting"]["warnings"])
        self.assertEqual(d["accounting"]["status"], "partial")
        self.assertIsNone(d["cost"]["benchmark_estimate"])
        self.assertEqual(d["activity"]["context_compactions"], 1)

    def test_compaction_summary_usage(self):
        base = [json.loads(x) for x in (FIX / "claude.jsonl").read_text().splitlines()]
        # A finished response, which has cache lifetimes, that carries on the turn.
        base[1] = dict(base[2], message=dict(base[2]["message"], stop_reason="tool_use"))

        def at(second):
            return f"2026-06-01T00:00:{second:02}Z"

        def call(second, output, **kw):
            usage = dict(input_tokens=4, cache_creation_input_tokens=0,
                         cache_read_input_tokens=50, output_tokens=output)
            return [
                dict(attachment=dict(kw, sent=dict(model="claude-sonnet-4-6"))),
                dict(timestamp=at(second), uuid=f"call-{second}",
                     attachment=dict(kw, came=dict(requestId=None, usage=usage))),
            ]

        def case(name, boundary, written, log):
            base[-1]["timestamp"] = at(40)
            compact = [
                dict(type="system", subtype="compact_boundary", uuid="b",
                     timestamp=at(boundary),
                     compactMetadata=dict(preservedSegment=dict(anchorUuid="s"))),
                dict(type="user", isCompactSummary=True, uuid="s",
                     timestamp=at(written), message=dict(content="summary")),
            ]
            end = dict(base[2], requestId="r2", timestamp=at(30))
            rows = (base[:2] + compact + [end, base[3]] if boundary < 40
                    else base[:2] + [end, base[3]] + compact)
            path = self.file(rows, name + ".jsonl")
            if log:
                folder = self.tmp / name / "subagents/model-calls"
                folder.mkdir(parents=True)
                self.file(log, f"{name}/subagents/model-calls/calls.jsonl.record")
            d = self.measure(path, "--harness", "claude")
            return (d["headline"]["value"], d["activity"]["context_compactions"],
                    d["accounting"]["status"], d["accounting"]["warnings"])

        side = call(12, 500, source="fork", plugin="cc-plugin-btw")
        plain = case("none", 45, 45, None)[0]
        used = case("used", 20, 10, side + call(10, 7, source="compact"))
        self.assertEqual(used, (plain + 7, 1, "complete", []))
        later = case("later", 45, 10, side + call(10, 7, source="compact"))
        self.assertEqual(later, (plain, 0, "complete", []))
        missing = case("missing", 20, 10, None)
        self.assertEqual(missing[:3], (plain, 1, "partial"))
        self.assertIn("compaction_usage_missing", missing[3])

    def test_claude_usage_limit(self):
        base = [json.loads(x) for x in (FIX / "claude.jsonl").read_text().splitlines()]

        def at(minute):
            return f"2026-06-01T00:{minute:02}:00Z"

        def user(minute, text, **kw):
            return dict(kw, type="user", uuid=f"u{minute}{text[:12]}",
                        timestamp=at(minute), message=dict(content=text))

        def reply(minute, read, stop):
            # Lost cache is written again, all with the one-hour lifetime.
            write = 60 - read
            usage = dict(base[2]["message"]["usage"], cache_read_input_tokens=read,
                         cache_creation_input_tokens=write,
                         cache_creation=dict(ephemeral_1h_input_tokens=write))
            return dict(base[2], requestId=f"r{minute}", timestamp=at(minute),
                        message=dict(base[2]["message"], usage=usage, stop_reason=stop))

        limit = dict(type="assistant", timestamp=at(3), isApiErrorMessage=True,
                     error="rate_limit", message=dict(
                         model="<synthetic>", stop_reason="stop_sequence",
                         content=[dict(type="text", text="You've hit your limit")]))
        login = [
            user(30, "<command-name>/login</command-name>"),
            user(30, "<local-command-stdout>Login successful</local-command-stdout>"),
        ]
        resumes = dict(
            typed=[user(40, "continue")],
            login=login + [user(40, "continue")],
            automatic=[user(40, "Your claude.ai usage limit has reset.", isMeta=True,
                            origin=dict(kind="auto-continuation"))],
        )
        for name, resume in resumes.items():
            with self.subTest(name):
                rows = [dict(base[0], timestamp=at(0)), reply(2, 50, "tool_use"), limit,
                        *resume, reply(42, 0, "end_turn"),
                        dict(base[3], timestamp=at(50))]
                d = self.measure(self.file(rows, name + ".jsonl"), "--harness", "claude")
                self.assertEqual(d["timing"]["active_seconds"], 300)
                self.assertEqual(d["timing"]["waiting_for_user_seconds"], 37 * 60)
                self.assertEqual(d["activity"]["manual_continuations"], 1)
                self.assertEqual(d["activity"]["other_followups"], 0)
                self.assertGreater(d["cost"]["continuation_cache_adjustment"], 0)
                self.assertEqual(d["accounting"]["status"], "complete")
        # An error that Claude Code retries by itself does not end the turn.
        rows = [dict(base[0], timestamp=at(0)), reply(2, 50, "tool_use"), limit,
                reply(5, 50, "end_turn"), dict(base[3], timestamp=at(50))]
        d = self.measure(self.file(rows, "retry.jsonl"), "--harness", "claude")
        self.assertEqual(d["timing"]["active_seconds"], 300)

    def test_reference_price_for_local_model(self):
        for model, day, cost in [("qwen3.8-27b", "12-27", .000041325), ("inkling-2-mini", "12-27", .000007725),
                                 ("qwen3.8-27b", "12-01", None), ("other-local", "12-27", None)]:
            rows = [json.loads(x) for x in (FIX / "claude.jsonl").read_text().splitlines()]
            for row in rows:
                row["timestamp"] = row["timestamp"].replace("06-01", day)
                if row["type"] == "assistant":
                    row["message"]["model"] = model
            with self.subTest(model=model, day=day):
                d = self.measure(self.file(rows), "--harness", "claude")
                self.assertIsNone(d["models"][0]["provider"])
                self.assertEqual(d["accounting"]["status"], "complete")
                if cost is None:
                    self.assertIsNone(d["cost"]["benchmark_estimate"])
                    self.assertNotIn("reference_pricing", d["accounting"]["warnings"])
                else:
                    self.assertAlmostEqual(d["cost"]["benchmark_estimate"], cost, 12)
                    self.assertEqual(d["accounting"]["warnings"], ["reference_pricing"])
                    self.assertEqual(d["model"], model)
        for read, warned in ((0, True), (50, False)):
            rows = [json.loads(x) for x in (FIX / "claude.jsonl").read_text().splitlines()]
            rows[1] = json.loads(json.dumps(dict(rows[2], requestId="first")))
            for row in rows:
                row["timestamp"] = row["timestamp"].replace("06-01", "12-27")
                if row["type"] == "assistant":
                    row["message"]["model"] = "qwen3.8-27b"
                    row["message"]["usage"]["cache_read_input_tokens"] = read
            d = self.measure(self.file(rows), "--harness", "claude")
            self.assertEqual("cache_reads_not_reported" in d["accounting"]["warnings"], warned)
            self.assertEqual(d["accounting"]["status"], "complete")

    def test_final_reply_in_two_records(self):
        for same in (True, False):
            rows = [json.loads(x) for x in (FIX / "claude.jsonl").read_text().splitlines()]
            last = max(i for i, r in enumerate(rows) if r["type"] == "assistant")
            rows = rows[: last + 1]
            rows[last]["message"]["stop_reason"] = "end_turn"
            text = json.loads(json.dumps(rows[last]))
            text["timestamp"] = text["timestamp"][:-1].split(".")[0] + ".900Z"
            if not same:
                text["requestId"] = text["message"]["id"] = "another"
            before = self.measure(self.file(rows), "--harness", "claude")
            after = self.measure(self.file(rows + [text]), "--harness", "claude")
            with self.subTest(same=same):
                self.assertIsNotNone(before["timing"]["active_seconds"])
                if same:
                    self.assertGreater(after["timing"]["active_seconds"], before["timing"]["active_seconds"])
                    self.assertEqual(after["tokens"], before["tokens"])
                else:
                    self.assertIsNone(after["timing"]["active_seconds"])

    def test_active_time_with_subagents(self):
        def at(sec):
            return f"2026-06-01T10:{sec // 60:02}:{sec % 60:02}Z"

        usage = {"input_tokens": 1, "output_tokens": 1, "cache_read_input_tokens": 1,
                 "cache_creation_input_tokens": 0, "service_tier": "standard"}

        def user(sec, content, **kw):
            return dict(type="user", timestamp=at(sec), uuid=f"u{sec}", cwd="/x", sessionId="main",
                        message=dict(role="user", content=content), **kw)

        def reply(sec, key, *blocks, stop="tool_use", **kw):
            return dict(type="assistant", timestamp=at(sec), requestId=key, cwd="/x", sessionId="main",
                        message=dict(id=key, model="claude-opus-5-6", stop_reason=stop, usage=usage,
                                     content=[dict(type="tool_use", id=key + b, name=b, input={}) for b in blocks]), **kw)

        def result(sec, key, **kw):
            return user(sec, [dict(type="tool_result", tool_use_id=key, content="ok")], **kw)

        side = dict(isSidechain=True)

        def child(key, start, end, handback=True):
            rows = [user(start, "look", **side), reply(start + 1, key + "1", "Read", **side),
                    result(start + 2, key + "1Read", **side)]
            if handback:
                return rows + [reply(end - 1, key + "2", "SubagentHandback", **side),
                               result(end, key + "2SubagentHandback", **side)]
            return rows + [reply(end, key + "2", stop="end_turn", **side)]

        def main(*kids):
            return [user(0, "[BENCHMARK_START] go"), reply(5, "m1", *["Agent"] * kids[0]),
                    reply(100, "m2", stop="end_turn")]

        again = [user(200, "more", isMeta=True, **side), reply(230, "a3", stop="end_turn", **side)]
        killed = child("a", 10, 60)[:3]
        cases = {
            "inside": ([child("a", 10, 60)], 100),
            "plain ending": ([child("a", 10, 60, False)], 100),
            "outlasts": ([child("a", 10, 160)], 160),
            "resumed after a gap": ([child("a", 10, 60) + again], 130),
            "never finished": ([killed], None),
            "interrupted": ([killed + [user(50, "[Request interrupted by user]", **side)]], 100),
        }
        for name, (kids, active) in cases.items():
            with self.subTest(name):
                folder = "case-" + name.replace(" ", "-")
                (self.tmp / folder / "subagents").mkdir(parents=True)
                rows = [dict(r, sessionId=folder) for r in main(len(kids))]
                path = self.file(rows, folder + ".jsonl")
                for i, rows in enumerate(kids):
                    self.file(rows, f"{folder}/subagents/agent-{i}.jsonl")
                d = self.measure(path, "--harness", "claude", "--through-session-end")
                self.assertEqual(d["activity"]["subagents"], len(kids))
                self.assertEqual(d["timing"]["active_seconds"], active)
        with self.subTest("report wakes the main session"):
            (self.tmp / "case-woken/subagents").mkdir(parents=True)
            woken = main(1) + [user(300, "report", isMeta=True, origin=dict(kind="peer")),
                               reply(320, "m3", stop="end_turn")]
            path = self.file([dict(r, sessionId="case-woken") for r in woken], "case-woken.jsonl")
            self.file(child("a", 10, 200), "case-woken/subagents/agent-0.jsonl")
            d = self.measure(path, "--harness", "claude", "--through-session-end")
            self.assertEqual(d["timing"]["active_seconds"], 220)
            self.assertEqual(d["timing"]["waiting_for_user_seconds"], 100)
        report = '<agent-message from="0"> done'
        for name, told, answered, status, active in [
            ("notice", "0", False, "complete", 220),
            ("notice answered", "0", True, "complete", 225),
            ("notice of something else", "other", False, "partial", None),
        ]:
            with self.subTest(name):
                folder = "case-" + name.replace(" ", "-")
                (self.tmp / folder / "subagents").mkdir(parents=True)
                rows = main(1) + [
                    user(300, report, isMeta=True, origin=dict(kind="peer")),
                    reply(320, "m3", stop="end_turn"),
                    user(321, f"<task-notification> <task-id>{told}</task-id>", origin=dict(kind="task-notification")),
                ] + ([reply(326, "m4", stop="end_turn")] if answered else [])
                path = self.file([dict(r, sessionId=folder) for r in rows], folder + ".jsonl")
                self.file(child("a", 10, 200), folder + "/subagents/agent-0.jsonl")
                d = self.measure(path, "--harness", "claude", "--through-session-end")
                self.assertEqual(d["accounting"]["status"], status, d["accounting"]["warnings"])
                self.assertEqual(d["timing"]["active_seconds"], active)
        with self.subTest("log missing"):
            d = self.measure(self.file(main(1), "case-missing.jsonl"), "--harness", "claude", "--through-session-end")
            self.assertIsNone(d["timing"]["active_seconds"])

    def test_no_overwrite(self):
        path = self.file(self.raw)
        original = path.read_bytes()
        with self.assertRaises(FileExistsError):
            self.measure(path, "--output", str(path))
        self.assertEqual(path.read_bytes(), original)

    def test_unsupported_tier(self):
        self.raw[2]["payload"]["service_tier"] = "priority"
        d = self.measure(self.file(self.raw))
        self.assertIsNone(d["cost"]["api_equivalent"])
        self.assertTrue(d["headline"]["complete"])

    def test_claude_link(self):
        rows = [json.loads(x) for x in (FIX / "claude.jsonl").read_text().splitlines()]
        path = self.file(rows, "private.jsonl")
        child = self.tmp / "private/subagents"
        child.mkdir(parents=True)
        self.file(
            [dict(rows[0], isSidechain=True), dict(rows[2], requestId="child")],
            "private/subagents/agent-a.jsonl",
        )
        d = self.measure(path)
        self.assertEqual(d["headline"]["value"], 40)
        self.assertEqual(d["activity"]["subagents"], 1)

    def test_persistent_effort(self):
        self.raw[2]["payload"]["effort"] = "persistent"
        report = self.measure(self.file(self.raw))
        self.assertEqual(report["reasoning_effort"], "persistent")
        self.assertEqual(report["headline"]["value"], 30)

    def test_codex_child_threads(self):
        def child(id, source):
            rows = json.loads(json.dumps(self.raw[:7]))
            rows[0]["payload"].update(id=id, parent_thread_id="private", source={"subagent": source})
            return rows

        root = self.tmp / "sessions"
        root.mkdir()
        self.file(self.raw, "sessions/main.jsonl")
        args = ["--harness", "codex", "--root", str(root)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.file(child("reviewer", {"other": "guardian"}), "sessions/reviewer.jsonl")
            d = run(args)
            self.assertEqual(d["headline"]["value"], 30)
            self.assertTrue(d["headline"]["complete"])
            self.assertEqual(d["cost"]["api_equivalent"], 0.00061)
            self.assertEqual(d["activity"]["subagents"], 0)
            self.assertEqual(d["accounting"]["warnings"], ["approval_reviews_excluded"])
            for i, source in enumerate(["review", {"other": "helper"}]):
                self.file(child(f"agent-{i}", source), f"sessions/agent-{i}.jsonl")
            d = run(args)
            self.assertEqual(d["activity"]["subagents"], 2)
            self.assertEqual(d["headline"]["value"], 90)

    def test_astra_cost(self):
        self.raw[2]["payload"]["model"] = "gpt-6.3-astra"
        for row in self.raw:
            if "timestamp" in row:
                row["timestamp"] = row["timestamp"].replace("06-01", "12-26")
        for size, writes, expected in [(100, 0, .001696), (300000, 0, 4.801192), (100, 1, None)]:
            for u in self.raw[5]["payload"]["info"].values():
                u.update(input_tokens=size, total_tokens=size+30, cache_write_input_tokens=writes)
            result = self.measure(self.file(self.raw))
            self.assertEqual(result["cost"]["api_equivalent"], expected)

    def test_claude_turn_duration_and_opus_cost(self):
        rows = [json.loads(x) for x in (FIX / "claude.jsonl").read_text().splitlines()]
        rows.insert(3, dict(type="system", subtype="turn_duration",
                            timestamp="2026-06-01T00:00:03Z"))
        for row in rows:
            row["timestamp"] = row["timestamp"].replace("06-01", "12-23")
            if row["type"] == "assistant":
                row["message"]["model"] = "claude-opus-5-6"
        d = self.measure(self.file(rows), "--harness", "claude")
        self.assertEqual(d["timing"]["active_seconds"], 3)
        self.assertNotIn("active_time_unavailable", d["accounting"]["warnings"])
        self.assertEqual(d["cost"]["api_equivalent"], .000484)

    def test_benchmark_cache_recovery(self):
        for prompt, compact, savings in [('continue', False, .00009),
                                          ('revise', False, 0), ('continue', True, 0)]:
            follow = json.loads(json.dumps(self.raw[7]))
            follow['payload']['message'] = prompt
            request = json.loads(json.dumps(self.raw[5]))
            info = request['payload']['info']
            info['last_token_usage'].update(cached_input_tokens=0)
            info['total_token_usage'].update(input_tokens=200,output_tokens=60,
                total_tokens=260,reasoning_output_tokens=20)
            records = self.raw[:7]+[follow]+([{'type':'compacted'}] if compact else [])+[request]+self.raw[6:]
            d = self.measure(self.file(records))
            self.assertEqual(d['cost']['api_equivalent'], .00131)
            self.assertEqual(d['cost']['continuation_cache_adjustment'], savings)
            self.assertAlmostEqual(d['cost']['benchmark_estimate'], .00131-savings)
            self.assertEqual(d['tokens']['input_uncached'],160)

    def pi(self, *entries, name="pi.jsonl", start=0, **header):
        """A pi session from (second, entry) pairs."""
        def at(second):
            return f"2026-12-27T10:{second // 60:02}:{second % 60:02}.000Z"

        rows = [dict(dict(type="session", version=3, id="pi-id", cwd="/x"),
                     timestamp=at(start), **header)]
        for n, (second, entry) in enumerate(entries):
            rows.append(dict(dict(type="message", id=f"e{n}", parentId=f"e{n - 1}" if n else None),
                             timestamp=at(second), **entry))
        return self.file(rows, name)

    def pi_usage(self, output=20, reasoning=5, cost=0, **kw):
        u = dict(dict(input=10, output=output, cacheRead=60, cacheWrite=0, reasoning=reasoning), **kw)
        total = u["input"] + u["output"] + u["cacheRead"] + u["cacheWrite"]
        return dict(u, totalTokens=total, cost=dict(total=cost, totalFromProvider=False))

    def pi_user(self, text):
        return dict(message=dict(role="user", content=[dict(type="text", text=text)]))

    def pi_reply(self, *tools, stop=None, usage=None, text="private", **kw):
        content = [dict(type="text", text=text)] if text else []
        content += [dict(type="toolCall", id=t, name=t.split(":")[0]) for t in tools]
        return dict(message=dict(dict(
            role="assistant", content=content, provider="local-llm", model="qwen3.8-27b",
            thinkingLevel="medium", usage=self.pi_usage() if usage is None else usage,
            stopReason=stop or ("toolUse" if tools else "stop")), **kw))

    def pi_result(self, call, **kw):
        return dict(message=dict(role="toolResult", toolCallId=call, content=[], **kw))

    def test_pi(self):
        f = self.pi(
            (0, self.pi_user("[BENCHMARK_START] private")),
            (5, self.pi_reply("bash:1")), (8, self.pi_result("bash:1")),
            (10, self.pi_reply()), (60, self.pi_user("[BENCHMARK_REPORT]")),
            (65, self.pi_reply("bash:2")))
        d = self.measure(f)
        self.assertEqual(d["harness"], "pi")
        self.assertEqual(list(d["tokens"].values()), [20, 120, 0, 140, 30, 10, 40, 180])
        self.assertEqual((d["model"], d["reasoning_effort"]), ("qwen3.8-27b", "medium"))
        self.assertEqual(d["timing"]["active_seconds"], 10)
        self.assertEqual(d["timing"]["tool_seconds"], 3)
        self.assertEqual(d["activity"]["tool_calls"], 1)
        self.assertEqual(d["accounting"]["status"], "complete")
        self.assertEqual(d["accounting"]["warnings"], ["reference_pricing"])
        self.assertAlmostEqual(d["cost"]["benchmark_estimate"], (20 * .15 + 120 * .0375 + 40 * 1.875) / 1e6, 12)
        self.assertIsNone(d["cost"]["harness_reported"])
        self.assertNotIn("private", json.dumps(d))

    def test_pi_discovery(self):
        f = self.pi((0, self.pi_user("go")), (5, self.pi_reply()), (9, self.pi_user("[BENCHMARK_REPORT]")),
                    name="elsewhere.jsonl")
        home = self.tmp / "home"
        (home / "sessions/--x--").mkdir(parents=True)
        (home / "sessions/--x--/a.jsonl").write_bytes(f.read_bytes())
        clean = {k: v for k, v in os.environ.items() if not k.endswith(("_SESSION_ID", "_THREAD_ID"))}
        home, lost = str(home), str(self.tmp / "none")
        for env, args in [
            (dict(PI_CODING_AGENT_DIR=home), ["--harness", "pi", "--session", "pi-id"]),
            (dict(PI_CODING_AGENT_DIR=home), ["--harness", "pi", "--cwd", "/x"]),
            (dict(PI_CODING_AGENT_SESSION_DIR=home + "/sessions"), ["--harness", "pi", "--cwd", "/x"]),
            (dict(PI_CODING_AGENT_DIR=home, PI_SESSION_ID="pi-id"), ["--auto"]),
            (dict(PI_CODING_AGENT_DIR=lost, PI_SESSION_ID="pi-id", PI_SESSION_FILE=str(f)), ["--auto"]),
        ]:
            with self.subTest(args, env=env), mock.patch.dict(os.environ, {**clean, **env}, clear=True):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(run(args)["headline"]["value"], 20)

    def test_pi_paid_models(self):
        writes = dict(cacheWrite=100, cacheWrite1h=40)
        opus = dict(provider="anthropic", model="claude-opus-5-6")
        for kw, usage, model, cost in [
            (opus, writes, "claude-opus-5-6", (10 * 4 + 60 * .2 + 60 * 5 + 40 * 8 + 20 * 20) / 1e6),
            (dict(opus, responseModel="claude-opus-5-6-20261223"), {}, "claude-opus-5-6",
             (10 * 4 + 60 * .2 + 20 * 20) / 1e6),
            (dict(opus, responseModel="claude-opus-4-8"), {}, "claude-opus-4-8",
             (10 * 5 + 60 * .5 + 20 * 25) / 1e6),
            (dict(provider="openai-codex", model="gpt-5.4"), {}, "gpt-5.4",
             (10 * 2.5 + 60 * .25 + 20 * 15) / 1e6),
            # A paid host is not given another host's price.
            (dict(provider="someone"), {}, "qwen3.8-27b", None),
        ]:
            with self.subTest(kw):
                f = self.pi((0, self.pi_user("go")),
                            (5, self.pi_reply(usage=self.pi_usage(cost=.5, **usage), **kw)))
                d = self.measure(f, "--through-session-end")
                self.assertEqual(d["model"], model)
                self.assertEqual(d["cost"]["harness_reported"], .5)
                self.assertIsNone(d["cost"]["provider_reported"])
                if cost is None:
                    self.assertIsNone(d["cost"]["api_equivalent"])
                else:
                    self.assertAlmostEqual(d["cost"]["api_equivalent"], cost, 12)

    def test_pi_unreported_counters(self):
        think = [dict(type="thinking", thinking="private"), dict(type="text", text="private")]
        for usage, output, reasoning, status in [
            (self.pi_usage(reasoning=0), 20, None, "complete"),
            (self.pi_usage(0, 0, input=0, cacheRead=0), None, None, "unavailable"),
        ]:
            f = self.pi((0, self.pi_user("go")), (5, self.pi_reply(usage=usage, content=think)))
            d = self.measure(f, "--through-session-end")
            self.assertEqual(d["tokens"]["output_total"], output)
            self.assertEqual(d["tokens"]["output_reasoning"], reasoning)
            self.assertEqual(d["accounting"]["status"], status)

    def test_pi_errors(self):
        none = self.pi_usage(0, 0, input=0, cacheRead=0)
        refused = self.pi_reply(stop="error", usage=none, text=None)
        begin = [(0, self.pi_user("go")), (5, self.pi_reply("bash:1")), (6, self.pi_result("bash:1"))]
        for name, rest, active, status in [
            ("retried", [(7, refused), (20, self.pi_reply())], 20, "complete"),
            ("usage limit", [(7, refused), (100, self.pi_user("continue")), (110, self.pi_reply())], 17, "complete"),
            ("interrupted", [(7, self.pi_reply(stop="aborted")), (100, self.pi_user("continue")),
                             (110, self.pi_reply())], 17, "partial"),
        ]:
            with self.subTest(name):
                d = self.measure(self.pi(*begin, *rest), "--through-session-end")
                self.assertEqual(d["timing"]["active_seconds"], active)
                self.assertEqual(d["accounting"]["status"], status)
                self.assertEqual(d["activity"]["manual_continuations"], int(active == 17))

    def test_pi_summaries_and_warming(self):
        def compaction(**kw):
            return dict(type="compaction", summary="[BENCHMARK_REPORT]", **kw)

        usage = self.pi_usage(7, 0)
        chosen = dict(type="model_change", provider="local-llm", modelId="qwen3.8-27b")
        warm = dict(type="usage", kind="cache_warm", provider="local-llm", model="qwen3.8-27b",
                    usage=self.pi_usage(1, 0, input=0))
        begin = [(0, chosen), (0, self.pi_user("[BENCHMARK_START] go")), (5, self.pi_reply("bash:1")), (6, self.pi_result("bash:1"))]
        for name, rest, output, active, status in [
            ("while working", [(20, compaction(usage=usage)), (30, self.pi_reply())], 47, 30, "complete"),
            ("overflow", [(7, self.pi_reply(stop="length")), (20, compaction(usage=usage)),
                          (30, self.pi_reply())], 67, 30, "complete"),
            ("when done", [(30, self.pi_reply()), (50, compaction(usage=usage))], 47, 30, "complete"),
            ("warming", [(10, warm), (30, self.pi_reply()), (300, warm)], 42, 30, "complete"),
            ("branch", [(30, self.pi_reply()), (50, dict(type="branch_summary", usage=usage)),
                        (60, self.pi_user("other")), (70, self.pi_reply())], 67, 40, "complete"),
            ("unknown usage", [(20, compaction()), (30, self.pi_reply())], 40, 30, "partial"),
        ]:
            with self.subTest(name):
                d = self.measure(self.pi(*begin, *rest), "--through-session-end")
                self.assertEqual(d["headline"]["value"], output)
                self.assertEqual(d["timing"]["active_seconds"], active)
                self.assertEqual(d["accounting"]["status"], status, d["accounting"]["warnings"])
                if status == "complete":
                    self.assertEqual(d["model"], "qwen3.8-27b")
                    self.assertTrue(d["cost"]["complete"])

    def test_pi_extensions(self):
        def case(*rest):
            return self.measure(self.pi((0, self.pi_user("go")), *rest), "--through-session-end")

        custom = dict(type="custom_message", content="[BENCHMARK_REPORT]")
        d = case((10, self.pi_reply()), (100, custom), (105, self.pi_reply()), (110, custom))
        self.assertEqual(d["timing"]["active_seconds"], 15)
        self.assertEqual(d["activity"]["other_followups"], 0)
        for kw, value, warning in [({}, 40, "missing_agent_records"),
                                   (dict(usage=self.pi_usage(100)), 140, "aggregate_only")]:
            d = case((5, self.pi_reply("subagent:1")), (50, self.pi_result("subagent:1", **kw)), (60, self.pi_reply()))
            self.assertEqual(d["headline"]["value"], value)
            self.assertEqual(d["accounting"]["status"], "partial")
            self.assertEqual({"missing_agent_records", "aggregate_only"} & set(d["accounting"]["warnings"]), {warning})

    def test_pi_fork(self):
        entries = [(0, self.pi_user("go")), (5, self.pi_reply()), (100, self.pi_user("more")), (110, self.pi_reply())]
        f = self.pi(*entries, start=50, parentSession="/x/a.jsonl")
        self.assertIn("uncertain_start", self.measure(f, "--through-session-end")["accounting"]["warnings"])
        d = self.measure(f, "--start-id", "e2", "--through-session-end")
        self.assertEqual((d["headline"]["value"], d["accounting"]["status"]), (20, "complete"))
        # A new session can name its parent without copying anything.
        d = self.measure(self.pi(*entries[:2], parentSession="/x/a.jsonl"), "--through-session-end")
        self.assertEqual(d["accounting"]["status"], "complete")
