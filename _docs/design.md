# Design: macOS DNS check of `openai-codex` 0.177.4 in `workspace-write` mode

## Problem statement

### Current behavior

airedale pins `openai-codex==0.177.4` (`pyproject.toml:26`). The lock file has `openai-codex` and `openai-codex-cli-bin` at 0.177.4 (`uv.lock:675-676`, `uv.lock:689-690`). Observed on `origin/main` at `cda1484`.

The docs still give the macOS DNS result of the earlier pin:

- `README.md:402` says that with 0.174.0 on macOS, the command of an agent turn in `workspace-write` with network access resolved external host names and reached a local HTTP server, and that both were blocked without network access. For 0.177.4 it says only: "macOS CI passes `test_agent_turn_network_access` ... DNS was not checked again."
- `AGENTS.md:284-288` says the same. `AGENTS.md:292` says: "Re-check on a Codex upgrade."

CI does not check DNS. `tests/test_codex_binary.py:420-434` (`test_agent_turn_network_access`) opens only `http://127.0.0.1:<port>/probe` from the agent command. `AGENTS.md:476` says that the macOS job checks "the loopback network switch of the pinned Codex binary, but not external DNS". The `test-macos` item of `CONTRIBUTING.md:179-181` names only the sandbox and the loopback network switch.

The last DNS check was by hand, on 0.174.0, and commit `c4159986` recorded it ([DataDog/airedale#96](https://github.com/DataDog/airedale/pull/96)). That commit changed only `README.md` and `AGENTS.md`. No script for the check is in the repository (observed: `git show --stat c4159986`, and no DNS probe under `tests/`).

### What the upstream issue reports

`README.md:402` and `AGENTS.md:280` cite the open Codex issue [openai/codex#10390](https://github.com/openai/codex/issues/10390). Both docs sum it up as "blocks DNS" or "DNS blocked". The issue does not say that. Observed with `gh issue view 10390 -R openai/codex` on 2026-12-21: it is open, and it reports that in the standalone Codex CLI on macOS, `network_access = true` in `~/.codex/config.toml` has no effect. The CLI sets `CODEX_SANDBOX_NETWORK_DISABLED=1`, and outbound connections of commands fail with connection timeouts. It does not isolate DNS as the cause.

airedale does not use that path. It starts the Codex app-server through the SDK, sets the network switch in the thread policy, and gives the turn no sandbox (`AGENTS.md:269-278`). Thus a check of airedale agent turns gives a result for airedale only. It does not show whether openai/codex#10390 is fixed.

`AGENTS.md:280-284` also says that the issue "did not reproduce" with 0.172.0. The checks behind that sentence measured DNS and a localhost server in `command/exec` and in an agent turn. They did not test the outbound connections of the standalone CLI that the issue reports, so they do not support that claim. Their measured results stay true.

### Why it matters

Users of `codex_network_access = true` on macOS read `README.md:402` to know if their agent commands can resolve host names. Now the docs do not say if this is true for the pinned release, and they describe the upstream issue in words that the issue does not use.

### Goals

- Check external DNS in a real `CodexRunner` agent turn, on macOS, with the launched Codex app-server at 0.177.4, in `workspace-write`, with `codex_network_access = true` and with `false`.
- Run the check only in a macOS host session that no sandbox confines, and confirm this before the turn.
- Update `README.md:402` and the `AGENTS.md` bullet (`AGENTS.md:279-292`) to give the 0.177.4 result, to describe openai/codex#10390 as the issue describes itself, and to make no claim about that issue that the checks do not support.

### Exclusions

- No committed test, script or CI change. The task excludes an automated external DNS test in CI. An earlier proposal to add an opt-in DNS test was cancelled.
- No new result for the 0.172.0 checks (`AGENTS.md:279-284`). Nobody checked `command/exec` again, and commit `c4159986` keeps that result tied to the release that was tested. The measured 0.172.0 results stay. Only the summary of openai/codex#10390 and the claim that it "did not reproduce" leave that sentence.
- No rerun of the standalone CLI scenario of openai/codex#10390, and no claim about it. airedale does not use that path.
- No change to the CI notes (`AGENTS.md:476`, `CONTRIBUTING.md:179-181`). They stay true.
- No check of an external TCP or HTTPS connection. The docs speak about DNS and a local server. An external connection also depends on the firewall and proxy of the host, which adds failures that do not come from the sandbox.

## Proposed solution

### Result already observed

Observed on 2026-12-21, on `cda1484`, on macOS 27.3 on Apple silicon: the final form of the probe below ran 3 times, and each run ended with `2 passed`. Earlier forms of the probe ran 14 more times and gave the same DNS and local-server results. The probe file was deleted after the runs, and `git status --short` was empty.

| `codex_network_access` | Launched Codex | `CODEX_SANDBOX` in the command | `CODEX_SANDBOX_NETWORK_DISABLED` | DNS of `pypi.org` | Local server |
|---|---|---|---|---|---|
| `true` | 0.177.4 | `seatbelt` | not set | resolved (8 addresses) | reached (`/probe-dns`) |
| `false` | 0.177.4 | `seatbelt` | `1` | blocked (`gaierror`, errno 8) | blocked (`URLError`) |

In each run, the controls showed: `sandbox_check` 0, macOS 27.3, nested `sandbox-exec` exit 0, 8 host addresses for `pypi.org`, and no `CODEX_SANDBOX` value in the pytest process.

Thus the airedale agent-turn check gives the same result with 0.177.4 as with 0.174.0. This is a result for airedale agent turns. It is not a result for the CLI scenario of openai/codex#10390. The doc text below is for this result.

### Required test environment

The check gives a result only when all of these are true. The test checks each of them before or during the turn. If one is false, the check stops, and nobody edits the docs.

1. **No sandbox confines the session.** In the pytest process, `sandbox_check(getpid(), NULL, 0)` from `libSystem` must return `0`. Reason: this asks the kernel if a Seatbelt profile confines the process itself. It does not depend on what the profile allows. A profile is inherited by the child processes, so a confined parent (an agent sandbox, `sandbox-exec`, App Sandbox) also makes the pytest process confined. Observed on 2026-12-21: `0` in the session that ran the check; `1` under a plain `(allow default)` profile, under a profile that blocks only the resolver socket, and under a `(deny default)` profile; `1` also in a child of a confined shell.
2. **macOS 27.3.** `platform.mac_ver()[0]` must be `27.3`. Reason: Seatbelt is part of macOS, so the result can change with macOS, and the doc text names this release.
3. **The launched Codex is 0.177.4.** The first word of `serverInfo.version` in the `initialize` response of the launched app-server must be `0.177.4`. Reason: this value comes from the process that ran the turn, not from the lock file. airedale launches `bundled_codex_path()` through its environment launcher (`src/airedale/harness/codex.py:428-432`, `:677-679`), and the SDK reads the same first word as the runtime version (`openai_codex/client.py:320-323` in the installed SDK). Observed value: `0.177.4 (Mac OS 27.3.0; arm64) ...`.

3 more checks run as controls. They catch some outer limits, but they do not prove that no sandbox exists, so the first condition above is the proof:

- **Nested sandbox:** `/usr/bin/sandbox-exec -p '(version 1)(allow default)' /usr/bin/true` must exit `0`. Observed on 2026-12-21: exit `71` with `sandbox-exec: sandbox_apply: Operation not permitted` under a `(deny default)` profile and under a profile that blocks the resolver socket; exit `0` under a plain `(allow default)` profile.
- **Host DNS:** `socket.getaddrinfo("pypi.org", 443)` in the pytest process must give at least 1 address. Reason: it shows that the host resolver works outside Codex. Without it, a DNS block inside Codex proves nothing.
- **No outer Codex:** `CODEX_SANDBOX` must not be set in the pytest process. Reason: Codex sets `CODEX_SANDBOX=seatbelt` in the commands that it sandboxes (observed in the probe output), so a set value is a sign that the run is a command of another Codex agent. It is a sign only, not a proof.

Inside the turn, the probe also must show `CODEX_SANDBOX=seatbelt`. Reason: this shows that the measured command ran in the Seatbelt sandbox of Codex, and not outside it.

### How the check works

The check is one temporary pytest file in `tests/`. It reuses the `fake_responses` fixture, the `listener` fixture and `run_binary` of `tests/test_codex_binary.py` (reuse, not changed). It makes the same agent turn as `test_agent_turn_network_access`: `allowed=["Bash"]`, `sandbox="workspace-write"`, and `network_access` set to `True` or `False`. With the shell allowed and the edit tools not allowed, approvals are denied, so the command stays in the sandbox (`tests/test_codex_binary.py:430`). Two things change: the command of the fake model runs the probe below instead of a plain fetch, and `run_binary` gets a recording `codex_factory` (its existing parameter, `tests/test_codex_binary.py:183`, `:219`). The file is deleted after the run and is never committed. Reason: the check needs the real binary, the real Seatbelt profile and the real `codex_sandbox_plan` path (`src/airedale/harness/codex.py`), and the fixtures already give all three with no new code in the repository.

```mermaid
flowchart LR
  C[Environment checks and controls in the pytest process] -->|fail| S[Stop: no doc edit]
  C -->|pass| T[CodexRunner agent turn]
  F[Fake model server] -->|first answer: shell call| T
  T -->|Seatbelt profile of Codex| P[Probe command]
  P -->|getaddrinfo pypi.org| N[macOS resolver]
  P -->|GET /probe-dns| L[Local listener]
  P -->|1 result line| T
  T -->|second request: command output| F
  F --> R[Test checks the launched version and the result line]
  R -->|2 passed in 3 of 3 runs| D[Edit README.md and AGENTS.md]
  R -->|other result| S
```

The probe uses `socket.getaddrinfo`, the system resolver of macOS. Reason: normal agent commands (Python, `curl`, package managers) resolve names this way, so this is the path that the docs say works. On macOS this path goes through the `mDNSResponder` socket. Observed on 2026-12-21: a Seatbelt profile that blocks only `/private/var/run/mDNSResponder` makes `getaddrinfo` and `curl` fail, but `dig`, `nslookup` and `host` still resolve `pypi.org`, because they send their own DNS queries. Thus these 3 tools can show a false pass.

The host name is `pypi.org`. Reason: it is public, stable, and the host already needs it for `uv sync`, so a DNS failure for it also breaks the setup and is easy to see.

### Contract of the temporary probe

The probe is new test code that is not committed. Its contract:

1. Signature or shape:
   - File `tests/test_codex_dns_probe.py`. Test `test_codex_dns_probe(tmp_path, fake_responses, listener, network_access: bool)`, with `network_access` in `[True, False]`. The file has no skip marker. On an OS that is not macOS, the platform check fails, so the test fails and does not skip.
   - Helper `_sandbox_check_self() -> int | str`: the return value of `sandbox_check(getpid(), NULL, 0)`, or `error:<class>` when `libSystem` or the symbol is missing.
   - Helper `_read_probe(requests: list[dict]) -> tuple[dict | None, int, str | None]`: reads the probe line from the second model request. It gives the probe object, the count of probe lines, and an error text. It does not raise: with fewer than 2 requests, a second request with no input list, 0 or more than 1 probe line, a line that is not JSON, or an object with other keys, it gives `None` for the object and an error text (`model requests: <n>`, `second request has no input list`, `probe lines: <n>`, `probe line is not JSON: <class>`, `probe line is not an object with the expected keys`).
   - Class `_RecordingCodex(AsyncCodex)`: the same behavior as `AsyncCodex`. After `__aenter__`, it adds the first word of `metadata.serverInfo.version` (or `None`) to the class list `servers`. The test empties the list before each turn and gives the class to `run_binary` as `codex_factory`.
   - Command: `uv run pytest tests/test_codex_dns_probe.py -s -q -p no:cacheprovider`. A good run exits `0` and its summary line is `2 passed`. Any other summary (`failed`, `error`, `skipped`, `deselected`, or fewer than 2 passed) is not a result.
   - Fixed output for each case, printed before the asserts:
     - `CONTROL <JSON>`, with sorted keys: `codex_sandbox_env` (string or null), `host_dns_addresses` (integer, or `error:<class>:<errno>`), `macos` (string), `nested_sandbox_exit` (integer, or `error:<class>`), `platform` (string), `sandbox_check` (integer, or `error:<class>`).
     - `RESULT <JSON>`, with sorted keys: `codex_server_versions` (list of string or null), `listener_paths` (list of string), `model_requests` (integer), `network_access` (boolean), `probe` (the probe object, or null), `probe_error` (string or null), `probe_lines` (integer). It is printed when the Codex turn returns, also when the second request or the probe line is missing or damaged.
   - Probe line, printed by the command in the sandbox: `AIREDALE_DNS_PROBE ` and then 1 JSON object with sorted keys: `codex_sandbox` (string or null), `dns_addresses` (integer, `0` on error), `dns_error` (`<class>:<errno>` or null), `local_error` (class name or null), `local_ok` (boolean), `network_disabled` (string or null).
   - The command in the sandbox, as given to the shell tool:

     ```python
     import json, os, socket, sys, urllib.request
     host, port = sys.argv[1], sys.argv[2]
     out = {"codex_sandbox": os.environ.get("CODEX_SANDBOX"),
            "network_disabled": os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED"),
            "dns_addresses": 0, "dns_error": None, "local_ok": False, "local_error": None}
     try:
         out["dns_addresses"] = len(socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP))
     except OSError as e:
         out["dns_error"] = "%s:%s" % (type(e).__name__, e.errno)
     try:
         urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
             "http://127.0.0.1:%s/probe-dns" % port, timeout=3)
         out["local_ok"] = True
     except OSError as e:
         out["local_error"] = type(e).__name__
     print("AIREDALE_DNS_PROBE " + json.dumps(out, sort_keys=True))
     ```

2. Limits: 1 host name (`pypi.org`) and 1 local port from the `listener` fixture. The local fetch has a 3-second timeout. `getaddrinfo` uses the timeout of the system resolver; a blocked lookup failed at once in the observed runs. The test requires exactly 1 probe line and exactly 1 launched app-server with version `0.177.4`.
3. Errors: the output in each failure case.
   - An environment check or a control fails: the `CONTROL` line shows the failed value (each check catches its own error, so the line is always printed), then pytest shows `AssertionError: control failed: <names>`. Codex does not start. There is no `RESULT` line.
   - Codex does not start, or the turn fails: the `CONTROL` line, then the `RuntimeError` of `CodexRunner.run` (its message starts with `codex`). There is no `RESULT` line.
   - The second request is missing, or the probe line is missing, repeated, not JSON or has other keys: the `CONTROL` and `RESULT` lines, with `"probe": null` and the error text in `probe_error`, then `AssertionError: probe: <error text>`.
   - The launched version is not `0.177.4`, or a value is not the expected one: the `CONTROL` and `RESULT` lines, then an `AssertionError` that names the failed item (`launched Codex version`, `codex_sandbox`, `network_disabled`, `dns` or `local`).
   - Any other error: pytest shows its error. Rule for all cases: a run that does not print 1 `RESULT` line for each case, or does not end with `2 passed`, failed. The person who runs the check reports the `CONTROL` lines, the `RESULT` lines that printed, and the `E` lines of the pytest error.
   - In each case, the fixtures stop the fake model server and the listener, and pytest keeps `tmp_path`. No tracked file in the repository changes.
4. Memory and size: the probe does not limit its output. Observed sizes: the `CONTROL` line is 145 bytes, and the `RESULT` line is 307 to 310 bytes. Pytest owns `tmp_path` and its cleanup. The person who runs the check deletes `tests/test_codex_dns_probe.py` after the run.
5. Concurrency: `_RecordingCodex.servers` is 1 list for the process, so 2 turns at the same time in 1 process would mix their versions. Thus run the file alone and without `-n`: the 2 cases then run one after the other, and the test empties the list before each turn. Each case has its own fake server and listener on free ports.

### Expected result and repeats

Run the probe 3 times on the PR head. Each run must exit `0` with the summary `2 passed`, and each run must show:

- `CONTROL` for both cases: `"codex_sandbox_env": null`, `"host_dns_addresses"` 1 or more, `"macos": "27.3"`, `"nested_sandbox_exit": 0`, `"platform": "darwin"`, `"sandbox_check": 0`.
- `RESULT` for both cases: `"codex_server_versions": ["0.177.4"]`, `"model_requests": 2`, `"probe_lines": 1` and `"probe_error": null`.
- With `True`: `"codex_sandbox": "seatbelt"`, `"network_disabled": null`, `"dns_addresses"` 1 or more, `"dns_error": null`, `"local_ok": true`, and `"listener_paths": ["/probe-dns"]`.
- With `False`: `"codex_sandbox": "seatbelt"`, `"network_disabled": "1"`, `"dns_addresses": 0`, `"dns_error"` that starts with `gaierror:`, `"local_ok": false` with a `local_error`, and `"listener_paths": []`.

Reason for 3 runs: 1 run can hit a short DNS failure of the host. A run takes about 2 seconds (observed), so 3 runs cost less than 15 seconds.

### How the result sets the doc text

- **Expected result in 3 of 3 runs:** make the 2 edits below. Change nothing else in the 2 files.
- **An environment check or a control fails:** stop. Do not edit the docs. The result says nothing about Codex. Report the `CONTROL` lines and the `E` lines of the pytest error.
- **A `RESULT` line is missing, or the summary is not `2 passed` for another reason:** stop. Do not edit the docs. Report the lines that the contract names for this case.
- **The checks pass, but a result is not the expected one, or the 3 runs do not agree:** stop. Do not edit the docs. Report the `CONTROL` and `RESULT` lines of each run. Reason: the result is then in conflict with the runs above on the same pin. The cause (a change of the host, the network or macOS) must be found before the docs can say anything, and the doc text of this design is then wrong. The design goes back for a new version with the new result.

#### Edit in `README.md:402`

Replace the first sentence, "The open Codex issue [openai/codex#10390](https://github.com/openai/codex/issues/10390) reports that the macOS sandbox ignores `network_access = true` in `workspace-write` and blocks DNS.", with:

```text
The open Codex issue [openai/codex#10390](https://github.com/openai/codex/issues/10390) reports that the Codex CLI on macOS ignores `network_access = true` in `workspace-write`: its sandbox still blocks the network, and the outbound connections of commands time out.
```

Keep the next sentence (Multica and `danger-full-access`). Then replace the text from "With `openai-codex` 0.174.0 on macOS," up to and including "DNS was not checked again." with:

```text
With `openai-codex` 0.177.4 on macOS 27.3, the command of an airedale agent turn in `workspace-write` with network access did resolve external host names and reach a local HTTP server; without network access, both were blocked. This was checked with a local fake model in place of a real one. It does not repeat the CLI scenario of that issue. macOS CI (`test_agent_turn_network_access`) checks only the local server.
```

Reasons:

- The first sentence must say what the issue reports. Now it says "blocks DNS", and the issue reports connection timeouts, so a reader can take the DNS result as an answer to that issue.
- The README gives the result of the pinned release only. Users need that result, and git keeps the old one. Commit `c4159986` did the same: it replaced 0.172.0 with 0.174.0.
- "It does not repeat the CLI scenario of that issue" keeps the airedale result apart from the upstream issue.
- The macOS release is named because Seatbelt is part of macOS. CI runs on `macos-15` and checks only the local server.
- The sentence about CI stays, so that users know which part is automatic.

#### Edit in the `AGENTS.md` bullet

In `AGENTS.md:279-288`, replace the text from "macOS:" up to and including "DNS was not checked again." with these sentences:

```text
macOS: openai/codex#10390 reports that, in the Codex CLI, Seatbelt ignores `network_access` and the outbound connections of commands time out. With 0.172.0 in `workspace-write` with network, in `command/exec` and in a `CodexRunner` agent turn driven by a local fake model through the gateway path, DNS and a localhost server were reachable (a turn that repeats the sandbox preset loses the network). With 0.177.4 on macOS 27.3, the `CodexRunner` agent-turn check had DNS and a localhost server reachable with network access and blocked without it; macOS CI (`test_agent_turn_network_access`) checks only the localhost server. These checks do not repeat the CLI scenario of openai/codex#10390. Check DNS with the system resolver (`socket.getaddrinfo`), not `dig` or `nslookup`: they send their own queries and do not use the macOS resolver socket, so they can resolve a name that the agent commands cannot.
```

Wrap each changed line at 80 columns or less, with the 2-space indent of the bullet. `AGENTS.md:292` ("Re-check on a Codex upgrade.") stays.

Reasons:

- The summary of the issue must say what the issue reports, for the same reason as in the README.
- The claim that the issue "did not reproduce" goes, because the 0.172.0 checks did not test the outbound connections of the standalone CLI. The measured 0.172.0 results stay as results: DNS and a localhost server reachable in `command/exec` and in an agent turn, and no network for a turn that repeats the sandbox preset. Nobody checked `command/exec` again.
- The newest agent-turn result replaces the 0.174.0 one, for the same reason as in the README.
- "These checks do not repeat the CLI scenario" keeps the airedale results apart from the upstream issue.
- The resolver sentence is new. Reason: the next maintainer who does "Re-check on a Codex upgrade" has no script. A check with `dig` or `nslookup` can pass while agent commands cannot resolve host names (observed above).

### What the pull request records

The PR description records the evidence, because the repository keeps no probe. It gives:

- the date and the commit of the runs;
- the 2 `CONTROL` lines, the 2 `RESULT` lines and the pytest summary line of each of the 3 runs. These lines include the macOS release, the `sandbox_check` value and the launched Codex version.

It does not give the host name, local paths or the pytest header. Reason: the repository is public (`gh repo view DataDog/airedale`), and these values do not help a reader to check the result. The `CONTROL` and `RESULT` lines contain no path.

## Edge cases and invariants

- Invariant: the docs say only what a run with passing environment checks and controls showed, with the Codex release and the macOS release.
- Invariant: the docs make no claim about the CLI scenario of openai/codex#10390.
- Invariant: no code, test, lock file or CI file changes. The pin stays at 0.177.4.
- Invariant: no commit of the PR contains the probe file, also not a commit that a later commit reverts, and also not a commit on a side branch that a merge brings in. With `jj`, the working-copy change includes the file while it exists, so the file must be deleted before `jj commit` or `jj describe`.
- Edge case: Codex can give the shell tool as `exec_command`, `shell_command` or `shell`. The `shell_call` method of `fake_responses` handles all 3 (`tests/test_codex_binary.py:40-55`).
- Edge case: the address count of `pypi.org` can change. The test requires 1 or more addresses with network access, not a fixed count.
- Edge case: a plain `(allow default)` outer profile does not fail the nested-sandbox control (observed). `sandbox_check` catches it (observed).
- Edge case: a host behind a VPN or a DNS proxy. The host DNS control shows if the host can resolve `pypi.org`. The docs give the result for the host resolver, whatever it uses.

## Alternatives considered

- **Use only the 3 controls to show that no sandbox confines the session.** Rejected. They detect effects, not the sandbox itself: a plain `(allow default)` profile passed the nested-sandbox control, and `CODEX_SANDBOX` is only a sign. `sandbox_check` asks the kernel about the process itself.
- **Trust the lock file or `codex --version` for the Codex release.** Rejected. They show what is installed, not what ran. The `initialize` response comes from the app-server that ran the turn.
- **Check with `dig`, `nslookup` or `curl` from the agent command.** Rejected. `dig` and `nslookup` do not use the macOS resolver socket, and a false pass with both was observed (see "How the check works"). `curl` uses the system resolver (observed: it fails when the resolver socket is blocked), but it also needs an external connection, which mixes DNS with the firewall and proxy of the host.
- **Repeat the CLI scenario of openai/codex#10390.** Rejected. airedale does not run Codex that way, so the result would not tell airedale users anything about their runs.
- **Commit an opt-in DNS test that runs only when an environment variable is set.** Rejected. The task excludes an automated external DNS test, an earlier proposal for this test was cancelled, and the result depends on the network of the host.
- **Check with the `command/exec` API of the Codex app-server or with the Codex CLI sandbox.** Rejected. airedale runs agent turns with its own sandbox plan (thread policy, no turn sandbox; `AGENTS.md:269-278`). A direct command does not use that path, and the docs speak about agent turns.
- **Change `test_agent_turn_network_access` in place for the check.** Rejected. A separate file is removed in 1 step, and `git status` proves that it is gone. A changed tracked test is easier to commit by mistake.
- **Keep the 0.174.0 result and add the 0.177.4 result.** Rejected. Users and maintainers need only the newest result. The older one is in git history.
- **Use only the runs of this design as evidence.** Rejected. The PR must record the output of runs that are tied to the PR head, and a second set of runs on the same pin shows that the result can be reproduced. The cost is less than 1 minute.

## Assumptions and risks

- Risk: `sandbox_check` is not in the public SDK header `sandbox.h` (observed in the Command Line Tools SDK), although `libSystem` exports it (observed: the call works). A future macOS can change it. Mitigation: the helper gives `error:<class>` when the symbol is missing, which fails the check, and the nested-sandbox and host DNS controls still run.
- Assumption (inferred from the observed values): a Seatbelt profile is inherited by all child processes, so `sandbox_check` of the pytest process also covers its parents. Observed for 1 case: a child of a confined shell returned `1`.
- Risk: the result can depend on the macOS release. Mitigation: the test requires macOS 27.3, and both docs name it. A user on a different release knows that it was not checked there.
- Risk: the host network changes between the design runs and the PR runs (VPN, DNS failure). Mitigation: the host DNS control, 3 runs, and a stop with no doc edit if a result is not the expected one.
- Risk: the probe file is in a commit of the PR, also one that a later commit reverts or one on a merged side branch. Mitigation: a success criterion checks the tree of each commit of the PR, not only the final diff. A path-filtered `git log` is not enough: observed on 2026-12-21 in a scratch clone, `git log --oneline base..HEAD -- tests/` printed nothing for a merged side branch that added and removed the probe, and the tree check found the probe in that branch.
- Risk: the PR description leaks host details in a public repository. Mitigation: the PR description gives only the listed fields.
- No escalation: the change needs no authority from outside the repository maintainers.

## Success criteria

Each criterion has a tag that gives its check type.

- `[manual probe]` In each of 3 runs on the PR head, pytest exits `0` with the summary `2 passed`.
- `[manual probe]` In each of 3 runs, both `CONTROL` lines show `"sandbox_check": 0`, `"macos": "27.3"`, `"platform": "darwin"`, `"nested_sandbox_exit": 0`, `"host_dns_addresses"` 1 or more, and `"codex_sandbox_env": null`. Proves: no sandbox confined the session, and the host is the macOS release that the docs name.
- `[manual probe]` In each of 3 runs, both `RESULT` lines show `"codex_server_versions": ["0.177.4"]`. Proves: the launched app-server is the pinned release.
- `[manual probe]` In each of 3 runs, the `True` case shows `seatbelt`, no `network_disabled`, `dns_addresses` 1 or more, `local_ok` true, and `"listener_paths": ["/probe-dns"]`. Proves: with network access, agent commands resolve external host names and reach a local server inside the Codex sandbox.
- `[manual probe]` In each of 3 runs, the `False` case shows `seatbelt`, `"network_disabled": "1"`, `dns_addresses` 0 with a `gaierror` error, `local_ok` false, and `"listener_paths": []`. Proves: without network access, both are blocked.
- `[diff check]` `grep -n "0.174.0\|not checked again\|blocks DNS\|DNS blocked\|reproduce with" README.md AGENTS.md` prints nothing. `README.md:402` and the `AGENTS.md` bullet contain the text of the edits above.
- `[diff check]` In `AGENTS.md`, the 0.172.0 results (DNS and a localhost server reachable in `command/exec` and in an agent turn; no network for a turn that repeats the sandbox preset) are still there, "Re-check on a Codex upgrade." is unchanged, and no changed line passes 80 columns.
- `[diff check]` After `git fetch origin`, with `head` set to the PR head commit (`head=$(gh pr view <pr> --json headRefOid --jq .headRefOid)`), `git diff --name-only origin/main..."$head"` lists only `README.md`, `AGENTS.md` and, until they are removed, the files under `_docs/`.
- `[history check]` With the same `head`, `git rev-list --count origin/main.."$head"` prints 1 or more, and this loop prints nothing:

  ```sh
  for c in $(git rev-list origin/main.."$head"); do
    git ls-tree -r --name-only "$c" -- tests/test_codex_dns_probe.py
    git grep -l -F AIREDALE_DNS_PROBE "$c" -- . ':(exclude)_docs'
  done
  ```

  `git rev-list` with no path lists every commit of the range, also the commits of merged side branches. The loop looks in the tree of each commit for the probe file, and for its marker text under any other name (`_docs/` is excluded, because the design names the marker). Proves: no commit of the PR contains the probe.
- `[CI]` All CI jobs pass on the PR head, including `test-macos (py3.13)`.
- `[review]` The PR description gives the fields of "What the pull request records", and no host name, local path or link to the internal tracker.

## Review requirements

- This design is reviewed as `_docs/design.md` in a draft PR. Romain approves it there before the plan is written.
- Before Romain sees the design, an adversarial reviewer challenges it, and the implementer runs the probe 1 time to check that the procedure works (less than 1 minute).
- A reviewer does a standard review of the PR. The reviewer checks that each changed sentence agrees with the `RESULT` lines in the PR description, and checks each `[diff check]`, `[history check]` and `[review]` criterion.
- An adversarial attack of the PR is not recommended. Reason: the PR changes only 2 doc paragraphs, and 2 independent sets of runs with recorded output support each claim.
- The `_docs/` files are removed from the PR before merge.
