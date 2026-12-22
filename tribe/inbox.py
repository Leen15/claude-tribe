"""First-message inbox: lets `zed-thread` hand a prompt to a thread Zed just opened, without
the keyboard (System Events keystrokes end up in the login window while the screen is locked).

The tap already sits between Zed's adapter and Claude Code, so it can write the message to
Claude's stdin as the host does. The channel is deliberately narrow: private to the OS user
(0700 directory), new sessions only, one message, closed by the first prompt or after TTL.
"""
from __future__ import annotations

import glob
import json
import os
import socket
import threading
import time

TTL = 30.0           # seconds a new session accepts a message
QUIET = 1.5          # Zed sets model and permission mode right after start: wait for silence
MAX_BYTES = 4_000_000


def inbox_dir(snapshot_file: str) -> str:
    return os.path.join(os.path.dirname(snapshot_file), "inbox")


def flag_value(args: list, name: str) -> str | None:
    for i, a in enumerate(args):
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
        if a == name and i + 1 < len(args):
            return args[i + 1]
    return None


def wants_inbox(args: list) -> bool:
    """Only new sessions driven over stdin; resumed ones keep an untouched stdin."""
    resumed = any(a in ("-r", "-c", "--continue") or a.split("=", 1)[0] == "--resume" for a in args)
    return flag_value(args, "--input-format") == "stream-json" and not resumed


def _line_type(line: bytes):
    try:
        d = json.loads(line)
        return d.get("type") if isinstance(d, dict) else None
    except ValueError:
        return None


class Inbox:
    """Tap side: forwards stdin to the child and can add one user message of its own."""

    def __init__(self, directory: str, child_stdin, session_id, ttl: float = TTL, quiet: float = QUIET):
        self.child, self.session_id, self.quiet = child_stdin, session_id, quiet
        self.deadline = time.monotonic() + ttl
        self.lock = threading.Lock()
        self.open = True
        self.pending = b""       # incomplete line already forwarded to the child
        self.last_input = None   # time of the last stdin data; None until the host speaks
        self.path = os.path.join(directory, f"{os.getpid()}.sock")
        self.sock = None
        try:
            os.makedirs(directory, mode=0o700, exist_ok=True)
            os.chmod(directory, 0o700)
            for p in glob.glob(os.path.join(directory, "*.sock")):
                if time.time() - os.lstat(p).st_mtime > 2 * ttl:  # left by a killed tap
                    os.unlink(p)
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(self.path)
            os.chmod(self.path, 0o600)
            s.listen(1)
            self.sock = s
        except OSError:
            self.open = False  # no inbox: the session itself must work anyway

    def start(self) -> None:
        threading.Thread(target=self._forward, daemon=True).start()
        if self.sock:
            threading.Thread(target=self._serve, daemon=True).start()

    def cleanup(self) -> None:
        self.open = False
        sock, self.sock = self.sock, None
        if sock:
            sock.close()
            try:
                os.unlink(self.path)
            except OSError:
                pass

    def _forward(self) -> None:
        try:
            while True:
                chunk = os.read(0, 65536)
                with self.lock:
                    if not chunk:
                        self.open = False
                        self.child.close()
                        return
                    self.child.write(chunk)
                    self.child.flush()
                    self.last_input = time.monotonic()
                    if self.open:
                        *lines, self.pending = (self.pending + chunk).split(b"\n")
                        if any(b'"user"' in ln and _line_type(ln) == "user" for ln in lines):
                            self.open = False  # the user wrote first
        except (OSError, ValueError):
            self.open = False  # child gone

    def _serve(self) -> None:
        try:
            while self.open and time.monotonic() < self.deadline:
                self.sock.settimeout(0.2)
                try:
                    conn, _ = self.sock.accept()
                except TimeoutError:
                    continue
                with conn:
                    conn.settimeout(5)
                    try:
                        reply = self._handle(_read_line(conn))
                    except (OSError, ValueError, KeyError, TypeError) as e:
                        reply = {"ok": False, "error": f"bad request: {e}"}
                    try:
                        conn.sendall(json.dumps(reply).encode() + b"\n")
                    except OSError:
                        pass
                    if reply["ok"]:
                        break
        except (OSError, AttributeError):
            pass  # socket closed by cleanup
        finally:
            self.cleanup()

    def _handle(self, line: bytes) -> dict:
        req = json.loads(line)
        text, uid = req["text"], req["uuid"]
        if not isinstance(text, str) or not text.strip() or not isinstance(uid, str):
            raise ValueError("text and uuid required")
        msg = {"type": "user", "session_id": "", "parent_tool_use_id": None, "uuid": uid,
               "message": {"role": "user", "content": [{"type": "text", "text": text}]}}
        while True:
            with self.lock:
                if not self.open:
                    return {"ok": False, "error": "the session already received a message or ended"}
                now = time.monotonic()
                if now > self.deadline:
                    return {"ok": False, "error": "the session was not ready in time"}
                if self.last_input and now - self.last_input >= self.quiet and not self.pending:
                    self.child.write(json.dumps(msg).encode() + b"\n")
                    self.child.flush()
                    self.open = False
                    return {"ok": True, "session_id": self.session_id}
            time.sleep(0.1)


def _read_line(conn) -> bytes:
    data = b""
    while not data.endswith(b"\n"):
        chunk = conn.recv(65536)
        if not chunk:
            raise ValueError("connection closed")
        data += chunk
        if len(data) > MAX_BYTES:
            raise ValueError("message too large")
    return data


# ---------------------------------------------------------------- client side

def new_sockets(directory: str, since: float) -> list:
    """Inboxes created at or after `since` (epoch seconds)."""
    found = []
    for p in glob.glob(os.path.join(directory, "*.sock")):
        try:
            if os.lstat(p).st_mtime >= since:
                found.append(p)
        except OSError:
            pass
    return found


def send(path: str, text: str, uid: str, timeout: float = TTL + 5) -> dict:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            s.sendall(json.dumps({"text": text, "uuid": uid}).encode() + b"\n")
            return json.loads(_read_line(s))
    except (OSError, ValueError) as e:
        return {"ok": False, "error": str(e)}
