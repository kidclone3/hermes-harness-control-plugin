# Hermes Harness Control Plugin

A standalone Hermes Agent plugin that lets Hermes control multiple ACP-compatible coding harnesses through [ACPX](https://github.com/openclaw/acpx).

Hermes remains the orchestrator. ACPX owns ACP framing, adapter launch, named sessions, queues, cancellation, reconnect/resume behavior, permission flags, and raw structured events.

## Status

Version **0.1.1** targets Hermes Agent **1.0.6** native directory plugins and ACPX **0.27.0** (npm `latest` when checked on 2026-12-17).

The plugin is native source only: it ships no wheel, build backend or `hermes_agent.plugins` entry point, so Hermes `pm` never makes it a uv workspace member and never installs a duplicate entry-point distribution beside the directory registration. `pyproject.toml` holds development tooling metadata only.

The plugin has no separately administered daemon. It launches ACPX directly with `subprocess.Popen(..., shell=False)`.

## Tools

| Tool | Purpose |
|---|---|
| `harness_list` | List configured named harnesses. |
| `harness_start` | Create or ensure a named persistent ACPX session. |
| `harness_prompt` | Start a prompt asynchronously and return a `run_id`. |
| `harness_status` | Read ACPX local session/process status. |
| `harness_events` | Poll bounded raw ACP JSON events by absolute cursor. |
| `harness_cancel` | Request cooperative ACP cancellation. |
| `harness_close` | Soft-close the named ACPX session. |

## Live prompt progress

`harness_prompt` still returns its `run_id` immediately after ACPX launches. When
the host exposes conversation notification APIs, the plugin also posts a start
notice bound to that exact calling conversation and watches the run's existing
local `harness_events` buffer on a plugin-owned daemon thread.

- The watcher polls about every two seconds and edits the captured notice at
  most once every ten seconds. Classic CLI receives only the start and final
  notice because each edit becomes a queued line there.
- Notices contain only fixed categories derived from structured ACP tool
  events, the harness and short run id, elapsed time, last-event age, and final
  return-code/controller-error category. Raw tool arguments, output, reasoning,
  arbitrary titles, and stderr are never copied into a notice or wake-up
  prompt.
- A terminal run is fully drained before the final edit. The plugin then makes
  one completion `inject_message` attempt using the parent session key captured
  by the tool call. An empty key is never guessed. Refused or unavailable host
  delivery remains fail-open and does not change the `harness_prompt` result.
  A successful post handle does not prove display delivery; an injection result
  of `True` means accepted for asynchronous dispatch, not processed.
- Return code 0 means only that the harness process ended; the notice says
  review is pending rather than claiming implementation success.

Completion wake-up uses Hermes's existing `allow_gateway_injection` permission;
the plugin does not grant or change it. Watchers are in-process only: unload
admits no new notice edits or completion injections and bounds watcher joins,
although an already-admitted host operation may settle later. Watchers are not
recovered after a plugin or Hermes restart.

Defaults:

- `claude` -> `@agentclientprotocol/claude-agent-acp@0.99.1` via ACPX, pinned to `claude-opus-5-5`. The ACPX built-in adapter resolved an older cached `0.76.0` with Claude Code 2.1.257, which cannot run Opus 5.5.
- `codex` -> ACPX built-in `codex`
- `pi` -> ACPX built-in `pi`
- `omp` -> custom ACP server command `omp acp`

Other ACP agents can be added through operator configuration.

## Security boundary

- `cwd` must be an absolute **Git worktree root** beneath an operator-configured `allowed_roots` entry.
- The ACPX subprocess receives the validated path both as `--cwd` and as its operating-system `cwd`.
- ACPX is invoked with an argv vector and no shell.
- Machine output uses `--format json --json-strict`.
- Permission mode is operator-owned per harness. It is not exposed in the model-facing tool schema.
- Default `approve_reads` permits ACPX-classified read/search operations and fails when non-interactive write approval is needed.
- `approve_all` routes each unrestricted harness turn through Hermes's native approval gate. Approval is coarse-grained for the whole turn, not each internal command. Hermes's normal yolo, cron, single-query, session, and permanent approval policy still applies.
- Event, stderr, control-output, line-size, and run-count limits are enforced. Control commands time out after 120 seconds by default; asynchronous prompt runs have no plugin wall-clock timeout and must be monitored or cancelled explicitly.
- Prompt and control processes use isolated process groups on POSIX and are terminated on plugin unload.
- Raw events are sensitive project data. They are stored locally with restricted permissions in Hermes's profile-scoped plugin data directory: `$HERMES_HOME/plugin-data/<plugin-namespace>/runs.sqlite3`.

With no `allowed_roots` configured, all workspace operations fail closed.

## Prerequisites

- Hermes Agent with native `plugin.yaml` support
- Python 3.11+
- Node.js 22.13+
- `npx`
- Installed/authenticated target harnesses
- `git`

The default runtime is pinned:

```text
npx -y acpx@0.27.0
```

## Install

### Published Git repository

The repository is `kidclone3/hermes-harness-control-plugin`:

```bash
hermes plugins install kidclone3/hermes-harness-control-plugin --enable
```

Installation is by directory only (`plugin.yaml`); there is no pip/wheel distribution.

### Local checkout

For local verification, link the checkout into the active profile and enable it:

```bash
ln -s /absolute/path/to/hermes-harness-control-plugin \
  "${HERMES_HOME:-$HOME/.hermes}/plugins/harness-control"
hermes plugins enable harness-control
```

A running Hermes process must be restarted to discover a newly installed plugin.

## Configure

Set at least one allowed parent directory. Do not hand-edit `config.yaml`:

```bash
hermes config set --force \
  plugins.entries.harness-control.settings.allowed_roots \
  '["/absolute/path/to/worktrees"]'
```

Configure named harnesses and their operator-owned permission modes:

```bash
hermes config set --force \
  plugins.entries.harness-control.settings.harnesses \
  '{"claude":{"command":"npx -y @agentclientprotocol/claude-agent-acp@0.99.1","model":"claude-opus-5-5","permission_mode":"approve_reads"},"codex":{"agent":"codex","permission_mode":"approve_reads"},"pi":{"agent":"pi","permission_mode":"approve_reads"},"omp":{"command":"omp acp","permission_mode":"approve_reads"}}'
```

Existing installations with an explicit `harnesses` mapping **do not inherit new defaults**. Migrate the `claude` entry to the pinned command and model while preserving your existing permission modes and other harness entries. Also update an explicit `acpx_argv` override to `acpx@0.27.0`. A running Hermes process must restart before it loads the changed plugin code; configuration alone is not proof of the active process version.

Supported permission modes:

- `deny_all`
- `approve_reads`
- `approve_all` — routes the turn through Hermes's native approval gate before launch; a missing gate denies the turn

To use a globally installed ACPX binary instead of the pinned `npx` command:

```bash
hermes config set --force \
  plugins.entries.harness-control.settings.acpx_argv \
  '["acpx"]'
```

## Example flow

```json
{"harness":"codex","cwd":"/absolute/worktree","session":"backend","fresh":false}
```

Then prompt:

```json
{"harness":"codex","cwd":"/absolute/worktree","session":"backend","prompt":"Inspect the failing tests and report the root cause."}
```

Poll the returned run id:

```json
{"run_id":"<run_id>","cursor":0,"limit":100}
```

Continue from `next_cursor` until `state` is terminal and `has_more` is false.

## Durable events and restart behavior

Each event gets a monotonically increasing absolute cursor. Per-run retention defaults to 2,000 events and 4 MiB; at most 32 runs are retained. Expired cursors return an explicit error with the oldest available cursor.

Completed events survive Hermes restart. Each run records the process that created it. A run left `running` is marked `interrupted` only when its owning process is gone or unknown (records written before the owner was tracked), so a second Hermes instance opening the same profile store leaves a live instance's runs alone; the plugin does not pretend a dead collector process is still attached. The underlying named ACPX session may still be resumable through ACPX. Liveness is checked with a zero-signal POSIX probe; on Windows, or when the probe cannot decide, a `running` run is preserved instead of interrupted.

## Development and verification

```bash
uv run --no-project --with pytest python -m pytest -q
uvx ruff check .
uvx mypy harness_control
HERMES_DISABLE_LAZY_INSTALLS=1 HERMES_SOURCE="$HOME/.hermes/hermes-agent" \
  "$HOME/.hermes/hermes-agent/scripts/run-in-hermes-env" python \
  scripts/verify_real_hermes_dispatch.py
```

The verification script uses a temporary `HERMES_HOME`, two copies of only the plugin's own files, public plugin discovery, the real scoped Hermes tool registry and a deterministic ACPX boundary fake. It asserts through the real Hermes `pm` declaration and workspace selection that neither copy becomes a uv workspace member, dispatches while an event loop is already running, then unloads, rediscovers with `force=True` and verifies durable event recovery after that reload.

Unrestricted turns use Hermes 1.0.6's canonical `approval.gate` (`request_tool_approval`). If that gate is unavailable, the turn is refused. `tools.approval` still exists on 1.0.6 as a legacy compatibility shim; the plugin does not route through it.

When moving to 0.1.1, drain old plugin instances first: runs recorded by earlier versions have no owner pid and are marked `interrupted` when a 0.1.1 instance opens the store. Restart every client sharing a profile so all load the new code. Stale editable install metadata for the old entry-point distribution may persist until Hermes `pm` resyncs the environment.

See [docs/prior-art.md](docs/prior-art.md) for the existing-plugin search and design comparison.

## Current limits

- Hermes's approval gate authorizes one unrestricted ACPX turn as a unit; it does not bridge each inner ACP permission request back into Hermes.
- Live Codex was exercised by the spike. Claude Code, Pi, and OMP adapter lifecycle was exercised, but their full edit/command/cancel/resume matrix still requires live conformance runs.
- POSIX/WSL process-group cleanup is covered. Native Windows process-tree cleanup is not yet live-verified.
- Events remain raw ACPX JSON. Stable cross-harness event normalization is deferred.
- Git-install verification against `kidclone3/hermes-harness-control-plugin` has not been run.

## License

MIT
