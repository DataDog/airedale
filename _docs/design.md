# Design — revision 1

**Tier:** Small. Test-only fix in `tests/test_harness_pi.py`. No change to `src/`.

**Brief.** The fake pi script (`FAKE_PI`) writes its record to a temporary file. Then it renames that file to the record path with `os.replace`. After this change, `record.exists()` is true only when the complete JSON is on disk, on Windows and on POSIX. A new test proves the fix: it fails on the current code and passes with the fix (checked locally on macOS). The test that fails in CI stays unchanged. The main risk is a 2-line merge conflict with [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78). The resolution keeps both changes.

## Decisions

### 1. How the fake pi writes the record file

**Selected:** write the JSON to a temporary file in the same directory, close the file, then `os.replace` it to the record path.

- **Temporary name `f"{record}.{os.getpid()}.tmp"`.** Reason: the same directory keeps the rename on one volume, so `os.replace` does not fail with a cross-device error. The PID suffix gives each fake pi process its own temporary file, so two processes never write to the same one. pytest uses the same pattern for its `.pyc` files on all platforms (`_pytest/assertion/rewrite.py`, `_write_pyc`).
- **Why the reader never sees partial JSON.** The content is complete and closed before the rename. A rename never changes the content of a file. So the record path is either missing or points to the complete file. On POSIX the rename is also atomic ([`os.replace` documentation](https://docs.python.org/3/library/os.html#os.replace)).
- **`os.replace` after the `with` block, not inside it.** Reason: on Windows, the rename of a file that is still open fails with `PermissionError`. Python opens files without delete sharing.
- **No `fsync`.** Reason: the reader is the test process on the same machine. After `close()`, the data is in the OS file cache, and all processes see it, also when the fake is stopped next. `fsync` helps only after an OS crash or a power loss, and it makes each fake run slower.
- **No clean-up of a temporary file that stays.** Reason: a temporary file stays only when the fake is stopped between `open` and `os.replace`. It is in the pytest `tmp_path`, and pytest removes old `tmp_path` directories. Its name is not the record name. No test lists the record directory (`grep -n "iterdir\|listdir\|glob" tests/test_harness_pi.py`: the listed directories are workspaces and report directories).
- **No retry when `os.replace` fails.** Reason: no process has the record open during the rename. Before the record appears, the tests only call `record.exists()`. They read the record only after it appears, or after the run. A failure is not silent: the fake exits with a traceback, and the run fails with a clear error. See "Risks".
- **New knob `FAKE_PI_RECORD_PAUSE` (seconds).** The fake sleeps after `json.dump` and before it closes the file. Reason: the knob makes the race window wide, so the new test shows the race on each run and on each OS. Without the knob, the race needs a stop at an exact moment, and no test can show it reliably.

**Rejected:**

- **Retry `json.loads` in each test until it succeeds.** Reason: each test that waits for the record must repeat the loop, also the deadline test in [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78), which is out of scope. A future test that copies the current poll loop is not protected either.
- **A separate "ready" marker file, written after the record.** Reason: each test must poll the new file, also the test in [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78).
- **Wait for a stdout event, as `test_cancelled_run_still_sends_spans` does (`tests/test_harness_pi.py:3127`).** Reason: each test needs a progress callback, which is a larger change. The record file stays unsafe for the next test that polls it.

### 2. Changes to `test_cancellation_stops_pi_and_removes_agent_dir`

**Selected:** no change to this test (`tests/test_harness_pi.py:2886-2907`).

- Reason: after the fix, `record.exists()` (`:2899`) is a correct "ready" signal, and `json.loads(record.read_text())` (`:2906`) reads complete JSON. A different poll loop adds nothing.
- Reason: the deadline test in [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78) copies the poll loop of this test. When the loops stay the same, one fixture rule protects both tests.
- Reason: an unchanged test adds no merge conflict near the new test of [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78).

**The fix also protects the deadline test of [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78)** (`test_deadline_stops_pi_and_removes_agent_dir`, head `0610feb`). That test polls `record.exists()`, moves the deadline to 0.5 s later, and reads the record after the timeout. This is the same race. Local check on macOS, in a scratch copy that was not pushed:

| `FAKE_PI` write | Deadline test with `FAKE_PI_RECORD_PAUSE=2` |
|---|---|
| Current code (`open(record, "w")`) | Fails: `JSONDecodeError: Expecting value: line 1 column 1 (char 0)` |
| Temporary file and `os.replace`, merged with the PR | Passes |

The protection applies in both merge orders, when the two changes are on the same branch.

### 3. Where the new test goes

**Selected:** add `test_record_file_appears_only_with_complete_json` at the end of `TestProcessLifecycle`, after the cancellation test (before `class TestPiSpans`, `tests/test_harness_pi.py:2910`).

- Reason: [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78) adds its test before the cancellation test. A new test at that position makes a second merge conflict. After the cancellation test, there is no conflict (both checked with `git merge-file`).

## Root cause

- `FAKE_PI` (`tests/test_harness_pi.py:2181-2187`) calls `open(record, "w")`, then `json.dump`. The file exists from the `open` call. The JSON is in a Python buffer until the `with` block closes the file.
- The cancellation test polls `record.exists()` every 50 ms (`:2897-2900`) and cancels the run when the file exists (`:2901`).
- On cancellation, the runner stops pi at once: `TerminateJobObject` on Windows, `SIGTERM` on POSIX (`src/airedale/harness/pi.py:1376-1450`). A Python process that is stopped this way does not flush its buffers.
- When the stop comes between `open` and close, the record has 0 bytes. Then `json.loads` fails at `:2906`.
- CI evidence: [failed `test-windows (py3.13)` job](https://github.com/DataDog/airedale/actions/runs/46902751904/job/143536544508) on [DataDog/airedale#81](https://github.com/DataDog/airedale/pull/81) (head `efadbff3`): `JSONDecodeError: Expecting value: line 1 column 1 (char 0)` with `s = ''`. The test came from [DataDog/airedale#51](https://github.com/DataDog/airedale/pull/51) (commit `fbe809f`).

## Change

The change has 2 parts, both in `tests/test_harness_pi.py`:

1. `FAKE_PI`, lines 2181-2187: the temporary file, the pause knob, and `os.replace`.
2. A new test after line 2907.

<details>
<summary>Code for both parts (prototype: the whole file passed locally, 660 tests)</summary>

`FAKE_PI`, from line 2180 (the `json.dump` arguments do not change):

```python
    stdin = sys.stdin.read()
    # Write the record to a temporary file, then rename it: a test that sees the
    # record file reads complete JSON, also when pi is stopped at any time.
    partial = f"{record}.{os.getpid()}.tmp"
    with open(partial, "w") as handle:
        json.dump({...}, handle)  # unchanged
        if os.environ.get("FAKE_PI_RECORD_PAUSE"):  # a slow write: opens the race window
            time.sleep(float(os.environ["FAKE_PI_RECORD_PAUSE"]))
    os.replace(partial, record)  # after close: Windows cannot rename an open file
    with open(record + ".runs", "a") as handle:
```

New test, at the end of `TestProcessLifecycle`:

```python
    def test_record_file_appears_only_with_complete_json(self, tmp_path, fake_pi, monkeypatch):
        # Tests that wait for record.exists() read the record next: it must be complete when it appears.
        import airedale.harness.pi as pi_module

        monkeypatch.setattr(pi_module, "PI_TERMINATE_GRACE_SECONDS", 0.5)
        command, record = fake_pi([{"type": "turn_start"}], FAKE_PI_HANG="1", FAKE_PI_RECORD_PAUSE="0.5")
        runner = PiRunner(cwd=tmp_path, pi_command=command)
        seen: dict[str, Any] = {}

        async def scenario():
            task = asyncio.create_task(
                runner._run_agent(model=MODEL, system_prompt="S", user_prompt="Q", trace_headers={}, progress=None)
            )
            try:
                for _ in range(100):
                    await asyncio.sleep(0.05)
                    if record.exists():
                        seen.update(json.loads(record.read_text()))  # read at once, while pi still runs
                        break
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

        asyncio.run(asyncio.wait_for(scenario(), timeout=20))
        assert seen.get("stdin") == "Q"
```

Local results at `0a25ea0` (macOS, Python 3.12):

| Code | New test |
|---|---|
| Current write, with the pause knob only | Fails 3 of 3 runs: `JSONDecodeError` |
| Temporary file and `os.replace` | Passes 3 of 3 runs. `tests/test_harness_pi.py`: 660 passed |

`ruff format --check`, `ruff check --no-fix` and `pyright` passed on the prototype file.

</details>

## Constraints

- Change only `tests/test_harness_pi.py` (the `_docs/` files of this PR are separate). Do not change `src/`.
- Do not change [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78).
- Keep the keys and values of the record JSON. Reason: 12 reads of `record.read_text()` in the file use them.
- Put the temporary file in the same directory as the record.
- Call `os.replace` after the file is closed.
- Do not skip the new test on Windows. Reason: Windows is where the flake shows.
- Add no dependency. Use only the standard library in `FAKE_PI`.
- Keep the CI checks green: `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright`.

## Acceptance criteria

- [ ] **[unit test]** The new test passes: `uv run pytest tests/test_harness_pi.py -k test_record_file_appears_only_with_complete_json`.
- [ ] **[unit test]** The new test fails without the fix. Revert only the temporary file and `os.replace` lines (keep the pause knob), run the new test, and see `JSONDecodeError`. Then restore the fix. The PR description shows the failure line.
- [ ] **[unit test]** `uv run pytest tests/test_harness_pi.py` passes, and `uv run pytest` (whole suite) passes.
- [ ] **[scope]** `test_cancellation_stops_pi_and_removes_agent_dir` has no diff.
- [ ] **[lint]** `uv run ruff format --check .`, `uv run ruff check --no-fix .` and `uv run pyright` pass.
- [ ] **[Linux CI]** `test (py3.11)` to `test (py3.14)` and `checks (format, lint)` are green on the PR head SHA.
- [ ] **[Windows CI]** `test-windows (py3.13)` is green on the PR head SHA, with 0 failed tests in the `Run tests` step.
- [ ] **[scope]** The diff changes only `tests/test_harness_pi.py` (plus the `_docs/` files until they are removed).
- [ ] **[merge]** The PR description names the conflict with [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78) and its resolution (see "Risks").

## Verification steps

Time: about 30 minutes for the code and the local runs. The Windows CI job takes about 2 minutes (the failed job ran 1 min 41 s).

1. Start from `main` at `0a25ea0` or later.
2. Apply the `FAKE_PI` change and add the new test (see "Change").
3. Run the new test. It passes.
4. Revert only the temporary file and `os.replace` lines. Run the new test. It fails with `JSONDecodeError`. Copy the failure line for the PR description. Restore the fix.
5. Run `uv run pytest`, then the 3 lint commands in "Constraints".
6. Push. Check that `test-windows (py3.13)` is green on the head SHA.

## Review requirements

- **Standard Reviewer only.** Reason: the change is test-only, small, and has no production, security or API effect. The issue is not classified as risky, so there is no Adversarial Reviewer.
- The Reviewer checks:
  1. `os.replace` is after the `with` block.
  2. The temporary file is in the record directory and has the PID suffix.
  3. The new test fails without the fix (proof in the PR description).
  4. `test-windows (py3.13)` is green on the head SHA.
  5. The diff has no change outside `tests/test_harness_pi.py` and `_docs/`.

## Risks

1. **Merge conflict with [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78).** That PR adds `"pid": os.getpid()` to the first `json.dump` line (`:2182`), next to the changed `open` line. `git merge-file` shows 1 conflict of 2 lines. The resolution keeps both: `with open(partial, "w")` and the `"pid"` field. The PR that merges second resolves it. That PR is already `CONFLICTING` with `main` (`gh pr view 78 --json mergeable`), so it needs a merge from `main` anyway.
2. **One green Windows run does not prove that a flake is gone.** Reduction: the new test opens the race window on purpose and fails on each run without the fix. This is the proof, not the CI run count.
3. **`os.replace` fails on Windows with `PermissionError`** (for example, an antivirus scanner holds the temporary file). Reduction: no process opens the record during the rename, and pytest uses the same rename pattern for its `.pyc` files on each Windows CI run. If this error shows in CI, the failure is clear (traceback names `os.replace`). Then the next design revision adds a bounded retry.
4. **A slower suite.** The new test adds about 1.5 s (0.5 s pause and the process start). The other tests do not set the knob and do not sleep.
5. **A red check that this PR does not cause** (for example, `verify LICENSE-3rdparty.csv` after an upstream release). Reduction: report it as follow-up work, and do not fix it in this PR.

## Out of scope

- Changes in `src/airedale/harness/pi.py`. The runner stops pi as designed. The bug is in the fake.
- Changes to [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78).
- The other files of the fake: `record + ".runs"` and `record + ".child"`. Reason: the tests read them only after the fake process exits, so their content is complete.
