# Changelog

What changed in each release, newest first. Versions follow [Semantic Versioning](https://semver.org).

## [v0.3.0](https://github.com/mateopinto56-go/opencode-session-tools/releases/tag/v0.3.0) - 2027-01-01

`opencode-wake` says before the wait, not hours later, that a message cannot arrive. **The session must exist when the wait starts.** No message is sent that v0.2.0 would not have sent.

### What was wrong

`opencode-wake`

- If OpenCode did not have the session, for example because of a typo in the ID, it waited for the event and only then ended with `HTTP 404` or `HTTP 400`. The message was never sent.
- `--dry-run` took any ID with valid characters as good: it exited with 0 for a session that did not exist.
- If OpenCode was not running when the wait started, or the log could not be written, nothing said so until the event happened.
- `--after-line` waited for a file that did not exist without saying so.
- `--after-pid` with a process that was not running, for example a wrong number, told the agent that the process had ended.

The three tools that talk to OpenCode

- If OpenCode was not running, they said `ConnectionRefusedError`, or `[Errno 2] No such file or directory` if there was no service file. If the service file had no `url`, the whole message was `'url'`.

### What changes

- Before the wait, `opencode-wake` checks that its log can be written and asks OpenCode for the session. If the log cannot be written, or if OpenCode does not have the session, it stops there with exit code 1. The question only reads: it starts no agent and uses no quota.
- If OpenCode does not answer, or answers with an error, a notice on stderr says why and the wait goes on, because OpenCode may be running when the event happens.
- It asks again when the event happens, before the send, and also in a dry run. A session that was deleted during the wait gets the same clear error.
- With `--after-line`, a notice says that the file does not exist yet.
- With `--after-pid` and a process that is not running, the message is still sent at once, but its event is now `process 12345 was not running when the wait started`.
- The errors are now `is OpenCode running? Nothing answers at http://127.0.0.1:4096`, `is OpenCode running? No service file at PATH` and `the service file PATH must hold a JSON object with a "url"`.

### What you need to do

- If a script starts the wait first and creates the session later, create the session first.
- If a script reads `ConnectionRefusedError`, or the `HTTP 404` of `opencode-wake` for a session that does not exist, change it: those texts are different now.
- For a session that does not exist, the exit code of `opencode-wake` is 1 before the wait, not 10 (a guard) or 124 (timed out) after it, and 1 instead of 0 in a dry run. If a script reads those codes, check it.

The tests run against a fake local service. The replies to an ID that does not exist follow the API that OpenCode publishes; this version has not been tested against a real OpenCode server.

## [v0.2.0](https://github.com/mateopinto56-go/opencode-session-tools/releases/tag/v0.2.0) - 2026-12-23

Fixes a dry run that was not dry, messages that could be sent twice, counts that said "room" without knowing it, and a quota wait that could be skipped. All of them are present in v0.1.0. If you use it, update. **The dry run no longer says which goals are paused, an unreadable reply is now an error, some option values are now usage errors, and `opencode-wake` needs Linux or macOS.**

### What was wrong

`opencode-wake`

- Two runs with the same `--key` at the same time could both send the message. The same happened if the reply to the first one was lost, and a 502 or 504 could send it up to three times in one run.
- If the log could not be written, the message was sent and not recorded, so the next run sent it again.
- An empty `--after-file`, usually a shell variable that is not set, sent the message at once. An empty `--key` turned that guard off.
- A negative `--key-hours` or `--debounce-min` turned that guard off without a word.
- `--after-pid` kept waiting for a process that had ended if its parent had not collected it.
- `--after-line` stopped seeing new lines after the log was truncated, and could miss a line, or an accented letter, that was written in two pieces. With a folder or a file it could not read, it waited without saying so.
- A typo in `--session` only came to light after the wait.
- A damaged record in the wake log, or one whose date had a time zone, could end in a traceback.

`session-cap`

- A reply without session data counted as "nobody is working": it said there was room and exited with 0. `opencode-wake` made the same mistake and did not queue the message.
- A reply that was cut short, or some invalid `--match` patterns, ended in a traceback with exit code 1, which means "the cap is reached".
- `--match` did not see accents or other non-ASCII letters, and failed if a session ended during the count.
- `--wait` with a cap of 0 or less waited for room that never comes. With a `--poll` longer than `--max-min`, it waited longer than you asked for.

`opencode-goal-resume`

- `--dry-run` still sent the goal command to every session. That can start the agent and use quota.
- `--dry-run` written after `--`, or inside the `--file` list, was taken as a session id, and the other sessions were resumed for real.
- If OpenCode returned no goal status, the tool said "not paused" and exited with 0. The API published in December 2026 returns none.
- If `resumed.log` could not be written, or a reply was cut short, it stopped with a traceback and left the rest of the list undone.

`quota-wait`

- It could run the command too early or without waiting: with a negative `--max-wait` or `--no-data`, with `nan` in `--until` or as a reset time in the file, and with an account that has no `windows`.
- If the command did not exist, you found out after the whole wait, with a traceback.
- `--until` refused times that end in `Z` on Python 3.8 to 3.10.

In three tools, `nan` as a limit removed it: `--timeout` in `opencode-wake`, `--max-min` in `session-cap` and `--max-wait` in `quota-wait`.

### What changes

- `opencode-wake`: if the reply to the send is lost, or is not JSON, or is a 502 or a 504, the message may have arrived. A notice says so, the exit code is 1, the message is not repeated and it counts for the guards, so the same `--key` is skipped for `--key-hours` (24 by default). To send it again anyway, add `--key-hours 0`.
- `opencode-wake` and `opencode-goal-resume` send or resume nothing if they cannot write their log (exit 1).
- A reply without the session data that the tools expect is a service error: exit 3 in `session-cap`, 1 in `opencode-wake`. An empty goal status is an error too, with exit code 1.
- `opencode-wake` runs wait for each other. It uses file locks, so it needs Linux or macOS.
- A dry run of `opencode-goal-resume` sends nothing. It lists the sessions it would ask, so it can no longer tell you which goals are paused.
- These are now usage errors (exit 2), and nothing is sent or run:
  - `opencode-wake`: an empty `--key`, `--after-file` or `--after-line` file name; an `--after-line` file that is a folder or cannot be read (one that does not exist yet is still waited for); an invalid `--session` (it was 1, and 0 with `--dry-run`); a negative or out-of-range `--key-hours` or `--debounce-min` (`0` still turns the guard off); a negative or `nan` `--timeout`; and an `--after-pid` above 2147483647.
  - `quota-wait`: a negative or `nan` `--max-wait` or `--no-data`, and a `--margin` that is not a finite number, and an `--until` that is `nan` or a negative `+SECONDS`, such as `+-30`. A negative `--margin` still works: it starts the command a little early, or at once if it is longer than the wait.
  - `session-cap`: a `--match` pattern that does not compile, `--wait` with a cap below 1, a negative or `nan` `--max-min`, and a negative, `nan` or infinite `--poll`.
- `--after-line` looks at complete lines. The last one also counts without a newline, once the file stops growing or when `--timeout` ends. A line of more than 1,048,576 characters may be dropped without being searched.
- `session-cap --match` reads letters as they are written. A pattern that looked for the escaped form, such as `\\u00f1`, no longer matches.
- `session-cap --wait` stops on time when `--poll` is longer than what is left of `--max-min`.
- `quota-wait` takes an account without `windows` as one without data: it waits 30 minutes (`--no-data`) plus the margin, unless another account says when it is ready. An empty list still means that the account is available. A reset time that is not a finite number counts as missing.
- `quota-wait` checks that the command exists before it waits, and exits with 127 if it cannot be started.
- SIGTERM, SIGHUP and SIGINT sent to `quota-wait` while the command runs are passed on to it and to the processes it started, and the exit code is 128 plus the signal. If the signal goes to the whole process group, as with `timeout` or systemd, the command receives it twice.
- A command ended by a signal now gives 128 plus the signal: 143 for SIGTERM, not 241.
- Wake log records that are not valid JSON or have a wrong date are skipped, and those with a time zone count for the debounce and the key (the daily cap reads the date as it is written). A log with bytes that are not UTF-8 text still ends in a traceback.
- An unreadable or malformed `--accounts` file, an unreadable `--file` list or a wrong `SESSION_CAP` gives a clear error instead of a traceback.

### What you need to do

- If a script reads "would resume" from the dry run, change it: that text is gone.
- If you use `opencode-goal-resume`, check that your OpenCode version returns the goal status. Without it, the tool resumes nothing.
- If a script passes `--key "$KEY"` or `--after-file "$FILE"`, make sure that the variable always has a value.
- If you used `-1` to say "no limit", change it: `0` is no limit for `opencode-wake --timeout` and `session-cap --max-min`, and `inf` is no limit for `quota-wait --max-wait`.
- If you count on the debounce of `opencode-wake`, pass `--origin` with the ID of the session that caused the event. Without it, the debounce does nothing.
- If the command for `quota-wait` is created during the wait, create it before: it must exist when the wait starts.
- If a script passes `--until "+$SECONDS_LEFT"`, make sure that the number is never negative: `+-30` used to run the command at once and is now a usage error. A past date or epoch time still runs it at once.

**Known limits.** `opencode-wake` can still send the same `--key` twice if the service answers with a 500 after accepting the message, or if the tool is interrupted while it is sending. `opencode-goal-resume` looks for "goal paused" anywhere in the reply, so an active goal whose own text says that is taken as paused.

The tests run against a fake local service. This version has not been tested against a real OpenCode server.

Thanks to @Harshitranjan07 for the `SESSION_CAP` fix, and to @kartikbhai23 for the fixes for unreadable `--file` lists and damaged wake-log records (#15 and #14).

## [v0.1.0](https://github.com/mateopinto56-go/opencode-session-tools/releases/tag/v0.1.0) - 2026-12-11

### What's Changed
- Enable Dependabot for GitHub Actions ([#1](https://github.com/mateopinto56-go/opencode-session-tools/pull/1))
- Add CONTRIBUTING guide ([#4](https://github.com/mateopinto56-go/opencode-session-tools/pull/4))
- fix(opencode-wake): reject --after-pid 0 and combined triggers ([#25](https://github.com/mateopinto56-go/opencode-session-tools/pull/25))
- fix(opencode-wake): report an unusable state directory as a service error ([#23](https://github.com/mateopinto56-go/opencode-session-tools/pull/23))
- fix(session-cap): report an invalid --match regex as a usage error ([#17](https://github.com/mateopinto56-go/opencode-session-tools/pull/17))
- fix(client): report a malformed service file as ServiceError ([#12](https://github.com/mateopinto56-go/opencode-session-tools/pull/12))
- chore(deps): bump actions/setup-python from 5 to 7 by dependabot[bot] ([#3](https://github.com/mateopinto56-go/opencode-session-tools/pull/3))
- chore(deps): bump actions/checkout from 4 to 7 by dependabot[bot] ([#2](https://github.com/mateopinto56-go/opencode-session-tools/pull/2))
- docs: add FUNDING.yml and an install-for-you link ([#26](https://github.com/mateopinto56-go/opencode-session-tools/pull/26))
