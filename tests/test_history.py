import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from benchmark_usage import history, stash

HERE = Path(__file__).resolve().parent.parent

# Stands in for Claude Code: notes its arguments and logs one request.
AGENT = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
if sys.argv[1:] == ["--version"]:
    sys.exit(print("1.0"))
log = Path(os.environ["CLAUDE_CONFIG_DIR"], "projects/-work/s1.jsonl")
log.parent.mkdir(parents=True, exist_ok=True)
n = len(log.read_text().splitlines()) if log.exists() else 0
common = dict(sessionId="s1", cwd=os.getcwd(), version="1.0")
rows = [
    dict(common, type="user", uuid=f"u{n}", timestamp=f"2026-06-01T00:{n:02}:00Z",
         message=dict(role="user", content="continue" if n else "[BENCHMARK_START] go")),
    dict(common, type="assistant", uuid=f"a{n}", requestId=f"r{n}", timestamp=f"2026-06-01T00:{n:02}:30Z",
         message=dict(id=f"m{n}", role="assistant", model="claude-opus-5-6", stop_reason="end_turn",
                      content=[dict(type="text", text="done")],
                      usage=dict(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                                 cache_creation_input_tokens=0))),
]
with log.open("a") as f:
    for row in rows:
        f.write(json.dumps(row) + "\\n")
with open(os.environ["AGENT_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
"""


class Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(os.path.realpath(tmp.name))
        self.config = self.home / "stash-paths"
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("CLAUDE", "CODEX", "PI_", "XDG_", "OPENCODE", "BENCHMARK"))}
        env["HOME"] = str(self.home)
        for patch in (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.multiple(stash, HOME=self.home, PATHS=self.config),
        ):
            patch.start()
            self.addCleanup(patch.stop)


class TestImport(Home):
    def write(self, path, text):
        path = self.home / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run_import(self, *names):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.argv", ["benchmark-import", *names]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = history.main()
        return code, out.getvalue(), err.getvalue()

    def test_claude(self):
        folder = "projects/" + str(self.home / "runs/a/work").replace("/", "-").replace("_", "-")
        source = self.write(f"runs/a/config/{folder}/s.jsonl", "1\n")
        os.utime(source, (1e9, 1e9))
        self.write(f"runs/a/config/{folder}/s/subagents/x.jsonl", "x\n")
        self.write("runs/a/config/file-history/s/f@v1", "old")
        self.write("runs/a/config/.credentials.json", "secret")
        goal = self.home / ".claude" / folder / "s.jsonl"

        code, out, err = self.run_import("a")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("3 file(s) copied", out)
        self.assertEqual((goal.read_text(), goal.stat().st_mtime), ("1\n", 1e9))
        self.assertTrue((goal.parent / "s/subagents/x.jsonl").exists())
        self.assertTrue((self.home / ".claude/file-history/s/f@v1").exists())
        self.assertFalse((self.home / ".claude/.credentials.json").exists())
        self.assertTrue(source.exists())
        self.assertIn("already up to date", self.run_import(str(self.home / "runs/a"))[1])

        source.write_text("1\n2\n")
        self.assertIn("1 file(s) copied", self.run_import("a")[1])
        self.assertEqual(goal.read_text(), "1\n2\n")
        # Continued in the normal history.
        goal.write_text("1\n2\n3\n")
        self.assertIn("already up to date", self.run_import("a")[1])
        self.assertEqual(goal.read_text(), "1\n2\n3\n")
        # Continued in both, so neither can replace the other.
        source.write_text("1\n2\nother\n")
        self.write("runs/a/config/file-history/s/f@v2", "new")
        code, out, err = self.run_import("a")
        self.assertEqual(code, 1)
        self.assertIn("something different", err)
        self.assertEqual(goal.read_text(), "1\n2\n3\n")
        self.assertFalse((self.home / ".claude/file-history/s/f@v2").exists())

    def test_visible_to_later_runs(self):
        prefix = str(self.home / "runs").replace("/", "-").replace("_", "-")
        self.write(f"runs/a/config/projects/{prefix}-a-work/s.jsonl", "1\n")
        self.config.write_text("~/.claude/file-history\n")
        self.assertIn(f"{self.home}/.claude/projects/{prefix}-*\n", self.run_import("a")[2])
        self.config.write_text(f"~/.claude/projects/{prefix}-*\n")
        self.assertEqual(self.run_import("a")[2], "")

    def test_others(self):
        for name, first, goal in (
            ("codex", "session_meta", ".codex/sessions/2026/s.jsonl"),
            ("pi", "session", ".pi/agent/sessions/2026/s.jsonl"),
        ):
            with self.subTest(name):
                self.write(f"runs/{name}/config/sessions/2026/s.jsonl", json.dumps(dict(type=first)) + "\n")
                self.assertEqual(self.run_import(name)[0], 0)
                self.assertTrue((self.home / goal).exists())
        (self.home / "runs/empty/config").mkdir(parents=True)
        for name in ("empty", "missing"):
            self.assertEqual(self.run_import(name)[0], 1)
        with mock.patch.dict(os.environ, CODEX_HOME=str(self.home / "runs/codex/config")):
            self.assertIn("the run itself", self.run_import("codex")[2])


class TestResume(Home):
    def test_resume(self):
        tools = self.home / "bin"
        tools.mkdir()
        for name, text in (("claude", AGENT), ("pbcopy", "#!/bin/sh\ncat > /dev/null\n")):
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)
        (tools / "benchmark-usage").symlink_to(HERE / "benchmark-usage")
        env = dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}", AGENT_LOG=str(self.home / "log"),
                   GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
        repo = self.home / "repo"
        repo.mkdir()
        (repo / "PROMPT.md").write_text("[BENCHMARK_START]\nMake a game\n")
        for args in (["init", "-q"], ["checkout", "-q", "-b", "main"], ["add", "."],
                     ["-c", "user.name=x", "-c", "user.email=x@example.org", "commit", "-qm", "x"]):
            subprocess.run(["git", *args], cwd=repo, env=env, check=True)

        def run(*args):
            return subprocess.run([str(HERE / "benchmark-run"), "--allow-leftovers", *args], env=env,
                                  cwd=self.home, capture_output=True, text=True)

        done = run("--repo", str(repo), "a", "--", "claude", "--model", "my model")
        self.assertEqual(done.returncode, 0, done.stderr)
        folder, = (self.home / "runs").iterdir()
        first = (folder / "usage.json").read_text()
        for args in ([folder.name], [str(folder), "--", "claude", "--effort", "low"]):
            done = run("--resume", *args)
            self.assertEqual(done.returncode, 0, done.stderr)
            if args == [folder.name]:
                self.assertIn(first, [p.read_text() for p in folder.glob("before-*.usage.json")])
        extra = ["--strict-mcp-config", "--no-chrome"]
        self.assertEqual([json.loads(x) for x in (self.home / "log").read_text().splitlines()], [
            ["--model", "my model", *extra],
            ["--model", "my model", *extra, "--continue"],
            ["--effort", "low", *extra, "--continue"],
        ])
        usage = json.loads((folder / "usage.json").read_text())
        self.assertEqual((json.loads(first)["headline"]["value"], usage["headline"]["value"]), (5, 15))
        self.assertEqual((folder / "run.txt").read_text().count("resumed: "), 2)

        folder.rename(folder.with_name("moved"))
        done = run("--resume", "moved")
        self.assertEqual(done.returncode, 1)
        self.assertIn("no single session", done.stderr)


if __name__ == "__main__":
    unittest.main()
