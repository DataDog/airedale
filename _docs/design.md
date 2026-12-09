# Design: wait for the MCP record before pi stops in the pi isolation test

## Problem statement

### Current behavior

`test_shell_and_mcp_receive_filtered_environment` (`tests/test_pi_isolation.py:150-192`) starts pi in RPC mode with `subprocess.run(..., input=request, timeout=60)` (`:178-180`). `subprocess.run` writes one `bash` request and then closes stdin. The test reads `tmp_path / "mcp-env.json"` only after pi has exited (`:189`).

Pi starts the stdio MCP stub (`tests/support/env_record_mcp.py`) in the background. Nothing in the test waits for it:

- Observed in the Pi 1.8.0 docs (`docs/mcp.md:103`): "Pi connects every enabled server in the background when a session starts." Observed in Pi 1.8.0 `dist/modes/rpc/rpc-mode.js:459-478`: the RPC `bash` handler runs the command and does not wait for MCP servers.
- Observed in `dist/modes/rpc/rpc-mode.js:659-661`: stdin end calls `shutdown()` at once. `shutdown()` (`:586-600`) disposes the runtime. Its comment says that this kills a running `bash` command.
- Observed in `docs/mcp.md:105`: "Stopping a stdio server closes its stdin, sends SIGTERM, then sends SIGKILL to its process group."
- Observed in `tests/support/env_record_mcp.py:13-24`: the stub imports `mcp` first, then opens the record file in append mode (this creates the file), then writes one JSON line.

So pi can stop the stub before the stub writes its line. Then the record file does not exist.

### Evidence

All observations are from 2026-12-09, Pi 1.8.0, macOS arm64, with scratch copies outside the repository.

- The original failure: one full-suite run failed at `tests/test_pi_isolation.py:189` because the file did not exist. The test passed alone and on the next full-suite run. Pi stderr and the pi version were not captured.
- A sleep of 0.75 s or 1.5 s in the stub, before its write, makes the current test fail with `FileNotFoundError` at the record read, 3 times out of 3 for each value. With no sleep it passes 3 times out of 3.
- `from mcp.server.fastmcp import FastMCP` takes 0.30 s to 0.34 s warm and 1.00 s cold. Under full-suite CPU load this time increases, so the stub can lose the race.
- When the record is missing, pi still exits with status 0 and empty stderr. Pi stderr alone does not explain the failure.
- Pi starts the stub in its own session and process group. Observed: a probe stub wrote its ids, and `@earendil-works/pi-mcp/dist/transports/stdio.js:10` and `:82-88` spawn stdio servers with `detached` on POSIX. When pi gets SIGKILL, the stub continues to run, and it wrote a late marker 8 s later. So the test cannot stop the stub through pi when pi does not stop.

### Impact

A local `uv run pytest` run fails for no real defect. CI does not run this test: `.github/workflows/ci.yml:58-80` does not install pi, so `needs_pi` (`tests/test_pi_isolation.py:53`) skips it. The [Linux](https://github.com/DataDog/airedale/actions/runs/48284535391/job/148235550097) and [Windows](https://github.com/DataDog/airedale/actions/runs/48284535391/job/148235549769) CI logs show the skip. So only local runs can prove the pi part of the fix. The new tests that do not need pi run in CI on Linux and in the `test-windows (py3.13)` job.

### Goals

1. The test waits until the stub has written a complete record before pi stops.
2. The environment-isolation assertions stay the same.
3. A failure tells what was missing, with pi exit status, pi version, pi stderr, the record file state and the stub state.
4. No stub process stays and no record is written after the test has decided, also when pi does not stop.
5. Permanent tests prove the slow-start fix and the forced-shutdown cleanup.

### Exclusions

- No change to pi, and no change in `src/`.
- No change to `tests/test_claude_binary.py` or `tests/test_codex_binary.py`.
- The same race in the MCP marker checks of `test_user_configuration_is_not_loaded_and_project_configuration_is`, and the `PiRunner` cleanup of stdio MCP servers in their own session, are separate follow-up work.

## Proposed solution

### Components

- Change: `test_shell_and_mcp_receive_filtered_environment` in `tests/test_pi_isolation.py`.
- Change: `tests/support/env_record_mcp.py` gets an `argparse` command line: the record path stays the only positional argument, and three options are added: `--control HOST:PORT:TOKEN:REPLY`, `--sleep-before-ready SECONDS` and `--sleep-before-record SECONDS`. With only the record path, the stub does what it does now, so the Claude and Codex tests (`tests/test_claude_binary.py:175`, `tests/test_codex_binary.py:192`) do not change.
- Add: private helpers in `tests/test_pi_isolation.py`: the record reader, the stub control (a loopback listener), and the run helper (runs pi, waits, cleans up, and returns the outcome and a diagnostics text).
- Add: three permanent tests (see "Forced shutdown checks").
- Reuse: the polling pattern with a `time.monotonic()` deadline and a 10 ms sleep (`tests/test_codex_env.py:61-63`).
- Reuse without change: `PiRunner._write_agent_dir`, `_command` and `_env`, `seed`, `assert_hidden`, `needs_pi`, and `_rpc`.

### Flow

```mermaid
sequenceDiagram
    participant T as Test
    participant P as pi in RPC mode
    participant S as MCP stub
    T->>T: open a loopback listener, make a random token and reply
    T->>P: start (stdin is a pipe, stdout and stderr go to files)
    P-->>S: start the stdio server in its own session
    S-->>T: connect and send the token (before import mcp)
    T-->>S: send the reply (the stub waits at most 5 s for it)
    T->>P: bash request line, stdin stays open
    P-->>T: the bash response (stdout file)
    S-->>T: one complete JSON line in mcp-env.json
    T->>P: close stdin
    alt pi exits in 30 s
        P->>S: stop the server (normal pi shutdown)
    else pi does not exit in 30 s
        T->>P: kill through the Popen handle
    end
    T->>S: close the listener, shut down the connection
    S-->>T: end of the connection (the stub has exited)
    Note over T: read the record, assert or report diagnostics
```

### Synchronization

1. The test opens the stub control: a TCP listener on `127.0.0.1`, port 0, and two random values, the token and the reply (`secrets.token_hex`). It passes `--control` with the address, the token and the reply to the stub.
2. The test starts pi with `subprocess.Popen`. Stdin is a pipe. Stdout and stderr go to two files in `tmp_path / "pi-io"`. Reason: a file has no pipe buffer limit, so pi cannot block on a full pipe, and files need no reader threads on any platform.
3. The test writes the request line and flushes stdin. It does not close stdin. Reason: pi stays alive while stdin is open (observed), so the stub has time to start.
4. The test polls every 10 ms. It accepts the stub connection that sends the token and answers it with the reply. It closes other connections. It stops the wait when one of these is true: the `bash` response is not a success; the response is a success and the record has a complete last line; pi has exited; 30 s have passed. The test waits for the response too, because stdin end kills a running `bash` command (`rpc-mode.js:586-600`).
5. The test closes stdin and waits at most 30 s for pi to exit. If pi does not exit, the test kills pi with `Popen.kill()` and waits for it. Reason: pi is a child that the test has not reaped, so the `Popen` handle always names pi. The test does not send SIGTERM first, because stdin end already started the same `shutdown()` (`rpc-mode.js:286-305`). A kill of pi fails the test with the shutdown-timeout text.
6. The test stops the stub control (see the next section), and only then reads the record. Reason: after the stub has exited, no late write can change the record.
7. Cleanup is in `finally`: stdin, pi, the stub control, the two output files and the agent directory, on every path.

The bounds are 30 s for the wait, 30 s for the exit and 5 s for the stub stop. Reason: 30 s is 30 times the measured cold import time of the stub, and 30 s plus 30 s is the current `timeout=60` (`tests/test_pi_isolation.py:179`). The bounds are module constants, so the forced shutdown test can lower them.

Observed with a prototype of this flow: the record was complete after 0.43 s to 0.48 s with no stub sleep, 1.17 s with 0.75 s, and 3.4 s with 3 s. All runs passed, and pi exited with status 0.

### Stub control

The stub, when it gets `--control`:

1. Sleeps for `--sleep-before-ready` seconds (0 by default; only tests use it).
2. Connects to the listener, sends the token, and waits at most 5 s for a line that is equal to the reply. If the connection fails, closes, or gives another line, or if the 5 s pass, the stub ends at once with `os._exit(0)`. This is before `import mcp` and before the record file is opened. Reason: after the test has closed its listener, another listener can get the same port and accept the connection (seen in a review probe). That listener does not know the reply, so it cannot make the stub continue.
3. Starts a watchdog thread that reads the connection. At the end of the data or at any socket error, the thread takes the record lock and ends the process with `os._exit(0)`.
4. Only then imports `mcp`, sleeps for `--sleep-before-record` seconds, and writes the record while it holds the record lock. Reason: the lock makes a stop happen before the file is opened or after the line is complete, never in between.

The test, when it stops the stub control:

1. Accepts the connections that are waiting, then closes the listener. A waiting connection that sends the token becomes the stub connection, but gets no reply, so the stub ends before `import mcp`.
2. If no connection sent the token, the stub state is "not connected".
3. If the stub connection is already at its end, the state is "exited with pi".
4. Else the test shuts down its write side (`socket.shutdown(SHUT_WR)`) and waits at most 5 s for the end of the connection. Then the state is "stopped by the test". If the end does not come, the state is "still running", and the test fails.

The end of the connection means that the stub process has ended. Reason: the socket is open only in the stub (Python sockets are not inherited, and the stub starts no child process), and the stub closes it only by ending. This check uses no PID, so it cannot reach another process.

Cleanup limit: for a stub that has not connected when the test closes its listener (state "not connected"), the test cannot confirm that the stub has ended, or that pi started it. The design gives a weaker guarantee for this case. When such a stub runs later, it cannot get the reply, so it ends before `import mcp` and never opens the record file. It ends at most `--sleep-before-ready` plus 10 s (connection timeout and reply deadline) after it starts. This is accepted, because the record is the only output of the stub that can change a test result. Also, the normal test fails with "not connected" anyway, because it needs the record, and the forced shutdown test waits for the token before it stops pi.

Observed with prototypes of this control on 2026-12-09. The first four rows used the control without the reply step; the reply step adds only a check before the watchdog starts, so it does not change these paths.

| Case | Result |
| --- | --- |
| Normal pi shutdown, 3 runs | "exited with pi", record present |
| Pi suspended, killed; stub in a 30 s sleep before the record | pi killed, "stopped by the test" in 0.013 s, no record |
| Same, with a 2 s sleep before ready, 2 runs | pi killed, "stopped by the test" in 0.011 s and 0.013 s, no record |
| Stub started directly, listener closed before it connects | stub ended with status 0 after its 1 s sleep, no record |
| Another listener holds the port and sends the token back | the other listener got the token; stub ended with status 0 in 0.55 s (0.5 s sleep before ready), no record |
| Another listener holds the port and sends nothing | the other listener got the token; stub ended with status 0 in 5.55 s (reply deadline), no record |
| The test listener sends the matching reply | record written; after `SHUT_WR`, end of the connection in 0.002 s, status 0 |

After these runs, `pgrep` found no stub process.

### Response selection

The response is the stdout record with `type == "response"` and `id == "env"`. Reason: when stdin stays open, Pi 1.8.0 also writes `bash_execution_update` events with `id == "env"` (observed). The current selection (`tests/test_pi_isolation.py:182`) matches only `id` and fails with "too many values to unpack".

### Complete record, no atomic write

The record counts as present only when the file text ends with a newline and its last line parses as JSON. The stdout file uses the same rule. Reason: `open("a")` creates the file before the data is written (`tests/support/env_record_mcp.py:15-24`), so "the file exists" is not enough.

The stub does not change to "write a temporary file, then rename". Reason: the file is in append mode and three tests share the stub; the Codex test reads every line (`tests/test_codex_binary.py:393-395`), and a rename would replace the lines of earlier server starts.

### Failure diagnostics

The run helper builds one diagnostics text, used as the message of each assertion after the run. It contains:

- the condition that failed, the time waited, and the bound;
- the pi exit status, or "pi did not exit within <bound> s after the stdin close; killed";
- the output of `pi --version`, run only on failure with a 10 s timeout, or "unknown";
- the last 2,000 characters of pi stderr (now 500, `tests/test_pi_isolation.py:185`);
- the record file state: absent, or its size and whether it ends with a newline;
- the stub state: "not connected", "exited with pi", "stopped by the test" or "still running";
- the `(type, id)` pairs of the stdout records.

It does not contain the bash output or the record content, because they are long and the isolation assertions check them.

### Slow-start variant

The test is parametrized with `--sleep-before-record 0` (`fast-start`) and `--sleep-before-record 1.5` (`slow-start`). Reason: 1.5 s is two times the 0.75 s that made the old flow fail 3 times out of 3. The sleep is an argument, not an environment variable, so the stub environment that the test checks is the same in both variants.

### Forced shutdown checks

- Stub control tests, without pi (run in CI on Linux and Windows). The test starts the stub directly with `subprocess.Popen` and `--sleep-before-record 30`:
  - Stop during the slow start: after the token arrives, stop the control. Expect "stopped by the test", the `Popen` process ended within 5 s with status 0, and no record file.
  - Late stub: close the listener first, then start the stub with `--sleep-before-ready 1`. Expect the `Popen` process ended within 5 s with status 0, and no record file.
  - Port in use: close the listener, bind another listener to the same port, then start the stub with the old `--control` value. Parametrized: the other listener sends the token back, or sends nothing. Expect that the other listener got the token (so the port was really in use), the `Popen` process ended within 10 s with status 0, and no record file. The second case takes about 5 s, because it proves the reply deadline.

  Here the `Popen` handle shows the end of the same process, so these tests also prove that the end of the connection is the end of the stub.
- Forced shutdown test, with pi (`needs_pi`, POSIX only). Parametrized with `--sleep-before-ready 0` and `--sleep-before-ready 1`, and always `--sleep-before-record 30`. The run helper waits for the stub token instead of the record, then sends `SIGSTOP` to pi before the stdin close, with the exit bound set to 1 s. Reason: a suspended pi cannot run its shutdown, so the timeout always happens and pi cannot stop the stub first. Expect: the stub connected (token received and reply sent), pi killed, the diagnostics contain "pi did not exit within 1 s after the stdin close; killed", the stub state "stopped by the test", and no record file. POSIX only, because Windows has no `SIGSTOP`; CI skips this test on all platforms anyway (no pi).

## Edge cases and invariants

- Invariant: the isolation assertions do not change: `"PATH" in output`, `assert_hidden(output, markers)` and `assert_hidden(<last record line>, markers)`.
- Invariant: the pi command and environment come from `PiRunner` as now; the test changes only `--mode` to `rpc`. The skip path for a pi without the RPC `bash` command stays.
- Invariant: with only the record path, the stub behaves as now.
- Pi exits before the response or the record: the wait stops at once, the stub control stops, and the message shows the exit status, stderr and the stub state.
- A partial last line in the stdout file or the record file: ignored until its newline arrives.
- A connection without the right token: closed, and it does not count as the stub.
- A connection that waits in the listener queue when the test closes the listener: the test accepts waiting connections first and gives them no reply; one that arrives after that gets a reset (inferred, standard TCP behavior) or reaches another listener. In each case the stub gets no reply and ends before `import mcp`.

## Alternatives considered

- Retry the whole pi run when the record is missing: rejected, because it hides the race.
- An RPC step that waits for MCP startup (a `prompt` with `/mcp`): rejected, because it goes through the model and UI path and depends on pi internals.
- A `bash` command that waits for the record file: rejected, because stdin end kills a running `bash` command, and stdin must stay open anyway.
- A fixed sleep before the stdin close: rejected, because it is slow when the start is fast and flaky when the start is slow.
- Move the record write before `import mcp`: rejected, because it makes the window smaller but does not remove it.
- Temporary file and rename in the stub: rejected (see "Complete record, no atomic write").
- Kill the pi process group: rejected, because pi starts the stub in its own session.
- A PID file and a signal to that PID: rejected, because the stub can end and the operating system can give the PID to another process between the check and the signal (seen in a review probe on macOS).
- Accept the stub after the token alone, with no reply: rejected, because another listener can get the same port after the test closes its listener and accept the token (seen in a review probe).
- A stop file that the stub polls: rejected, because the test then needs a second mechanism to know that the stub has ended. The connection gives the stop and the end in one handle.
- Let the stub end at the end of its stdin: rejected, because the stub reads stdin only after its import and its record write.
- Pipes with reader threads for pi output: rejected, because files give the same result with less code.

## Assumptions and risks

- Assumption: pi stays alive while stdin is open, and a stdin close starts a normal shutdown (observed in Pi 1.8.0). If a later pi exits by itself after a command, the test fails with "pi exited" diagnostics. It does not pass silently.
- Assumption: the watchdog thread can run while the main thread imports `mcp` (the import releases the GIL often; observed: stops in 0.011 s to 0.013 s during the sleep). If a long C call keeps the GIL, the stop can take longer; the 5 s bound then reports "still running".
- Assumption: the stub control works the same on Windows. Not observed locally. Check: the stub control tests in the `test-windows (py3.13)` job. That job is not a required check, so the review must read its result.
- Risk: 30 s is too short under very high load. Mitigation: the message shows the time waited.
- Risk: on a very slow machine pi stops in more than 1.5 s, so the old flow passes the slow-start variant. Mitigation: the reproduction check runs on two machines; it is not a CI gate.
- Assumption: the token and the reply protect against an accidental port reuse, not against a hostile local process that reads the stub command line. Such a process is out of scope for a test helper.
- No escalation is necessary: the change is in test code only, and the listener accepts only loopback connections.

## Success criteria

- [unit] The record reader returns nothing for an absent file, an empty file, a last line without a newline and a last line that is not JSON, and the last record for one or more complete lines. Runs in CI.
- [unit] The stub control tests (stop during the slow start, late stub, and both port-in-use cases) pass in CI on Linux and in `test-windows (py3.13)`.
- [integration] With Pi 1.8.0, `uv run pytest tests/test_pi_isolation.py -v` passes, with `fast-start`, `slow-start` and both forced shutdown cases shown as passed.
- [reproduction] The `slow-start` variant with the old flow (read the record after pi exits) fails with the missing-record error. With the new flow it passes.
- [reproduction] 30 runs of both variants in sequence, with one busy process for each CPU core, give 0 failures.
- [reproduction] After the local runs, `pgrep -f env_record_mcp` prints nothing.
- [integration] `uv run pytest`, `uv run ruff format --check .`, `uv run ruff check --no-fix .` and `uv run pyright` pass.
- [integration] The diff changes only `tests/test_pi_isolation.py` and `tests/support/env_record_mcp.py`.

## Review requirements

- Run the test file on a machine with pi installed, because CI skips the live tests.
- Read the result of the stub control tests in the `test-windows (py3.13)` job.
- Confirm that the isolation assertion lines are the same as before, and that `src/`, `tests/test_claude_binary.py` and `tests/test_codex_binary.py` have no change.
- Confirm that the stub gets the matching reply and starts its watchdog before `import mcp`, that it ends on any other result of the handshake, and that it writes the record only while it holds the record lock.
- Confirm that no code sends a signal to a PID read from a file; pi is stopped only through its `Popen` handle.
- Confirm that the reproduction results are in the pull request description.
