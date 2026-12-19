"""Per-account plan usage: push snapshots, read-only Keychain token, usage API, TTL cache.

Never refreshes, copies or prints OAuth tokens. At most one API call per account per TTL
(per-account flock shared by `usage`, `serve` and hooks); 429s back off a full TTL.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone

from . import fsutil, snapshot
from .config import Config

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
OAUTH_BETA = "oauth-2025-04-20"
USER_AGENT = "claude-tribe/0.1"
STALE_AFTER = 3600.0  # data older than this is served as "stale"
WEEK = 7 * 86400.0
PACE_SUPPRESS = 24 * 3600.0
PACE_AHEAD = 15.0
SWITCH_ERROR = {"schemaVersion": 1, "error": {
    "type": "SwitchingDisabled",
    "message": "Account switching is disabled: claude-tribe only monitors accounts; "
               "each account keeps its own Claude Code login."}}


# ---------------------------------------------------------------- fetching

def keychain_service(config_dir: str) -> str:
    """Claude Code's per-config-dir Keychain service name."""
    d = unicodedata.normalize("NFC", config_dir)
    return "Claude Code-credentials-" + hashlib.sha256(d.encode()).hexdigest()[:8]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # a redirect becomes an HTTPError: the token never leaves the first host


def request_usage(token: str) -> dict:
    req = urllib.request.Request(USAGE_URL, headers={"anthropic-beta": OAUTH_BETA, "User-Agent": USER_AGENT})
    req.add_unredirected_header("Authorization", f"Bearer {token}")
    with urllib.request.build_opener(_NoRedirect).open(req, timeout=10) as r:
        return json.loads(r.read().decode())


def keychain_fetch(acc) -> tuple:
    """Default fetcher: (raw usage dict | None, error kind | None). Never logs secrets."""
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", keychain_service(acc.config_dir), "-w"],
                           capture_output=True, text=True, timeout=10)
    except Exception:
        return None, "no_credentials"
    if r.returncode != 0:
        return None, "no_credentials"
    try:
        oa = json.loads(r.stdout)["claudeAiOauth"]
        token = oa["accessToken"]
    except Exception:
        return None, "no_credentials"
    if oa.get("expiresAt") and oa["expiresAt"] / 1000 < time.time():
        return None, "token_expired"  # Claude Code renews it; tribe never does
    try:
        return request_usage(token), None
    except urllib.error.HTTPError as e:
        return None, f"http-{e.code}"
    except Exception as e:
        return None, type(e).__name__


def normalize_raw(data) -> dict | None:
    """Keep the five_hour/seven_day windows of a usage API response."""
    if not isinstance(data, dict):
        return None
    out = {}
    for k in snapshot.WINDOWS:
        w = data.get(k)
        if isinstance(w, dict) and "utilization" in w:
            out[k] = {"utilization": w["utilization"], "resets_at": w.get("resets_at")}
    return out or None


# ---------------------------------------------------------------- cache

class Store:
    def __init__(self, cfg: Config, fetcher=keychain_fetch, clock=time.time):
        self.cfg, self.fetcher, self.clock = cfg, fetcher, clock

    def cache_path(self, alias):
        return os.path.join(self.cfg.account_dir(alias), "usage.json")

    def lock_path(self, alias):
        return os.path.join(self.cfg.cache_dir, f"{alias}.lock")

    def load(self, alias) -> dict:
        c = fsutil.read_json(self.cache_path(alias), {})
        return c if isinstance(c, dict) else {}

    def save(self, alias, c):
        fsutil.ensure_private_dir(self.cfg.account_dir(alias))
        fsutil.write_json(self.cache_path(alias), c, 0o600)

    def _locked(self, alias):
        fsutil.ensure_private_dir(self.cfg.cache_dir)
        lk = open(self.lock_path(alias), "a")
        fcntl.flock(lk, fcntl.LOCK_EX)
        return lk

    def _snapshot_newer(self, alias, c):
        snap = snapshot.read(self.cfg.snapshot_path(alias))
        if snap and snap[0] > c.get("fetched_at", 0):
            return {"raw": snap[1], "fetched_at": snap[0], "source": snap[2]}
        return None

    def state(self, acc, mode: str = "auto") -> dict:
        """mode: auto (poll after TTL), force (poll after force_floor), cached (never poll, never write)."""
        alias = acc.alias
        c = self.load(alias)
        newer = self._snapshot_newer(alias, c)
        if mode == "cached":
            return newer or c
        if newer:
            with self._locked(alias):
                c = self.load(alias)
                newer = self._snapshot_newer(alias, c)
                if newer:
                    c = newer
                    self.save(alias, c)
        wait = self.cfg.force_floor if mode == "force" else self.cfg.ttl
        if self.clock() - max(c.get("fetched_at", 0), c.get("attempt_at", 0)) < wait:
            return c
        with self._locked(alias):
            c = self.load(alias)
            now = self.clock()
            if now - max(c.get("fetched_at", 0), c.get("attempt_at", 0)) >= wait:
                raw, err = self.fetcher(acc)
                raw = normalize_raw(raw) if raw is not None else None
                if raw is not None:
                    c = {"raw": raw, "fetched_at": now, "source": "api"}
                else:
                    c["attempt_at"] = now
                    c["error"] = err or "bad-response"
                self.save(alias, c)
            return c


# ---------------------------------------------------------------- compact payload (serve / --json)

def iso_z(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def _window(raw, key):
    w = (raw or {}).get(key)
    if not w or w.get("utilization") is None:
        return None
    return {"usedPercent": w["utilization"], "resetsAt": w.get("resets_at")}


def status_of(c: dict, now: float) -> str:
    fetched = c.get("fetched_at")
    if not c.get("raw"):
        err = c.get("error")
        return err if err in ("no_credentials", "token_expired") else "error"
    if not fetched or now - fetched > STALE_AFTER:
        return "stale"
    return "ok"


def compact(cfg: Config, acc, c: dict, now: float) -> dict:
    fetched = c.get("fetched_at")
    raw = c.get("raw")
    status = status_of(c, now)
    out = {"account": acc.alias, "label": acc.label, "status": status, "fetchedAt": iso_z(fetched),
           "ageSeconds": round(now - fetched, 1) if fetched else None,
           "fiveHour": _window(raw, "five_hour"), "sevenDay": _window(raw, "seven_day"),
           "source": c.get("source", "api")}
    if c.get("error") and status != "ok":
        out["lastError"] = c["error"]
    last = max(c.get("fetched_at", 0), c.get("attempt_at", 0))
    out["nextAutoInSeconds"] = max(0, round(cfg.ttl - (now - last)))
    out["nextForceInSeconds"] = max(0, round(cfg.force_floor - (now - last)))
    if c.get("error") and c.get("attempt_at", 0) > (fetched or 0):
        out["lastAttemptError"] = c["error"]
        out["lastAttemptAgeSeconds"] = round(now - c["attempt_at"], 1)
    return out


# ---------------------------------------------------------------- cswap-shaped JSON (--codexbar)

def _parse_iso(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def countdown(seconds: float) -> str:
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {rem // 60}m"
    return f"{rem // 60}m"


def clock(ts: float, now: float) -> str:
    r, n = datetime.fromtimestamp(ts).astimezone(), datetime.fromtimestamp(now).astimezone()
    if r.date() == n.date():
        return r.strftime("%H:%M")
    return r.strftime(f"%b {r.day} %H:%M")


def pace_fields(pct, resets_at, fetched_at) -> dict:
    """Weekly pace like cswap: expected share of the week elapsed at fetch time."""
    reset = _parse_iso(resets_at)
    if not isinstance(pct, (int, float)) or reset is None or fetched_at is None:
        return {}
    remaining = (reset - fetched_at) % WEEK
    elapsed = 0.0 if remaining == 0 else WEEK - remaining
    if elapsed < PACE_SUPPRESS:
        return {}
    expected = min(100.0, elapsed / WEEK * 100.0)
    out = {"expectedPct": round(expected, 1), "aheadOfPace": (float(pct) - expected) >= PACE_AHEAD}
    if elapsed > 0 and pct > 0:
        rate = pct / elapsed
        left = 100.0 - pct
        eta = fetched_at if left <= 0 else fetched_at + left / rate
        out["projectedExhaustionAt"] = iso_z(eta)
        out["willLastToReset"] = pct + rate * (WEEK - elapsed) <= 100.0
    elif pct <= 0:
        out["willLastToReset"] = True
    return out


def usage_json(raw: dict, fetched_at, now) -> dict:
    out = {}
    for key, name in (("five_hour", "fiveHour"), ("seven_day", "sevenDay")):
        w = raw.get(key)
        if not w:
            continue
        j = {"pct": w.get("utilization")}
        reset = _parse_iso(w.get("resets_at"))
        if w.get("resets_at"):
            j["resetsAt"] = w["resets_at"]
        if reset is not None:
            j["countdown"], j["clock"] = countdown(reset - now), clock(reset, now)
        if key == "seven_day":
            j.update(pace_fields(w.get("utilization"), w.get("resets_at"), fetched_at))
        out[name] = j
    return out


def identity(acc) -> tuple:
    """(email, org name, org uuid) of the logged-in account. Reads only `oauthAccount`
    from the profile's .claude.json; the file is never printed or logged."""
    try:
        with open(os.path.join(acc.config_dir, ".claude.json")) as f:
            a = json.load(f)["oauthAccount"]
        return a.get("emailAddress") or acc.label, a.get("organizationName") or "", a.get("organizationUuid") or ""
    except Exception:
        return acc.label, "", ""


def codexbar_row(number: int, acc, c: dict, now: float, ident=None) -> dict:
    email, org, org_uuid = ident or identity(acc)
    raw, fetched = c.get("raw"), c.get("fetched_at")
    age = (now - fetched) if fetched else None
    usage = usage_json(raw, fetched, now) if raw else None
    fresh = usage is not None and age is not None and age <= STALE_AFTER
    err = c.get("error")
    if fresh:
        status = "ok"
    elif err in ("no_credentials", "token_expired"):
        status = err
    else:
        status = "unavailable"
    row = {"number": number, "email": email, "organizationName": org, "organizationUuid": org_uuid,
           "isOrganization": bool(org_uuid), "active": acc.is_primary, "usageStatus": status,
           "usage": usage if fresh else None, "alias": acc.alias}
    if fresh:
        row["usageFetchedAt"] = iso_z(fetched)
        row["usageAgeSeconds"] = round(age, 1)
    else:
        if usage is not None and fetched:
            row["lastGoodUsage"] = usage
            row["lastGoodFetchedAt"] = iso_z(fetched)
            row["lastGoodAgeSeconds"] = round(age, 1)
        if status == "unavailable" and err:
            row["usageError"] = err
    return row


def _whole_floats_to_int(x):
    """cswap prints integral numbers as ints (17, not 17.0): keep that rendering."""
    if isinstance(x, dict):
        return {k: _whole_floats_to_int(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_whole_floats_to_int(v) for v in x]
    if isinstance(x, float) and x.is_integer():
        return int(x)
    return x


def codexbar_doc(cfg: Config, states: dict, now: float, ident=None) -> dict:
    """Account numbers follow the config order (primary first in a typical config)."""
    rows = [codexbar_row(i + 1, a, states[a.alias], now, ident(a) if ident else None)
            for i, a in enumerate(cfg.accounts) if a.alias in states]
    active = next((r["number"] for r in rows if r["active"]), None)
    return {"schemaVersion": 1, "activeAccountNumber": active, "accounts": _whole_floats_to_int(rows),
            "supportsAccountSwitching": False}


# ---------------------------------------------------------------- text / quota line

def _fmt_pct(w, missing="?"):
    v = (w or {}).get("usedPercent")
    return f"{round(v)}%" if isinstance(v, (int, float)) else missing


def text_table(payloads: list) -> str:
    lines = [f"{'ACCOUNT':<14}{'5H':>6}{'7D':>6}  {'STATUS':<15}{'SOURCE':<11}AGE"]
    for p in payloads:
        age = p.get("ageSeconds")
        age_s = "-" if age is None else countdown(age) if age >= 60 else f"{int(age)}s"
        lines.append(f"{p['account']:<14}{_fmt_pct(p['fiveHour']):>6}{_fmt_pct(p['sevenDay']):>6}  "
                     f"{p['status']:<15}{p.get('source', ''):<11}{age_s}")
        if p.get("lastAttemptError"):
            lines.append(f"{'':<14}last refresh failed: {p['lastAttemptError']}")
    return "\n".join(lines)


def _reset_label(iso):
    ts = _parse_iso(iso) if iso else None
    return datetime.fromtimestamp(ts).strftime("%a %H:%M") if ts else "?"


def quota_line(cfg: Config, payloads: dict, current_dir: str | None) -> str:
    me = cfg.by_config_dir(current_dir)
    parts, scores = [], {}
    for acc in cfg.accounts:
        p = payloads.get(acc.alias) or {}
        ok = p.get("status") == "ok"
        fh, sd = (p.get("fiveHour") if ok else None), (p.get("sevenDay") if ok else None)
        name = "me" if me is not None and acc.alias == me.alias else acc.launcher
        parts.append(f"{name}: 5h {_fmt_pct(fh, '?%')} (reset {_reset_label((fh or {}).get('resetsAt'))}), "
                     f"7d {_fmt_pct(sd, '?%')} (reset {_reset_label((sd or {}).get('resetsAt'))})")
        candidate = not acc.is_primary and (me is None or acc.alias != me.alias)
        if candidate and fh and sd:
            scores[acc.alias] = (2 * sd["usedPercent"] + fh["usedPercent"]) / 3  # weekly weighs more
    line = "[quota] " + " | ".join(parts)
    n_candidates = sum(1 for a in cfg.workers if me is None or a.alias != me.alias)
    if n_candidates >= 2 and scores:
        line += f" | least loaded worker: {cfg.get(min(scores, key=scores.get)).launcher}"
    return line


def cmd_quota_line(cfg_loader, out=None) -> int:
    """Never polls, never blocks a prompt, always exits 0 (empty output on any failure)."""
    out = out or sys.stdout
    try:
        cfg = cfg_loader()
        store = Store(cfg, fetcher=lambda acc: (None, "no-poll"))
        now = time.time()
        payloads = {a.alias: compact(cfg, a, store.state(a, "cached"), now) for a in cfg.accounts}
        out.write(quota_line(cfg, payloads, os.environ.get("CLAUDE_CONFIG_DIR")) + "\n")
    except Exception:
        pass
    return 0


# ---------------------------------------------------------------- `tribe usage`

USAGE_HELP = "usage: tribe usage [--json | --codexbar] [--account ALIAS] [--force]"
CSWAP_READ_ARGS = {"--list", "list", "--json", "--version"}


def cmd_usage(cfg: Config, args: list, store: Store | None = None, out=None) -> int:
    out = out or sys.stdout
    store = store or Store(cfg)
    fmt, account, force, extra = "text", None, False, []
    it = iter(args)
    for a in it:
        if a == "--json":
            fmt = "json" if fmt == "text" else fmt
        elif a == "--codexbar":
            fmt = "codexbar"
        elif a == "--force":
            force = True
        elif a == "--account":
            account = next(it, None)
        elif a.startswith("--account="):
            account = a.split("=", 1)[1]
        elif a in ("-h", "--help"):
            print(USAGE_HELP, file=out)
            return 0
        else:
            extra.append(a)
    if fmt == "codexbar":
        # CodexBar calls the entrypoint with cswap-style arguments: only read-only ones pass.
        bad = [a for a in extra if a not in CSWAP_READ_ARGS]
        if bad:
            if "--json" in args:
                print(json.dumps(SWITCH_ERROR), file=out)
            else:
                print("Account switching is disabled", file=sys.stderr)
            return 1
        if "--version" in extra and "--list" not in extra and "list" not in extra:
            print("tribe 0.1", file=out)
            return 0
    elif extra:
        print(USAGE_HELP, file=sys.stderr)
        return 2
    accounts = cfg.accounts
    if account:
        acc = cfg.find(account)
        if acc is None:
            print(f"tribe usage: unknown account '{account}'", file=sys.stderr)
            return 2
        accounts = [acc]
    mode = "force" if force else "auto"
    states = {a.alias: store.state(a, mode) for a in accounts}
    now = store.clock()
    if fmt == "codexbar":
        print(json.dumps(codexbar_doc(cfg, states, now), indent=2), file=out)
        return 0
    payloads = [compact(cfg, a, states[a.alias], now) for a in accounts]
    if fmt == "json":
        doc = payloads[0] if account else payloads
        print(json.dumps(doc, separators=(",", ":")), file=out)
    else:
        print(text_table(payloads), file=out)
    return 0
