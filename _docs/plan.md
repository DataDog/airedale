# Plan — revision 2

### Changes from revision 1

- New step 6: the workflow mirror URLs for airedale do not contain
  `GITHUB_TOKEN` anymore. The tool logs mirror URLs at `DEBUG`, and also at
  `ERROR` when a clone fails. airedale is public, so the clone needs no
  token.
- The debug run (now step 7) runs only after step 6. Before the log is used,
  a check confirms that it has no credential. If it finds one, the run log
  is deleted.
- New section "Credential audit of the debug log": every log call of
  `dd-license-attribution` v0.10.1 that can print a credential, and why
  step 6 makes each one safe.
- New acceptance criteria for credentials and for `--log-level`. The
  `actionlint` command ignores `SC2086`, a warning that `main` already has.
- Steps 1 to 5 are done in a local commit that is not pushed (see "Current
  state").

## Brief

- **Tier:** Small.
- **Goal:** the LICENSE-3rdparty workflow uses `datadog-license-attribution`
  0.10.1 from PyPI. It scans `docstring-parser` at tag `0.18.0`. The
  `verify LICENSE-3rdparty.csv` check is green. No CI log contains a token.
  This plan does the approved design (`_docs/design.md`).
- **First action:** in `.github/workflows/license-3rdparty.yml`, remove the
  token from the 2 mirror URLs (step 6), in a new commit after the local
  commit for steps 1 to 5.
- **Main risk:** a credential in the debug log. Step 6 removes the only
  credential that the tool can log. Step 7 checks the log before it is
  used, and deletes the run log if the check fails.
- **Effort:** about 45 minutes of work for the Implementer, plus 2 or 3 CI
  runs of the license check (about 3 minutes each).

## Current state

- Steps 1 to 5 are in local commit
  `e55ef6312cb0507106639f89a7bf863620b62a7d`. It is **not pushed**. The lock
  selects `datadog-license-attribution` `0.10.1` and `pluggy` `1.6.0`. It
  also changes `typer` from `0.27.3` to `0.27.2`. This is correct:
  `datadog-license-attribution` 0.10.1 requires `typer==0.27.2` (PyPI
  metadata).
- [DataDog/airedale#81](https://github.com/DataDog/airedale/pull/81) is at
  `291e59de2ca8123baf036e39cd2432cc1ae2ea2b`. That commit (by Romain) already
  changed the design text about moved tags (see the next section).
- Local checks passed on the local commit: `uv lock --check --project
  .github/ddla`, JSON validation, and `actionlint -ignore SC2086`.

## Corrections to the approved design

1. **Select the tag from the scanned version, not from `uv.lock`.** From a
   Copilot comment on `_docs/design.md`. The scan installs airedale with
   unpinned versions (`.github/workflows/license-3rdparty.yml:20-23`). Thus
   the scanned version can be different from the locked version. Today
   both are `0.18.0`: `uv.lock:369-370` locks `0.18.0`, and `0.18.0` is the
   newest stable release on PyPI (`1.0.0a1` is a pre-release). Step 7 checks
   the scanned version in the debug log. `CONTRIBUTING.md` (step 5) says
   "when the scanned version of a mapped package changes". The automatic
   check stays follow-up work.
2. **A moved tag does not fail the check.** From a Copilot comment. Commit
   `291e59de` already changed the "Risks" section of the design. Step 5 uses
   the same statement.
3. **The airedale mirror entry changes: its URL has no token.** The design
   says "Do not change the scan target or the airedale mirror entry". This
   plan changes 1 part of that entry, the credential in `mirror_url`. The
   scan target and the `ref_mapping` logic do not change. Reasons:
   - The tool logs the mirror URL with its credential. At `DEBUG`, it does so
     on each scan. At `ERROR`, it does so when a clone fails, also without
     `--log-level DEBUG` (see the audit below). Thus the workflow on `main`
     can already log the token today.
   - airedale is public (`gh repo view DataDog/airedale --json visibility`
     gives `PUBLIC`). The fork of a public repository is also public. Thus
     `git clone` needs no token for all 3 events.
   - With the change, the debug run tests the final configuration, not a
     temporary one.

   `GITHUB_TOKEN` stays in the environment of the step
   (`.github/workflows/license-3rdparty.yml:70`). Reason: the tool uses it
   for GitHub API calls, and without it the API limit is 60 calls per hour.
   The audit shows that the tool does not log it.

## Credential audit of the debug log

Source: `dd-license-attribution` tag `v0.10.1`. Line numbers are in
`src/dd_license_attribution/`. The audit read every `logger.*` call in the
package, and the logging setup.

**Paths that log a credential today.** All of them print the mirror URL,
which has the form `https://git:<token>@github.com/...` in the workflow on
`main`:

| Location | Level | What it prints |
|---|---|---|
| `artifact_management/source_code_manager.py:708` | `DEBUG` | "Found mirror definition": the mirror URL |
| `artifact_management/source_code_manager.py:737` | `DEBUG` | "Mapped ... in": the mirror URL |
| `artifact_management/source_code_manager.py:852` | `DEBUG` | "Effective repository URL": the mirror URL |
| `artifact_management/source_code_manager.py:894` and `:959` | `DEBUG` | "Cloning" and "Cloned repository": the mirror URL |
| `artifact_management/source_code_manager.py:721` | `ERROR` | default branch of the mirror not found: the mirror URL |
| `artifact_management/source_code_manager.py:951` | `ERROR` | clone failed: the mirror URL |
| `artifact_management/source_code_manager.py:848`, `cli/generate_sbom_command.py` `logger.error(str(e))` | `ERROR` | exception text, which can contain the mirror URL (`:726-728`) |

Step 6 removes the token from the mirror URL. Then each of these lines
prints a public URL.

**Paths that do not log a credential:**

- **`GITHUB_TOKEN` and the HTTP headers.** The token goes only into the
  GitHub API client (`cli/generate_sbom_command.py:660-663`, `agithub`
  2.2.2). No log call of the tool prints it. `agithub` 2.2.2 logs only page
  URLs, at `DEBUG`. `utils/logging.py` keeps the root logger at `INFO` when
  `--log-level DEBUG` is set. Only the `dd_license_attribution` logger goes
  to `DEBUG`. Thus `DEBUG` messages of `agithub`, `urllib3` and `requests`
  are not printed. No library prints HTTP headers at `INFO`.
- **Git commands.** `adaptors/os.py` runs commands with `subprocess` and
  does not log the arguments. `extract_ref`
  (`artifact_management/source_code_manager.py:329`) logs the canonical URL
  (`:815`), not the mirror URL. Git writes its own errors to the job log.
  With step 6, the URLs in these errors are public.
- **Other `DEBUG` lines.** PyPI metadata
  (`metadata_collector/strategies/pypi_collection_strategy.py:188, 198-199`) and local paths are public data. The npm, Go and Rust strategies
  are off.

## Steps

All edits go on the branch of
[DataDog/airedale#81](https://github.com/DataDog/airedale/pull/81). Line
numbers are on `main` at `70deee5`.

1. **Tool dependency (done in `e55ef631`).** In
   `.github/ddla/pyproject.toml`:
   - Line 20: replace `"dd-license-attribution",` with
     `"datadog-license-attribution>=0.10.1",`.
   - Lines 21-25: remove the `pluggy<1.7` comment and entry. Reason in the
     design: 0.10.1 declares the same cap.
   - Lines 32-33: remove the `[tool.uv.sources]` table and its entry.
   - Lines 5-12 (header comment): replace "dd-license-attribution tool" with
     "dd-license-attribution tool (PyPI package `datadog-license-attribution`)".
     Reason: the name in the dependency list is now different from the
     command name.
2. **Lock (done in `e55ef631`).** Run `uv lock --project .github/ddla`.
3. **Mirror file (done in `e55ef631`).** Create
   `.github/ddla/upstream-mirrors.json` with the content in the design: one
   entry, `original_url` and `mirror_url` both
   `https://github.com/rr-/docstring_parser`, `ref_mapping`
   `{"branch:main": "tag:0.18.0"}`.
4. **Workflow (done in `e55ef631`).** In
   `.github/workflows/license-3rdparty.yml`: the header comment (lines
   17-19), `--no-rust-strategy` in `FLAGS` (line 79), the mirror file in both
   Python snippets (lines 91-104 and 113-126), and
   `--use-mirrors=.github/ddla/upstream-mirrors.json` in the printed command
   (line 136).
5. **Documentation (done in `e55ef631`).** In `CONTRIBUTING.md`: the PyPI
   package name (lines 106-109), "Dependabot updates both lock files, and
   also the tool version" (lines 115-118), no Git source build dependencies
   (lines 123-125), the new flags in the command (lines 196-200), and a
   paragraph after line 191 about the mirror file. That paragraph says:
   update the tag when the scanned version of a mapped package changes; a
   deleted tag makes the scan fail; a moved tag does not.
6. **Mirror URLs without a token (new commit).** In
   `.github/workflows/license-3rdparty.yml`:
   - Line 91: remove `"${GITHUB_TOKEN}"` from the `python3 -` arguments.
     Line 93: remove `token` from the unpacked `sys.argv` values. Line 97:
     `"mirror_url": f"https://github.com/{head_repo}"`.
   - Line 113: remove `"${GITHUB_TOKEN}"`. Line 115: remove `token`. Line
     119: `"mirror_url": f"https://github.com/{repo_id}"`.
   - Keep `GITHUB_TOKEN` at line 70 (API calls, see the corrections).
   - Above line 88, add a comment: the mirror URLs have no credentials,
     because airedale and its forks are public, and the tool logs mirror
     URLs (at `ERROR` too, when a clone fails).
   - Commit message: `ci(license): clone the public repository without a
     token`. Reason for a separate commit: the reviewer sees the security
     change alone.
   - Before the push, check: `grep -nE 'git:|@github\.com' .github/workflows/license-3rdparty.yml`
     prints nothing.
7. **Debug run.** Add a temporary commit that adds `--log-level DEBUG` to
   the `generate-sbom` call (line 131). Push the 3 commits together. Then
   CI runs once, on the temporary commit. Wait for the result with one
   blocking call: `gh pr checks 81 --repo DataDog/airedale --watch`. Get the
   log of the license job only: `gh run view --job <job-id> --repo
   DataDog/airedale --log > ddla-debug.log`.
   - **Credential check, first.** Both commands must print nothing:
     `grep -n '\*\*\*' ddla-debug.log` (GitHub replaces a secret with
     `***`), and `grep -nE 'gh[pousr]_[A-Za-z0-9]{20,}|https://[^/@ ]+:[^/@ ]+@' ddla-debug.log`.
     If one prints a line: delete the run log
     (`gh api -X DELETE repos/DataDog/airedale/actions/runs/<run-id>/logs`),
     delete `ddla-debug.log`, do not continue, and report it with the
     location of the line (not the line itself). The job token expires when
     the job ends, but the rule against logged tokens still applies.
   - Keep `ddla-debug.log` local. Do not attach it anywhere. Quote only the
     lines that the checks below need. Delete it after step 9.
   - **Scanned version.** `grep -n -i 'docstring' ddla-debug.log` shows the
     `dependency: ..., version: ...` line for `docstring-parser`
     (`metadata_collector/strategies/pypi_collection_strategy.py:188`). If the version is not `0.18.0`,
     change the tag in `.github/ddla/upstream-mirrors.json` to the tag of
     the scanned version. If the log does not show the version, stop and
     report it in the pull request.
   - **Clone at the tag.** `grep -n 'Effective repository URL' ddla-debug.log`.
     The line for `rr-/docstring_parser` must show `0.18.0`.
   - **Other cloned repositories.** List them from the same `grep`. For each
     repository except airedale, do the 4-step check in the design ("Other
     repositories that ScanCode clones"). Record each result for the pull
     request description. Add an entry to the mirror file only where the
     check says so.
   - Remove the temporary commit (`jj abandon <change>`), and push again.
     Reason: a debug log in each run makes the CI log too long to read.
8. **CSV.** If the license check of the run after step 7 fails with
   `LICENSE-3rdparty.csv is out of date.`, download the output:
   `gh run download <run-id> --repo DataDog/airedale -n ddla-output`. Use it
   as `LICENSE-3rdparty.csv`, and commit. If a changed row has a wrong value,
   do not add an override. Stop and report it in the pull request (design
   decision). If the check passes, do not change the CSV.
9. **Pull request description.** Add 3 items: each changed CSV row with old
   value, new value and reason (or "no row changed"); each cloned
   repository with the result of the mapping check; and 1 sentence on why
   the mirror URLs have no token. Reply to the open Copilot comment on
   scanned versions with a link to this plan.
10. **Remove the design and plan files** at the step of the workflow that
    says so, before the pull request leaves draft.

## Tests

There is no unit test for a workflow file. These commands check the change.

Local, after steps 1 to 6:

```bash
uv lock --check --project .github/ddla
python3 -m json.tool .github/ddla/upstream-mirrors.json > /dev/null
# SC2086 is on the unquoted ${FLAGS}, which must split into words. main has
# the same warning.
actionlint -ignore SC2086 .github/workflows/license-3rdparty.yml
grep -n 'name = "datadog-license-attribution"' -A2 .github/ddla/uv.lock
grep -c 'dd-license-attribution.git' .github/ddla/uv.lock   # must print 0
grep -n -A1 'name = "pluggy"' .github/ddla/uv.lock
grep -nE 'git:|@github\.com' .github/workflows/license-3rdparty.yml   # must print nothing
```

CI: the `verify LICENSE-3rdparty.csv` job on
[DataDog/airedale#81](https://github.com/DataDog/airedale/pull/81), with the
debug flag (step 7) and without it (after step 7). The other jobs in
`.github/workflows/ci.yml` do not read these files, but they must stay green.

## Acceptance criteria and checks

The criteria come from the design, plus 4 that this plan adds (marked
"plan"). The tag tells what it checks: `[deps]` the tool environment, `[ci]`
the workflow, `[config]` the mirror file, `[csv]` the generated file,
`[docs]` `CONTRIBUTING.md`.

| Criterion | Check |
|---|---|
| `[deps]` `pyproject.toml` has `datadog-license-attribution>=0.10.1` and no `[tool.uv.sources]` entry for the tool | `grep -n 'datadog-license-attribution>=0.10.1' .github/ddla/pyproject.toml` prints 1 line; `grep -c 'tool.uv.sources' .github/ddla/pyproject.toml` prints `0` |
| `[deps]` `uv.lock` has `datadog-license-attribution` `0.10.1` from PyPI, and no Git source | `grep -n -A2 'name = "datadog-license-attribution"' .github/ddla/uv.lock` shows `version = "0.10.1"` and `registry = "https://pypi.org/simple"`; `grep -c 'dd-license-attribution.git' .github/ddla/uv.lock` prints `0`; `uv lock --check --project .github/ddla` passes |
| `[deps]` `uv.lock` selects `pluggy` below `1.7` | `grep -n -A1 'name = "pluggy"' .github/ddla/uv.lock` shows `1.6.0` |
| `[ci]` `FLAGS` has `--no-rust-strategy` and not `--no-scancode-strategy` | `grep -n '^ *FLAGS=' .github/workflows/license-3rdparty.yml` |
| `[ci]` Header comment says ScanCode is on, and npm, GoPkg and Rust are off | Reviewer reads `.github/workflows/license-3rdparty.yml:1-30` |
| `[config]` The mirror file exists, is valid JSON, and maps `rr-/docstring_parser` `branch:main` to the tag of the scanned version | `python3 -m json.tool .github/ddla/upstream-mirrors.json`; the step 7 log shows scanned version `0.18.0` |
| `[ci]` `mirrors.json` has the airedale entry first, then the mirror file entries, for all 3 events | Reviewer reads both Python snippets; the pull request run shows it for `pull_request`; the `push` and `merge_group` snippets use the same code |
| `[ci]` The debug log shows the `docstring_parser` clone at `tag:0.18.0` | Step 7 `grep 'Effective repository URL'`; the run link is in the pull request description |
| `[ci]` (plan) No mirror URL in the workflow has a credential | `grep -nE 'git:|@github\.com' .github/workflows/license-3rdparty.yml` prints nothing |
| `[ci]` (plan) `GITHUB_TOKEN` stays in the environment of the generate step | `grep -n 'GITHUB_TOKEN: \${{ secrets.GITHUB_TOKEN }}' .github/workflows/license-3rdparty.yml` prints 1 line |
| `[ci]` (plan) The debug log has no credential | Step 7 credential check: both `grep` commands print nothing; the Implementer reports this in the pull request |
| `[ci]` (plan) The final workflow has no `--log-level` | `grep -c -- '--log-level' .github/workflows/license-3rdparty.yml` prints `0` |
| `[csv]` `verify LICENSE-3rdparty.csv` passes on the pull request | Green check on the last head commit |
| `[csv]` `LICENSE-3rdparty.csv:16` says `Marcin Kurczewski` | `sed -n 16p LICENSE-3rdparty.csv` |
| `[csv]` The description lists each changed CSV row with its reason, or says no row changed | Reviewer reads the pull request description; `git diff origin/main -- LICENSE-3rdparty.csv` matches it |
| `[config]` The description lists each cloned repository, and the reason for each mapping | Reviewer compares it with the step 7 report |
| `[docs]` `CONTRIBUTING.md` has no manual `rev` instruction, and says Dependabot updates the tool | `grep -n 'Update that commit by hand' CONTRIBUTING.md` prints nothing; `grep -n 'Dependabot' CONTRIBUTING.md` shows the new sentence |
| `[docs]` The `CONTRIBUTING.md` command and the printed command are the same, with `--no-rust-strategy` and `--use-mirrors=.github/ddla/upstream-mirrors.json` | Reviewer compares the command in `CONTRIBUTING.md` with the `echo "  uv run ..."` line after `FLAGS` expansion |
| `[docs]` `CONTRIBUTING.md` says to update the tag when the scanned version of a mapped package changes | Reviewer reads the paragraph from step 5 |

## Risks

- **A credential in the debug log.** Step 6 removes the token from the only
  values that the tool logs with a credential (audit above). Step 7 checks
  the log first, and deletes the run log if the check fails.
- **A clone fails without the token.** Not expected: airedale and its forks
  are public. If it happens, the check is red with a clear error, and no
  token is in the log.
- **The scanned version is not `0.18.0`.** Step 7 reads it from the log
  before the mapping is final.
- **The tool upgrade changes other CSV rows.** Step 8 takes the CSV from CI,
  and step 9 lists each changed row with its reason.
- **The temporary debug commit stays in the pull request.** Step 7 removes
  it. The acceptance criteria check that `--log-level` is not in the
  workflow.
- **A mapped tag goes stale.** Not fixed here. The `CONTRIBUTING.md`
  paragraph (step 5) tells contributors what to do.
- **Conflict with
  [DataDog/airedale#80](https://github.com/DataDog/airedale/pull/80) on
  `LICENSE-3rdparty.csv`.** If #80 merges first, merge `main` into this
  branch and do step 8 again.

## Out of scope

- Changes to `.ddla-overrides`.
- An automatic check that compares the mapped tags with the scanned versions.
- A change in `dd-license-attribution` so that it removes credentials from
  the URLs that it logs.
- Closing [DataDog/airedale#80](https://github.com/DataDog/airedale/pull/80):
  Romain does it.
