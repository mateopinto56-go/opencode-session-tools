English | [Español](README.es.md)

# opencode-session-tools

Four small command-line tools for people who leave [OpenCode](https://opencode.ai) sessions running. They send a message to a session when something happens, wait for a quota reset, and tell you whether there is room for one more session. The fourth resumes paused goals, but only on OpenCode versions that return the goal status; the API published in December 2026 does not.

The tools do not call a model themselves, but a message sent by `opencode-wake` starts the agent and uses your model quota. `opencode-goal-resume` can do the same, even when it only asks for a goal's status; its `--dry-run` sends nothing.

Three of them talk to OpenCode's **local service API** (loopback only). `quota-wait` works on its own and does not contact OpenCode. No dependencies beyond Python.

## Try it with one command

```sh
uv run -q --script https://raw.githubusercontent.com/mateopinto56-go/opencode-session-tools/v0.3.0/bin/quota-wait --until +2 --margin 0 -- echo 'quota is back'
```

This waits two seconds and then runs the command once. You need [uv](https://docs.astral.sh/uv/); there is nothing to clone. It works for `quota-wait`; the other three tools share a module and need the clone below.

![Terminal: quota-wait waits two seconds and then runs the command, which prints quota is back](docs/demo.gif)

| Tool | What it does |
| --- | --- |
| `bin/opencode-wake` | Send, or queue if the session is busy, a message to a session when an event happens (a process ends, a file appears, a log line matches). Has guards: debounce for self-caused events (only when you pass `--origin` with the ID of the session that caused the event), a daily cap per session, an idempotency key. See [what it checks before the wait](#what-opencode-wake-checks-before-it-waits). |
| `bin/opencode-goal-resume` | Resume paused goals, for example after a server restart. It never creates or changes goals. It needs an OpenCode version whose `goal` command returns its status as text: see [when it resumes](#when-opencode-goal-resume-resumes). |
| `bin/quota-wait` | Sleep once (no polling) until the expected quota reset (6 hours at most by default), plus a margin, then run a command once. See [how it waits](#how-quota-wait-waits). |
| `bin/session-cap` | Read-only count of sessions working right now against a cap (`--cap`, or `SESSION_CAP`; 10 by default), with optional `--wait`, which needs a cap of 1 or more and has no time limit unless you set `--max-min`. Run it before launching one more parallel agent. |

## Install

```sh
git clone https://github.com/mateopinto56-go/opencode-session-tools.git && cd opencode-session-tools && chmod +x bin/*
export PATH="$PWD/bin:$PATH"
```

Python 3.8+. `opencode-wake` needs Linux or macOS (it uses `fcntl` file locks), not native Windows. The tools read the service description from `~/.local/state/opencode/service.json` (`{"url": "http://127.0.0.1:PORT", "password": "..."}`); change it with `OPENCODE_SERVICE_JSON`. State (logs for the guards) goes to `~/.local/state/opencode-session-tools` (`OPENCODE_TOOLS_STATE`). The credential is sent only to the local service, never printed or logged, and redirects are not followed; non-loopback URLs are refused. See `examples/` for sample files.

## We install it for you

Rather not set it up yourself? We can do it for you:

- connect the tools to your OpenCode server: wake-ups when a process ends, a file appears or a log line matches, goal resume after restarts (if your OpenCode version supports it), quota waits and a session cap;
- set the guards (debounce, daily caps, idempotency keys) for your workload;
- leave it tested, documented and handed over to your team.

Tell us what you run today and you get scope and timeline before any work starts: [We install it for you](https://github.com/mateopinto56-go/agent-ops-toolkit/blob/main/docs/lo-instalamos.md?utm_source=github&utm_medium=readme&utm_campaign=opencode-session-tools).

## Examples

Tell a session when a long build ends, queued if it is busy. The same key is sent to the same session at most once in 24 hours (`--key-hours`). If the reply is lost, the message may have arrived: the tool says so, exits with 1 and treats the key as sent; to send it again anyway, add `--key-hours 0`:

```sh
opencode-wake --session session-example --message "build finished, check the result" --after-pid 12345 --key build-42
```

List the sessions in a file without sending anything; remove `--dry-run` to ask each goal's status and resume the paused ones:

```sh
opencode-goal-resume --file examples/sessions.example.txt --dry-run
```

Wait for the first account to reset (6 hours at most by default, plus the margin), then run the job once; add `--dry-run` before the `--` to see the wait first:

```sh
quota-wait --accounts examples/accounts.example.json --margin 60 -- ./run-job.sh
```

Only launch another agent if fewer than 8 are working:

```sh
session-cap --cap 8 --wait --max-min 30 && ./launch-agent.sh
```

Before running these, replace `session-example`, `12345`, `./run-job.sh` and `./launch-agent.sh` with your own session ID, process ID and scripts (the two scripts are not in this repository). `opencode session list`, run in the folder of your project, shows the IDs of its sessions. **The `quota-wait` line sleeps about 6 hours** with the example accounts file: every account there is exhausted until 2030, so the wait is the `--max-wait` cap (21600 s by default) plus `--margin`. Add `--dry-run` before `--` to print the wait without sleeping or running the command.

Exit codes are documented in each tool's `--help` (for example `opencode-wake`: 10 means a guard skipped the message, 124 means the wait timed out).

## What `opencode-wake` checks before it waits

- Its log can be written and OpenCode has the session. If not, it stops there with exit code 1: you do not find out hours later that the message could not arrive.
- If OpenCode does not answer, a notice says so and the wait goes on, because OpenCode may be running when the event happens. If it is not, the message is not sent and the exit code is 1.
- With `--after-line`, only the lines written after the start count. If the file does not exist yet, a notice says so.
- With `--after-pid`, a process that is not running counts as ended, so the message is sent at once. The event written in the message then says that the process was not running when the wait started.
- `--dry-run` waits for the event, checks the session and the guards, and sends nothing. It does not check that the log can be written. Without a trigger it answers at once, so it is a quick way to check a session ID:

```sh
opencode-wake --session session-example --message "test" --dry-run
```

## How `quota-wait` waits

- It sleeps once (no polling) until the expected quota reset, plus a margin (120 s by default), then runs a command once (right away if an account is already available). It takes the reset time from a JSON file with reset times or from `--until`.
- The wait before the margin is capped at 6 hours by default (`--max-wait`): if the reset is later than the cap plus the margin, the command runs before quota is back.
- Without reset data it waits 30 minutes (`--no-data`) plus the margin.
- `--margin` can be negative, to start a little early (`--margin=-30`); if it is longer than the wait, the command runs right away.
- A command that is not found is reported before the wait (exit code 127).
- While the command runs, SIGTERM, SIGHUP and SIGINT sent to `quota-wait` are passed on to it and to the processes it started, and the exit code is 128 plus the signal; with `nohup`, SIGHUP stays ignored.
- If the signal goes to the whole process group, as with `timeout` or systemd, the command receives it twice. Ctrl-C reaches the command as if you had run it directly.

## When `opencode-goal-resume` resumes

- Resume paused goals (for example after a server restart), only on OpenCode versions that have a `goal` command and return its status text in a JSON reply.
- It asks the goal status first and resumes a session only when that reply contains "goal paused"; it never creates or changes goals.
- The API published in December 2026 returns no text for commands: there, nothing is resumed and the tool reports an error and exits with 1.

## Limits

The endpoints used (`/api/session/active`, `/api/session/{id}`, `/api/session/{id}/prompt`, `/api/session/{id}/command`) belong to the OpenCode version you run and may change; the tests run against a fake local service, not against a real one. If a reply does not carry the session data the tools expect, `session-cap` and `opencode-wake` report a service error (exit 3 and 1) instead of taking it as "nobody is working". `session-cap --match` filters on the session record as JSON text, which is a heuristic.

## Tests

```sh
bash tests/run.sh
```

## License

MIT, see [LICENSE](LICENSE).
