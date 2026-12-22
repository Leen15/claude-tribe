"""`run` (launcher + delegation guards), `acp` (Zed ACP adapter) and `tap` (usage pass-through)."""
from __future__ import annotations

import glob
import os
import re
import signal
import subprocess
import sys

from . import inbox, snapshot
from .config import TAP_SHIM, Config

ZED_REGISTRY = "~/Library/Application Support/Zed/external_agents/registry/claude-acp"
HEADLESS_FLAGS = ("-p", "--print")


class Refused(Exception):
    pass


def is_headless(args: list) -> bool:
    return any(a in HEADLESS_FLAGS for a in args)


def check_guards(cfg: Config, acc, args: list, env: dict) -> None:
    """Hard delegation guards for headless launches; raises Refused."""
    if not is_headless(args):
        return
    if env.get("TRIBE_DELEGATED") == "1":
        raise Refused("this is already a delegated run: it cannot delegate again (TRIBE_DELEGATED=1)")
    caller_dir = env.get("CLAUDE_CONFIG_DIR")
    caller = cfg.by_config_dir(caller_dir)
    if caller is not None and caller.alias == acc.alias:
        raise Refused(f"self-delegation refused: the caller already runs on account '{acc.alias}'")
    if acc.is_primary and caller is not None and not caller.is_primary \
            and env.get("TRIBE_ALLOW_PRIMARY") != "1":
        raise Refused(f"the primary account '{acc.alias}' is not a delegation target "
                      "(set TRIBE_ALLOW_PRIMARY=1 only on the user's explicit request)")


def account_env(cfg: Config, acc, base: dict) -> dict:
    env = dict(base)
    env["CLAUDE_CONFIG_DIR"] = acc.config_dir
    env["TRIBE_ACCOUNT"] = acc.alias
    env["TRIBE_RATELIMIT_FILE"] = cfg.snapshot_path(acc.alias)
    return env


def cmd_run(cfg: Config, alias: str, args: list) -> int:
    acc = cfg.find(alias)
    if acc is None:
        print(f"tribe run: unknown account '{alias}'", file=sys.stderr)
        return 2
    try:
        check_guards(cfg, acc, args, os.environ)
    except Refused as e:
        print(f"tribe run: {e}", file=sys.stderr)
        return 1
    real = cfg.resolve_claude_bin()
    if not real:
        print("tribe run: Claude Code binary not found (tribe.claude_bin, ~/.local/bin/claude or PATH)",
              file=sys.stderr)
        return 127
    env = account_env(cfg, acc, os.environ)
    if is_headless(args):
        env["TRIBE_DELEGATED"] = "1"
        if acc.on("tap") and "stream-json" in args:
            return tap_stream(real, args, env["TRIBE_RATELIMIT_FILE"], env)
    os.execve(real, [real] + args, env)


def _version_key(path: str):
    v = os.path.basename(os.path.dirname(path))
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", v)]


def newest_adapter(registry: str | None = None) -> str | None:
    registry = os.path.expanduser(registry or os.environ.get("TRIBE_ZED_REGISTRY") or ZED_REGISTRY)
    found = [p for p in glob.glob(os.path.join(registry, "v_*", "claude-agent-acp")) if os.access(p, os.X_OK)]
    return max(found, key=_version_key) if found else None


def acp_env(cfg: Config, acc, base: dict, real: str) -> dict:
    env = account_env(cfg, acc, base)
    env["TRIBE_REAL_EXECUTABLE"] = real
    env["CLAUDE_CODE_EXECUTABLE"] = TAP_SHIM if acc.on("tap") else real
    return env


def cmd_acp(cfg: Config, alias: str, args: list) -> int:
    acc = cfg.find(alias)
    if acc is None:
        print(f"tribe acp: unknown account '{alias}'", file=sys.stderr)
        return 2
    adapter = newest_adapter()
    if not adapter:
        print("tribe acp: claude-agent-acp not found in Zed's registry; open a Claude thread in Zed once",
              file=sys.stderr)
        return 127
    real = cfg.resolve_claude_bin()
    if not real:
        print("tribe acp: Claude Code binary not found", file=sys.stderr)
        return 127
    os.execve(adapter, [adapter] + args, acp_env(cfg, acc, os.environ, real))


def cmd_tap(args: list, env=None) -> int:
    """Invoked as CLAUDE_CODE_EXECUTABLE (argv0 tribe-tap) or `tribe tap ARGS`."""
    env = os.environ if env is None else env
    real = env.get("TRIBE_REAL_EXECUTABLE")
    if not real:
        sys.stderr.write("tribe tap: TRIBE_REAL_EXECUTABLE not set\n")
        return 127
    out_file = env.get("TRIBE_RATELIMIT_FILE")
    if not out_file:
        try:
            from .config import load
            cfg = load()
            acc = cfg.by_config_dir(env.get("CLAUDE_CONFIG_DIR"))
            out_file = cfg.snapshot_path(acc.alias) if acc else None
        except Exception:
            out_file = None
    if "stream-json" not in args or not out_file:
        os.execv(real, [real] + args)  # nothing to tap: no overhead, no buffering
    box = inbox.inbox_dir(out_file) if inbox.wants_inbox(args) else None
    return tap_stream(real, args, out_file, None, box)


def pump(fd: int, out, on_line) -> bool:
    """Copy bytes from fd to out unchanged; call on_line for complete lines mentioning
    rate_limit_event. Returns False if the reader went away."""
    pending = b""
    while True:
        try:
            chunk = os.read(fd, 65536)
        except InterruptedError:
            continue
        if not chunk:
            return True
        try:
            out.write(chunk)
            out.flush()
        except BrokenPipeError:
            return False
        pending += chunk
        *lines, pending = pending.split(b"\n")
        for ln in lines:
            if b"rate_limit_event" in ln:
                on_line(ln)
        if len(pending) > 4_000_000:  # a huge partial line is never a rate_limit_event
            pending = b""


def tap_stream(real: str, args: list, out_file: str, env, inbox_dir: str | None = None) -> int:
    # stdin/stderr are inherited, except stdin of a new session with an inbox
    child = subprocess.Popen([real] + args, stdout=subprocess.PIPE, env=env,
                             stdin=subprocess.PIPE if inbox_dir else None)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda s, _f: child.send_signal(s))
    box = None
    if inbox_dir:
        box = inbox.Inbox(inbox_dir, child.stdin, inbox.flag_value(args, "--session-id"))
        box.start()
    ok = pump(child.stdout.fileno(), sys.stdout.buffer, lambda ln: snapshot.store_event_line(ln, out_file))
    if not ok:
        child.terminate()
    rc = child.wait()
    if box:
        box.cleanup()
    return 128 - rc if rc < 0 else rc
