# Design: the agent environment launcher must not pass names that `/bin/sh` adds

## Problem statement

### Current behavior

Claude and Codex start the real agent CLI through the console script `airedale-env-launcher`. The runner gives the script path to the SDK as the CLI executable: `cli_path=str(launcher[0])` for Claude (`src/airedale/harness/claude.py:335`) and `codex_bin=str(launcher[0])` for Codex (`src/airedale/harness/codex.py:432`). Pi does not use the launcher: it gets a replacement environment directly (`src/airedale/harness/pi.py:846-849`), so this problem does not apply to Pi.

The installer writes the console script in one of two forms (observed with `uv` 0.13.1 on macOS, 2026-12-21):

- A short interpreter path with no space gives a direct shebang, `#!<venv>/bin/python`. The kernel starts Python directly.
- An interpreter path that is longer than 127 bytes, or that contains a space, gives a `/bin/sh` wrapper:

  ```text
  #!/bin/sh
  '''exec' '<venv>/bin/python' "$0" "$@"
  ' '''
  ```

  Observed: a venv path of 177 characters and a venv path of 118 characters with a space both gave this wrapper.

When the wrapper runs, the shell adds names to the environment before Python starts. Observed on macOS with a wrapper that prints `sorted(os.environ)` and a parent environment from `env -i PATH=/usr/bin:/bin`:

| `/bin/sh` program | Names that the shell adds | Effect on a name that the parent has |
|---|---|---|
| bash 3.2 (the macOS `/bin/sh`: `/private/var/select/sh -> /bin/bash`) and bash 5.3 | `SHLVL` (value `0`), `PWD` | `SHLVL=3` stays `3`. A `PWD` that is not the working directory becomes the working directory. |
| dash (the `/bin/sh` of Debian and Ubuntu; inferred for those systems, observed for the program on this host) | `PWD` | `SHLVL=3` stays `3`. |

The launcher then filters its own `os.environ` (`src/airedale/env_launcher.py:122-128`). It passes each name in `keep`, and each other name for which `inherited(...)` is true. Under the default `allow = ["*"]` (`src/airedale/agent_env.py:93`, README `#### Agent environment`), a name that the shell added passes like any other name. Then `os.execve` gives it to the CLI (`src/airedale/env_launcher.py:131`).

### Evidence

- Observed: in a venv whose path is longer than 127 bytes, `tests/test_claude_env.py:98` (`test_sdk_adds_no_unlisted_environment_names`) fails with `Extra items in the left set: 'SHLVL'`. A venv path of 114 characters passes. The same failure occurs on `main` at `7499ffeb`.
- Observed: GitHub Actions passes. The CI venvs (`uv sync` in the checkout, `.github/workflows/ci.yml:36`, `:80`, `:108`, `:136`) have short paths, so no shell runs.
- Observed: for Claude, `PWD` does not leak, because `PWD` is a Claude runtime name in `keep` (`CLAUDE_RUNTIME_NAMES`, `src/airedale/agent_env.py:44`). For Codex, `keep` has no `PWD`, so with the wrapper Codex gets both `SHLVL` and `PWD` (inferred from the same filter; no Codex test checks the names: `tests/test_codex_env.py:104` checks only `PATH`).

### Impact

- A local full test run fails in a checkout with a long or spaced path (for example nested review worktrees). This stops local verification of pull requests.
- In such an install, the Claude CLI gets `SHLVL`, and the Codex CLI gets `SHLVL` and `PWD`, although the parent environment did not have them. The README says that `allow` selects "Parent names to inherit" (README `#### Agent environment`, table row `allow`). The recorded per-run metadata (`EnvReport.passed`) does not list these names, so the metadata is not correct for that run.

### Goals

- The agent CLI gets `SHLVL` or `PWD` only when the parent environment has the name, when `set` or the runner gives it, or when it is in `keep`. This is true with or without the `/bin/sh` wrapper.
- `tests/test_claude_env.py::test_sdk_adds_no_unlisted_environment_names` passes for every venv path.
- CI runs the wrapper case, although the CI venv paths are short.

### Exclusions

- Changing how `uv` or `pip` write console scripts (out of scope in the issue).
- Shells other than bash and dash as `/bin/sh` (see "Assumptions and risks").
- Names that the launcher's own Python process adds (`LC_CTYPE` from the locale coercion of PEP 538, `__CF_USER_TEXT_ENCODING` on macOS). They are not a defect of the start path: Airedale runs on the same interpreter, so its own `os.environ` already has them (observed: `env -i <venv>/bin/python -c "import os; print(sorted(os.environ))"` prints both). The test lists them in `set` for that reason (`tests/test_claude_env.py:94-96`).

## Proposed solution

### Summary

The resolver adds a new fixed removal rule. For each shell start name (`SHLVL`, `PWD`) that the parent environment does not have, the resolver puts the name in `rules.always_remove`. The launcher already applies `always_remove` to every name that is not in `keep` (`src/airedale/agent_env.py:98-100`, `src/airedale/env_launcher.py:126`). So it now removes a start name that the shell added, and it keeps a start name that the parent had. The launcher code and the launch spec format do not change.

```mermaid
flowchart LR
  parent["Airedale os.environ (parent)"] --> resolver["resolve(): rules + keep<br/>always_remove gets each absent shell start name"]
  resolver --> spec["launch spec in AIREDALE_ENV_LAUNCH"]
  parent --> sdk["Claude or Codex SDK<br/>merges os.environ + env"]
  spec --> sdk
  sdk -->|"short path: direct shebang"| py["launcher Python"]
  sdk -->|"long or spaced path"| sh["/bin/sh wrapper<br/>adds SHLVL (bash), PWD"]
  sh --> py
  py -->|"keep names pass; always_remove first; then allow and deny"| cli["agent CLI"]
```

### How each part works, with the reason

- **Fix the start names in the resolver, not in the launcher** (change: `resolve()` in `src/airedale/agent_env.py`). Reason: only the parent knows which names it has. The launcher sees one environment that mixes the parent names, the SDK names and the shell names, and it cannot tell them apart. `resolve()` already reads the parent (`src/airedale/agent_env.py:143-179`) and already makes the per-run `always_remove` list. Both Claude and Codex call it (`src/airedale/harness/claude.py:300`, `src/airedale/harness/codex.py:643` and `:665`).
- **Use `always_remove`, not a new spec field** (reuse: `EnvRules.always_remove`, `inherited()`, `launch_spec()`, `_read_spec()`). Reason: the launcher already reads `always_remove` and applies it before `allow` and `deny`, and keeps `keep` names first. So the launcher needs no change, and the spec keeps its four fields (`src/airedale/env_launcher.py:34`). The spec grows by at most 16 characters, far below the 32,000 limit (`src/airedale/agent_env.py:220`).
- **The list is `SHLVL` and `PWD`** (add: `SHELL_START_NAMES` in `src/airedale/agent_env.py`). Reason: these are the names that bash and dash add (observed, table above). bash is the `/bin/sh` of macOS, and dash is the `/bin/sh` of the Linux CI runner (`ubuntu-latest`, `.github/workflows/ci.yml:54`). A longer list of names that no observed `/bin/sh` adds would remove parent-absent names with no evidence of need.
- **A name is "present" when a parent name has the same upper-case form.** Reason: the launcher compares `always_remove` without case (`src/airedale/agent_env.py:99-100`). If the resolver compared with case, a parent `shlvl` on POSIX would make `SHLVL` a removal, and the launcher would then remove the parent's own `shlvl` too. The rule must never remove a name that the parent has.
- **The rule applies on every platform.** Reason: one code path is simpler to test. On Windows no shell starts the launcher: the installer writes `airedale-env-launcher.exe` (`src/airedale/agent_env.py:184`), and the Claude SDK refuses `.bat` and `.cmd` as `cli_path` (`_reject_windows_batch_cli`, checked by `tests/test_claude_env.py:37-45`). So on Windows the rule has no effect, unless code adds `SHLVL` or `PWD` to `os.environ` after the resolution.
- **Keep the approved rule for late names.** A name that appears after the resolution (an SDK name, or a name that other code writes to `os.environ`) is still checked by `allow` and `deny`, and passes under `allow = ["*"]`. Reason: the design approved for [DataDog/airedale#89](https://github.com/DataDog/airedale/pull/89) chose this so that a name that a new SDK release adds is not removed in silence, and `tests/test_env_launcher.py:65` and `:72` test it (`LATE == "ok"`). The new rule changes this only for the two start names.
- **Document the rule** (change: README `#### Agent environment`, list "The following fixed rules apply before `allow` and `deny`", `README.md:328`). Add one bullet: "`SHLVL` and `PWD` pass only when the parent environment has them (any case), or when `set` or the runner gives them. Reason: when the Python path of the install is long or has a space, the installer starts the launcher through `/bin/sh`, which adds these names." The README is the user contract of the policy, so a new fixed rule goes there.

### Contracts of new and changed code

`SHELL_START_NAMES` (add, `src/airedale/agent_env.py`):

1. Signature or shape: `SHELL_START_NAMES: frozenset[str] = frozenset({"PWD", "SHLVL"})`. Upper-case names.
2. Limits: fixed at import. It is not configurable.
3. Errors: none.
4. Memory and size: 2 strings.
5. Concurrency: immutable; safe to read from any thread.

`resolve(parent, *, ...) -> ResolvedEnv` (change, `src/airedale/agent_env.py:143`):

1. Signature or shape: no change to the parameters or to the result type. New behavior: `result.rules.always_remove` is `tuple(sorted(set(rules_for_run(...).always_remove) | absent))`, where `absent` is each name in `SHELL_START_NAMES` for which no name in `parent` has the same `str.upper()` value. `result.env`, `result.keep` and `result.report` do not change for any input.
2. Limits: `parent` can be any mapping, also empty (then both names are added). The other inputs have their current limits.
3. Errors: no new error. The current `ValueError` for a `set` name that is a gateway key name stays.
4. Memory and size: at most 2 more names in `always_remove`; the launch spec grows by at most 16 characters.
5. Concurrency: pure function. It reads `parent` one time and writes nothing. Calls at the same time from concurrent runs are safe.

`shell_wrapped_launcher(directory: Path, shell: str) -> Path` (add, test support, `tests/support/launcher_wrapper.py`):

1. Signature or shape: writes `directory / "airedale-env-launcher"` with the 3-line header that `uv` writes for a long path (`#!<shell>`, `'''exec' '<sys.executable>' "$0" "$@"`, `' '''`), followed by a body that imports `airedale.env_launcher.main` and calls `sys.exit(main())`. It sets mode `0o755` and returns the path.
2. Limits: POSIX only. `shell` must be an absolute path to an existing program. If `sys.executable` contains `'`, the helper raises `ValueError`, because the header puts the path in single quotes.
3. Errors: `ValueError` as above; `OSError` from the file write goes to the caller. After an error, at most a partial file stays in `directory`.
4. Memory and size: one file of less than 1 KiB in `directory`. The test's `tmp_path` owns it, and pytest removes it.
5. Concurrency: each test gives its own `tmp_path`, so parallel tests do not share the file.

## Edge cases and invariants

### Edge cases

| Case | Result after the change | Reason |
|---|---|---|
| `allow = ["*"]`, parent has no `SHLVL`, wrapper runs | `SHLVL` removed | `always_remove` has `SHLVL`. |
| `allow = ["*"]`, parent has `SHLVL=3`, wrapper runs | `SHLVL=3` passes | Not in `always_remove`; bash and dash keep the value (observed). |
| `allow = ["*"]`, parent has `SHLVL`, no wrapper | Passes, as today | Not in `always_remove`. |
| `allow = ["SHLVL"]`, parent has no `SHLVL` | Removed | `allow` selects parent names; the parent has none. A fixed rule wins over `allow`, as for credentials. |
| `allow = ["SHLVL"]` or `allow = ["S*"]`, parent has `SHLVL` | Passes | Normal `allow` rule. |
| `deny = ["SHLVL"]` | Removed in all cases | Normal `deny` rule; no change. |
| `allow = []` | `SHLVL` never passes unless `set` gives it | No change. |
| `set = { SHLVL = "7" }`, parent with or without `SHLVL` | `SHLVL=7` passes | `set` names are in `keep`, and the launcher passes `keep` first. The SDK gives `7` to the shell, which keeps it. |
| Claude, parent has no `PWD` | The SDK `PWD` (run directory) passes | `PWD` is in `keep` (`CLAUDE_RUNTIME_NAMES`). |
| Codex, parent has no `PWD`, wrapper runs | `PWD` removed | `always_remove` has `PWD`; Codex `keep` has no `PWD`. |
| Codex, parent has a `PWD` that is not the run directory, wrapper runs | `PWD` passes with the run directory as value | bash replaces the value (observed). See "Assumptions and risks". |
| POSIX parent has only `shlvl` | `shlvl` passes; a shell `SHLVL` also passes | Present ignoring case, so no removal; the rule never removes a parent name. |
| Windows | No effect | No shell in the start chain. |

### Invariants

- The launcher never removes a name in `keep` (no change).
- The new rule never removes a name that the parent environment has, ignoring case.
- `ResolvedEnv.env`, `keep` and `report` are the same as before the change for every input. So Pi, which uses only `env`, does not change, and the per-run metadata does not change.
- With the wrapper or without it, the agent CLI gets the same set of names for the same parent environment and policy, except for the launcher Python names in "Exclusions".

## Alternatives considered

- **The launcher passes only `keep` and the parent names that the rules inherit (a parent name list in the spec).** Rejected. It also removes names that only the SDK adds, such as `TRACEPARENT` and future SDK names, under `allow = ["*"]`. The design approved for [DataDog/airedale#89](https://github.com/DataDog/airedale/pull/89) rejected this behavior so that a new SDK name does not break a run in silence, and `tests/test_env_launcher.py:72` tests it. The name list also adds the size of the full parent name list to a spec that has a 32,000-character limit, so a large CI environment could fail every run.
- **Do not start the launcher through a shell.** Rejected, because there is no safe way to do it. Both SDKs take one executable path and add their own arguments after it: Claude builds `[cli_path, "--output-format", ...]` (`claude_agent_sdk/_internal/transport/subprocess_cli.py:729`), and Codex builds `[codex_bin, "--config", ...]` (`openai_codex/client.py:253-256`). So `[sys.executable, "-m", "airedale.env_launcher"]` cannot be given, and Python itself cannot be the executable. A script that Airedale writes needs a shebang with the same long interpreter path. Changing the installer is out of scope.
- **The launcher always removes `SHLVL` (and `PWD`).** Rejected. It changes the result for normal installs: today an operator's `SHLVL` passes under `allow = ["*"]`, and an explicit `allow = ["SHLVL"]` would stop working.
- **The launcher detects the wrapper (reads the first line of its own script) and removes the start names only then.** Rejected. It needs a launcher change and a file read on each start, and it still needs the parent's answer to "did the parent have the name". The resolver rule gives the same result in all installs with no launcher change.
- **Change only the test (delete `SHLVL` or add it to `set`).** Rejected. The agent CLI would still get `SHLVL` (and Codex `PWD`) in long or spaced installs, which is against the documented `allow` meaning.

## Assumptions and risks

- **Other `/bin/sh` programs add other names.** Observed on this host: ksh adds `SHLVL`, `PWD`, `_` and `A__z`; zsh run as `zsh` reads `~/.zshenv` and adds many names. busybox ash (Alpine) was not checked. When such a program is `/bin/sh` and the install path is long or has a space, names other than `SHLVL` and `PWD` can still pass. Mitigation: the README bullet names the covered names and the cause. This is not a regression: today all those names pass.
- **The shell changes values, not only names.** bash replaces a parent `PWD` that is not the working directory (observed: `PWD=/elsewhere` became the working directory). For Codex with a parent `PWD`, the value differs between a wrapper start and a direct start. The design does not restore values, because the approved launch spec holds no values (design approved for [DataDog/airedale#89](https://github.com/DataDog/airedale/pull/89)). The new value is the real working directory, which is more correct.
- **A later SDK release sets `PWD` or `SHLVL` itself.** Then, for a parent without the name, the new rule removes it. Observed: Codex SDK 0.177.4 adds no names (`openai_codex/client.py:258-261`), and Claude's `PWD` is in `keep`. A later Codex SDK that sets `PWD` is visible in the new Codex names test only if the test checks `PWD`; it does (see "Success criteria").
- **Assumption: the CI `/bin/sh` programs are as stated.** `macos-15` uses bash 3.2 and `ubuntu-latest` uses dash (inferred from the platform defaults; observed for this macOS host). If the Linux runner's `/bin/sh` is not dash, the `/bin/sh` cases still test what that runner has, and the `bash` cases still cover `SHLVL`. The test does not depend on this assumption to fail before the fix, because the `bash` case adds `SHLVL` on every runner that has bash.
- **No escalation is needed.** The change keeps the approved launcher design and adds one fixed rule that matches the documented meaning of `allow`.

## Success criteria

Each criterion has a check type in brackets.

1. **The reported test passes through a shell wrapper.** [automated test, CI on `ubuntu-latest` and `macos-15`] Parametrize `tests/test_claude_env.py::test_sdk_adds_no_unlisted_environment_names` with three launchers: the installed launcher, `shell_wrapped_launcher(tmp_path, "/bin/sh")`, and `shell_wrapped_launcher(tmp_path, <bash path from shutil.which("bash")>)`, given to the runner through `claude.find_launcher`. The test finds bash before it removes `PATH` from the environment. Skip the wrapper cases on Windows, and the `bash` case when bash is not found. Expect: before the resolver change, the `bash` case fails with `'SHLVL'` in `Extra items in the left set` on both runners, and the `/bin/sh` case fails on macOS; after the change, all cases pass.
2. **The launcher keeps parent and `set` values and removes shell names.** [automated test, CI on POSIX] Add `tests/test_env_launcher_posix.py::test_shell_wrapper_adds_no_names`, run through `shell_wrapped_launcher` with `/bin/sh` and with `bash`. Expect the recorded child environment: no `SHLVL` and no `PWD` for a parent with neither; `SHLVL=3` for a parent with `SHLVL=3`; `SHLVL=7` for `set = { SHLVL = "7" }`; no `SHLVL` for `allow = ["SHLVL"]` and a parent without it; no `SHLVL` for `deny = ["SHLVL"]` and a parent with `SHLVL=3`.
3. **Codex gets no shell names.** [automated test, CI on POSIX] Add a test in `tests/test_codex_env.py` that starts `CodexClient` with `codex_bin` set to `shell_wrapped_launcher(tmp_path, <bash>)`, the default policy, and a parent environment without `SHLVL` and `PWD`. Expect neither name in the recorded child names.
4. **The resolver rule is exact.** [automated unit test, CI on all three platforms] In `tests/test_agent_env.py`, call `resolve()` with `provider="anthropic"` and the default policy. Expect: for `parent={}`, `always_remove` has `PWD` and `SHLVL`; for `parent={"SHLVL": "3", "PWD": "/w"}`, it has neither, and `env == {"SHLVL": "3", "PWD": "/w"}`; for the POSIX parent `{"shlvl": "1"}` (`windows=False`), it has `PWD` but not `SHLVL`, and `env == {"shlvl": "1"}`; for `parent={"PATH": "/bin"}`, `env == {"PATH": "/bin"}`, `keep == ()`, `report.passed == ("PATH",)` and `report.removed == ()`.
5. **The reported failure is gone in a real long install.** [manual probe, one time, by the Implementer on macOS] Create a venv whose Python path is longer than 127 bytes, and a venv whose path has a space (`uv venv <dir>/.venv --python 3.12`, then `uv pip install -e . pytest pytest-asyncio` into it). Confirm that line 1 of `<venv>/bin/airedale-env-launcher` is `#!/bin/sh`. Run `<venv>/bin/python -m pytest tests/test_claude_env.py tests/test_env_launcher_posix.py tests/test_codex_env.py`. Expect all tests to pass.
6. **The rule is documented.** [review] The README fixed-rules list has the `SHLVL` and `PWD` bullet with its reason.
7. **No other behavior changes.** [automated test, CI on all three platforms] The full suite passes on `ubuntu-latest`, `macos-15` and `windows-latest`, including `tests/test_env_launcher.py:56-72` (late names still pass under `allow = ["*"]`).
