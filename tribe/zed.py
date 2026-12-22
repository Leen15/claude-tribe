"""Zed module: `zed-thread` (open an agent thread via AppleScript) and the settings/keymap fragment."""
from __future__ import annotations

import glob
import json
import os
import plistlib
import re
import subprocess
import sys
import time
import urllib.parse
import uuid

from . import inbox
from .config import Config

ACTION = "agent::NewExternalAgentThread"
KEY_CODES = {**{str(d): c for d, c in zip("1234567890", (18, 19, 20, 21, 23, 22, 26, 28, 25, 29))},
             **dict(zip("asdfhgzxcvbqweryt", (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17))),
             "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46}
MODIFIERS = {"ctrl": "control down", "alt": "option down", "cmd": "command down", "shift": "shift down"}


def parse_keybinding(kb: str) -> tuple[int, list]:
    """'ctrl-alt-2' -> (19, ['control down', 'option down'])."""
    *mods, key = kb.lower().split("-")
    if key not in KEY_CODES or any(m not in MODIFIERS for m in mods):
        raise ValueError(f"unsupported keybinding for zed-thread: {kb}")
    return KEY_CODES[key], [MODIFIERS[m] for m in mods]


# ---------------------------------------------------------------- fragment

def fragment(cfg: Config) -> dict:
    servers, keys = {}, {}
    for a in cfg.accounts:
        if not (a.on("zed") and a.zed_agent_name):
            continue
        servers[a.zed_agent_name] = {"type": "custom", "command": cfg.link_path(a.acp_name), "args": [], "env": {}}
        if a.zed_keybinding:
            keys[a.zed_keybinding] = [ACTION, {"agent": a.zed_agent_name}]
    return {"agent_servers": servers, "keymap": keys}


def has_comments_or_trailing_commas(text: str) -> bool:
    try:
        json.loads(text)
        return False
    except ValueError:
        return True


def merge_settings(settings: dict, frag: dict, old_frag: dict) -> dict:
    """Update only tribe-owned agent_servers keys (command/args/env/type); other keys and
    order are preserved; names owned before and no longer configured are removed."""
    servers = settings.setdefault("agent_servers", {})
    for name in (old_frag.get("agent_servers") or {}):
        if name not in frag["agent_servers"]:
            servers.pop(name, None)
    for name, entry in frag["agent_servers"].items():
        cur = servers.get(name)
        if not isinstance(cur, dict):
            servers[name] = dict(entry)
        else:
            cur.update(entry)
    return settings


def merge_keymap(keymap: list, frag: dict, old_frag: dict) -> list:
    owned = set(frag["keymap"]) | set(old_frag.get("keymap") or {})
    block = None
    for b in keymap:
        if isinstance(b, dict) and b.get("context") == "Workspace" and isinstance(b.get("bindings"), dict):
            for k in list(b["bindings"]):
                v = b["bindings"][k]
                if k in owned and isinstance(v, list) and v and v[0] == ACTION:
                    del b["bindings"][k]
            block = block or b
    if frag["keymap"]:
        if block is None:
            block = {"context": "Workspace", "bindings": {}}
            keymap.append(block)
        block["bindings"].update(frag["keymap"])
    return keymap


# ---------------------------------------------------------------- zed-thread

USAGE = "usage: tribe zed-thread [-a alias] [-w window-title-substring] [-s] [-l] [message...]"


def osascript(*lines, args=()):
    cmd = ["osascript"]
    for ln in lines:
        cmd += ["-e", ln]
    return subprocess.run(cmd + list(args), capture_output=True, text=True)


# argv: mode ("find" | "list"), window-title filter.
# Zed sometimes stops exposing its windows as AXWindow elements (its AXWindows list holds an
# AXApplication element titled "Zed"), so `windows` of System Events comes back empty. The
# Window menu still lists every open window by title, so it is used as a fallback: its window
# entries are the items after the last separator, and clicking one brings that window forward.
FIND_WINDOW = """on run argv
  set mode to item 1 of argv
  set filterText to item 2 of argv
  tell application "System Events" to tell process "Zed"
    if mode is "list" then
      if (count of windows) > 0 then return my joinLines(name of every window)
    else
      repeat with w in windows
        if filterText is "" then
          if value of attribute "AXMain" of w is true then return name of w
        else if name of w contains filterText then
          perform action "AXRaise" of w
          return name of w
        end if
      end repeat
      if filterText is "" and (count of windows) > 0 then return name of window 1
    end if
    set winItems to {}
    repeat with m in menu items of menu 1 of menu bar item "Window" of menu bar 1
      if name of m is missing value then
        set winItems to {}
      else
        set end of winItems to contents of m
      end if
    end repeat
    if mode is "list" then
      set names to {}
      repeat with m in winItems
        set end of names to name of m
      end repeat
      return my joinLines(names)
    end if
    if winItems is {} then return ""
    if filterText is "" then
      repeat with m in winItems
        try
          set mark to value of attribute "AXMenuItemMarkChar" of m
          if mark is not missing value and mark is not "" then return name of m
        end try
      end repeat
      return name of item 1 of winItems
    end if
    repeat with m in winItems
      if name of m contains filterText then
        click m
        return name of m
      end if
    end repeat
  end tell
  return ""
end run

on joinLines(theList)
  set AppleScript's text item delimiters to linefeed
  return theList as text
end joinLines"""


def window_script(mode: str, filter_text: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(["osascript", "-", mode, filter_text], input=FIND_WINDOW,
                          capture_output=True, text=True)


def report_osascript_error(r: subprocess.CompletedProcess) -> None:
    if r.returncode != 0:
        print(f"zed-thread: osascript failed (exit {r.returncode}): {r.stderr.strip()}", file=sys.stderr)


def lock_state(plist: bytes, uid: int) -> bool:
    """True if user `uid` has no unlocked console session in `ioreg -n Root -d1 -a` output."""
    for sess in plistlib.loads(plist).get("IOConsoleUsers") or []:
        if sess.get("kCGSSessionUserIDKey") == uid and sess.get("kCGSSessionOnConsoleKey"):
            return bool(sess.get("CGSSessionScreenIsLocked"))
    return True


def screen_locked() -> bool:
    """An unreadable state counts as locked: keystrokes could land in the password field."""
    try:
        r = subprocess.run(["ioreg", "-n", "Root", "-d1", "-a"], capture_output=True, timeout=5)
        return lock_state(r.stdout, os.getuid())
    except Exception:
        return True


def send_key(stroke: str) -> bool:
    """Send a keystroke to Zed, never while the screen is locked."""
    if screen_locked():
        print("zed-thread: the screen is locked, no key sent", file=sys.stderr)
        return False
    r = osascript(f'tell application "System Events" to tell process "Zed" to {stroke}')
    report_osascript_error(r)
    return r.returncode == 0


def _plain(text: str) -> str:
    return re.sub(r"\W+", "", text) or text.strip()


def is_message(row: dict, message: str, uid: str | None) -> bool:
    """Whether a transcript row is `message`, by uuid if known, else by content."""
    if row.get("type") != "user":
        return False
    if uid and row.get("uuid") == uid:
        return True
    if row.get("isMeta"):
        return False
    content = (row.get("message") or {}).get("content")
    if isinstance(content, list):
        content = "".join(b.get("text", "") for b in content if isinstance(b, dict))
    if not isinstance(content, str):
        return False
    m = re.search(r"<command-name>/?(.*?)</command-name>", content)
    if m:  # "/name" may be recorded as "/plugin:name"
        name = (message.split() or [""])[0]
        return name.startswith("/") and (":" + m[1]).endswith(":" + name[1:])
    return not uid and _plain(content)[:200] == _plain(message)[:200]


def find_message(cfg: Config, message: str, since: float, uid=None, session_id=None) -> str | None:
    """Session id of the transcript, created after `since`, that contains the message."""
    for d in {os.path.realpath(os.path.join(a.config_dir, "projects")) for a in cfg.accounts}:
        for path in glob.glob(os.path.join(glob.escape(d), "*", (session_id or "*") + ".jsonl")):
            try:
                st = os.stat(path)
                if getattr(st, "st_birthtime", st.st_mtime) < since:
                    continue
                with open(path, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        try:
                            row = json.loads(line)
                        except ValueError:
                            continue  # line still being written
                        if isinstance(row, dict) and is_message(row, message, uid):
                            return os.path.basename(path)[:-len(".jsonl")]
            except OSError:
                continue
    return None


def poll(fn, timeout: float):
    end = time.monotonic() + timeout
    while True:
        result = fn()
        if result or time.monotonic() >= end:
            return result
        time.sleep(0.3)


def confirm(cfg: Config, message: str, since: float, uid=None, session_id=None) -> int:
    sid = poll(lambda: find_message(cfg, message, since, uid, session_id), 20)
    if not sid:
        print("zed-thread: could NOT verify that the message arrived: no new Claude session contains it. "
              "Check the thread in Zed before retrying", file=sys.stderr)
        return 1
    print(f"zed-thread: message submitted (session {sid})")
    return 0


def new_session(cfg: Config, since: float):
    """(account, inbox socket) of the session Zed just started, or None after printing why."""
    def look():
        return [(a, p) for a in cfg.accounts
                for p in inbox.new_sockets(inbox.inbox_dir(cfg.snapshot_path(a.alias)), since)]

    if poll(look, 15):
        time.sleep(0.5)  # a second session starting at the same time makes the target ambiguous
    found = look()
    if len(found) == 1:
        return found[0]
    print("zed-thread: " + ("several sessions started at once, cannot tell which one is the new thread"
                            if found else "no new Claude session with the tribe tap appeared"), file=sys.stderr)
    return None


def thread_without_keys(cfg: Config, acc, message: str, submit: bool, title: str) -> int:
    """Locked screen: the account cannot be chosen (it takes a key), so Zed uses the last one;
    the message goes through the tap's inbox, and only if the account is the requested one."""
    since = time.time()
    # with submit the thread starts empty: a prefilled copy could be sent a second time by hand
    if not open_thread("" if submit else message):
        return 1
    print(f"zed-thread: screen locked, new thread opened in window: {title}")
    if not submit and acc is None:
        return 0
    found = new_session(cfg, since)
    if found is None:
        print("zed-thread: message NOT submitted" if submit else "zed-thread: account NOT verified",
              file=sys.stderr)
        return 1
    got, path = found
    if acc is not None and got.alias != acc.alias:
        print(f"zed-thread: Zed opened the thread on account '{got.alias}', not '{acc.alias}'; the account "
              "cannot be changed while the screen is locked" + (". Message NOT submitted" if submit else ""),
              file=sys.stderr)
        return 1
    if not submit:
        return 0
    uid = str(uuid.uuid4())
    reply = inbox.send(path, message, uid)
    if not reply.get("ok"):
        print(f"zed-thread: message NOT submitted: {reply.get('error')}", file=sys.stderr)
        return 1
    return confirm(cfg, message, since, uid, reply.get("session_id"))


def open_thread(prompt: str) -> bool:
    url = "zed://agent" + ("?" + urllib.parse.urlencode({"prompt": prompt}) if prompt else "")
    if subprocess.run(["open", url]).returncode != 0:
        print("zed-thread: could not open the zed:// link", file=sys.stderr)
        return False
    return True


def parse_args(args: list):
    opts = {"a": None, "w": "", "s": False, "l": False}
    rest = []
    it = iter(args)
    for a in it:
        if a in ("-a", "-w"):
            opts[a[1]] = next(it, None)
            if opts[a[1]] is None:
                raise ValueError(USAGE)
        elif a in ("-s", "-l"):
            opts[a[1]] = True
        elif a in ("-h", "--help"):
            raise ValueError(USAGE)
        elif a == "--":
            rest += list(it)
        else:
            rest.append(a)
    return opts, rest


def cmd_zed_thread(cfg: Config, args: list) -> int:
    try:
        opts, rest = parse_args(args)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    key = acc = None
    if opts["a"]:
        acc = cfg.find(opts["a"])
        if acc is None or not acc.zed_keybinding:
            print(f"zed-thread: no account with a zed.keybinding matches '{opts['a']}'", file=sys.stderr)
            return 2
        try:
            key = parse_keybinding(acc.zed_keybinding)
        except ValueError as e:
            print(f"zed-thread: {e}", file=sys.stderr)
            return 2

    def activate():
        osascript('tell application "Zed" to activate')
        time.sleep(0.5)

    if opts["l"]:
        activate()
        r = window_script("list")
        report_osascript_error(r)
        names = r.stdout.strip()
        if not names:
            print("zed-thread: no Zed window found", file=sys.stderr)
            return 1
        print(names)
        return 0
    if rest:
        message = " ".join(rest)
    elif not sys.stdin.isatty():
        message = sys.stdin.read()
    else:
        message = ""
    if not message.strip():
        print("zed-thread: missing message", file=sys.stderr)
        return 2
    if subprocess.run(["pgrep", "-xq", "zed"]).returncode != 0:
        print("zed-thread: Zed is not running", file=sys.stderr)
        return 1
    activate()
    def find() -> str:
        r = window_script("find", opts["w"])
        report_osascript_error(r)
        return r.stdout.strip()

    title = find()
    if not title:
        time.sleep(1)  # the Space switch triggered by activate can take a moment
        title = find()
    if not title:
        print(f"zed-thread: no Zed window {'matches ' + repr(opts['w']) if opts['w'] else 'found'} "
              "(use -l to list; Zed may be on another Space)", file=sys.stderr)
        return 1
    if screen_locked():
        return thread_without_keys(cfg, acc, message, opts["s"], title)
    if key:
        code, mods = key
        time.sleep(0.3)
        if not send_key(f'key code {code} using {{{", ".join(mods)}}}'):
            print("zed-thread: account not selected, thread not opened", file=sys.stderr)
            return 1
        time.sleep(1)
    since = time.time()
    if not open_thread(message):
        return 1
    print(f"zed-thread: new thread opened in window: {title}")
    if opts["s"]:
        time.sleep(1.5)
        if not send_key("key code 36"):
            print("zed-thread: message NOT submitted, it is only prefilled in the thread", file=sys.stderr)
            return 1
        return confirm(cfg, message, since)
    return 0
