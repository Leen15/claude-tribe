import io
import json
import os
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from helpers import TempHome, WORKER2, fixture

from tribe import serve, snapshot, usage

API = json.load(open(fixture("usage_api.json")))
LEGACY_SERVE_KEYS = {"status", "fetchedAt", "ageSeconds", "fiveHour", "sevenDay", "source",
                     "nextAutoInSeconds", "nextForceInSeconds"}


class Clock:
    def __init__(self, t=2_000_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeFetcher:
    def __init__(self, results):
        self.results, self.calls = list(results), 0

    def __call__(self, acc):
        self.calls += 1
        return self.results.pop(0) if self.results else (API, None)


class StoreTest(TempHome):
    def store(self, results=()):
        self.clock, self.fetch = Clock(), FakeFetcher(results)
        return usage.Store(self.cfg(), fetcher=self.fetch, clock=self.clock)

    def test_keychain_service_name(self):
        # Claude Code's scheme: sha256 of the NFC config dir, first 8 hex chars.
        import hashlib
        d = "/Users/someone/.claude-work"
        self.assertEqual(usage.keychain_service(d),
                         "Claude Code-credentials-" + hashlib.sha256(d.encode()).hexdigest()[:8])

    def test_ttl_one_call(self):
        st = self.store()
        acc = self.cfg().get("worker1")
        c = st.state(acc)
        self.assertEqual(c["source"], "api")
        self.clock.t += 299
        st.state(acc)
        self.assertEqual(self.fetch.calls, 1)
        self.clock.t += 2
        st.state(acc)
        self.assertEqual(self.fetch.calls, 2)

    def test_429_backoff_full_ttl_and_force_floor(self):
        st = self.store([(None, "http-429")])
        acc = self.cfg().get("worker1")
        c = st.state(acc)
        self.assertEqual(c["error"], "http-429")
        p = usage.compact(st.cfg, acc, c, self.clock())
        self.assertEqual(p["status"], "error")
        self.clock.t += 119
        st.state(acc, "force")
        self.assertEqual(self.fetch.calls, 1)  # force floor 120 s
        self.clock.t += 2
        st.state(acc, "force")
        self.assertEqual(self.fetch.calls, 2)

    def test_stale_data_kept_with_last_attempt_error(self):
        st = self.store([(API, None), (None, "http-429")])
        acc = self.cfg().get("worker1")
        st.state(acc)
        self.clock.t += 400
        c = st.state(acc)
        p = usage.compact(st.cfg, acc, c, self.clock())
        self.assertEqual(p["status"], "ok")
        self.assertEqual(p["lastAttemptError"], "http-429")
        self.assertEqual(p["fiveHour"], {"usedPercent": 11, "resetsAt": "2030-03-17T15:20:00+00:00"})
        self.assertTrue(LEGACY_SERVE_KEYS <= set(p))  # superset of the legacy service payload
        self.clock.t += 3600
        p = usage.compact(st.cfg, acc, st.state(acc, "cached"), self.clock())
        self.assertEqual(p["status"], "stale")

    def test_token_expired_no_credentials(self):
        st = self.store([(None, "token_expired")])
        acc = self.cfg().get("worker1")
        self.assertEqual(usage.compact(st.cfg, acc, st.state(acc), self.clock())["status"], "token_expired")

    def test_snapshot_newer_than_cache_is_adopted(self):
        st = self.store()
        acc = self.cfg().get("worker1")
        snapshot.write(st.cfg.snapshot_path("worker1"),
                       {"unifiedWindows": {"five_hour": {"utilization": 0.3, "resetsAt": 2000003600}}},
                       "statusline", now=self.clock())
        c = st.state(acc)
        self.assertEqual(self.fetch.calls, 0)  # fresh snapshot: no API call
        self.assertEqual(c["source"], "statusline")
        self.assertEqual(c["raw"]["five_hour"]["utilization"], 30.0)

    def test_cached_mode_never_polls_or_writes(self):
        st = self.store()
        acc = self.cfg().get("worker1")
        st.state(acc, "cached")
        self.assertEqual(self.fetch.calls, 0)
        self.assertFalse(os.path.exists(st.cache_path("worker1")))

    def test_shape_mismatch_falls_back(self):
        p = os.path.join(self.home, "snap.json")
        with open(p, "w") as f:
            json.dump({"updatedAt": 1, "rate_limit_info": {"unifiedWindows": [1, 2]}}, f)
        self.assertIsNone(snapshot.read(p))


class CodexbarTest(TempHome):
    def doc(self):
        from datetime import datetime, timezone
        cfg = self.cfg()
        now = datetime(2030, 3, 17, 10, 53, 8, tzinfo=timezone.utc).timestamp()
        st = {"main": {"raw": usage.normalize_raw(API), "fetched_at": now - 621.1, "source": "api"},
              "worker1": {"raw": {"five_hour": {"utilization": 6.0, "resets_at": "2030-03-17T15:50:00+00:00"},
                                  "seven_day": {"utilization": 21.0, "resets_at": "2030-03-18T03:00:00+00:00"}},
                          "fetched_at": now - 11.8, "source": "tap"}}
        ident = lambda a: (f"{a.alias}@example.com", "Example Org", "uuid-" + a.alias)  # noqa: E731
        return usage.codexbar_doc(cfg, st, now, ident)

    def shape(self, x):
        if isinstance(x, dict):
            return {k: self.shape(v) for k, v in x.items()}
        if isinstance(x, list):
            return [self.shape(v) for v in x]
        return "num" if isinstance(x, (int, float)) and not isinstance(x, bool) else type(x).__name__

    def test_matches_golden_shape(self):
        golden = json.load(open(fixture("codexbar-list.golden.json")))
        doc = self.doc()
        self.assertEqual(list(doc), list(golden))
        self.assertIs(doc["supportsAccountSwitching"], False)
        for got, exp in zip(doc["accounts"], golden["accounts"]):
            self.assertEqual(list(got), list(exp))
            self.assertEqual(list(got["usage"]["fiveHour"]), list(exp["usage"]["fiveHour"]))
            self.assertEqual(set(got["usage"]["sevenDay"]), set(exp["usage"]["sevenDay"]))
        self.assertEqual(self.shape(doc["accounts"][0]), self.shape(golden["accounts"][0]))
        self.assertTrue(doc["accounts"][0]["usageFetchedAt"].endswith("Z"))
        self.assertIsInstance(doc["accounts"][1]["usage"]["fiveHour"]["pct"], int)  # 6.0 -> 6 like cswap
        self.assertTrue(doc["accounts"][0]["usage"]["fiveHour"]["resetsAt"].endswith("+00:00"))

    def test_stale_row_uses_last_good(self):
        cfg = self.cfg()
        row = usage.codexbar_row(2, cfg.get("worker1"),
                                 {"raw": usage.normalize_raw(API), "fetched_at": 1.0, "error": "http-429"},
                                 5000.0, ("w@example.com", "", ""))
        self.assertIsNone(row["usage"])
        self.assertEqual(row["usageStatus"], "unavailable")
        self.assertEqual(row["usageError"], "http-429")
        self.assertIn("lastGoodUsage", row)
        self.assertFalse(row["isOrganization"])

    def test_switch_arguments_rejected(self):
        cfg = self.cfg()
        out = io.StringIO()
        rc = usage.cmd_usage(cfg, ["--codexbar", "--switch", "2", "--json"], store=mock.Mock(), out=out)
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out.getvalue())["error"]["type"], "SwitchingDisabled")
        rc = usage.cmd_usage(cfg, ["--codexbar", "--version"], store=mock.Mock(), out=io.StringIO())
        self.assertEqual(rc, 0)


class QuotaLineTest(TempHome):
    def seed(self, cfg, alias, fh, sd, age=10.0):
        st = usage.Store(cfg)
        st.save(alias, {"raw": {"five_hour": {"utilization": fh, "resets_at": "2030-03-17T15:20:00+00:00"},
                                "seven_day": {"utilization": sd, "resets_at": "2030-03-19T23:00:00+00:00"}},
                        "fetched_at": time.time() - age, "source": "api"})

    def test_line_and_never_polls(self):
        cfg = self.cfg()
        self.seed(cfg, "main", 11, 53)
        os.environ["CLAUDE_CONFIG_DIR"] = cfg.primary.config_dir
        out = io.StringIO()
        with mock.patch.object(usage, "keychain_fetch", side_effect=AssertionError("polled")), \
                mock.patch.object(usage.Store, "_locked", side_effect=AssertionError("locked")):
            self.assertEqual(usage.cmd_quota_line(lambda: cfg, out), 0)
        line = out.getvalue().strip()
        self.assertTrue(line.startswith("[quota] me: 5h 11% (reset "), line)
        self.assertIn("claude-worker1: 5h ?% (reset ?), 7d ?% (reset ?)", line)
        self.assertNotIn("least loaded", line)  # only one candidate

    def test_never_fails(self):
        def boom():
            raise RuntimeError("broken config")
        out = io.StringIO()
        self.assertEqual(usage.cmd_quota_line(boom, out), 0)
        self.assertEqual(out.getvalue(), "")

    def test_cli_exit_zero_on_missing_config(self):
        import subprocess
        from helpers import TRIBE
        r = subprocess.run([TRIBE, "quota-line"], env=dict(os.environ, TRIBE_CONFIG="/nonexistent.toml"),
                           capture_output=True, text=True, timeout=10)
        self.assertEqual((r.returncode, r.stdout), (0, ""))


class QuotaLineTwoWorkersTest(QuotaLineTest):
    extra = WORKER2

    def test_least_loaded_marker(self):
        cfg = self.cfg()
        self.seed(cfg, "worker1", 90, 10)  # score (20 + 90) / 3 = 36.7
        self.seed(cfg, "worker2", 5, 40)   # score (80 + 5) / 3 = 28.3
        os.environ["CLAUDE_CONFIG_DIR"] = cfg.primary.config_dir
        out = io.StringIO()
        usage.cmd_quota_line(lambda: cfg, out)
        self.assertTrue(out.getvalue().strip().endswith("least loaded worker: claude-worker2"), out.getvalue())

    def test_current_worker_is_not_a_candidate(self):
        cfg = self.cfg()
        self.seed(cfg, "worker1", 1, 1)
        self.seed(cfg, "worker2", 5, 40)
        p = {a.alias: usage.compact(cfg, a, usage.Store(cfg).state(a, "cached"), time.time()) for a in cfg.accounts}
        line = usage.quota_line(cfg, p, cfg.get("worker1").config_dir)
        self.assertIn("me: 5h 1%", line)
        self.assertNotIn("least loaded", line)  # one candidate left (worker2); primary never a candidate

    def test_line_and_never_polls(self):
        pass


class StatuslineTest(TempHome):
    def test_writes_snapshot_and_prints(self):
        cfg = self.cfg()
        os.environ["CLAUDE_CONFIG_DIR"] = cfg.get("worker1").config_dir
        out = io.StringIO()
        snapshot.cmd_statusline(cfg, open(fixture("statusline_input.json")), out)
        self.assertEqual(out.getvalue().strip(), "Worker 1 · Opus · 5h 12% · 7d 55%")
        ts, raw, src = snapshot.read(cfg.snapshot_path("worker1"))
        self.assertEqual(src, "statusline")
        self.assertEqual(raw["five_hour"]["utilization"], 12.4)
        self.assertEqual(raw["seven_day"]["utilization"], 55.0)

    def test_unknown_profile_or_bad_input(self):
        cfg = self.cfg()
        out = io.StringIO()
        snapshot.cmd_statusline(cfg, io.StringIO("not json"), out)
        self.assertEqual(out.getvalue().strip(), "Claude")
        self.assertFalse(os.path.exists(cfg.snapshot_path("worker1")))


class ServeTest(TempHome):
    def test_endpoints(self):
        cfg = self.cfg()
        st = usage.Store(cfg, fetcher=lambda a: (API, None))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(cfg, st))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            one = json.load(urllib.request.urlopen(base + "/usage?account=worker1"))
            self.assertEqual(one["account"], "worker1")
            self.assertTrue(LEGACY_SERVE_KEYS <= set(one))
            many = json.load(urllib.request.urlopen(base + "/usage"))
            self.assertEqual([p["account"] for p in many], ["main", "worker1"])
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(base + "/usage?account=nope")
            self.assertEqual(e.exception.code, 404)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
