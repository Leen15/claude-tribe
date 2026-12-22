# claude-tribe

Use several Claude Code accounts, each with its own subscription quota, on one
Mac from a single config file. `tribe` gives every account its own launcher and
Zed agent, keeps the secondary (**worker**) profiles in sync with your main
(**primary**) one, so they see the same `CLAUDE.md`, skills, project memory and
MCP servers, and shows the live 5-hour and 7-day usage of every account.

`tribe` does not move work between accounts by itself. To let a session on one
account hand a task to another account, add the
[`claude-delegate`](https://github.com/Leen15/leen15-claude-marketplace#claude-delegate)
plugin: tribe provides the launchers, the profile wiring and the safety guards it
relies on (see [Delegating work to another account](#delegating-work-to-another-account)).

`tribe` is a single stdlib-only Python CLI. It never touches OAuth tokens.

## Features

- **Per-account launchers**: `claude-<alias>` starts Claude Code with that
  account's `CLAUDE_CONFIG_DIR`; `claude-<alias>-acp` is the matching Zed agent.
- **Profile sync**: workers mirror the primary's settings, `CLAUDE.md`, skills,
  handoff notes, projects and MCP servers, while keeping their own profile-only
  keys and login.
- **Live usage** for every account (5-hour and 7-day windows):
  - pushed from running sessions (stream-json `rate_limit_event`, statusline
    input), so delegated runs update it without polling;
  - otherwise polled from the usage API at most once per TTL per account, with a
    read-only Keychain token and 429 backoff;
  - shown in a `[quota]` line on every prompt, a SwiftBar menu bar card, CodexBar
    and a loopback JSON endpoint.
- **Delegation support** (with `claude-delegate`): each profile gets a default
  delegation target, and the launcher refuses self-delegation, workers calling
  the primary, and delegation chains.
- **Zed integration**: agent entries, keybindings and a thread opener
  (`zed-thread`) that can open a thread on a given account and submit a message.
- **Idempotent install**: symlinks, LaunchAgent and integration files; reruns are
  safe, foreign files are never overwritten, `--check` reports drift.

## Requirements

- macOS (Keychain, LaunchAgent, SwiftBar and the AppleScript thread opener are
  macOS-only).
- Python 3.11 or newer (`tomllib`). The system `/usr/bin/python3` is too old;
  `tribe install` records the interpreter it runs with and re-execs with it.
- Claude Code, native install recommended (`~/.local/bin/claude`). Each account
  logs in once in its own config dir (`CLAUDE_CONFIG_DIR=~/.claude-work claude`).
- Optional: [Zed](https://zed.dev) with its Claude agent installed once (tribe
  reuses its `claude-agent-acp` adapter), [SwiftBar](https://github.com/swiftbar/SwiftBar)
  (plus Pillow for the rendered card), [CodexBar](https://github.com/steipete/CodexBar).

## Install

```sh
git clone https://github.com/Leen15/claude-tribe.git && cd claude-tribe
mkdir -p ~/.config/claude-tribe
cp accounts.example.toml ~/.config/claude-tribe/accounts.toml   # edit it
python3.11 bin/tribe install --dry-run                           # review the plan
python3.11 bin/tribe install
tribe sync --dry-run && tribe sync                               # mirror worker profiles
tribe usage
```

`install` creates symlinks in `bin_dir` (default `~/.local/bin`, keep it in
`PATH`): `tribe`, `claude-<alias>` and `claude-<alias>-acp` for every account,
plus the integrations enabled in the config. Run it again after every config
change. Remove everything with `tribe install --uninstall`, or one module with
`--uninstall --only <module>` (`links`, `launchagent`, `zed`, `swiftbar`,
`codexbar`, `quota_line`).

If a name in `bin_dir` already belongs to something else (an old script, for
example), install reports a conflict and skips it. `--force-name <name>` moves
that file to `<name>.pre-tribe` first; nothing is ever deleted.

## Configuration

`~/.config/claude-tribe/accounts.toml` (honours `XDG_CONFIG_HOME`; override with
`TRIBE_CONFIG`). Minimal two-account setup:

```toml
[[account]]
alias      = "1"
config_dir = "~/.claude"
role       = "primary"

  [account.integrations]
  quota_line = true

[[account]]
alias      = "2"
config_dir = "~/.claude-work"
role       = "worker"
label      = "Work"

  [account.integrations]
  statusline = true
  tap = true
```

This gives `claude-1`, `claude-2`, `claude-2-acp`, a synced worker profile and a
`[quota] me: … | claude-2: …` line in the primary's prompts.
[`accounts.example.toml`](accounts.example.toml) shows every option; the full
schema is in [docs/design.md §4](docs/design.md#4-config-configclaude-tribeaccountstoml).

Integrations per account (`[account.integrations]`):

| Key | Effect |
|---|---|
| `zed` | Zed agent entry `claude-<alias>-acp` and keybinding for `zed-thread` |
| `tap` | live usage from sessions started by `tribe run`/`acp` |
| `statusline` | statusline command that also records usage (set by `sync`) |
| `quota_line` | `UserPromptSubmit` hook printing the `[quota]` line |
| `swiftbar` | menu bar card for the account |
| `codexbar` | CodexBar provider (workers) or entrypoint (primary) |

## Commands

| Command | What it does |
|---|---|
| `tribe run <alias> [args…]` (`claude-<alias>`) | start Claude Code on an account |
| `tribe acp <alias>` (`claude-<alias>-acp`) | ACP server for Zed |
| `tribe sync [--dry-run] [alias…]` | mirror worker profiles from their source |
| `tribe usage [--json\|--codexbar] [--account A] [--force]` | usage of all accounts |
| `tribe serve [--port N]` | loopback `GET /usage[?account=A][&force=1]` (run by the LaunchAgent) |
| `tribe quota-line` | one-line summary for the prompt hook |
| `tribe statusline` | statusline command (JSON on stdin) |
| `tribe zed-thread [-a alias] [-w title] [-s] [-l] [msg]` | open a Zed agent thread, optionally submit `msg` |
| `tribe install [--check\|--dry-run] [--uninstall] [--only M]` | install, verify or remove |

## Delegating work to another account

Delegation is done by the
[`claude-delegate`](https://github.com/Leen15/leen15-claude-marketplace#claude-delegate)
plugin. In a session on the primary account you run
`/claude-delegate <task>`: Claude writes a self-contained prompt, runs it on a
worker account in the background (`claude-<alias> -p …`, headless, with the
worker's own quota), then reads back only the worker's final message and the
`git diff`, and reviews the result. The worker never commits, pushes, asks
questions or delegates again.

Setup:

1. Install the plugin in the primary profile (inside Claude Code):

   ```
   /plugin marketplace add Leen15/leen15-claude-marketplace
   /plugin install claude-delegate@leen15-claude-marketplace
   ```

2. Run `tribe sync`. It sets `CLAUDE_DELEGATE_BIN` in the primary's
   `settings.json` to the first worker's launcher (`~/.local/bin/claude-<alias>`),
   so the plugin knows which account to use. With two or more workers, `sync`
   also enables the plugin in each worker, pointing at the first *other* worker.
3. Restart the primary's Claude Code sessions so they pick up the new `env`.

Choosing the account: the default is the first worker. To use another one for a
task, tell Claude which account to use (it then runs the plugin with
`CLAUDE_DELEGATE_BIN=~/.local/bin/claude-<alias>`). With two or more workers the
`[quota]` line marks the least loaded one, so Claude can suggest it; it never
picks on its own.

Guards enforced by `tribe run` on every headless (`-p`) launch, whatever starts
it:

- an account never launches itself;
- a worker cannot launch the primary unless `TRIBE_ALLOW_PRIMARY=1` is set;
- a delegated run (`TRIBE_DELEGATED=1`) cannot delegate again.

Delegated runs also update the worker's usage live (`tap`), so the `[quota]`
line reflects them without extra API calls.

## Zed

For each account with `zed = true`, `tribe install` prints the
`agent_servers` entry and keybinding to merge into `~/.config/zed/settings.json`
and `keymap.json` (it merges them itself when the files contain no comments).
The adapter is Zed's own `claude-agent-acp`; the Claude binary is always
`claude_bin`, never the copy bundled by Zed.

Custom agent entries cannot have their own icon, so several `claude-*-acp`
entries look the same in the thread list. To keep Zed's built-in **Claude
Agent** (with its icon) for one account, set `zed = false` for it and add the
tribe variables to the built-in entry by hand:

```jsonc
"claude-acp": {
  "type": "registry",
  "env": {
    "CLAUDE_CONFIG_DIR": "/Users/<you>/.claude",
    "TRIBE_ACCOUNT": "1",
    "TRIBE_RATELIMIT_FILE": "/Users/<you>/.cache/claude-tribe/1/ratelimit.json",
    "TRIBE_REAL_EXECUTABLE": "/Users/<you>/.local/bin/claude",
    "CLAUDE_CODE_EXECUTABLE": "/path/to/claude-tribe/bin/tribe-tap"
  }
}
```

Zed keeps running adapters after a settings change: new settings apply when the
agent's adapter restarts (Zed restart, or "Reload Agent" after the adapter
exited). `zed-thread` uses System Events, so the calling app needs Accessibility
permission.

`zed-thread -s` prints "message submitted" and exits 0 only after finding the
message in the new session's transcript; otherwise it prints an error and exits
non-zero (so also when the thread is not a Claude one). With the screen locked it
never sends keys. The message is handed to the new session through `tribe-tap`
instead, which requires `tap` on that account. While locked the account cannot be
chosen (Zed offers that only through a key): the thread opens on the last used
account. If that is not the one given with `-a`, nothing is submitted and the
command fails, leaving an empty thread.

For this, a new session started through the tap accepts one message on a socket
in `cache_dir/<alias>/inbox`, readable by your user only, until its first prompt
or for 30 seconds at most. Any program running as your user could use it in that
window.

## Usage monitoring

- **`[quota]` line**: reads caches only, never triggers an API call, never blocks
  a prompt.
- **SwiftBar**: `swiftbar = true` writes a plugin per account into SwiftBar's
  plugin folder (rendered card with Pillow, text without).
- **CodexBar**: the primary goes through the `tribe-codexbar` entrypoint (set it
  as the Claude provider's executable in CodexBar's settings); it lists all
  accounts and refuses account switching. Workers can also get a provider file
  in `~/.config/codexbar/providers/` (set its base URL once in CodexBar's UI).
  Tribe never reads or writes CodexBar's `config.json`.
- **HTTP**: `http://127.0.0.1:47821/usage?account=<alias>`, served by the
  LaunchAgent `dev.claude-tribe.usage`.

Claude Code polls the same usage endpoint with the same token, so occasional
HTTP 429s are normal; tribe then shows the last value with its age.

## Safety

- OAuth tokens are read from the Keychain read-only and never refreshed, copied
  or stored. An expired token shows `token_expired` until that account's Claude
  Code renews it.
- `.claude.json`, credentials and CodexBar's config are never printed or logged.
- Files in `bin_dir` that tribe did not create are never overwritten.
- Tribe never kills or restarts Zed adapters.

## Development

```sh
python3.11 -m unittest
```

Tests use synthetic fixtures only: no network, no Keychain. Design and
behaviour details: [docs/design.md](docs/design.md).

## License

[MIT](LICENSE)
