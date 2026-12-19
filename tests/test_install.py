import contextlib
import io
import json
import os
import shutil
import unittest

from helpers import TempHome, fixture

from tribe import install, zed
from tribe.config import TRIBE_EXE


def run(cfg, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = install.cmd_install(cfg, list(args))
    return rc, out.getvalue()


class InstallTest(TempHome):
    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.home, "bin")
        os.makedirs(self.bin)
        self.make_profiles()
        zdir = os.path.join(self.home, ".config", "zed")
        os.makedirs(zdir)
        with open(os.path.join(zdir, "settings.json"), "w") as f:
            json.dump({"theme": "x", "agent_servers": {
                "Other Agent": {"type": "custom", "command": "/bin/other"},
                "Claude Agent (Worker 1)": {"type": "custom", "command": "/old", "default_config_options": {"m": "o"}}}}, f)
        with open(os.path.join(zdir, "keymap.json"), "w") as f:
            json.dump([{"context": "Workspace", "bindings": {"ctrl-x": "foo::Bar"}}], f)

    def links(self):
        return sorted(n for n in os.listdir(self.bin) if os.path.islink(os.path.join(self.bin, n)))

    def test_install_check_idempotent(self):
        rc, out = run(self.cfg())
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.links(), ["claude-main", "claude-main-acp", "claude-work", "claude-worker1",
                                        "claude-worker1-acp", "tribe", "tribe-codexbar", "zed-agent"])
        for n in self.links():
            self.assertEqual(os.path.realpath(os.path.join(self.bin, n)), TRIBE_EXE)
        rc, out = run(self.cfg(), "--check")
        self.assertEqual((rc, out.strip()), (0, "tribe install --check: no drift"))
        self.assertTrue(os.path.exists(os.path.join(self.home, "Library", "LaunchAgents",
                                                    "dev.claude-tribe.usage.plist")))
        self.assertTrue(os.path.exists(os.path.join(self.home, "swiftbar", "tribe-worker1.1m.py")))
        self.assertTrue(os.path.exists(os.path.join(self.home, "codexbar", "tribe-worker1.js")))
        self.assertFalse(os.path.exists(os.path.join(self.home, "codexbar", "tribe-main.js")))

    def test_refuses_foreign_files(self):
        foreign_file = os.path.join(self.bin, "claude-work")
        with open(foreign_file, "w") as f:
            f.write("#!/bin/sh\necho legacy\n")
        os.symlink("/usr/bin/true", os.path.join(self.bin, "claude-worker1"))
        rc, out = run(self.cfg())
        self.assertEqual(rc, 1)
        self.assertIn("conflict:", out)
        self.assertEqual(open(foreign_file).read(), "#!/bin/sh\necho legacy\n")
        self.assertEqual(os.readlink(os.path.join(self.bin, "claude-worker1")), "/usr/bin/true")
        # --force-name moves aside (never deletes), only for that name
        rc, out = run(self.cfg(), "--force-name", "claude-work")
        self.assertEqual(rc, 1)  # claude-worker1 still conflicts
        self.assertTrue(os.path.islink(foreign_file))
        self.assertEqual(open(foreign_file + ".pre-tribe").read(), "#!/bin/sh\necho legacy\n")

    def test_foreign_integration_file_not_overwritten(self):
        os.makedirs(os.path.join(self.home, "swiftbar"))
        p = os.path.join(self.home, "swiftbar", "tribe-worker1.1m.py")
        with open(p, "w") as f:
            f.write("user's own plugin\n")
        rc, out = run(self.cfg(), "--only", "swiftbar")
        self.assertEqual(rc, 1)
        self.assertEqual(open(p).read(), "user's own plugin\n")

    def test_prunes_only_tribe_links(self):
        run(self.cfg())
        stale = os.path.join(self.bin, "claude-gone")
        os.symlink(TRIBE_EXE, stale)
        other = os.path.join(self.bin, "claude-other")
        os.symlink("/usr/bin/true", other)
        regular = os.path.join(self.bin, "claude-regular")
        open(regular, "w").close()
        rc, out = run(self.cfg())
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.lexists(stale))
        self.assertTrue(os.path.islink(other))
        self.assertTrue(os.path.exists(regular))

    def test_uninstall_links_only_tribe(self):
        run(self.cfg())
        other = os.path.join(self.bin, "claude-other")
        os.symlink("/usr/bin/true", other)
        rc, out = run(self.cfg(), "--uninstall", "--only", "links")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.links(), ["claude-other"])

    def test_dry_run_changes_nothing(self):
        rc, out = run(self.cfg(), "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("would link", out)
        self.assertEqual(self.links(), [])

    def test_zed_merge_preserves_foreign_keys(self):
        rc, out = run(self.cfg(), "--only", "zed")
        self.assertEqual(rc, 0, out)
        s = json.load(open(os.path.join(self.home, ".config", "zed", "settings.json")))
        self.assertEqual(s["theme"], "x")
        self.assertEqual(s["agent_servers"]["Other Agent"], {"type": "custom", "command": "/bin/other"})
        w = s["agent_servers"]["Claude Agent (Worker 1)"]
        self.assertEqual(w["command"], f"{self.home}/bin/claude-worker1-acp")
        self.assertEqual(w["default_config_options"], {"m": "o"})  # user's per-agent options kept
        k = json.load(open(os.path.join(self.home, ".config", "zed", "keymap.json")))
        self.assertEqual(k[0]["bindings"]["ctrl-x"], "foo::Bar")
        self.assertEqual(k[0]["bindings"]["ctrl-alt-2"], [zed.ACTION, {"agent": "Claude Agent (Worker 1)"}])
        backups = [n for n in os.listdir(os.path.join(self.home, ".config", "zed")) if ".tribe-backup-" in n]
        self.assertEqual(len(backups), 2)
        # uninstall removes only tribe-owned entries
        rc, out = run(self.cfg(), "--uninstall", "--only", "zed")
        s = json.load(open(os.path.join(self.home, ".config", "zed", "settings.json")))
        self.assertEqual(set(s["agent_servers"]), {"Other Agent"})
        k = json.load(open(os.path.join(self.home, ".config", "zed", "keymap.json")))
        self.assertEqual(k[0]["bindings"], {"ctrl-x": "foo::Bar"})

    def test_zed_with_comments_is_not_rewritten(self):
        p = os.path.join(self.home, ".config", "zed", "settings.json")
        shutil.copy(fixture("zed_settings_comments.json"), p)
        before = open(p).read()
        rc, out = run(self.cfg(), "--only", "zed")
        self.assertEqual(rc, 1)
        self.assertIn("merge by hand", out)
        self.assertEqual(open(p).read(), before)

    def test_quota_hook(self):
        rc, out = run(self.cfg(), "--only", "quota_line")
        self.assertEqual(rc, 0, out)
        s = json.load(open(os.path.join(self.home, ".claude-main", "settings.json")))
        cmds = [h["command"] for e in s["hooks"]["UserPromptSubmit"] for h in e["hooks"]]
        self.assertIn(f"{self.home}/bin/tribe quota-line", cmds)
        self.assertIn("~/.local/bin/claude-quota-line", cmds)  # legacy hook untouched
        self.assertIn("legacy quota-line hook", out)
        self.assertEqual(s["hooks"]["Stop"][0]["hooks"][0]["command"], "echo stop")
        run(self.cfg(), "--uninstall", "--only", "quota_line")
        s = json.load(open(os.path.join(self.home, ".claude-main", "settings.json")))
        cmds = [h["command"] for e in s["hooks"]["UserPromptSubmit"] for h in e["hooks"]]
        self.assertEqual(cmds, ["~/.local/bin/claude-quota-line"])


class KeybindingTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(zed.parse_keybinding("ctrl-alt-2"), (19, ["control down", "option down"]))
        self.assertEqual(zed.parse_keybinding("cmd-shift-k"), (40, ["command down", "shift down"]))
        with self.assertRaises(ValueError):
            zed.parse_keybinding("hyper-2")


if __name__ == "__main__":
    unittest.main()
