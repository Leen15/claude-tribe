import contextlib
import io
import json
import os
import unittest

from helpers import TempHome, WORKER2

from tribe import sync


def run_sync(cfg, args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = sync.cmd_sync(cfg, args)
    return rc, out.getvalue()


class SyncTest(TempHome):
    def setUp(self):
        super().setUp()
        self.main, self.work = self.make_profiles()
        with open(os.path.join(self.main, ".claude.json"), "w") as f:
            json.dump({"oauthAccount": {"emailAddress": "main@example.com"},
                       "mcpServers": {"srv-a": {"type": "http", "url": "https://a.example"}},
                       "projects": {"/p/one": {"hasTrustDialogAccepted": True, "disabledMcpServers": ["x"],
                                               "mcpServers": {"proj-srv": {"command": "c"}}},
                                    "/p/two": {"hasTrustDialogAccepted": False}}}, f)
        with open(os.path.join(self.work, ".claude.json"), "w") as f:
            json.dump({"oauthAccount": {"emailAddress": "worker@example.com"},
                       "mcpServers": {"own": {"command": "o"}}}, f)

    def settings(self, d):
        return json.load(open(os.path.join(d, "settings.json")))

    def test_profile_only_keys_preserved(self):
        rc, _ = run_sync(self.cfg(), ["worker1"])
        self.assertEqual(rc, 0)
        s = self.settings(self.work)
        # profile-only keys survive
        self.assertIs(s["inputNeededNotifEnabled"], True)
        self.assertEqual(s["profileOnlyNested"], {"a": 1})
        self.assertEqual(s["env"]["WORKER_ONLY_VAR"], "w")
        # remoteControlAtStartup keeps the worker's own value
        self.assertIs(s["remoteControlAtStartup"], True)
        # source keys mirrored
        self.assertEqual(s["permissions"], {"defaultMode": "bypassPermissions"})
        self.assertEqual(s["env"]["SHARED_VAR"], "1")
        self.assertEqual(s["theme"], "dark")
        # managed keys
        self.assertEqual(s["enabledPlugins"], {"handoff@example-marketplace": True})  # no other worker
        self.assertEqual(s["statusLine"]["command"], f"{self.home}/bin/tribe statusline")
        self.assertNotIn("UserPromptSubmit", s["hooks"])  # primary's quota hook dropped
        self.assertIn("Stop", s["hooks"])
        self.assertNotIn("CLAUDE_DELEGATE_BIN", s["env"])  # never inherit a target (could be itself)

    def test_remote_control_default_false(self):
        os.unlink(os.path.join(self.work, "settings.json"))
        run_sync(self.cfg(), ["worker1"])
        self.assertIs(self.settings(self.work)["remoteControlAtStartup"], False)

    def test_idempotent_and_dry_run(self):
        run_sync(self.cfg(), [])
        before = open(os.path.join(self.work, "settings.json")).read()
        rc, out = run_sync(self.cfg(), ["--dry-run"])
        self.assertEqual(rc, 0)
        self.assertNotIn("would write", out)
        self.assertNotIn("would merge", out)
        self.assertEqual(before, open(os.path.join(self.work, "settings.json")).read())

    def test_dry_run_writes_nothing(self):
        snap = {p: open(p).read() for p in (os.path.join(self.work, "settings.json"),
                                            os.path.join(self.work, ".claude.json"))}
        rc, out = run_sync(self.cfg(), ["--dry-run"])
        self.assertIn("would write", out)
        for p, c in snap.items():
            self.assertEqual(open(p).read(), c)
        self.assertFalse(os.path.lexists(os.path.join(self.work, "CLAUDE.md")))

    def test_links(self):
        os.makedirs(os.path.join(self.work, "handoff"))  # real dir: skipped, never replaced
        rc, out = run_sync(self.cfg(), ["worker1"])
        self.assertEqual(os.readlink(os.path.join(self.work, "CLAUDE.md")), os.path.join(self.main, "CLAUDE.md"))
        self.assertFalse(os.path.islink(os.path.join(self.work, "handoff")))
        self.assertIn("skip (real file/dir exists", out)
        self.assertTrue(os.path.islink(os.path.join(self.work, "skills", "skill-a")))
        self.assertFalse(os.path.lexists(os.path.join(self.work, "skills", "synced")))
        self.assertTrue(os.path.islink(os.path.join(self.work, "projects")))

    def test_claude_json_merge_keeps_login_and_never_prints_values(self):
        rc, out = run_sync(self.cfg(), ["worker1"])
        d = json.load(open(os.path.join(self.work, ".claude.json")))
        self.assertEqual(d["oauthAccount"]["emailAddress"], "worker@example.com")
        self.assertEqual(set(d["mcpServers"]), {"own", "srv-a"})
        self.assertEqual(d["projects"]["/p/one"]["mcpServers"], {"proj-srv": {"command": "c"}})
        self.assertTrue(d["projects"]["/p/one"]["hasTrustDialogAccepted"])
        self.assertNotIn("/p/two", d["projects"])
        self.assertTrue(d["hasCompletedOnboarding"])
        self.assertNotIn("https://a.example", out)
        self.assertNotIn("example.com", out)
        self.assertEqual(os.stat(os.path.join(self.work, ".claude.json")).st_mode & 0o777, 0o600)  # private: may hold MCP secrets

    def test_primary_delegate_default(self):
        run_sync(self.cfg(), [])
        s = self.settings(self.main)
        self.assertEqual(s["env"]["CLAUDE_DELEGATE_BIN"], f"{self.home}/bin/claude-worker1")
        self.assertIn("UserPromptSubmit", s["hooks"])  # primary otherwise untouched


class SyncTwoWorkersTest(TempHome):
    extra = WORKER2

    def test_delegate_plugin_and_target(self):
        main, work = self.make_profiles()
        run_sync(self.cfg(), [])
        s1 = json.load(open(os.path.join(work, "settings.json")))
        self.assertTrue(s1["enabledPlugins"]["claude-delegate@example-marketplace"])
        self.assertEqual(s1["env"]["CLAUDE_DELEGATE_BIN"], f"{self.home}/bin/claude-worker2")
        s2 = json.load(open(os.path.join(self.home, ".claude-work2", "settings.json")))
        self.assertEqual(s2["env"]["CLAUDE_DELEGATE_BIN"], f"{self.home}/bin/claude-worker1")
        self.assertIs(s2["remoteControlAtStartup"], False)


if __name__ == "__main__":
    unittest.main()
