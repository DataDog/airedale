# Design — revision 2

### Changes from revision 1

- Rewritten as a design document. The problem, the mechanism and the proof come first. The decisions are two short tables.
- Added a sequence diagram of the race, before and after the fix.
- The small choices (temporary file name, no `fsync`, no clean-up, no retry) are now part of the design text, not separate decisions.
- Removed the code dump and the step-by-step verification. They belong in the plan.
- The technical solution did not change.

**Tier:** Small. Test-only change in `tests/test_harness_pi.py`.

**In short:** the fake pi publishes its record file with an atomic rename. Thus a test that sees the file always reads complete JSON. A new regression test proves this on each run, on each OS. Main risk: a 2-line merge conflict with [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78). The resolution keeps both changes.

## Problem and root cause

`test_cancellation_stops_pi_and_removes_agent_dir` (`tests/test_harness_pi.py:2886-2907`) fails on `test-windows (py3.13)` from time to time, with `JSONDecodeError: Expecting value: line 1 column 1 (char 0)` on an empty record ([failed job](https://github.com/DataDog/airedale/actions/runs/46902751904/job/143536544508)).

The test uses the record file of the fake pi script (`FAKE_PI`) as a "pi is ready" signal. It polls `record.exists()` every 50 ms, cancels the run when the file exists, and then reads the file. But `FAKE_PI` (`:2181-2187`) creates the file with `open(record, "w")`, and the JSON stays in a Python buffer until the file is closed. On cancellation, the runner stops pi at once (`TerminateJobObject` on Windows, `SIGTERM` on POSIX). A process that is stopped this way does not flush its buffers. If the stop comes between `open` and close, the record stays empty. This window is short, so the test fails only from time to time.

```mermaid
sequenceDiagram
    participant T as Test
    participant F as Fake pi
    participant D as Record directory
    Note over T,D: Before the fix
    F->>D: open record.json for write (file exists, 0 bytes)
    T->>D: record.exists() is true
    T->>F: cancel the run, the runner stops the fake (no flush)
    T->>D: read record.json, empty, JSONDecodeError
    Note over T,D: After the fix
    F->>D: write and close record.json.PID.tmp
    T->>D: record.exists() is false, poll again
    F->>D: os.replace to record.json (complete file)
    T->>D: record.exists() is true
    T->>F: cancel the run, the runner stops the fake
    T->>D: read record.json, complete JSON
```

## Proposed design

### Atomic publication of the record

`FAKE_PI` writes the JSON to a sibling temporary file, closes it, and only then gives it the record name:

```python
partial = f"{record}.{os.getpid()}.tmp"
with open(partial, "w") as handle:
    json.dump({...}, handle)  # the record keys and values do not change
os.replace(partial, record)   # after the close
```

This gives one rule that all tests can use: **when `record.exists()` is true, the file holds complete JSON.** The rule holds on POSIX and on Windows for these reasons:

- **The content is complete before the name exists.** The `with` block closes the file, and the close moves the Python buffer to the OS. A rename changes only the file that a name points to. It never changes the content. Thus the record path points to no file, or to the complete file.
- **The rename is atomic.** On POSIX, `os.replace` is `rename(2)`, which is atomic. On Windows, it is `MoveFileExW` with replace. On one volume, this changes the directory entry in one operation. The temporary file is in the same directory as the record, so the two names are always on one volume.
- **The close comes before the rename.** Windows cannot rename a file that is still open, because Python opens files without delete sharing.
- **A stop at any moment is safe.** After the close, all processes see the data in the OS file cache, also if the fake is stopped next, so `fsync` is not necessary. A stop before the rename leaves no record, only a temporary file in the pytest `tmp_path`, which no test reads.
- **The temporary name is unique.** The PID suffix gives each fake pi process its own temporary file. pytest uses the same pattern (`.pyc` files written to `<name>.<pid>`, then `os.replace`) on all platforms.

All tests that poll `record.exists()` get the rule with no change of their own. Thus `test_cancellation_stops_pi_and_removes_agent_dir` stays unchanged. The deadline test in [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78) (`test_deadline_stops_pi_and_removes_agent_dir`) copies the same poll loop, and the rule protects it too. A local check showed this: with a slow record write, that test fails on the current code and passes when it is merged with the fix.

### Regression test that proves the rule

A race that depends on timing does not show on demand. Thus `FAKE_PI` gets a knob, `FAKE_PI_RECORD_PAUSE=<seconds>`. With the knob, the fake sleeps after `json.dump` and before the close, in the exact window of the bug. Tests that do not set the knob do not sleep.

The new test `test_record_file_appears_only_with_complete_json` starts the fake with `FAKE_PI_HANG=1` and a 0.5 s pause. It polls `record.exists()` every 50 ms, and parses the record when the record first exists, while the fake still runs. Then it cancels the run. The result does not depend on how fast the runner stops the fake:

- **Current write:** the record exists during the 0.5 s pause, with 0 bytes. The test sees it and fails. In a local prototype on macOS, it failed 3 of 3 runs.
- **New write:** during the pause, only the temporary file exists. The record appears after the rename, complete, and the test passes. In the prototype, it passed 3 of 3 runs, and all 660 tests of `tests/test_harness_pi.py` passed.

The test goes at the end of `TestProcessLifecycle`, after the cancellation test. [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78) adds its own test before the cancellation test, so this position adds no second merge conflict.

## Decisions

| Decision | Choice | Reason |
|---|---|---|
| How a test knows that the record is ready | Atomic publication in `FAKE_PI` (temporary file, close, `os.replace`) | One fixture change protects all tests that poll `record.exists()`, also the test in [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78). |
| Changes to the cancellation test | None | With the rule, its poll loop is correct. It is also the loop that [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78) copies. |
| Proof of the fix | Regression test with `FAKE_PI_RECORD_PAUSE` | One green Windows run cannot prove that a flake is gone. The pause makes the bug show on each run. |

Rejected alternatives:

| Alternative | Reason for rejection |
|---|---|
| Retry `json.loads` in each test until it succeeds | Each test that polls must change, also the test in [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78), which is out of scope. |
| A separate "ready" marker file, written after the record | Each test must poll the new file. |
| Wait for a stdout event, as `test_cancelled_run_still_sends_spans` does | Each test needs a progress callback, which is a larger change. The record stays unsafe for the next test that polls it. |

## Constraints

- Change only `tests/test_harness_pi.py`. Do not change `src/` or [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78).
- Keep the keys and values of the record JSON. The tests read them in 12 places.
- Use only the standard library in `FAKE_PI`.
- Do not skip the new test on Windows. Windows is where the flake shows.

## Risks

- **Merge conflict with [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78).** That PR adds `"pid": os.getpid()` to the first `json.dump` line, next to the changed `open` line (`git merge-file`: 1 conflict of 2 lines). The PR that merges second keeps both: `open(partial, "w")` and the `"pid"` field. That PR already conflicts with `main`, so it needs a merge from `main` in all cases.
- **`os.replace` fails on Windows with `PermissionError`**, for example when an antivirus scanner holds the temporary file. No test opens the record during the rename, and pytest renames its `.pyc` files the same way on each Windows CI run. If the error shows, the traceback names `os.replace`, and the next design revision adds a bounded retry.
- **Slower suite:** the new test adds about 1.5 s (the 0.5 s pause and the process start).

## Acceptance criteria

- [ ] **[unit test]** `test_record_file_appears_only_with_complete_json` passes.
- [ ] **[unit test]** The new test fails on the current write: with the knob added but the old `open(record, "w")` write kept, it fails with `JSONDecodeError`. The PR description shows the failure line.
- [ ] **[unit test]** `uv run pytest` passes.
- [ ] **[lint]** `uv run ruff format --check .`, `uv run ruff check --no-fix .` and `uv run pyright` pass.
- [ ] **[Linux CI]** `test (py3.11)` to `test (py3.14)` and `checks (format, lint)` are green on the PR head SHA.
- [ ] **[Windows CI]** `test-windows (py3.13)` is green on the PR head SHA, with 0 failed tests.
- [ ] **[scope]** The diff changes only `tests/test_harness_pi.py` (and `_docs/` until removal). `test_cancellation_stops_pi_and_removes_agent_dir` has no diff.

## Review requirements

- **Standard Reviewer only.** The change is test-only and is not classified as risky, so there is no Adversarial Reviewer.
- The Reviewer checks that `os.replace` comes after the close, that the temporary file is in the record directory, that the PR description shows the failure on the current write, and that `test-windows (py3.13)` is green.

## Out of scope

- The runner in `src/airedale/harness/pi.py`. It stops pi as designed. The bug is in the fake.
- The other files of the fake (`record + ".runs"`, `record + ".child"`). The tests read them only after the fake exits, so they are always complete.
