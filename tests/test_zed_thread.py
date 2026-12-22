import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from helpers import TRIBE, TempHome

from tribe import inbox, zed

FAKE = """#!{py}
import sys
print('ready', flush=True)
for line in sys.stdin:
    print('GOT ' + line, end='', flush=True)
print('EOF', flush=True)
"""
STREAM = ["--input-format", "stream-json", "--output-format", "stream-json", "--session-id=sid-1"]


class TapInboxTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="tt", dir="/tmp")  # short: socket paths are capped
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.real = os.path.join(self.dir, "fake")
        with open(self.real, "w") as f:
            f.write(FAKE.format(py=sys.executable))
        os.chmod(self.real, 0o755)
        self.box = os.path.join(self.dir, "1", "inbox")

    def tap(self, *args):
        env = dict(os.environ, TRIBE_REAL_EXECUTABLE=self.real,
                   TRIBE_RATELIMIT_FILE=os.path.join(self.dir, "1", "ratelimit.json"))
        p = subprocess.Popen([TRIBE + "-tap", *args], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdin.close(), p.stdout.close()))
        self.assertEqual(p.stdout.readline(), b"ready\n")
        return p

    def write(self, p, data):
        p.stdin.write(data)
        p.stdin.flush()

    def socket(self):
        found = zed.poll(lambda: inbox.new_sockets(self.box, 0), 5)
        self.assertEqual(len(found), 1)
        return found[0]

    def test_message_follows_setup_and_is_accepted_once(self):
        p = self.tap(*STREAM)
        path = self.socket()
        self.assertEqual(os.stat(self.box).st_mode & 0o777, 0o700)
        self.write(p, b'{"type":"control_request"}\n')
        reply = inbox.send(path, "/handoff è \"x\"\ny", "u1", 10)
        self.assertEqual(reply, {"ok": True, "session_id": "sid-1"})
        self.assertEqual(p.stdout.readline(), b'GOT {"type":"control_request"}\n')
        msg = json.loads(p.stdout.readline()[4:])
        self.assertEqual((msg["uuid"], msg["message"]["content"][0]["text"]), ("u1", "/handoff è \"x\"\ny"))
        self.assertFalse(inbox.send(path, "again", "u2", 2)["ok"])
        self.write(p, b'{"type":"user","n":2}\n')  # stdin keeps flowing
        self.assertEqual(p.stdout.readline(), b'GOT {"type":"user","n":2}\n')
        p.stdin.close()
        self.assertEqual(p.stdout.read(), b"EOF\n")
        self.assertEqual(p.wait(5), 0)
        self.assertEqual(os.listdir(self.box), [])

    def test_closed_by_first_prompt(self):
        p = self.tap(*STREAM)
        path = self.socket()
        self.write(p, b'{"type":"us')
        time.sleep(0.1)
        self.write(p, b'er"}\n')
        self.assertEqual(p.stdout.readline(), b'GOT {"type":"user"}\n')
        self.assertFalse(inbox.send(path, "x", "u1", 5)["ok"])

    def test_resumed_session_has_no_inbox(self):
        p = self.tap(*STREAM[:4], "--resume=sid-1")
        self.write(p, b'x\n')
        self.assertEqual(p.stdout.readline(), b"GOT x\n")
        self.assertFalse(os.path.exists(self.box))


class LockTest(unittest.TestCase):
    def state(self, *sessions):
        return zed.lock_state(plistlib.dumps({"IOConsoleUsers": list(sessions)}), 501)

    def test_lock_state(self):
        me = {"kCGSSessionUserIDKey": 501, "kCGSSessionOnConsoleKey": True}
        self.assertFalse(self.state(me))
        self.assertTrue(self.state({**me, "CGSSessionScreenIsLocked": True}))
        self.assertTrue(self.state({**me, "kCGSSessionOnConsoleKey": False}))
        self.assertTrue(self.state())

    def test_unreadable_is_locked_and_blocks_keys(self):
        with mock.patch.object(zed.subprocess, "run", side_effect=OSError), \
                mock.patch.object(zed, "osascript") as osa, redirect_stderr(io.StringIO()):
            self.assertTrue(zed.screen_locked())
            self.assertFalse(zed.send_key("key code 36"))
            osa.assert_not_called()


class ThreadTest(TempHome):
    """cmd_zed_thread with Zed, the keyboard and the inbox replaced."""

    def run_cmd(self, *args, locked=True, account="main", arrives=True, key_ok=True):
        cfg = self.cfg()
        self.keys, self.sent, self.urls = [], [], []

        def transcript(content, uid="z"):
            d = os.path.join(self.home, ".claude-main", "projects", "p")
            os.makedirs(d, exist_ok=True)
            if arrives:
                with open(os.path.join(d, "sid.jsonl"), "w") as f:
                    f.write('{"type":"x"}\n' + json.dumps(
                        {"type": "user", "uuid": uid, "message": {"content": content}}) + "\n")

        def send(path, text, uid, *_):
            self.sent.append(text)
            transcript(text, uid)
            return {"ok": True, "session_id": "sid"}

        def osa(line, *_, **__):
            if "key code" in line:
                self.keys.append(line)
                if "key code 36" in line and key_ok:
                    transcript([{"type": "text", "text": args[-1]}])
            return subprocess.CompletedProcess([], 0 if key_ok else 1, "", "denied")

        def sockets(directory, since):
            return ["/s"] if directory == inbox.inbox_dir(cfg.snapshot_path(account)) else []

        real_poll = zed.poll
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(zed, "screen_locked", return_value=locked), \
                mock.patch.object(zed, "osascript", osa), \
                mock.patch.object(zed, "window_script",
                                  return_value=subprocess.CompletedProcess([], 0, "win\n", "")), \
                mock.patch.object(zed.subprocess, "run", side_effect=lambda c, **k: (
                    self.urls.append(c[-1]), subprocess.CompletedProcess(c, 0))[1]), \
                mock.patch.object(zed.time, "sleep"), \
                mock.patch.object(zed, "poll", lambda fn, t: real_poll(fn, 0)), \
                mock.patch.object(inbox, "new_sockets", sockets), mock.patch.object(inbox, "send", send), \
                redirect_stdout(out), redirect_stderr(err):
            rc = zed.cmd_zed_thread(cfg, list(args))
        return rc, out.getvalue(), err.getvalue()

    def test_locked_uses_inbox_and_no_keys(self):
        rc, out, err = self.run_cmd("-a", "main", "-s", "hello")
        self.assertEqual((rc, self.keys, self.sent), (0, [], ["hello"]), err)
        self.assertIn("message submitted", out)
        self.assertEqual(self.urls[-1], "zed://agent")

    def test_locked_wrong_account_sends_nothing(self):
        rc, out, err = self.run_cmd("-a", "worker1", "-s", "hello")
        self.assertEqual((rc, self.keys, self.sent), (1, [], []))
        self.assertNotIn("message submitted", out)
        self.assertIn("'main', not 'worker1'", err)

    def test_not_arrived_is_an_error(self):
        for locked in (True, False):
            rc, out, err = self.run_cmd("-a", "main", "-s", "hello", locked=locked, arrives=False)
            self.assertEqual(rc, 1)
            self.assertNotIn("message submitted", out)
            self.assertIn("could NOT verify", err)

    def test_unlocked_uses_keys(self):
        rc, out, err = self.run_cmd("-a", "worker1", "-s", "ciao, test 1", locked=False)
        self.assertEqual((rc, len(self.keys), self.sent), (0, 2, []), err)
        self.assertIn("prompt=ciao", self.urls[-1])

    def test_unlocked_key_failure(self):
        rc, out, _ = self.run_cmd("-s", "hello", locked=False, key_ok=False)
        self.assertEqual(rc, 1)
        self.assertNotIn("message submitted", out)

    def test_command_rows(self):
        row = {"type": "user", "uuid": "a", "message": {"content": "<command-name>/handoff:handoff</command-name>"}}
        self.assertTrue(zed.is_message(row, "/handoff resume X", None))
        self.assertFalse(zed.is_message(row, "/off", None))
        self.assertFalse(zed.is_message(row, "handoff", None))


if __name__ == "__main__":
    unittest.main()
