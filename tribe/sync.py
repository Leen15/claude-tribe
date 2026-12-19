"""`tribe sync`: make worker profiles mirror their source profile (see design §7).

settings.json rules (worker):
  - start from the source settings; keys only present in the worker survive (profile-only keys);
  - managed: enabledPlugins (= sync.plugins [+ claude-delegate when another worker exists]),
    statusLine (= tribe statusline), hooks.UserPromptSubmit quota entries (dropped, or tribe's
    own entry when the worker has quota_line on), env.CLAUDE_DELEGATE_BIN;
  - remoteControlAtStartup keeps the worker's value (default false);
  - env/hooks: source entries plus worker-only entries.
.claude.json: MCP servers / folder trust / disabledMcpServers merged by key; never printed.
"""
from __future__ import annotations

import copy
import os
import sys

from . import fsutil
from .config import Config

QUOTA_MARK = "quota-line"
DELEGATE_PREFIX = "claude-delegate@"
DELEGATE_ENV = "CLAUDE_DELEGATE_BIN"


def log(msg: str) -> None:
    print(msg)


# ---------------------------------------------------------------- hooks helpers (shared with install)

def _hook_cmds(entry) -> list:
    return [h.get("command") or "" for h in (entry.get("hooks") or []) if isinstance(h, dict)] \
        if isinstance(entry, dict) else []


def quota_entry(cmd: str) -> dict:
    return {"hooks": [{"type": "command", "command": cmd, "timeout": 10}]}


def strip_quota_hooks(settings: dict) -> None:
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict) or "UserPromptSubmit" not in hooks:
        return
    kept = [e for e in hooks["UserPromptSubmit"] if not any(QUOTA_MARK in c for c in _hook_cmds(e))]
    if kept:
        hooks["UserPromptSubmit"] = kept
    else:
        del hooks["UserPromptSubmit"]
    if not hooks:
        del settings["hooks"]


def has_tribe_quota_hook(settings: dict, cmd: str) -> bool:
    entries = ((settings.get("hooks") or {}).get("UserPromptSubmit") or [])
    return any(cmd in c for e in entries for c in _hook_cmds(e))


def add_quota_hook(settings: dict, cmd: str) -> bool:
    if has_tribe_quota_hook(settings, cmd):
        return False
    settings.setdefault("hooks", {}).setdefault("UserPromptSubmit", []).append(quota_entry(cmd))
    return True


def remove_tribe_quota_hook(settings: dict, cmd: str) -> bool:
    hooks = settings.get("hooks") or {}
    entries = hooks.get("UserPromptSubmit") or []
    kept = [e for e in entries if not any(cmd in c for c in _hook_cmds(e))]
    if len(kept) == len(entries):
        return False
    if kept:
        hooks["UserPromptSubmit"] = kept
    else:
        hooks.pop("UserPromptSubmit", None)
        if not hooks:
            settings.pop("hooks", None)
    return True


# ---------------------------------------------------------------- settings generation

def delegate_target(cfg: Config, acc):
    """Safe default delegation target: primary -> first worker; worker -> first other worker."""
    for w in cfg.workers:
        if w.alias != acc.alias:
            return w
    return None


def delegate_plugin_id(src: dict) -> str | None:
    for k in (src.get("enabledPlugins") or {}):
        if k.startswith(DELEGATE_PREFIX):
            return k
    return None


def set_delegate_env(cfg: Config, acc, settings: dict) -> None:
    target = delegate_target(cfg, acc)
    env = settings.get("env")
    if target is not None:
        if not isinstance(env, dict):
            env = settings["env"] = {}
        env[DELEGATE_ENV] = cfg.link_path(target.launcher)
    elif isinstance(env, dict):
        env.pop(DELEGATE_ENV, None)
        if not env:
            settings.pop("env", None)


def worker_settings(cfg: Config, acc, src: dict, old: dict) -> dict:
    new = copy.deepcopy(src)
    for k, v in old.items():  # profile-only keys win (absent from the source)
        if k not in new and k not in ("enabledPlugins", "statusLine", "hooks", "env"):
            new[k] = copy.deepcopy(v)
    # env: source entries plus worker-only entries
    env = dict(new.get("env") or {})
    for k, v in (old.get("env") or {}).items():
        env.setdefault(k, v)
    if env:
        new["env"] = env
    # hooks: source hooks plus worker-only events, quota entries dropped
    hooks = copy.deepcopy(new.get("hooks") or {})
    for k, v in (old.get("hooks") or {}).items():
        hooks.setdefault(k, copy.deepcopy(v))
    if hooks:
        new["hooks"] = hooks
    strip_quota_hooks(new)
    if acc.on("quota_line"):
        add_quota_hook(new, f"{cfg.tribe_cmd()} quota-line")
    plugins = {p: True for p in acc.sync_plugins}
    dp = delegate_plugin_id(src)
    if dp and delegate_target(cfg, acc) is not None:
        plugins[dp] = True
    new["enabledPlugins"] = plugins
    new["remoteControlAtStartup"] = old.get("remoteControlAtStartup", False)
    if acc.on("statusline"):
        new["statusLine"] = {"type": "command", "command": f"{cfg.tribe_cmd()} statusline"}
    elif "statusLine" in old:
        new["statusLine"] = old["statusLine"]
    set_delegate_env(cfg, acc, new)
    return new


def key_diff(old, new, prefix="", depth=2) -> list:
    """Key-level diff lines ('+ a.b', '- a.b', '~ a.b'); values never shown."""
    out = []
    for k in list(old) + [k for k in new if k not in old]:
        name = f"{prefix}{k}"
        if k not in new:
            out.append(f"- {name}")
        elif k not in old:
            out.append(f"+ {name}")
        elif old[k] != new[k]:
            if depth > 1 and isinstance(old[k], dict) and isinstance(new[k], dict):
                out.extend(key_diff(old[k], new[k], name + ".", depth - 1))
            else:
                out.append(f"~ {name}")
    return out


def _write_settings(path: str, old: dict, new: dict, dry_run: bool) -> None:
    diff = key_diff(old, new)
    if not diff:
        log(f"settings: {path} up to date")
        return
    for d in diff:
        log(f"  {d}")
    if dry_run:
        log(f"settings: would write {path}")
    else:
        fsutil.write_json(path, new)
        log(f"settings: wrote {path}")


# ---------------------------------------------------------------- links

def link(target: str, path: str, dry_run: bool) -> None:
    if os.path.islink(path):
        if os.readlink(path) == target:
            return
        action = "relink"
    elif os.path.exists(path):
        log(f"skip (real file/dir exists, move it away first): {path}")
        return
    else:
        action = "link"
    log(f"{'would ' if dry_run else ''}{action} {path} -> {target}")
    if not dry_run:
        if action == "relink":
            os.unlink(path)
        os.symlink(target, path)


def share_items(src_dir: str, dst_dir: str, share: list, dry_run: bool) -> None:
    for item in share:
        s, d = os.path.join(src_dir, item), os.path.join(dst_dir, item)
        if item == "skills":
            if not os.path.isdir(s):
                continue
            if os.path.islink(d) or (os.path.exists(d) and not os.path.isdir(d)):
                log(f"skip skills: {d} is not a directory")
                continue
            if not os.path.isdir(d):
                log(f"{'would create' if dry_run else 'create'} {d}/")
                if dry_run:
                    for name in sorted(os.listdir(s)):
                        if name != "synced" and not name.startswith("."):
                            log(f"would link {os.path.join(d, name)} -> {os.path.join(s, name)}")
                    continue
                os.makedirs(d)
            for name in sorted(os.listdir(s)):
                if name == "synced" or name.startswith("."):  # account-specific synced skills
                    continue
                link(os.path.join(s, name), os.path.join(d, name), dry_run)
        elif os.path.lexists(s):
            link(s, d, dry_run)


# ---------------------------------------------------------------- .claude.json

def merge_claude_json(src: dict, dst: dict) -> dict:
    out = copy.deepcopy(dst)
    out["hasCompletedOnboarding"] = True
    projects = out.setdefault("projects", {})
    for path, p in (src.get("projects") or {}).items():
        if not isinstance(p, dict):
            continue
        if p.get("hasTrustDialogAccepted") is True:
            projects.setdefault(path, {})["hasTrustDialogAccepted"] = True
        if p.get("disabledMcpServers") is not None:
            projects.setdefault(path, {})["disabledMcpServers"] = copy.deepcopy(p["disabledMcpServers"])
        if p.get("mcpServers"):
            tgt = projects.setdefault(path, {})
            tgt["mcpServers"] = {**(tgt.get("mcpServers") or {}), **copy.deepcopy(p["mcpServers"])}
    if not projects:
        del out["projects"]
    out["mcpServers"] = {**(out.get("mcpServers") or {}), **copy.deepcopy(src.get("mcpServers") or {})}
    return out


def sync_claude_json(src_dir: str, dst_dir: str, dry_run: bool) -> None:
    sp, dp = os.path.join(src_dir, ".claude.json"), os.path.join(dst_dir, ".claude.json")
    src = fsutil.read_json(sp)
    if not isinstance(src, dict):
        log(f".claude.json: source missing or unreadable, skipped")
        return
    dst = fsutil.read_json(dp, {}) if os.path.exists(dp) else {}
    if not isinstance(dst, dict):
        log(f".claude.json: {dp} unreadable, skipped")
        return
    new = merge_claude_json(src, dst)
    if new == dst:
        log(f".claude.json: {dp} up to date")
        return
    changed_mcp = sorted(k for k in new.get("mcpServers", {}) if dst.get("mcpServers", {}).get(k) != new["mcpServers"][k])
    log(f".claude.json: {'would merge' if dry_run else 'merged'} into {dp}; "
        f"MCP servers changed: {', '.join(changed_mcp) or '-'}; "
        f"projects touched: {sum(1 for k in new.get('projects', {}) if dst.get('projects', {}).get(k) != new['projects'][k])}")
    if not dry_run:
        fsutil.write_json(dp, new, 0o600)


# ---------------------------------------------------------------- command

def sync_account(cfg: Config, acc, dry_run: bool) -> int:
    if acc.is_primary:
        path = os.path.join(acc.config_dir, "settings.json")
        old = fsutil.read_json(path, {}) if os.path.exists(path) else {}
        if not isinstance(old, dict):
            log(f"error: {path} is not valid JSON, skipped")
            return 1
        new = copy.deepcopy(old)
        set_delegate_env(cfg, acc, new)
        log(f"[{acc.alias}] primary: delegation default only")
        _write_settings(path, old, new, dry_run)
        return 0
    src_acc = cfg.get(acc.sync_from) if acc.sync_from else cfg.primary
    sdir, ddir = src_acc.config_dir, acc.config_dir
    log(f"[{acc.alias}] from {src_acc.alias}")
    if not os.path.isdir(sdir):
        log(f"error: source profile not found: {sdir}")
        return 1
    if not os.path.isdir(ddir):
        log(f"{'would create' if dry_run else 'create'} {ddir}/")
        if not dry_run:
            os.makedirs(ddir, mode=0o700)
    share_items(sdir, ddir, acc.sync_share, dry_run)
    src = fsutil.read_json(os.path.join(sdir, "settings.json"), {})
    path = os.path.join(ddir, "settings.json")
    old = fsutil.read_json(path, {}) if os.path.exists(path) else {}
    if not isinstance(src, dict) or not isinstance(old, dict):
        log("error: settings.json is not valid JSON, skipped")
        return 1
    _write_settings(path, old, worker_settings(cfg, acc, src, old), dry_run)
    sync_claude_json(sdir, ddir, dry_run)
    return 0


def cmd_sync(cfg: Config, args: list) -> int:
    dry_run = "--dry-run" in args
    names = [a for a in args if not a.startswith("-")]
    try:
        targets = [cfg.get(n) for n in names] if names else [cfg.primary] + cfg.workers
    except Exception as e:
        print(f"tribe sync: {e}", file=sys.stderr)
        return 2
    rc = 0
    for acc in targets:
        rc |= sync_account(cfg, acc, dry_run)
    return rc
