"""Entry point: busybox-style dispatch on argv[0], then subcommand parsing."""
from __future__ import annotations

import os
import sys

from . import config

HELP = """usage: tribe <command> [args...]

  run <alias> [args...]       launch Claude Code on an account (symlink: claude-<alias>)
  acp <alias> [args...]       ACP server for Zed (symlink: claude-<alias>-acp)
  tap [args...]               usage pass-through for the Claude binary (CLAUDE_CODE_EXECUTABLE)
  statusline                  statusline command (JSON on stdin)
  sync [--dry-run] [alias...] mirror worker profiles from their source profile
  usage [--json|--codexbar] [--account A] [--force]
  serve [--port N]            loopback HTTP: GET /usage?account=<alias>[&force=1]
  quota-line                  one-line [quota] summary for a UserPromptSubmit hook
  zed-thread [-a alias] [-w title] [-s] [-l] [msg]
  install [--check|--dry-run] [--uninstall] [--only MODULE] [--force-name NAME]
"""


def resolve(argv0: str, args: list, cfg_loader):
    """Map (basename(argv0), args) to (command, args). Loads config only for account shims."""
    name = os.path.basename(argv0)
    if name == "tribe-tap":
        return "tap", args
    if name == "tribe-codexbar":
        return "usage", ["--codexbar"] + args
    if name == "zed-agent":
        return "zed-thread", args
    if name not in ("tribe", "tribe.py", "__main__.py"):
        try:
            cfg = cfg_loader()
        except config.ConfigError:
            if name.startswith("claude"):
                raise
            cfg = None
        for a in (cfg.accounts if cfg else []):
            if name == a.acp_name:
                return "acp", [a.alias] + args
            if name in (a.launcher, a.bin):
                return "run", [a.alias] + args
        if name.startswith("claude"):
            raise config.ConfigError(f"'{name}' does not match any account in {cfg.path}")
    if not args:
        return "help", []
    return args[0], args[1:]


def main(argv: list) -> int:
    argv0 = os.environ.pop("TRIBE_ARGV0", None) or argv[0]
    os.environ.pop("TRIBE_REEXEC", None)
    args = argv[1:]
    cache = {}

    def load():
        if "cfg" not in cache:
            cache["cfg"] = config.load()
        return cache["cfg"]

    try:
        cmd, args = resolve(argv0, args, load)
        if cmd == "tap":  # hot path: no config needed when the env carries everything
            from .launch import cmd_tap
            return cmd_tap(args)
        if cmd == "quota-line":  # must never fail or block a prompt
            from .usage import cmd_quota_line
            return cmd_quota_line(load)
        if cmd == "statusline":
            from .snapshot import cmd_statusline
            try:
                cfg = load()
            except Exception:
                cfg = None
            return cmd_statusline(cfg)
        if cmd in ("help", "-h", "--help"):
            print(HELP)
            return 0
        if cmd == "--version":
            print("tribe 0.1")
            return 0
        cfg = load()
        if cmd in ("run", "acp"):
            if not args:
                print(f"usage: tribe {cmd} <alias> [args...]", file=sys.stderr)
                return 2
            from . import launch
            return (launch.cmd_run if cmd == "run" else launch.cmd_acp)(cfg, args[0], args[1:])
        if cmd == "sync":
            from .sync import cmd_sync
            return cmd_sync(cfg, args)
        if cmd == "usage":
            from .usage import cmd_usage
            return cmd_usage(cfg, args)
        if cmd == "serve":
            from .serve import cmd_serve
            return cmd_serve(cfg, args)
        if cmd == "zed-thread":
            from .zed import cmd_zed_thread
            return cmd_zed_thread(cfg, args)
        if cmd == "install":
            from .install import cmd_install
            return cmd_install(cfg, args)
        print(f"tribe: unknown command '{cmd}'\n\n{HELP}", file=sys.stderr)
        return 2
    except config.ConfigError as e:
        print(f"tribe: config error: {e}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 1
