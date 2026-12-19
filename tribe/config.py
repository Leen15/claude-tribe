"""Load and validate ~/.config/claude-tribe/accounts.toml."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field

TRIBE_EXE = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "bin", "tribe"))
TAP_SHIM = os.path.join(os.path.dirname(TRIBE_EXE), "tribe-tap")

INTEGRATIONS = ("zed", "swiftbar", "codexbar", "quota_line", "statusline", "tap")
DEFAULT_SHARE = ["CLAUDE.md", "handoff", "skills", "projects"]
RESERVED = {"tribe", "tribe-tap", "tribe-codexbar", "zed-agent"}
ALIAS_RE = re.compile(r"^[a-z0-9-]+$")


class ConfigError(Exception):
    pass


def expand(p: str) -> str:
    return os.path.normpath(os.path.abspath(os.path.expanduser(p)))


def same_dir(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return os.path.realpath(expand(a)) == os.path.realpath(expand(b))


def is_tribe_link(path: str) -> bool:
    """A symlink whose target resolves to the tribe executable."""
    return os.path.islink(path) and os.path.realpath(path) == TRIBE_EXE


@dataclass
class Account:
    alias: str
    config_dir: str
    role: str
    bin: str | None = None
    label: str = ""
    zed_agent_name: str | None = None
    zed_keybinding: str | None = None
    integrations: dict = field(default_factory=dict)
    sync_from: str | None = None
    sync_plugins: list = field(default_factory=list)
    sync_share: list = field(default_factory=lambda: list(DEFAULT_SHARE))

    @property
    def is_primary(self) -> bool:
        return self.role == "primary"

    def on(self, integration: str) -> bool:
        return bool(self.integrations.get(integration))

    @property
    def launcher(self) -> str:
        return f"claude-{self.alias}"

    @property
    def acp_name(self) -> str:
        return f"claude-{self.alias}-acp"


@dataclass
class Config:
    path: str
    accounts: list
    bin_dir: str
    cache_dir: str
    port: int = 47821
    ttl: float = 300.0
    force_floor: float = 120.0
    claude_bin: str | None = None
    launchagent_label: str = "dev.claude-tribe.usage"
    swiftbar_dir: str = ""
    codexbar_dir: str = ""
    python: str | None = None

    def get(self, alias: str) -> Account:
        for a in self.accounts:
            if a.alias == alias:
                return a
        raise ConfigError(f"unknown account: {alias}")

    def find(self, name: str) -> Account | None:
        """Account by alias, legacy bin name or label (case-insensitive); then alias/label
        ignoring case, spaces and dashes (legacy `zed-agent -a claude2` -> label "Claude 2")."""
        for a in self.accounts:
            if name in (a.alias, a.bin) or name.lower() == a.label.lower():
                return a
        norm = lambda s: re.sub(r"[\s-]", "", s).lower()  # noqa: E731
        for a in self.accounts:
            if norm(name) in (norm(a.alias), norm(a.label)):
                return a
        return None

    @property
    def primary(self) -> Account:
        return next(a for a in self.accounts if a.is_primary)

    @property
    def workers(self) -> list:
        return [a for a in self.accounts if not a.is_primary]

    def by_config_dir(self, path: str | None) -> Account | None:
        for a in self.accounts:
            if same_dir(a.config_dir, path):
                return a
        return None

    def account_dir(self, alias: str) -> str:
        return os.path.join(self.cache_dir, alias)

    def snapshot_path(self, alias: str) -> str:
        return os.path.join(self.account_dir(alias), "ratelimit.json")

    def link_path(self, name: str) -> str:
        return os.path.join(self.bin_dir, name)

    def tribe_cmd(self) -> str:
        """Command line prefix used in generated hooks/statusLine entries."""
        return self.link_path("tribe")

    def resolve_claude_bin(self) -> str | None:
        """tribe.claude_bin, else ~/.local/bin/claude, else first non-tribe `claude` in PATH."""
        if self.claude_bin:
            return self.claude_bin if os.access(self.claude_bin, os.X_OK) else None
        cands = [expand("~/.local/bin/claude")]
        for d in os.environ.get("PATH", "").split(os.pathsep):
            if d:
                cands.append(os.path.join(d, "claude"))
        for c in cands:
            if os.path.isfile(c) and os.access(c, os.X_OK) and os.path.realpath(c) != TRIBE_EXE:
                return c
        return None


def config_path() -> str:
    if os.environ.get("TRIBE_CONFIG"):
        return expand(os.environ["TRIBE_CONFIG"])
    base = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return expand(os.path.join(base, "claude-tribe", "accounts.toml"))


def _str(d: dict, key: str, ctx: str, required=False):
    v = d.get(key)
    if v is None:
        if required:
            raise ConfigError(f"{ctx}: missing '{key}'")
        return None
    if not isinstance(v, str) or not v:
        raise ConfigError(f"{ctx}: '{key}' must be a non-empty string")
    return v


def parse(data: dict, path: str = "<memory>") -> Config:
    t = data.get("tribe") or {}
    serve = t.get("serve") or {}
    usage = t.get("usage") or {}
    swiftbar = t.get("swiftbar") or {}
    codexbar = t.get("codexbar") or {}
    la = t.get("launchagent") or {}
    cfg = Config(
        path=path,
        accounts=[],
        bin_dir=expand(t.get("bin_dir", "~/.local/bin")),
        cache_dir=expand(t.get("cache_dir", "~/.cache/claude-tribe")),
        port=int(serve.get("port", 47821)),
        ttl=float(usage.get("ttl", 300)),
        force_floor=float(usage.get("force_floor", 120)),
        claude_bin=expand(t["claude_bin"]) if t.get("claude_bin") else None,
        launchagent_label=la.get("label", "dev.claude-tribe.usage"),
        swiftbar_dir=expand(swiftbar.get("plugin_dir", "~/Library/Application Support/SwiftBar/Plugins")),
        codexbar_dir=expand(codexbar.get("providers_dir", "~/.config/codexbar/providers")),
        python=expand(t["python"]) if t.get("python") else None,
    )
    raw = data.get("account")
    if not isinstance(raw, list) or not raw:
        raise ConfigError("at least one [[account]] is required")
    for i, a in enumerate(raw):
        ctx = f"account #{i + 1}"
        alias = _str(a, "alias", ctx, required=True)
        if not ALIAS_RE.match(alias):
            raise ConfigError(f"{ctx}: alias must match [a-z0-9-]+")
        ctx = f"account '{alias}'"
        role = a.get("role")
        if role not in ("primary", "worker"):
            raise ConfigError(f"{ctx}: role must be 'primary' or 'worker'")
        integ = {k: False for k in INTEGRATIONS}
        if role == "worker":
            integ["statusline"] = integ["tap"] = True
        for k, v in (a.get("integrations") or {}).items():
            if k not in INTEGRATIONS:
                raise ConfigError(f"{ctx}: unknown integration '{k}'")
            integ[k] = bool(v)
        zed = a.get("zed") or {}
        sync = a.get("sync") or {}
        cfg.accounts.append(Account(
            alias=alias,
            config_dir=expand(_str(a, "config_dir", ctx, required=True)),
            role=role,
            bin=_str(a, "bin", ctx),
            label=_str(a, "label", ctx) or alias,
            zed_agent_name=_str(zed, "agent_name", ctx),
            zed_keybinding=_str(zed, "keybinding", ctx),
            integrations=integ,
            sync_from=_str(sync, "from", ctx),
            sync_plugins=list(sync.get("plugins", [])),
            sync_share=list(sync.get("share", DEFAULT_SHARE)),
        ))
    validate(cfg)
    return cfg


def validate(cfg: Config) -> None:
    aliases = [a.alias for a in cfg.accounts]
    dup = {x for x in aliases if aliases.count(x) > 1}
    if dup:
        raise ConfigError(f"duplicate alias: {', '.join(sorted(dup))}")
    if sum(a.is_primary for a in cfg.accounts) != 1:
        raise ConfigError("exactly one account must have role = \"primary\"")
    dirs = [os.path.realpath(a.config_dir) for a in cfg.accounts]
    if len(set(dirs)) != len(dirs):
        raise ConfigError("two accounts share the same config_dir")
    names: dict = {}
    for a in cfg.accounts:
        for n in filter(None, (a.launcher, a.acp_name, a.bin)):
            if n in RESERVED or (n in names and names[n] != a.alias):
                raise ConfigError(f"command name '{n}' of account '{a.alias}' collides with another name")
            names[n] = a.alias
        if a.sync_from and a.sync_from not in aliases:
            raise ConfigError(f"account '{a.alias}': sync.from '{a.sync_from}' is not an alias")
        if a.sync_from == a.alias:
            raise ConfigError(f"account '{a.alias}': sync.from cannot be itself")


def load(path: str | None = None) -> Config:
    path = path or config_path()
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"config not found: {path} (copy accounts.example.toml there)")
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}")
    return parse(data, path)


