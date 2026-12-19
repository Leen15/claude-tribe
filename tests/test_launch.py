import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from helpers import TRIBE, TempHome, WORKER2, fixture

from tribe import fsutil, launch, snapshot


class GuardTest(TempHome):
    def check(self, target, args, **env):
        cfg = self.cfg()
        launch.check_guards(cfg, cfg.get(target), args, env)

    def test_self_delegation_refused(self):
        with self.assertRaisesRegex(launch.Refused, "self"):
            self.check("worker1", ["-p", "x"], CLAUDE_CONFIG_DIR=f"{self.home}/.claude-work")

    def test_self_detected_through_trailing_slash_and_tilde(self):
        with self.assertRaises(launch.Refused):
            self.check("worker1", ["--print", "x"], CLAUDE_CONFIG_DIR=f"{self.home}/.claude-work/")

    def test_primary_protected_from_worker(self):
        with self.assertRaisesRegex(launch.Refused, "primary"):
            self.check("main", ["-p", "x"], CLAUDE_CONFIG_DIR=f"{self.home}/.claude-work")
        self.check("main", ["-p", "x"], CLAUDE_CONFIG_DIR=f"{self.home}/.claude-work", TRIBE_ALLOW_PRIMARY="1")

    def test_no_chains(self):
        with self.assertRaisesRegex(launch.Refused, "delegated"):
            self.check("worker1", ["-p", "x"], CLAUDE_CONFIG_DIR=f"{self.home}/.claude-main", TRIBE_DELEGATED="1")

    def test_allowed_cases(self):
        self.check("worker1", ["-p", "x"], CLAUDE_CONFIG_DIR=f"{self.home}/.claude-main")  # primary -> worker
        self.check("worker1", ["--version"], CLAUDE_CONFIG_DIR=f"{self.home}/.claude-work")  # not headless
        self.check("main", ["-p", "x"])  # user's own shell (no caller profile)

    def test_run_cli_refuses_and_exports_delegated(self):
        env = dict(os.environ, CLAUDE_CONFIG_DIR=f"{self.home}/.claude-work")
        r = subprocess.run([TRIBE, "run", "worker1", "-p", "x"], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("self-delegation", r.stderr)
        env["CLAUDE_CONFIG_DIR"] = f"{self.home}/.claude-main"
        fake = os.path.join(self.home, "fake-claude")
        with open(fake, "w") as f:
            f.write('#!/bin/sh\necho "dir=$CLAUDE_CONFIG_DIR delegated=$TRIBE_DELEGATED args=$*"\n')
        r = subprocess.run([TRIBE, "run", "worker1", "-p", "x"], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), f"dir={self.home}/.claude-work delegated=1 args=-p x")

    def test_missing_binary_127(self):
        os.unlink(os.path.join(self.home, "fake-claude"))
        r = subprocess.run([TRIBE, "run", "worker1", "--version"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 127)


class AcpTest(TempHome):
    def test_newest_adapter_and_env(self):
        reg = os.path.join(self.home, "reg")
        for v in ("v_0.9.0", "v_0.10.1", "v_0.10.0"):
            os.makedirs(os.path.join(reg, v))
            p = os.path.join(reg, v, "claude-agent-acp")
            open(p, "w").close()
            os.chmod(p, 0o755)
        self.assertTrue(launch.newest_adapter(reg).endswith("v_0.10.1/claude-agent-acp"))
        cfg = self.cfg()
        env = launch.acp_env(cfg, cfg.get("worker1"), {}, "/real/claude")
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], f"{self.home}/.claude-work")
        self.assertEqual(env["TRIBE_REAL_EXECUTABLE"], "/real/claude")
        self.assertTrue(env["CLAUDE_CODE_EXECUTABLE"].endswith("bin/tribe-tap"))
        env = launch.acp_env(cfg, cfg.get("main"), {}, "/real/claude")  # tap off
        self.assertEqual(env["CLAUDE_CODE_EXECUTABLE"], "/real/claude")


class TapTest(TempHome):
    def setUp(self):
        super().setUp()
        self.real = os.path.join(self.home, "fake-stream")
        with open(self.real, "w") as f:
            f.write(f"#!{sys.executable}\nimport sys\n"
                    f"if '--output-format' in sys.argv: sys.stdout.write(open({fixture('rate_limit_stream.jsonl')!r}).read())\n"
                    "else: print('plain', *sys.argv[1:])\n")
        os.chmod(self.real, 0o755)
        self.out = os.path.join(self.home, "cache", "worker1", "ratelimit.json")
        self.env = dict(os.environ, TRIBE_REAL_EXECUTABLE=self.real, TRIBE_RATELIMIT_FILE=self.out)

    def test_stream_passthrough_and_snapshot(self):
        r = subprocess.run([TRIBE + "-tap", "-p", "--output-format", "stream-json"], env=self.env,
                           capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(fixture("rate_limit_stream.jsonl"), "rb") as f:
            self.assertEqual(r.stdout, f.read())  # byte-identical pass-through
        snap = json.load(open(self.out))
        self.assertEqual(snap["source"], "tap")
        self.assertEqual(snap["rate_limit_info"]["unifiedWindows"]["five_hour"]["utilization"], 0.42)
        ts, raw, src = snapshot.read(self.out)
        self.assertEqual(raw["five_hour"]["utilization"], 42.0)
        self.assertEqual(raw["seven_day"]["resets_at"], "2030-03-21T05:06:40+00:00")
        self.assertEqual(os.listdir(os.path.dirname(self.out)), ["ratelimit.json"])  # no tmp leftovers
        self.assertEqual(os.stat(os.path.dirname(self.out)).st_mode & 0o777, 0o700)

    def test_non_stream_is_plain_exec(self):
        r = subprocess.run([TRIBE + "-tap", "--version"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "plain --version")
        self.assertFalse(os.path.exists(self.out))

    def test_store_is_atomic_rename(self):
        line = open(fixture("rate_limit_stream.jsonl")).read().splitlines()[2]
        with mock.patch.object(fsutil.os, "replace", wraps=os.replace) as rep:
            self.assertTrue(snapshot.store_event_line(line, self.out))
        rep.assert_called_once()
        src, dst = rep.call_args[0]
        self.assertEqual(dst, self.out)
        self.assertEqual(os.path.dirname(src), os.path.dirname(self.out))

    def test_bad_lines_never_raise(self):
        for line in (b"{", b'{"type":"rate_limit_event"}', b"[]", b'{"type":"rate_limit_event","rate_limit_info":{}}'):
            self.assertFalse(snapshot.store_event_line(line, self.out))
        self.assertFalse(os.path.exists(self.out))

    def test_pump_splits_lines_across_chunks(self):
        r, w = os.pipe()
        data = open(fixture("rate_limit_stream.jsonl"), "rb").read()
        os.write(w, data)
        os.close(w)
        got, seen = [], []

        class Out:
            def write(self, b): got.append(b)
            def flush(self): pass
        launch.pump(r, Out(), seen.append)
        self.assertEqual(b"".join(got), data)
        self.assertEqual(len(seen), 1)


class TapRunTest(TempHome):
    extra = WORKER2

    def test_run_headless_stream_json_taps(self):
        real = os.path.join(self.home, "fake-claude")
        with open(real, "w") as f:
            f.write(f"#!/bin/sh\ncat {fixture('rate_limit_stream.jsonl')}\n")
        env = dict(os.environ, CLAUDE_CONFIG_DIR=f"{self.home}/.claude-main")
        r = subprocess.run([TRIBE, "run", "worker2", "-p", "x", "--output-format", "stream-json"],
                           env=env, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.home, "cache", "worker2", "ratelimit.json")))


if __name__ == "__main__":
    unittest.main()
