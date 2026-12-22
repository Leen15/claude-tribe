# claude-tribe — design

Command: `tribe`.

## 1. Problem

Running more than one Claude Code account on one machine (for example an
orchestrator account plus one or more worker accounts) currently takes a pile of
loosely coupled scripts: launchers, a Zed ACP wrapper, a profile sync script, a
usage tap, a statusline script, a loopback usage service, a menu bar plugin, a
CodexBar provider, a prompt hook and a Zed thread opener. They hard-code paths,
account names and ports, depend on a third-party tool (`claude-swap`, `cswap`)
that keeps its own refreshing copy of the primary account's OAuth token, and are
not shareable.

## 2. Goals and non-goals

Goals
- One config file describes N accounts; everything else is derived from it.
- One stdlib-only Python CLI replaces every script and removes `cswap`.
- Usage monitoring for every account, read-only with respect to credentials.
- Optional integrations (Zed, SwiftBar, CodexBar, prompt hook) enabled per account.
- Idempotent `tribe install`; safe to re-run; never clobbers foreign files.
- No personal paths, names, emails or account labels anywhere in the repo.

Non-goals
- Switching accounts, logging in, or refreshing OAuth tokens (Claude Code does that).
- Replacing Claude Code, Zed, CodexBar or SwiftBar; tribe only configures and feeds them.
- Moving the `claude-delegate` plugin in: it stays a separate public plugin. Tribe
  does not choose the worker automatically: the user decides which account a
  delegation uses, per task, by pointing `CLAUDE_DELEGATE_BIN` at that account's
  launcher (`claude-<alias>`). Tribe only provides the launchers and the data:
  with two or more candidate workers, `quota-line` marks the least loaded one
  (weekly weighted above 5 h) so the session can *propose* it.
- Delegation targets: the primary account is never a delegation target unless
  the user explicitly asks for it, and an account never delegates to itself.
  `quota-line` therefore lists, as candidates, only worker accounts other than
  the current one (`CLAUDE_CONFIG_DIR`); the primary is shown for information.
- Windows/Linux support in v1 (Keychain, LaunchAgent, SwiftBar are macOS).
  Linux/other keychain readers (`secret-tool`, credentials file) are out of v1.
  The core (`run`, `sync`, `statusline`, `tap`) should avoid macOS-only code so a
  Linux port is possible later.
- Codex-side tooling (launchers/profiles): out of v1; possible future account type.

## 3. Pieces it replaces

The ad-hoc scripts a multi-account setup typically accumulates, and the `tribe`
command that replaces each one.

| Old piece | What it does | Replaced by |
|---|---|---|
| launcher script | Forces `CLAUDE_CONFIG_DIR` for the worker profile, picks the newest Claude binary shipped by Zed's registry, else `claude` in PATH | `tribe run <alias>` (symlink `claude-<alias>`) |
| ACP wrapper | Starts the newest `claude-agent-acp` from Zed's registry with the worker profile; sets `CLAUDE_CODE_EXECUTABLE` to the usage tap, real binary in a side variable | `tribe acp <alias>` (symlink `claude-<alias>-acp`) |
| profile sync script | Regenerates worker `settings.json` from the primary profile, symlinks memory/handoff/skills/projects/CLAUDE.md, merges MCP server definitions into the worker `.claude.json` | `tribe sync [alias]` |
| usage tap | Pass-through for the Claude binary in stream-json mode; writes the latest `rate_limit_event` to a snapshot file | `tribe tap` |
| statusline script | Writes the same snapshot from the statusline `rate_limits` input | `tribe statusline` |
| cswap monitor wrapper | CodexBar entrypoint: `cswap --list --json` plus an appended extra account, forces `supportsAccountSwitching:false`, rejects switch commands | `tribe usage --codexbar` |
| usage merger + lib | Reads token from Keychain (read-only), polls usage API, TTL cache, adopts worker snapshot | `tribe usage` (internal module) |
| usage HTTP service + LaunchAgent | Loopback `GET /usage`, force-refresh floor, exposes source/next-update hints | `tribe serve` + LaunchAgent written by `tribe install` |
| quota line hook | `UserPromptSubmit` hook printing a one-line `[quota]` summary | `tribe quota-line` |
| Zed thread opener | AppleScript: opens an agent thread via keybinding, optionally types and submits a message | `tribe zed-thread` (symlink `zed-agent` optional) |
| menu bar plugin (SwiftBar) | PIL-rendered card with CodexBar look, countdown, refresh item | `integrations/swiftbar` template installed by `tribe install` (a thin script calling `tribe usage --json`) |
| CodexBar provider JS | Reads loopback `/usage`, maps to CodexBar windows | shipped template, base URL from config |
| `cswap` / `claude-swap` | Primary account list/usage; holds its own refreshing token copy | **removed** (see §10) |

Behaviors to keep (observed): ACP adapter lookup in Zed's registry by `sort -V`
of `v_*` directories (adapter only, see `claude_bin`); per-account Keychain service name derived from the config dir path
(Claude Code's own scheme); 5 min TTL also after errors; forced refresh floor of
120 s; status values `ok|stale|no_credentials|token_expired|error`.

## 4. Config: `~/.config/claude-tribe/accounts.toml`

Location honours `XDG_CONFIG_HOME`; override with `TRIBE_CONFIG`. Parsed with
`tomllib`: **Python ≥ 3.11 is required**, no vendored TOML reader. The system
`/usr/bin/python3` is 3.9 and must never be used: `tribe install` writes the
absolute path of a ≥ 3.11 interpreter into the shims and the LaunchAgent. The repo
ships only `accounts.example.toml`; the real file is never
committed.

Schema

| Key | Scope | Type | Required | Meaning |
|---|---|---|---|---|
| `[tribe]` | global | table | no | global settings |
| `tribe.bin_dir` | global | path | no (`~/.local/bin`) | where symlinks go |
| `tribe.cache_dir` | global | path | no (`~/.cache/claude-tribe`) | snapshots, usage cache, lock files |
| `tribe.serve.port` | global | int | no (`47821`) | loopback port, bound to 127.0.0.1 only |
| `tribe.usage.ttl` / `force_floor` | global | seconds | no (`300` / `120`) | poll TTL and manual refresh floor |
| `tribe.claude_bin` | global | path | no (`~/.local/bin/claude`, the native self-updating install; else the first `claude` in PATH that is not a tribe symlink) | Claude Code binary used by `run`, `acp` and `tap`; never resolved from Zed's registry |
| `[[account]]` | list | table | ≥ 1 | one per account |
| `alias` | account | string `[a-z0-9-]+` | yes | unique id; used in command and file names |
| `config_dir` | account | path | yes | the account's `CLAUDE_CONFIG_DIR` |
| `role` | account | `primary` \| `worker` | yes | exactly one `primary`; workers may be 0..N |
| `bin` | account | string | no | legacy launcher name kept as an extra symlink |
| `label` | account | string | no | display name in usage output (default: alias) |
| `zed.agent_name` | account | string | no | Zed `agent_servers` key / display name |
| `zed.keybinding` | account | string | no | key for `zed-thread` (e.g. `ctrl-alt-2`) |
| `integrations` | account | table of bool | no | `zed`, `swiftbar`, `codexbar`, `quota_line`, `statusline`, `tap` (defaults: all false except `statusline`/`tap` true for workers) |
| `sync.from` | worker | alias | no (the primary) | profile to mirror |
| `sync.plugins` | worker | list | no | plugin ids enabled in the generated settings |
| `sync.share` | worker | list | no | defaults `["CLAUDE.md","handoff","skills","projects"]` |

Validation (fatal at load): duplicate alias, not exactly one primary, two
accounts sharing a `config_dir`, `bin` colliding with a non-tribe file.

Delegation between accounts (claude-delegate plugin):
- The primary profile keeps the plugin as configured by the user.
- A worker profile gets the plugin enabled by `sync` only when at least one
  *other* worker exists, so an interactive worker session (e.g. opened from Zed)
  can delegate to another worker when the user asks.
- `sync` sets `CLAUDE_DELEGATE_BIN` in each profile's `env` to a safe default
  launcher: for the primary, the first worker; for a worker, the first *other*
  worker. The plugin's own default launcher name must never apply,
  because on a worker it could point at the worker itself. The user still picks
  the target per task; the default only avoids a wrong implicit target.
- Hard guards in `tribe run` (code, not prompt rules), applied to headless
  (`-p`) launches:
  - **no self-delegation**: refuse when the caller's `CLAUDE_CONFIG_DIR` equals
    the target account's;
  - **primary protected**: refuse to launch the primary when the caller is a
    worker, unless `TRIBE_ALLOW_PRIMARY=1` is set (only on the user's explicit
    request);
  - **no chains**: `tribe run` exports `TRIBE_DELEGATED=1` to headless runs and
    refuses a headless launch when it is already set, so a delegated run cannot
    delegate again even though the plugin is enabled in its profile.

Example (`accounts.example.toml`)

```toml
# ~/.config/claude-tribe/accounts.toml
[tribe]
bin_dir   = "~/.local/bin"
cache_dir = "~/.cache/claude-tribe"

[tribe.serve]
port = 47821                  # loopback only

[tribe.usage]
ttl = 300                     # seconds between API polls per account
force_floor = 120             # minimum seconds between forced refreshes

[[account]]
alias      = "main"
config_dir = "~/.claude-main"
role       = "primary"
label      = "Main"

  [account.zed]
  agent_name = "Claude Agent"         # key in Zed agent_servers
  keybinding = "ctrl-alt-1"

  [account.integrations]
  zed = true
  codexbar = true
  quota_line = true                   # UserPromptSubmit hook in this profile
  tap = true                          # live usage while running under Zed
  swiftbar = false

[[account]]
alias      = "worker1"
config_dir = "~/.claude-work"
role       = "worker"
bin        = "claude-work"            # optional legacy name, extra symlink
label      = "Worker 1"

  [account.sync]
  from    = "main"
  plugins = ["handoff@example-marketplace"]

  [account.zed]
  agent_name = "Claude Agent (Worker 1)"
  keybinding = "ctrl-alt-2"

  [account.integrations]
  zed = true
  codexbar = true
  swiftbar = true
  statusline = true
  tap = true
```

## 5. Architecture

- One executable Python file `tribe` (plus a small package dir `tribe_lib/` once it
  outgrows one file), **stdlib only**. Optional: Pillow for the SwiftBar card
  (text fallback without it). External tools used: `security` (Keychain),
  `osascript` (zed-thread), `launchctl`.
- **Busybox dispatch**: `main()` inspects `basename(argv[0])`:
  `claude-<alias>` → `run <alias>`; `claude-<alias>-acp` → `acp <alias>`;
  a legacy `bin` name → `run` of its account; `zed-agent` → `zed-thread`;
  anything else (`tribe`) → normal subcommand parsing. Symlinks, not wrappers, so
  `ps` shows the real thing and there is no extra exec hop.
- Data lives in `cache_dir` (0700): `<alias>/ratelimit.json` (tap/statusline
  snapshot), `<alias>/usage.json` (poll cache), `<alias>.lock`.
- Exit codes: 0 ok, 1 runtime error, 2 usage/config error, 127 binary not found.

### Subcommands

| Command | Purpose | Inputs | Outputs | Side effects |
|---|---|---|---|---|
| `tribe run <alias> [args…]` | Launch Claude Code on an account | alias, passthrough args | exec's the binary | sets `CLAUDE_CONFIG_DIR`; binary = `tribe.claude_bin`; works without Zed installed; fails 127 if none |
| `tribe acp <alias> [args…]` | ACP server for Zed (part of the optional Zed module) | alias, args from Zed | exec's newest `claude-agent-acp` from Zed's registry (the only registry dependency) | sets `CLAUDE_CONFIG_DIR`; `CLAUDE_CODE_EXECUTABLE` = `tribe.claude_bin` (the registry's bundled `claude` is never used); if `tap` on: `CLAUDE_CODE_EXECUTABLE=<tribe tap shim>`, real binary in `TRIBE_REAL_EXECUTABLE`. Never spawned or killed by tribe other than via exec |
| `tribe tap` | Pass-through for the Claude binary; harvests `rate_limit_event` | invoked as `CLAUDE_CODE_EXECUTABLE` with the account in env | transparent stdio | atomic write of `<alias>/ratelimit.json`; non-stream-json invocations are plain `execv` (no overhead, no buffering). New sessions also get a one-shot inbox socket `<alias>/inbox/<pid>.sock` (`tribe/inbox.py`): one user message, before the first prompt, 30 s at most; resumed sessions keep an inherited stdin |
| `tribe statusline` | Statusline command for interactive sessions | JSON on stdin (`rate_limits`: `used_percentage` 0-100, `resets_at` epoch) | short status text on stdout | atomic write of the same snapshot file; account from `CLAUDE_CONFIG_DIR` |
| `tribe sync [alias…]` | Make worker profiles mirror the primary | config | per-step log lines | see §7; idempotent; `--dry-run` prints a diff |
| `tribe usage [--json\|--codexbar] [--account A] [--force]` | Print usage for all (or one) account | config, snapshots, Keychain | text table (default), compact JSON, or cswap-shaped JSON | may write `usage.json`; at most one API call per account per TTL |
| `tribe serve` | Loopback HTTP: `GET /usage?account=<alias>[&force=1]` | config | compact JSON per account (all accounts as array if omitted) | binds 127.0.0.1 only; shares cache and locks with `usage` |
| `tribe quota-line` | One-line `[quota] …` for the prompt hook | usage (cache only, never forces a poll) | one line on stdout, empty on any failure | none; always exit 0 so it can never block a prompt |
| `tribe zed-thread [-a alias] [-w title] [-s] [-l] [msg]` | Open a Zed agent thread, optionally submit | msg arg or stdin | none | AppleScript via System Events (needs Accessibility); uses the keybinding from config; never touches adapter processes. Screen locked: no keys, message sent through the tap inbox. `-s` succeeds only once the message is in the new transcript |
| `tribe install [--check\|--uninstall\|--only X]` | Create links, LaunchAgent, integration files | config | actions taken | see §6 |

Compact JSON from `usage --json` / `serve` per account: `status`, `fetchedAt`,
`ageSeconds`, `fiveHour`/`sevenDay` as `{usedPercent, resetsAt}`, `source`
(`tap|statusline|api`), `lastError`, `lastAttemptError`, `nextAutoInSeconds`,
`nextForceInSeconds`. This is a superset of today's service payload, so the
existing CodexBar provider and menu bar plugin keep working unchanged.

## 6. `tribe install`

1. **Symlinks** in `bin_dir`, per account: `claude-<alias>` → tribe (`run`),
   `claude-<alias>-acp` → tribe (`acp`), optional `bin` → tribe. Plus `tribe`
   itself, and `zed-agent` if Zed integration is on.
2. **Pruning**: only symlinks whose target resolves to the tribe executable and
   whose name no longer matches any account are removed. Anything else is left.
3. **Never overwrite foreign files**: an existing regular file, or a symlink
   pointing elsewhere (e.g. `claude`, `claude-swap`, or a not-yet-migrated old
   script), is reported as a conflict and skipped; exit code 1 unless
   `--force-name <name>` is given for that specific name, which first moves the
   file to `<name>.pre-tribe` (never deletes).
4. **LaunchAgent** (only if any integration needs `serve`): label
   `dev.claude-tribe.usage` (configurable; port default 47821, configurable), runs `tribe serve`, `RunAtLoad` +
   `KeepAlive`, logs to `~/Library/Logs/claude-tribe-usage.log`. Loaded with
   `launchctl bootstrap`; reload only if the plist content changed.
5. **Integrations as optional modules**, each independently enabled by config
   and individually removable with `tribe install --uninstall --only <module>`:
   - `zed`: merged fragment (below).
   - `swiftbar`: writes the plugin script (shebang → a Python with Pillow if found)
     into SwiftBar's plugin dir; does not install SwiftBar. The PIL card renderer
     ships in the repo as an optional extra; without Pillow the plugin shows text only.
   - `codexbar`: writes the provider JS into `~/.config/codexbar/providers/`
     and prints the one manual step (set BASE_URL in the UI). **Tribe never reads
     or writes CodexBar's `config.json`** (holds secrets).
   - `quota_line`: ensures a `UserPromptSubmit` hook entry running
     `tribe quota-line` in that profile's `settings.json` (jq-style merge; other
     hooks untouched).
   - `statusline` / `tap`: handled by `sync` (statusline) and `acp` (tap).
6. **Zed settings: merged fragment, never a full copy.** Tribe keeps a generated
   fragment `<cache_dir>/zed-fragment.json` containing `agent_servers.<name>`
   per enabled account (command = symlink path, `env.CLAUDE_CONFIG_DIR` for the
   primary entry if it uses the registry adapter) and the keybinding entries.
   Install deep-merges that fragment into `~/.config/zed/settings.json` and
   `keymap.json`: only keys under tribe-owned `agent_servers` names and
   tribe-tagged keymap entries are added/updated/removed; every other key and the
   file's order are preserved (JSONC comments are not stripped: if the file has
   comments the merge uses a minimal text patch or aborts with the manual
   snippet printed). A timestamped backup is written before the first change.
   By default the primary account gets its own custom agent entry
   (`claude-<primary>-acp`), not the built-in `claude-acp` entry. Custom entries
   have no icon of their own, so one account may instead keep Zed's built-in
   entry: `zed = false` for it, and the tribe variables (`CLAUDE_CONFIG_DIR`,
   `TRIBE_ACCOUNT`, `TRIBE_RATELIMIT_FILE`, `TRIBE_REAL_EXECUTABLE`,
   `CLAUDE_CODE_EXECUTABLE` = the `tribe-tap` shim) set by hand in its `env`. Zed picks up launcher changes only after an adapter restart, so tribe prints
   "restart Zed to apply" instead of acting on the adapter.
7. `tribe install --check` reports drift (missing/stale links, plist differences,
   fragment not merged) without changing anything; `--dry-run` for all modes.

## 7. Profile sync (`tribe sync`)

For each worker, relative to `sync.from`:
- Symlink the shared items (`CLAUDE.md`, `handoff`, `projects`, each local skill
  except account-specific/synced ones). Existing real files/dirs are skipped with
  a warning, never replaced.
- Generate the worker `settings.json` from the source settings, then:
  `enabledPlugins` = `sync.plugins`, plus claude-delegate when another worker
  exists (see §4, delegation between accounts);
  `remoteControlAtStartup` keeps the worker's own value (default false);
  `statusLine` = `tribe statusline`; the primary's quota hook is dropped.
- **Profile-only keys are preserved**: every key present in the worker's current
  `settings.json` that is not in the managed set (`enabledPlugins`, `statusLine`,
  `hooks.UserPromptSubmit` quota entry) wins over the source.
  A regression test with a fixture containing profile-only keys is mandatory.
- Merge MCP server definitions (user- and project-scope, folder trust,
  `disabledMcpServers`) into the worker `.claude.json` by key, without touching
  login/account data. The file is read and written but **never printed**;
  logs show key names only, never values (MCP headers can contain API keys).
- All writes are tmp-file + atomic rename; `--dry-run` shows the key-level diff.

## 8. Usage data flow

Per account, in order:

1. **Fresh push snapshot** (`<alias>/ratelimit.json` from `tap` or `statusline`,
   including headless `-p` runs such as delegations, see `tap`):
   used if newer than the cache. Header utilization is 0–1 with 2 decimals
   (7d can read 1 point below the endpoint); statusline is 0–100 plus epoch
   reset. Both are normalized to `{usedPercent, resetsAt}`; `source` records
   which. `unifiedWindows` is internal to Claude Code and may change: parse
   defensively and fall back on any shape mismatch.
2. **Poll the usage API** only if no fresh snapshot (older than TTL) and the
   cache is older than TTL (default 300 s) and the previous attempt is older than
   TTL. The OAuth access token is read **read-only** from the Keychain
   (service name derived from `config_dir` as Claude Code does). If it is
   expired, status becomes `token_expired` and **no refresh is attempted**: the
   data stays stale until the account's own Claude Code runs and renews it.
3. **Backoff**: any HTTP 429 sets `attempt_at`; the next try waits a full TTL
   (stale data shown with `lastAttemptError`). Claude Code itself polls the same
   endpoint with the same token, so 429s are expected while a session is active.
   `--force` / `?force=1` shortens the wait to `force_floor` (120 s) only.
4. A per-account `flock` serializes polls across `usage`, `serve` and hooks, so
   at most one API call per account per TTL regardless of callers.

`quota-line` reads caches/snapshots only, never triggering a poll. With N
accounts it lists all, so the user can decide which account to delegate to.

### Output formats

- default: text table; `--json`: compact payload above (array, or object with
  `--account`).
- `--codexbar`: the **cswap-shaped JSON** CodexBar consumes today
  (`schemaVersion`, `accounts[]` with `alias`, `usage.fiveHour/sevenDay` as
  `{pct, resetsAt}`, …), always with top-level `supportsAccountSwitching:false`.
  Any switch-style argument with `--json` returns
  `{"schemaVersion":1,"error":{"type":"SwitchingDisabled",…}}` and exit 1, so the
  "Switch Account…" button can never log an account out.
- **Golden-fixture parity**: before cutover, capture the current
  `cswap-zed-monitor --list --json` output (redacted of account identifiers) as
  `tests/fixtures/codexbar-list.golden.json` in a throwaway local copy; the repo
  fixture is a synthetic equivalent with the same keys/types. A test diffs
  `tribe usage --codexbar` against it field by field (key set, types, ordering of
  accounts, rounding, ISO timestamp format with `Z`/`+00:00` as the hook expects).
  A live comparison script runs both commands and diffs values within ±1 point
  and ±TTL age.

## 9. Never-do list

- Never refresh, rotate, copy or store OAuth tokens; Keychain access is read-only.
- Never run `cswap add` (or any tool that keeps its own token copy) for a worker:
  refresh-token rotation logs the profile out.
- Never kill, signal or respawn a Zed ACP adapter process. Zed keeps the dead
  connection and only a Zed restart recovers; restarting Zed is the user's call.
- Never overwrite profile-only keys in a worker's `settings.json`, or replace
  Zed `settings.json`/`keymap.json` wholesale.
- Never read, print, log, copy or commit `.claude.json`, credentials files,
  Keychain items, CodexBar `config.json`. Logs redact values; tests use synthetic
  fixtures only.
- Never write ACP clients; open threads with `zed-thread`.
- Never overwrite a file in `bin_dir` that is not a tribe symlink.
- Never call the usage API faster than the TTL; never bind `serve` beyond loopback.
- Never use the primary account as a delegation target unless the user explicitly
  asks; never delegate from an account to itself.
- Never let a delegated (headless) run delegate again.
- No personal paths, account names, emails, labels or ports in repo files
  (examples use `main`, `worker1`, `~/.claude-work`).
- No commit/push without explicit approval for that action.

## 10. Migrating from existing scripts

Each step leaves the old setup working and can be rolled back by re-pointing a
symlink.

1. Back up the old scripts, `~/.config/zed/{settings,keymap}.json`, the profile
   `settings.json` files, any LaunchAgent plist and menu bar plugin.
2. Write `accounts.toml` describing the current accounts; keep old launcher names
   through `bin` so existing hooks and keybindings keep working.
3. `tribe install --dry-run`, then `tribe install`: foreign files in `bin_dir` are
   renamed to `*.pre-tribe`, never overwritten. Compare old and new outputs
   (`sync --dry-run` against the current worker settings must be empty;
   `usage --codexbar` against the old CodexBar entrypoint).
4. Point integrations at tribe: Zed agent commands (`claude-<alias>-acp`, edited
   by hand when the files have comments), CodexBar's Claude entrypoint
   (`tribe-codexbar`, set in CodexBar's UI), the `[quota]` hook.
5. Enable `tap` for the primary through its own Zed agent entry
   (`claude-<primary>-acp`); existing threads keep their old agent.
6. After a parity period, uninstall `cswap` (archive its store first) and remove
   the `*.pre-tribe` files. Rollback after that: reinstall the archived version.

## 11. Testing

Stdlib `unittest`; no network or Keychain in tests (injected fetchers).
Fixtures: usage API responses, `rate_limit_event` lines, statusline input,
profile settings with profile-only keys, Zed settings with comments. Dispatch
tests for every argv[0] form. `install` tests run against a temp HOME and assert
the foreign-file refusal and prune-only-tribe-links rules.

## 12. Decisions on former open questions

1. Codex tooling: out of v1 (§2).
2. Primary Zed launcher: separate custom agent entry (§6). The adapter is resolved
   from Zed's registry (newest `v_*`) at every launch, never pinned in Zed settings;
   the Claude binary is always `claude_bin`.
3. Python ≥ 3.11 required, absolute interpreter path written at install (§4).
4. Primary headless tap: resolved. The tap in `tribe run` covers every `-p` run of
   any account; the primary is never a delegation target. Statusline covers
   interactive sessions.
5. LaunchAgent label `dev.claude-tribe.usage`, port 47821 configurable (§6).
6. SwiftBar PIL card: in repo as optional extra (§6).
7. Linux/other keychains: out of v1 (§2).

No open questions remain.

## 13. Implementation notes (conservative readings of ambiguous points)

- `bin` colliding with a non-tribe file is not fatal at config load (it would break every
  command while old links still exist); `install` reports it as a conflict.
- Profile-only keys: keys absent from the source survive; keys present in both take the
  source value (legacy semantics), except `remoteControlAtStartup`; `env` and `hooks` are
  merged per entry. `.claude.json` is written with mode 0600.
- `serve` without `account` returns an array (as specified), so the *old* provider/plugin
  calling bare `/usage` need the shipped templates (`/usage?account=<alias>`). The compact
  payload adds `account` and `label`. No data at all → `status: "error"` (+ `lastError`);
  data older than 3600 s → `stale` (legacy horizon).
- CodexBar entrypoint: symlink `tribe-codexbar` (argv[0] → `usage --codexbar`) accepting the
  cswap-style `--list --json`. `codexbar` integration: provider JS for workers only; the
  primary goes through the entrypoint. `--codexbar` has no `loginExpiresAt`/`plan` (cswap-only
  data); email/org come from `oauthAccount` in the profile's `.claude.json` (read, never logged).
- Tap shim: `bin/tribe-tap` (repo symlink, argv[0] → `tap`) is the `CLAUDE_CODE_EXECUTABLE`;
  `run` taps only headless `stream-json` runs of accounts with `tap` on.
- Shims are symlinks, so `install` records the ≥ 3.11 interpreter in
  `<config dir>/python`; `bin/tribe` stays 3.9-parseable and re-execs with it.
- Zed files with comments/trailing commas are never rewritten: install prints the snippet
  and exits 1. Tribe-owned keymap entries = configured keys bound to
  `agent::NewExternalAgentThread`.
- Extra optional keys: `tribe.python`, `tribe.launchagent.label`, `tribe.swiftbar.plugin_dir`,
  `tribe.codexbar.providers_dir`. `quota-line` names the current account `me`.
