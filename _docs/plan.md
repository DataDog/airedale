# Plan — revision 1

**Tier:** Small. One commit, one file: `tests/test_harness_pi.py`. Based on the approved `_docs/design.md` (revision 2), at `main` `0a25ea0`.

**First action:** add the pause knob and the new test, and see the new test fail on the current write. **Main risk:** `os.replace` fails on Windows CI with `PermissionError`. Then stop and report: the design gets a revision with a bounded retry.

**Checked:** steps 1 to 5 were done in a scratch copy on macOS. Step 3 failed with `JSONDecodeError`, step 5 passed, and `ruff` and `pyright` passed. Nothing was pushed.

**Time:** about 20 minutes of edits. Local runs: about 5 minutes (the whole suite takes 4 minutes on macOS). The Windows CI job takes about 2 minutes.

## Goal

The fake pi publishes its record file with an atomic rename. Thus a test that sees `record.exists()` always reads complete JSON, and the Windows cancellation flake stops.

## Approach

As in the design: `FAKE_PI` writes a sibling temporary file, closes it, then calls `os.replace`. A new test uses `FAKE_PI_RECORD_PAUSE` to keep the bug window open on each run. The test is written before the fix, so that it is seen to fail first.

Rejected (reasons in the design):

- Retry `json.loads` in each test: each test that polls must change, also the test in [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78).
- A "ready" marker file: each test must poll the new file.
- Wait for a stdout event: each test needs a progress callback.

## Steps

Work on the branch of [DataDog/airedale#85](https://github.com/DataDog/airedale/pull/85) (`romain.marcadier/atomic-fake-pi-record`).

1. **Add the knob.** In `FAKE_PI`, inside the `with` block, after `json.dump(..., handle)` (`tests/test_harness_pi.py:2187`), add:

   ```python
           if os.environ.get("FAKE_PI_RECORD_PAUSE"):  # a slow write: keeps the bug window open
               time.sleep(float(os.environ["FAKE_PI_RECORD_PAUSE"]))
   ```

   It must be inside the `with` block, before the close. Do not change the write yet.

2. **Add the new test.** Add `test_record_file_appears_only_with_complete_json` at the end of `TestProcessLifecycle`, after `tests/test_harness_pi.py:2907` (before `class TestPiSpans`, `:2910`). Copy `test_cancellation_stops_pi_and_removes_agent_dir` (`:2886-2907`), with 4 differences:
   - Call `fake_pi([{"type": "turn_start"}], FAKE_PI_HANG="1", FAKE_PI_RECORD_PAUSE="0.5")`.
   - Inside the poll loop, when `record.exists()` is true, parse the record at once (`seen.update(json.loads(record.read_text()))`), then `break`. `seen` is a `dict[str, Any]` that is defined before `scenario()`.
   - Put the poll loop in `try:`, and put `task.cancel()` and the `pytest.raises(asyncio.CancelledError)` await in `finally:`. Thus the fake stops also when the parse fails.
   - The last line is `assert seen.get("stdin") == "Q"`. Do not read the record after the run.

3. **See the test fail.** Run the new test (command in "Tests"). It must fail with `JSONDecodeError`. Copy the `E   json.decoder.JSONDecodeError: ...` line for the PR description. If it passes, the knob is outside the `with` block: correct step 1.

4. **Apply the fix.** In `FAKE_PI`:
   - Before the `with` block (`:2181`), add `partial = f"{record}.{os.getpid()}.tmp"` and a one-line comment: the rename makes the record appear only when it is complete.
   - Change `with open(record, "w") as handle:` (`:2181`) to `with open(partial, "w") as handle:`.
   - After the `with` block (after the knob, before `with open(record + ".runs", "a")` at `:2188`), add `os.replace(partial, record)` with the comment `# after the close: Windows cannot rename an open file`.
   - Do not change the `json.dump` arguments.

5. **Run the local checks.** Run all commands in "Tests". Run `uv run ruff format .` first if the format check fails.

6. **Commit and push.** One commit: `test(pi): write fake pi record file atomically to prevent Windows cancellation flake`. The body says why: the test read an empty record when the stop came between `open` and close. Push to the branch of [DataDog/airedale#85](https://github.com/DataDog/airedale/pull/85).

7. **Update the PR description.** Add the failure line from step 3. Add one sentence about the merge with [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78): the PR that merges second keeps `open(partial, "w")` and the `"pid"` field.

## Tests

Run these in the repository root:

```bash
uv run pytest tests/test_harness_pi.py -k test_record_file_appears_only_with_complete_json   # step 3: fails; step 5: passes
uv run pytest tests/test_harness_pi.py -k "test_record_file_appears_only_with_complete_json or test_cancellation_stops_pi_and_removes_agent_dir"
uv run pytest
uv run ruff format --check .
uv run ruff check --no-fix .
uv run pyright
```

After the push, read the result once. Do not wait in a loop:

```bash
gh pr diff 85 --repo DataDog/airedale --name-only
gh pr diff 85 --repo DataDog/airedale | grep -E '^-[^-]'
gh pr checks 85 --repo DataDog/airedale
```

## Acceptance criteria

Each line is a criterion of the design, with its check.

| Criterion | Check | Pass when |
|---|---|---|
| **[unit test]** The new test passes | First command of "Tests", after step 4 | `1 passed` |
| **[unit test]** The new test fails on the current write | First command of "Tests", in step 3 | `JSONDecodeError`. The line is in the PR description |
| **[unit test]** The whole suite passes | `uv run pytest` | 0 failed |
| **[lint]** Format, lint and types | The 3 `ruff` and `pyright` commands | All 3 exit with 0 |
| **[Linux CI]** `test (py3.11)` to `test (py3.14)` and `checks (format, lint)` | `gh pr checks 85 --repo DataDog/airedale` | All `pass` on the head SHA |
| **[Windows CI]** `test-windows (py3.13)`, 0 failed tests | `gh pr checks 85 --repo DataDog/airedale` | `pass` on the head SHA (the job fails on any failed test) |
| **[scope]** Only `tests/test_harness_pi.py` changes (and `_docs/`) | `gh pr diff 85 --repo DataDog/airedale --name-only` | `_docs/design.md`, `_docs/plan.md`, `tests/test_harness_pi.py` only |
| **[scope]** No diff in `test_cancellation_stops_pi_and_removes_agent_dir` | `gh pr diff 85 --repo DataDog/airedale \| grep -E '^-[^-]'` | 1 removed line only: `with open(record, "w") as handle:` |

The Reviewer also checks the code: `os.replace` comes after the `with` block, and `partial` is in the record directory (`f"{record}..."`).

## Risks

- **`os.replace` fails on Windows CI with `PermissionError`.** Do not add a retry in this PR. Report the traceback, so that the design gets a revision. Step 4 reduces the risk: the rename comes after the close.
- **The new test does not fail in step 3.** The knob is in the wrong place. Step 3 says how to correct it. Do not continue to step 4 before you see the failure.
- **[DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78) merges first.** Merge `main` into this branch (a merge, not a rebase). Keep both `open(partial, "w")` and the `"pid"` field. Then run "Tests" again: its deadline test must also pass.
- **A red check that this PR does not cause** (for example `verify LICENSE-3rdparty.csv`). Do not fix it here. Report it as follow-up work.

## Out of scope

- `src/`, and changes to [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78).
- The `.runs` and `.child` files of the fake.
- A retry around `os.replace`.
