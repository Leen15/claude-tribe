"""Zed module: `zed-thread` (open an agent thread via AppleScript) and the settings/keymap fragment."""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.parse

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


FIND_WINDOW = """on run argv
  set filterText to item 1 of argv
  tell application "System Events" to tell process "Zed"
    repeat with w in windows
      if filterText is "" then
        if value of attribute "AXMain" of w is true then return name of w
      else if name of w contains filterText then
        perform action "AXRaise" of w
        return name of w
      end if
    end repeat
    if filterText is "" and (count of windows) > 0 then return name of window 1
  end tell
  return ""
end run"""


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
    key = None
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
        r = osascript("set AppleScript's text item delimiters to linefeed",
                      'tell application "System Events" to tell process "Zed" to return (name of every window) as text')
        print(r.stdout.rstrip())
        return 0
    if rest:
        message = " ".join(rest)
    elif not sys.stdin.isatty():
        message = sys.stdin.read()
    else:
        print("zed-thread: missing message", file=sys.stderr)
        return 2
    if subprocess.run(["pgrep", "-xq", "zed"]).returncode != 0:
        print("zed-thread: Zed is not running", file=sys.stderr)
        return 1
    activate()
    find = lambda: subprocess.run(["osascript", "-", opts["w"]], input=FIND_WINDOW,  # noqa: E731
                                  capture_output=True, text=True).stdout.strip()
    title = find()
    if not title:
        time.sleep(1)  # the Space switch triggered by activate can take a moment
        title = find()
    if not title:
        print(f"zed-thread: no Zed window {'matches ' + repr(opts['w']) if opts['w'] else 'found'} "
              "(use -l to list; Zed may be on another Space)", file=sys.stderr)
        return 1
    if key:
        code, mods = key
        time.sleep(0.3)
        osascript(f'tell application "System Events" to tell process "Zed" to key code {code} using {{{", ".join(mods)}}}')
        time.sleep(1)
    subprocess.run(["open", "zed://agent?" + urllib.parse.urlencode({"prompt": message})])
    print(f"zed-thread: new thread opened in window: {title}")
    if opts["s"]:
        time.sleep(1.5)
        osascript('tell application "System Events" to tell process "Zed" to key code 36')
        print("zed-thread: message submitted")
    return 0
