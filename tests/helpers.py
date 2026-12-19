"""Shared test helpers: temp HOME with synthetic profiles, config builder."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")
TRIBE = os.path.join(ROOT, "bin", "tribe")
sys.path.insert(0, ROOT)

from tribe import config  # noqa: E402

TOML = """
[tribe]
bin_dir = "{home}/bin"
cache_dir = "{home}/cache"
swiftbar = {{ plugin_dir = "{home}/swiftbar" }}
codexbar = {{ providers_dir = "{home}/codexbar" }}
claude_bin = "{home}/fake-claude"

[[account]]
alias = "main"
config_dir = "{home}/.claude-main"
role = "primary"
label = "Main"
  [account.zed]
  agent_name = "Claude Agent"
  keybinding = "ctrl-alt-1"
  [account.integrations]
  zed = true
  codexbar = true
  quota_line = true

[[account]]
alias = "worker1"
config_dir = "{home}/.claude-work"
role = "worker"
bin = "claude-work"
label = "Worker 1"
  [account.sync]
  plugins = ["handoff@example-marketplace"]
  [account.zed]
  agent_name = "Claude Agent (Worker 1)"
  keybinding = "ctrl-alt-2"
  [account.integrations]
  zed = true
  swiftbar = true
  codexbar = true
{extra}
"""

WORKER2 = """
[[account]]
alias = "worker2"
config_dir = "{home}/.claude-work2"
role = "worker"
"""


def fixture(name: str) -> str:
    return os.path.join(FIX, name)


class TempHome(unittest.TestCase):
    """Each test gets HOME=<tmp> with a config at <tmp>/accounts.toml."""

    extra = ""

    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="tribe-test-"))
        self._env = dict(os.environ)
        os.environ["HOME"] = self.home
        os.environ["TRIBE_NO_LAUNCHCTL"] = "1"
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        os.environ.pop("TRIBE_DELEGATED", None)
        os.environ.pop("TRIBE_ALLOW_PRIMARY", None)
        self.cfg_path = os.path.join(self.home, "accounts.toml")
        self.write_config(self.extra)
        os.environ["TRIBE_CONFIG"] = self.cfg_path
        fake = os.path.join(self.home, "fake-claude")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\necho fake-claude \"$@\"\n")
        os.chmod(fake, 0o755)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.home, ignore_errors=True)

    def write_config(self, extra=""):
        with open(self.cfg_path, "w") as f:
            f.write(TOML.format(home=self.home, extra=extra.format(home=self.home)))

    def cfg(self):
        return config.load(self.cfg_path)

    def make_profiles(self):
        main = os.path.join(self.home, ".claude-main")
        os.makedirs(os.path.join(main, "skills", "skill-a"))
        os.makedirs(os.path.join(main, "skills", "synced"))
        os.makedirs(os.path.join(main, "handoff"))
        os.makedirs(os.path.join(main, "projects"))
        with open(os.path.join(main, "CLAUDE.md"), "w") as f:
            f.write("# global\n")
        shutil.copy(fixture("primary_settings.json"), os.path.join(main, "settings.json"))
        work = os.path.join(self.home, ".claude-work")
        os.makedirs(work)
        shutil.copy(fixture("worker_settings.json"), os.path.join(work, "settings.json"))
        return main, work
