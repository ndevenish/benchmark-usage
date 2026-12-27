import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from benchmark_usage import stash


class TestStash(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(os.path.realpath(tmp.name))
        config = self.home / ".config/benchmark-usage/stash-paths"
        config.parent.mkdir(parents=True)
        self.config = config
        for patch in (
            mock.patch.dict(os.environ, HOME=str(self.home)),
            mock.patch.multiple(stash, HOME=self.home, PATHS=config,
                                IMAGE=self.home / "image", mounted=lambda: False),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.game = self.home / "GTP"
        (self.game / "empty").mkdir(parents=True)
        (self.game / "code").write_text("code")
        (self.game / "code").chmod(0o754)
        (self.game / "broken").symlink_to("/nope")

    def check(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            return stash.check(), out.getvalue()

    def test_check(self):
        self.config.write_text("# mine\n~/G*\n~/GTP/code\n~/missing\n")
        self.assertEqual(self.check(), (1, f"readable: {self.game}\n"))
        stash.remove(self.game)
        self.assertEqual(self.check()[0], 0)

    def test_refusals(self):
        (self.home / "link").symlink_to("/etc")
        for entry in ("~", "/etc/hosts", "~/.config", "~/link", "relative"):
            with self.subTest(entry), self.assertRaises(stash.Problem):
                self.config.write_text(entry)
                self.check()

    def test_copy_is_compared(self):
        copy = self.home / "copy"
        stash.copy(self.game, copy)
        self.assertEqual(stash.snapshot(copy), stash.snapshot(self.game))
        (copy / "code").chmod(0o644)
        self.assertNotEqual(stash.snapshot(copy), stash.snapshot(self.game))


if __name__ == "__main__":
    unittest.main()
