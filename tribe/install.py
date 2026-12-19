"""`tribe install [--check|--dry-run|--uninstall] [--only MODULE] [--force-name NAME]` (design §6).

Every change is planned as an Action first, so --check/--dry-run share the same logic.
Never overwrites a foreign file: conflicts are reported and the exit code is 1.
"""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field

from . import fsutil, sync, zed
from .config import TRIBE_EXE, Config, is_tribe_link

MODULES = ("links", "launchagent", "zed", "swiftbar", "codexbar", "quota_line")
MARKER = "claude-tribe:generated"
REPO = os.path.dirname(os.path.dirname(TRIBE_EXE))


@dataclass
class Action:
    module: str
    desc: str
    apply: object = None          # callable; None for conflicts / manual steps
    conflict: bool = False
    notes: list = field(default_factory=list)


# ---------------------------------------------------------------- links

def desired_links(cfg: Config) -> set:
    names = {"tribe"}
    for a in cfg.accounts:
        names |= {a.launcher, a.acp_name}
        if a.bin:
            names.add(a.bin)
    if any(a.on("codexbar") for a in cfg.accounts):
        names.add("tribe-codexbar")
    if any(a.on("zed") for a in cfg.accounts):
        names.add("zed-agent")
    return names


def plan_links(cfg: Config, uninstall: bool, force_names: set) -> list:
    acts = []
    bd = cfg.bin_dir
    want = set() if uninstall else desired_links(cfg)
    for name in sorted(want):
        path = os.path.join(bd, name)
        if is_tribe_link(path):
            continue
        if os.path.lexists(path):
            if name in force_names:
                bak = path + ".pre-tribe"
                if os.path.lexists(bak):
                    acts.append(Action("links", f"conflict: {path} (and {bak} already exists)", conflict=True))
                    continue

                def mv_link(path=path, bak=bak):
                    os.rename(path, bak)
                    os.symlink(TRIBE_EXE, path)
                acts.append(Action("links", f"move {path} -> {bak}; link {path} -> tribe", mv_link))
            else:
                kind = "symlink to " + os.readlink(path) if os.path.islink(path) else "file"
                acts.append(Action("links", f"conflict: {path} exists ({kind}); not a tribe link, skipped "
                                            f"(use --force-name {name})", conflict=True))
            continue
        acts.append(Action("links", f"link {path} -> {TRIBE_EXE}",
                           lambda path=path: (os.makedirs(os.path.dirname(path), exist_ok=True),
                                              os.symlink(TRIBE_EXE, path))))
    if os.path.isdir(bd):
        for name in sorted(os.listdir(bd)):
            path = os.path.join(bd, name)
            if name not in want and is_tribe_link(path):
                acts.append(Action("links", f"prune {path}", lambda path=path: os.unlink(path)))
    # Absolute >= 3.11 interpreter for the entry point's fallback re-exec.
    pyfile = os.path.join(os.path.dirname(cfg.path), "python")
    py = cfg.python or sys.executable
    cur = open(pyfile).read().strip() if os.path.exists(pyfile) else None
    if uninstall:
        if cur is not None:
            acts.append(Action("links", f"remove {pyfile}", lambda: os.unlink(pyfile)))
    elif cur != py:
        acts.append(Action("links", f"record interpreter {py} in {pyfile}",
                           lambda: fsutil.atomic_write(pyfile, py + "\n", 0o644)))
    return acts


# ---------------------------------------------------------------- LaunchAgent

def plist_path(cfg: Config) -> str:
    return os.path.expanduser(f"~/Library/LaunchAgents/{cfg.launchagent_label}.plist")


def plist_bytes(cfg: Config) -> bytes:
    log = os.path.expanduser("~/Library/Logs/claude-tribe-usage.log")
    return plistlib.dumps({
        "Label": cfg.launchagent_label,
        "ProgramArguments": [cfg.python or sys.executable, TRIBE_EXE, "serve"],
        "EnvironmentVariables": {"TRIBE_CONFIG": cfg.path},
        "RunAtLoad": True, "KeepAlive": True,
        "StandardOutPath": log, "StandardErrorPath": log,
    })


def launchctl(*args) -> None:
    if os.environ.get("TRIBE_NO_LAUNCHCTL") == "1":
        print(f"  (launchctl {' '.join(args)} skipped: TRIBE_NO_LAUNCHCTL=1)")
        return
    subprocess.run(["launchctl", *args], check=False)


def plan_launchagent(cfg: Config, uninstall: bool) -> list:
    path = plist_path(cfg)
    target = f"gui/{os.getuid()}"
    needed = not uninstall and any(a.on("codexbar") or a.on("swiftbar") for a in cfg.accounts)
    exists = os.path.exists(path)
    if not needed:
        if not exists:
            return []

        def remove():
            launchctl("bootout", f"{target}/{cfg.launchagent_label}")
            os.unlink(path)
        return [Action("launchagent", f"unload and remove {path}", remove)]
    body = plist_bytes(cfg)
    if exists and open(path, "rb").read() == body:
        return []

    def write():
        if exists:
            launchctl("bootout", f"{target}/{cfg.launchagent_label}")
        fsutil.atomic_write(path, body, 0o644)
        launchctl("bootstrap", target, path)
    return [Action("launchagent", f"{'update' if exists else 'write'} {path} and (re)load it "
                                  f"(serve on 127.0.0.1:{cfg.port})", write)]


# ---------------------------------------------------------------- generated integration files

def _template(name: str) -> str:
    with open(os.path.join(REPO, "integrations", name)) as f:
        return f.read()


def _render(tpl: str, cfg: Config, acc, python: str) -> str:
    return (tpl.replace("{{PYTHON}}", python).replace("{{TRIBE}}", cfg.tribe_cmd())
            .replace("{{ALIAS}}", acc.alias).replace("{{LABEL}}", acc.label)
            .replace("{{PORT}}", str(cfg.port)).replace("{{MARKER}}", MARKER))


def _is_generated(path: str) -> bool:
    try:
        with open(path) as f:
            return MARKER in f.read(4096)
    except OSError:
        return False


def plan_files(module: str, cfg: Config, uninstall: bool, directory: str, pattern: str, wanted: dict) -> list:
    """wanted: {filename: content}. Writes/updates tribe-generated files, removes stale ones,
    never touches files without the marker."""
    acts = []
    if uninstall:
        wanted = {}
    for fname, content in wanted.items():
        path = os.path.join(directory, fname)
        if os.path.lexists(path) and (os.path.islink(path) or not _is_generated(path)):
            acts.append(Action(module, f"conflict: {path} exists and was not generated by tribe, skipped",
                               conflict=True))
            continue
        if os.path.exists(path) and open(path).read() == content:
            continue
        acts.append(Action(module, f"write {path}",
                           lambda path=path, content=content: fsutil.atomic_write(path, content, 0o755)))
    if os.path.isdir(directory):
        for fname in sorted(os.listdir(directory)):
            path = os.path.join(directory, fname)
            if fname.startswith(pattern) and fname not in wanted and not os.path.islink(path) \
                    and _is_generated(path):
                acts.append(Action(module, f"remove {path}", lambda path=path: os.unlink(path)))
    return acts


def _python_with_pillow(cfg: Config) -> str:
    for py in filter(None, [cfg.python, sys.executable, "/opt/homebrew/bin/python3"]):
        try:
            if subprocess.run([py, "-c", "import PIL"], capture_output=True, timeout=10).returncode == 0:
                return py
        except Exception:
            pass
    return cfg.python or sys.executable  # text-only card


def plan_swiftbar(cfg: Config, uninstall: bool) -> list:
    accs = [a for a in cfg.accounts if a.on("swiftbar")]
    py = _python_with_pillow(cfg) if accs and not uninstall else sys.executable
    tpl = _template("swiftbar/tribe-usage.py") if accs else ""
    wanted = {f"tribe-{a.alias}.1m.py": _render(tpl, cfg, a, py) for a in accs}
    return plan_files("swiftbar", cfg, uninstall, cfg.swiftbar_dir, "tribe-", wanted)


def plan_codexbar(cfg: Config, uninstall: bool) -> list:
    # Workers get a provider JS; the primary is fed through the `tribe-codexbar` entrypoint.
    accs = [a for a in cfg.workers if a.on("codexbar")]
    tpl = _template("codexbar/provider.js") if accs else ""
    wanted = {f"tribe-{a.alias}.js": _render(tpl, cfg, a, "") for a in accs}
    acts = plan_files("codexbar", cfg, uninstall, cfg.codexbar_dir, "tribe-", wanted)
    if acts and not uninstall:
        acts[-1].notes.append(f"manual step: in CodexBar > Settings > Plugins set BASE_URL to "
                              f"http://127.0.0.1:{cfg.port} for the tribe providers")
        if cfg.primary.on("codexbar"):
            acts[-1].notes.append(f"manual step: set CodexBar's Claude entrypoint to "
                                  f"{cfg.link_path('tribe-codexbar')}")
    return acts


# ---------------------------------------------------------------- quota_line hook

def plan_quota_line(cfg: Config, uninstall: bool) -> list:
    acts = []
    cmd = f"{cfg.tribe_cmd()} quota-line"
    for a in cfg.accounts:
        path = os.path.join(a.config_dir, "settings.json")
        if not os.path.exists(path):
            continue
        settings = fsutil.read_json(path)
        if not isinstance(settings, dict):
            acts.append(Action("quota_line", f"conflict: {path} is not valid JSON", conflict=True))
            continue
        want = a.on("quota_line") and not uninstall
        have = sync.has_tribe_quota_hook(settings, cmd)
        if want == have:
            continue
        legacy = any("quota-line" in c and cmd not in c
                     for e in (settings.get("hooks") or {}).get("UserPromptSubmit") or []
                     for c in sync._hook_cmds(e))

        def apply(path=path, want=want):
            s = fsutil.read_json(path)
            (sync.add_quota_hook if want else sync.remove_tribe_quota_hook)(s, cmd)
            fsutil.write_json(path, s)
        act = Action("quota_line", f"{'add' if want else 'remove'} UserPromptSubmit hook '{cmd}' in {path}", apply)
        if want and legacy:
            act.notes.append("a legacy quota-line hook is still present in that file: remove it by hand")
        acts.append(act)
    return acts


# ---------------------------------------------------------------- Zed

def plan_zed(cfg: Config, uninstall: bool) -> list:
    frag_path = os.path.join(cfg.cache_dir, "zed-fragment.json")
    old = fsutil.read_json(frag_path, {}) or {}
    frag = {"agent_servers": {}, "keymap": {}} if uninstall else zed.fragment(cfg)
    if not frag["agent_servers"] and not frag["keymap"] and not old:
        return []
    acts = []
    zdir = os.path.expanduser("~/.config/zed")
    for fname, merge in (("settings.json", zed.merge_settings), ("keymap.json", zed.merge_keymap)):
        path = os.path.join(zdir, fname)
        text = open(path).read() if os.path.exists(path) else ("{}" if fname == "settings.json" else "[]")
        if zed.has_comments_or_trailing_commas(text):
            snippet = frag["agent_servers"] if fname == "settings.json" else frag["keymap"]
            act = Action("zed", f"manual: {path} has comments/trailing commas; tribe does not rewrite it",
                         conflict=True)
            act.notes.append("merge by hand (" + ("agent_servers" if fname == "settings.json"
                                                  else "Workspace bindings") + "): " + json.dumps(snippet))
            acts.append(act)
            continue
        cur = json.loads(text)
        new = merge(json.loads(text), frag, old)
        if new == cur:
            continue

        def apply(path=path, new=new):
            if os.path.exists(path):
                shutil.copy2(path, f"{path}.tribe-backup-{time.strftime('%Y%m%d-%H%M%S')}")
            fsutil.write_json(path, new)
        acts.append(Action("zed", f"merge tribe entries into {path} (backup first)", apply))
    if frag != old:
        acts.append(Action("zed", f"write {frag_path}", lambda: (fsutil.ensure_private_dir(cfg.cache_dir),
                                                                fsutil.write_json(frag_path, frag))))
    if acts and not uninstall:
        acts[-1].notes.append("restart Zed to apply agent changes (tribe never restarts adapters)")
    return acts


# ---------------------------------------------------------------- command

def plan(cfg: Config, uninstall=False, only=None, force_names=()) -> list:
    builders = {"links": lambda: plan_links(cfg, uninstall, set(force_names)),
                "launchagent": lambda: plan_launchagent(cfg, uninstall),
                "zed": lambda: plan_zed(cfg, uninstall),
                "swiftbar": lambda: plan_swiftbar(cfg, uninstall),
                "codexbar": lambda: plan_codexbar(cfg, uninstall),
                "quota_line": lambda: plan_quota_line(cfg, uninstall)}
    acts = []
    for m in MODULES:
        if only and m not in only:
            continue
        acts += builders[m]()
    return acts


def cmd_install(cfg: Config, args: list) -> int:
    check, dry, uninstall = "--check" in args, "--dry-run" in args, "--uninstall" in args
    only, force = [], []
    it = iter(args)
    for a in it:
        if a == "--only":
            only.append(next(it, ""))
        elif a == "--force-name":
            force.append(next(it, ""))
        elif a not in ("--check", "--dry-run", "--uninstall"):
            print("usage: tribe install [--check|--dry-run] [--uninstall] [--only MODULE] [--force-name NAME]",
                  file=sys.stderr)
            return 2
    bad = [m for m in only if m not in MODULES]
    if bad:
        print(f"tribe install: unknown module(s) {', '.join(bad)}; choose from {', '.join(MODULES)}", file=sys.stderr)
        return 2
    acts = plan(cfg, uninstall, only, force)
    if not acts:
        print("tribe install: nothing to do" if not check else "tribe install --check: no drift")
        return 0
    rc = 0
    for act in acts:
        if act.conflict:
            rc = 1
            print(f"[{act.module}] {act.desc}")
        elif check or dry:
            print(f"[{act.module}] {'drift: ' if check else 'would '}{act.desc}")
            rc = 1 if check else rc
        else:
            try:
                act.apply()
                print(f"[{act.module}] {act.desc}")
            except Exception as e:
                rc = 1
                print(f"[{act.module}] FAILED {act.desc}: {type(e).__name__}: {e}")
        for n in act.notes:
            print(f"    {n}")
    return rc
