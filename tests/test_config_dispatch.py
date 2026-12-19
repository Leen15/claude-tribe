import contextlib
import io
import os
import unittest

from helpers import TempHome, config

from tribe import cli


class ConfigTest(TempHome):
    def test_defaults(self):
        cfg = self.cfg()
        self.assertEqual(cfg.primary.alias, "main")
        w = cfg.get("worker1")
        self.assertTrue(w.on("statusline") and w.on("tap"))  # worker defaults
        self.assertFalse(cfg.primary.on("tap"))
        self.assertEqual(w.sync_share, ["CLAUDE.md", "handoff", "skills", "projects"])
        self.assertEqual(cfg.port, 47821)
        self.assertEqual(cfg.ttl, 300)

    def _bad(self, data, msg):
        with self.assertRaisesRegex(config.ConfigError, msg):
            config.parse(data)

    def test_validation(self):
        acc = lambda alias, role, d: {"alias": alias, "role": role, "config_dir": d}  # noqa: E731
        self._bad({"account": [acc("a", "primary", "/x"), acc("a", "worker", "/y")]}, "duplicate alias")
        self._bad({"account": [acc("a", "worker", "/x")]}, "exactly one")
        self._bad({"account": [acc("a", "primary", "/x"), acc("b", "primary", "/y")]}, "exactly one")
        self._bad({"account": [acc("a", "primary", "/x"), acc("b", "worker", "/x")]}, "config_dir")
        self._bad({"account": [acc("A", "primary", "/x")]}, "alias must match")
        self._bad({"account": [acc("a", "primary", "/x"), {**acc("b", "worker", "/y"), "bin": "claude-a"}]},
                  "collides")
        self._bad({"account": []}, "at least one")

    def test_find_loose_label(self):
        cfg = self.cfg()
        self.assertEqual(cfg.find("worker1").alias, "worker1")
        self.assertEqual(cfg.find("Worker 1").alias, "worker1")
        self.assertEqual(cfg.find("worker-1").alias, "worker1")  # legacy `zed-agent -a` style
        self.assertIsNone(cfg.find("nope"))


class DispatchTest(TempHome):
    def r(self, argv0, args=()):
        return cli.resolve(argv0, list(args), self.cfg)

    def test_forms(self):
        self.assertEqual(self.r("/x/tribe", ["usage", "--json"]), ("usage", ["--json"]))
        self.assertEqual(self.r("/x/tribe"), ("help", []))
        self.assertEqual(self.r("/x/claude-worker1", ["-p", "hi"]), ("run", ["worker1", "-p", "hi"]))
        self.assertEqual(self.r("/x/claude-main"), ("run", ["main"]))
        self.assertEqual(self.r("/x/claude-worker1-acp"), ("acp", ["worker1"]))
        self.assertEqual(self.r("/x/claude-work", ["--version"]), ("run", ["worker1", "--version"]))
        self.assertEqual(self.r("/x/zed-agent", ["-s", "msg"]), ("zed-thread", ["-s", "msg"]))
        self.assertEqual(self.r("/x/tribe-tap", ["--x"]), ("tap", ["--x"]))
        self.assertEqual(self.r("/x/tribe-codexbar", ["--list", "--json"]),
                         ("usage", ["--codexbar", "--list", "--json"]))
        with self.assertRaises(config.ConfigError):
            self.r("/x/claude-nobody")

    def test_main_unknown_alias_exit_2(self):
        self.assertEqual(cli.main(["/x/tribe", "run", "nobody"]), 2)

    def test_argv0_env_is_consumed(self):
        os.environ["TRIBE_ARGV0"] = "/x/tribe"
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["/x/tribe", "--version"])
        self.assertNotIn("TRIBE_ARGV0", os.environ)


if __name__ == "__main__":
    unittest.main()
