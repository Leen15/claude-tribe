"""Push snapshots of plan usage (<cache>/<alias>/ratelimit.json) and the statusline command.

File format (compatible with the claude-delegate rate-limit file):
  {"updatedAt": epoch, "source": "tap"|"statusline",
   "rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization": 0..1, "resetsAt": epoch}, ...}}}
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone

from . import fsutil

WINDOWS = ("five_hour", "seven_day")


def write(path: str, rate_limit_info: dict, source: str, now: float | None = None) -> None:
    fsutil.ensure_private_dir(os.path.dirname(path))
    body = {"updatedAt": int(now if now is not None else time.time()), "source": source,
            "rate_limit_info": rate_limit_info}
    fsutil.atomic_write(path, json.dumps(body, separators=(",", ":")), 0o600)


def read(path: str):
    """Return (epoch, raw, source) with raw in usage-API shape
    ({"five_hour": {"utilization": 0..100, "resets_at": iso}}), or None.

    `unifiedWindows` is internal to Claude Code: any shape mismatch yields None."""
    try:
        with open(path) as f:
            d = json.load(f)
        ts = float(d["updatedAt"])
        wins = d["rate_limit_info"]["unifiedWindows"]
        raw = {}
        for k in WINDOWS:
            w = wins.get(k)
            if not isinstance(w, dict):
                continue
            raw[k] = {"utilization": round(float(w["utilization"]) * 100, 1),
                      "resets_at": datetime.fromtimestamp(int(w["resetsAt"]), timezone.utc).isoformat()}
    except Exception:
        return None
    if not raw:
        return None
    return ts, raw, d.get("source") or "tap"


def store_event_line(line: bytes | str, path: str) -> bool:
    """Persist a stream-json `rate_limit_event` line; never raises."""
    try:
        ev = json.loads(line)
        if not isinstance(ev, dict) or ev.get("type") != "rate_limit_event":
            return False
        info = ev.get("rate_limit_info")
        if not isinstance(info, dict) or not info:
            return False
        write(path, info, "tap")
        return True
    except Exception:
        return False


def statusline_text(data: dict, label: str) -> tuple[str, dict]:
    """Return (status text, unifiedWindows dict) from Claude Code's statusline input."""
    rl = data.get("rate_limits") or {}
    wins, parts = {}, []
    for key, short in (("five_hour", "5h"), ("seven_day", "7d")):
        w = rl.get(key) or {}
        pct, reset = w.get("used_percentage"), w.get("resets_at")
        if not isinstance(pct, (int, float)) or isinstance(pct, bool):
            continue
        parts.append(f"{short} {round(pct)}%")
        if reset is not None:
            wins[key] = {"utilization": float(pct) / 100, "resetsAt": int(reset)}
    model = (data.get("model") or {}).get("display_name") or ""
    return " · ".join([label] + ([model] if model else []) + parts), wins


def cmd_statusline(cfg, stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    try:
        data = json.load(stdin)
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    acc = cfg.by_config_dir(os.environ.get("CLAUDE_CONFIG_DIR")) if cfg else None
    text, wins = statusline_text(data, acc.label if acc else "Claude")
    if acc and wins:
        try:
            write(cfg.snapshot_path(acc.alias), {"unifiedWindows": wins}, "statusline")
        except Exception:
            pass
    print(text, file=stdout)
    return 0
