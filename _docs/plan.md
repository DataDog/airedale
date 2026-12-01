# Plan — revision 1

Tier: **Small**.

## Brief

- **Goal:** the LICENSE-3rdparty workflow uses `datadog-license-attribution`
  0.10.1 from PyPI. It scans `docstring-parser` at tag `0.18.0`. The
  `verify LICENSE-3rdparty.csv` check is green. This plan does the approved
  design (`_docs/design.md`, revision 1).
- **First action:** in `.github/ddla/pyproject.toml:19-33`, replace the tool
  entry and remove the Git source (step 1). Then run
  `uv lock --project .github/ddla` (step 2).
- **Main risk:** the scan resolves its own versions, not the versions in
  `uv.lock`. Thus the tag must match the version that the scan uses. Step 6
  reads that version from the CI log. Two corrections to the design text
  follow from the Copilot review of the design (see the next section).
- **Effort:** about 1 hour of work for the Implementer, plus 3 CI runs of the
  license check (about 3 minutes each).

## Corrections to the approved design

These come from 2 Copilot comments on `_docs/design.md` in
[DataDog/airedale#81](https://github.com/DataDog/airedale/pull/81). They do
not change a decision. They change how a decision is checked and documented.

1. **Select the tag from the scanned version, not from `uv.lock`.** The scan
   installs airedale with unpinned versions
   (`.github/workflows/license-3rdparty.yml:20-23`). Thus the scanned version
   of a package can be different from the locked version. Today they are the
   same: `uv.lock:369-370` locks `docstring-parser` `0.18.0`, and `0.18.0` is
   the newest stable release on PyPI (`1.0.0a1` is a pre-release). Step 6
   checks the scanned version in the CI debug log. `CONTRIBUTING.md`
   (step 5) says "when the scanned version of a mapped package changes", not
   "when Dependabot updates it". Reason: an upstream release changes the
   scanned version without a Dependabot pull request. The automatic check
   that finds a mismatch stays out of scope (see "Follow-up" in the design).
2. **A moved tag does not fail the check.** The design says that a moved or
   deleted tag makes the check red. That is true only for a deleted tag: the
   clone fails. A tag that points to a new commit clones without an error,
   and the check fails only if the CSV row changes. Step 5 does not promise
   more than this.

## Steps

All edits go on the branch of
[DataDog/airedale#81](https://github.com/DataDog/airedale/pull/81). Make one
commit for steps 1 to 5. Steps 6 and 7 add commits only if they find
changes.

1. **Tool dependency.** In `.github/ddla/pyproject.toml`:
   - Line 20: replace `"dd-license-attribution",` with
     `"datadog-license-attribution>=0.10.1",`.
   - Lines 21-25: remove the `pluggy<1.7` comment and entry. Reason in the
     design: 0.10.1 declares the same cap.
   - Lines 32-33: remove the `[tool.uv.sources]` table and its entry.
   - Lines 5-12 (header comment): replace "dd-license-attribution tool" with
     "dd-license-attribution tool (PyPI package `datadog-license-attribution`)".
     Reason: the name in the dependency list is now different from the
     command name.
2. **Lock.** Run `uv lock --project .github/ddla`. This works on macOS,
   because it resolves for all platforms and installs nothing. Commit the
   new `.github/ddla/uv.lock`.
3. **Mirror file.** Create `.github/ddla/upstream-mirrors.json` with the
   content in the design ("Tag mappings" section): one entry, `original_url`
   and `mirror_url` both `https://github.com/rr-/docstring_parser`,
   `ref_mapping` `{"branch:main": "tag:0.18.0"}`. JSON has no comments, so
   the file has no license header.
4. **Workflow.** In `.github/workflows/license-3rdparty.yml`:
   - Lines 17-19: replace the ScanCode, npm and GoPkg bullet. New text: npm,
     GoPkg and Rust are off, because airedale has no JS, Go or Rust code.
     ScanCode is on, because it supplies the license and copyright when
     PyPI metadata does not have them. ScanCode clones the upstream
     repository at its default branch, unless
     `.github/ddla/upstream-mirrors.json` maps it to a release tag.
   - Line 79: add `--no-rust-strategy` to `FLAGS`.
   - Lines 93-105 (pull request) and 115-127 (push and merge group): in each
     Python snippet, read `.github/ddla/upstream-mirrors.json`, and write
     `[airedale_entry, *upstream]` (snippet in the design). Pass the file
     path as a new `sys.argv` argument, so both snippets have the same code.
   - The `echo "  uv run ..."` line (line 136): add
     `--use-mirrors=.github/ddla/upstream-mirrors.json` after `${FLAGS}`.
5. **Documentation.** In `CONTRIBUTING.md`:
   - Lines 106-109: say that the tool is the PyPI package
     `datadog-license-attribution`, and that its command is
     `dd-license-attribution`.
   - Lines 115-118: replace the paragraph about the manual `rev` update with
     "Dependabot updates both lock files, and also the tool version."
   - Lines 123-125: remove "or `setuptools` and `wheel` for the Git source of
     `dd-license-attribution`".
   - Lines 196-200: add `--no-rust-strategy` to the flag line, and add a
     line `--use-mirrors=.github/ddla/upstream-mirrors.json \`.
   - After line 191: add a paragraph. It says that
     `.github/ddla/upstream-mirrors.json` maps some upstream repositories to
     a release tag. When the scanned version of a mapped package changes,
     update its tag in the same pull request. A deleted tag makes the scan
     fail. A moved tag does not.
6. **First CI run, with debug log.** Add a temporary commit that adds
   `--log-level DEBUG` to the `generate-sbom` call at
   `.github/workflows/license-3rdparty.yml:131`. Push. When the run ends,
   get the log: `gh run view <run-id> --repo DataDog/airedale --log >
   ddla-debug.log`. Then:
   - Find the scanned version of `docstring-parser`:
     `grep -n -i 'docstring' ddla-debug.log`. If it is not `0.18.0`, change
     the tag in `.github/ddla/upstream-mirrors.json` to the tag of the
     scanned version. If the log does not show the version, stop and report
     it in the pull request.
   - Confirm the clone at the tag:
     `grep -n 'Effective repository URL' ddla-debug.log`. The line for
     `rr-/docstring_parser` must show `0.18.0`.
   - List all cloned repositories from the same `grep`. For each repository
     except airedale, do the 4-step check in the design ("Other
     repositories that ScanCode clones"). Record each result for the pull
     request description. Add an entry to the mirror file only where the
     check says so.
   - Remove the temporary commit (`jj abandon <change>`), and push again.
     Reason: a debug log in each run makes the CI log too long to read.
7. **CSV.** If the license check of the run after step 6 fails with
   `LICENSE-3rdparty.csv is out of date.`, download the output:
   `gh run download <run-id> --repo DataDog/airedale -n ddla-output`. Use it
   as `LICENSE-3rdparty.csv`, and commit. If a changed row has a wrong value,
   do not add an override. Stop and report it in the pull request (design
   decision). If the check passes, do not change the CSV.
8. **Pull request description.** Add 2 lists: each changed CSV row with old
   value, new value and reason (or "no row changed"), and each cloned
   repository with the result of the mapping check. Reply to the 2 Copilot
   comments with a link to this plan.
9. **Remove the design and plan files** at the step of the workflow that
   says so, before the pull request leaves draft.

## Tests

There is no unit test for a workflow file. These commands check the change.

Local, after steps 1 to 5:

```bash
uv lock --check --project .github/ddla
python3 -m json.tool .github/ddla/upstream-mirrors.json > /dev/null
actionlint .github/workflows/license-3rdparty.yml
grep -n 'name = "datadog-license-attribution"' -A2 .github/ddla/uv.lock
grep -c 'dd-license-attribution.git' .github/ddla/uv.lock   # must print 0
grep -n -A1 'name = "pluggy"' .github/ddla/uv.lock
```

CI: the `verify LICENSE-3rdparty.csv` job on
[DataDog/airedale#81](https://github.com/DataDog/airedale/pull/81), with and
without the debug flag (step 6). The other jobs in `.github/workflows/ci.yml`
do not read these files, but they must stay green.

## Acceptance criteria and checks

Each criterion comes from the design. The tag tells what it checks: `[deps]`
the tool environment, `[ci]` the workflow, `[config]` the mirror file,
`[csv]` the generated file, `[docs]` `CONTRIBUTING.md`.

| Criterion | Check |
|---|---|
| `[deps]` `pyproject.toml` has `datadog-license-attribution>=0.10.1` and no `[tool.uv.sources]` entry for the tool | `grep -n 'datadog-license-attribution>=0.10.1' .github/ddla/pyproject.toml` prints 1 line; `grep -c 'tool.uv.sources' .github/ddla/pyproject.toml` prints `0` |
| `[deps]` `uv.lock` has `datadog-license-attribution` `0.10.1` from PyPI, and no Git source | `grep -n -A2 'name = "datadog-license-attribution"' .github/ddla/uv.lock` shows `version = "0.10.1"` and `registry = "https://pypi.org/simple"`; `grep -c 'dd-license-attribution.git' .github/ddla/uv.lock` prints `0`; `uv lock --check --project .github/ddla` passes |
| `[deps]` `uv.lock` selects `pluggy` below `1.7` | `grep -n -A1 'name = "pluggy"' .github/ddla/uv.lock` shows a version below `1.7` |
| `[ci]` `FLAGS` has `--no-rust-strategy` and not `--no-scancode-strategy` | `grep -n '^ *FLAGS=' .github/workflows/license-3rdparty.yml` |
| `[ci]` Header comment says ScanCode is on, and npm, GoPkg and Rust are off | Reviewer reads `.github/workflows/license-3rdparty.yml:1-30` |
| `[config]` The mirror file exists, is valid JSON, and maps `rr-/docstring_parser` `branch:main` to the tag of the scanned version | `python3 -m json.tool .github/ddla/upstream-mirrors.json`; step 6 log shows scanned version `0.18.0` |
| `[ci]` `mirrors.json` has the airedale entry first, then the mirror file entries, for all 3 events | Reviewer reads both Python snippets; the pull request run shows it for `pull_request`; the `push` and `merge_group` snippets use the same code (step 4) |
| `[ci]` The debug log shows the `docstring_parser` clone at `tag:0.18.0` | Step 6 `grep 'Effective repository URL'`; the run link is in the pull request description |
| `[csv]` `verify LICENSE-3rdparty.csv` passes on the pull request | Green check on the last head commit |
| `[csv]` `LICENSE-3rdparty.csv:16` says `Marcin Kurczewski` | `sed -n 16p LICENSE-3rdparty.csv` |
| `[csv]` The description lists each changed CSV row with its reason, or says no row changed | Reviewer reads the pull request description; `git diff origin/main -- LICENSE-3rdparty.csv` matches it |
| `[config]` The description lists each cloned repository, and the reason for each mapping | Reviewer compares it with the step 6 `grep` output |
| `[docs]` `CONTRIBUTING.md` has no manual `rev` instruction, and says Dependabot updates the tool | `grep -n 'Update that commit by hand' CONTRIBUTING.md` prints nothing; `grep -n 'Dependabot' CONTRIBUTING.md` shows the new sentence |
| `[docs]` The `CONTRIBUTING.md` command and the printed command are the same, with `--no-rust-strategy` and `--use-mirrors=.github/ddla/upstream-mirrors.json` | Reviewer compares `CONTRIBUTING.md:196-202` with the `echo "  uv run ..."` line after `FLAGS` expansion |
| `[docs]` `CONTRIBUTING.md` says to update the tag when the scanned version of a mapped package changes | Reviewer reads the paragraph from step 5 |

## Risks

- **The scanned version is not `0.18.0`.** Step 6 reads it from the log
  before the mapping is final.
- **The tool upgrade changes other CSV rows.** Step 7 takes the CSV from CI,
  and step 8 lists each changed row with its reason.
- **The temporary debug commit stays in the pull request.** Step 6 removes it
  before review. The reviewer checks that `--log-level` is not in the
  workflow.
- **A mapped tag goes stale.** Not fixed here. The `CONTRIBUTING.md`
  paragraph (step 5) tells contributors what to do. The automatic check is
  follow-up work.
- **Conflict with
  [DataDog/airedale#80](https://github.com/DataDog/airedale/pull/80) on
  `LICENSE-3rdparty.csv`.** If #80 merges first, merge `main` into this
  branch and do step 7 again.

## Out of scope

- Changes to `.ddla-overrides`.
- An automatic check that compares the mapped tags with the scanned versions.
- Closing [DataDog/airedale#80](https://github.com/DataDog/airedale/pull/80):
  Romain does it.
