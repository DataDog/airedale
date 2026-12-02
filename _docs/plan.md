# Plan — revision 3

### Changes from revision 2

- No debug run. Step 7 removes the temporary `--log-level DEBUG` commit
  `f80e810b`. All checks use the log of the normal license workflow run.
  Reason: the debug log is not necessary, and a `***` check on it stops at
  the normal secret-masking lines of the setup steps.
- New step 8: merge `main` into the branch before the CI run. Reason: `main`
  is now at `e2b6d18b`, and that commit
  ([DataDog/airedale#79](https://github.com/DataDog/airedale/pull/79))
  changed `LICENSE-3rdparty.csv:16` to `Laura Kurczewska`. Thus the pull
  request must change line 16 back to `Marcin Kurczewski`.
- The tag clone, the scanned version and the list of cloned repositories
  are proved from the normal log, from Git output (`Cloning into`, `From`,
  `[new tag]`), and from PyPI. Step 9 tells how.
- The credential check of the log accepts `***` only in the 4 known
  step-header forms. The token-pattern check does not change.
- CI is collected with `gh run watch` on the license workflow run only.
  Reason: `devflow/mergegate` stays pending on a draft pull request, so
  `gh pr checks --watch` does not end.

## Brief

- **Tier:** Small.
- **Goal:** the LICENSE-3rdparty workflow uses `datadog-license-attribution`
  0.10.1 from PyPI. It scans `docstring-parser` at tag `0.18.0`. The
  `verify LICENSE-3rdparty.csv` check is green. No CI log contains a token.
  This plan does the approved design (`_docs/design.md`).
- **First action:** remove commit `f80e810b` (`ci(license): inspect
  attribution scan`) from the branch (step 7).
- **Main risk:** the normal log does not show the Git lines for the tag
  fetch. Then the proof is the CSV row: line 16 can be `Marcin Kurczewski`
  only if the scan read tag `0.18.0` (step 9 explains why).
- **Effort:** about 1 hour of work for the Implementer. Most of it is the
  mapping check of about 38 cloned repositories (step 9, with a script).
  Plus 2 runs of the license workflow, about 3 minutes each.

## Current state

- [DataDog/airedale#81](https://github.com/DataDog/airedale/pull/81)
  (branch `agent/implementer/d112575b6737`) is at
  `f80e810b9917d4942cf1fda213b8230786d3f2b0`. On top of the 4 document
  commits, it has:
  - `abe30d21` `ci(license): use release tag for attribution`: steps 1 to 5.
  - `938fa82b` `ci(license): clone public repositories without a token`:
    step 6.
  - `f80e810b` `ci(license): inspect attribution scan`: the temporary
    `--log-level DEBUG` flag. Step 7 removes it.
- The license run on `f80e810b` failed. Its log is deleted, so the cause is
  not known. A probable cause: CI scans the merge with `main`, where line 16
  says `Laura Kurczewska`, and the tag mapping gives `Marcin Kurczewski`.
  Step 9 shows the real cause.
- [DataDog/airedale#80](https://github.com/DataDog/airedale/pull/80) is
  closed without a merge.
- The last normal license run on this branch (job `143369099434`, commit
  `f5a05163`, old tool) passed. Its log has 38 `Cloning into` lines for
  upstream repositories, and 1 for airedale. It has `***` on 5 lines, all
  in step headers (lines 40, 96, 166, 181 and 440).

## Corrections to the approved design

1. **Select the tag from the scanned version, not from `uv.lock`.** From a
   Copilot comment on `_docs/design.md`. The scan installs airedale with
   unpinned versions. Step 9 checks the scanned version. `CONTRIBUTING.md`
   (step 5) says "when the scanned version of a mapped package changes".
2. **A moved tag does not fail the check.** From a Copilot comment. Commit
   `291e59de` already changed the "Risks" section of the design.
3. **The airedale mirror URL has no token** (step 6, approved in revision
   2). The tool logs the mirror URL with its credential at `DEBUG`, and at
   `ERROR` when a clone fails. airedale and its forks are public.
   `GITHUB_TOKEN` stays in the environment of the step for GitHub API calls.
   Details are in "Credential audit" at the end of this plan.
4. **Line 16 of the CSV changes.** The design expected no change to line
   16. That was true on `70deee5`. On `main` at `e2b6d18b`, line 16 says
   `Laura Kurczewska`. With the tag mapping, the scan gives
   `Marcin Kurczewski`. Thus the pull request changes line 16 back. The
   design decision does not change: the CSV comes from the CI output.

## Steps

Steps 1 to 6 are done and pushed. Their text is the same as in revision 2.
Line numbers in steps 1 to 6 are on `70deee5`.

1. **Tool dependency (done, `abe30d21`).** `.github/ddla/pyproject.toml`
   depends on `datadog-license-attribution>=0.10.1`, without the
   `pluggy<1.7` entry and without `[tool.uv.sources]`.
2. **Lock (done, `abe30d21`).** `uv lock --project .github/ddla`. The lock
   selects `datadog-license-attribution` `0.10.1`, `pluggy` `1.6.0`, and
   `typer` `0.27.2` (0.10.1 requires `typer==0.27.2`).
3. **Mirror file (done, `abe30d21`).** `.github/ddla/upstream-mirrors.json`
   maps `https://github.com/rr-/docstring_parser` `branch:main` to
   `tag:0.18.0`.
4. **Workflow (done, `abe30d21`).** Header comment, `--no-rust-strategy`,
   the mirror file in both Python snippets, and
   `--use-mirrors=.github/ddla/upstream-mirrors.json` in the printed
   command.
5. **Documentation (done, `abe30d21`).** `CONTRIBUTING.md`: PyPI package
   name, Dependabot updates the tool, no Git source build dependencies, the
   new flags in the command, and the paragraph about the mirror file.
6. **Mirror URLs without a token (done, `938fa82b`).**
7. **Remove the debug commit.** Remove `f80e810b` with `jj abandon`. Reason:
   the pull request is a draft, and the history then has no add-and-remove
   pair. If jj reports that the commit is immutable, add a revert commit
   with `jj revert` instead. Then check:
   `grep -c -- '--log-level' .github/workflows/license-3rdparty.yml` prints
   `0`.
8. **Merge `main`.** Make a merge commit of the branch and `main`
   (`e2b6d18b` or newer). Do not rebase. Reason: the CSV that CI makes is
   for the merge with `main`, so the committed CSV must start from
   `main`. Then push.
9. **Normal CI run.** Find the license run of the new head commit:

   ```bash
   gh run list --repo DataDog/airedale --workflow license-3rdparty.yml \
     --branch agent/implementer/d112575b6737 --limit 5 \
     --json databaseId,headSha,status
   ```

   Wait for it with one blocking call:
   `gh run watch <run-id> --repo DataDog/airedale --exit-status`. Then get
   the job log (the job is `verify LICENSE-3rdparty.csv`):

   ```bash
   gh run view <run-id> --repo DataDog/airedale --json jobs \
     --jq '.jobs[] | "\(.databaseId) \(.name)"'
   gh api --allow-escape-sequences \
     repos/DataDog/airedale/actions/jobs/<job-id>/logs > license.log
   ```

   If `gh` fails with `creating cache directory`, set
   `XDG_CACHE_HOME="$PWD/.ghcache"` and try again. Keep `license.log` local.
   Do not attach it anywhere. Delete it after step 11.

   Then do these checks in this sequence:

   1. **Credential check.** Both commands must print nothing:

      ```bash
      grep -nE 'gh[pousr]_[A-Za-z0-9]{20,}|https://[^/@ ]+:[^/@ ]+@' license.log
      grep -n '\*\*\*' license.log \
        | grep -vE '^[0-9]+:[^ ]+ +(token|github-token|GITHUB_TOKEN): \*\*\*$|git-credentials-.*extraheader'
      ```

      The second command accepts `***` only in the 4 step-header forms
      that GitHub masks in each run: `token: ***` (checkout and
      setup-python), `github-token: ***` (setup-uv), `GITHUB_TOKEN: ***`
      (the generate step), and the `extraheader` line of checkout. These
      forms are in the log of job `143369099434`, and the command prints
      nothing on it. If a command prints a line: delete the run log
      (`gh api -X DELETE repos/DataDog/airedale/actions/runs/<run-id>/logs`),
      delete `license.log`, stop, and report the line number only.
   2. **Result.**
      - `LICENSE-3rdparty.csv is up to date.`: continue.
      - `LICENSE-3rdparty.csv is out of date.`: read the diff in the log.
        Expected: line 16 changes from `Laura Kurczewska` to
        `Marcin Kurczewski`. Download the output
        (`gh run download <run-id> --repo DataDog/airedale -n ddla-output`),
        use it as `LICENSE-3rdparty.csv`, commit, push, and do step 9 again
        (one more run). If another row changes, record the old value, the
        new value and the reason for step 10. If a new value is wrong, do
        not add an override: stop and report it in the pull request.
      - Neither message (the scan failed): read the `ERROR` and `WARNING`
        lines, stop, and report the cause in the pull request.
   3. **Clone at the tag.** For a tag target, the tool runs `git fetch` of
      `refs/tags/0.18.0`, not `git clone`
      (`artifact_management/source_code_manager.py:900-920` at `v0.10.1`).
      Expected in `license.log`:
      - a `From https://github.com/rr-/docstring_parser` line, a
        `* [new tag]         0.18.0     -> 0.18.0` line, and a
        `HEAD is now at 87dca55 Bump version: 0.17.0 → 0.18.0` line. A
        local run of the same Git commands, without a terminal, printed
        these 3 lines;
      - no `Cloning into '.../rr--docstring_parser/...'` line;
      - no `Skipping source scan for docstring-parser` warning.

      Run: `grep -nE "Cloning into|From https://github.com/rr-|\[new tag\]|HEAD is now at 87dca55|Skipping source scan" license.log`.
      If the `From` and `[new tag]` lines are not there, use the CSV proof:
      `LICENSE-3rdparty.csv:16` says `Marcin Kurczewski`. This value can
      come only from tag `0.18.0`. Reasons: the PyPI strategy takes the
      copyright only from the `author` field
      (`metadata_collector/strategies/pypi_collection_strategy.py:271-296`),
      and `docstring-parser` 0.18.0 has `author: null` on PyPI; `LICENSE.md`
      on `main` of `rr-/docstring_parser` says `Laura Kurczewska`. Write
      which proof you used in the pull request.
   4. **Scanned version.** The scan runs `pip install .` without `--pre`
      (`artifact_management/python_env_manager.py:206` at `v0.10.1`). Thus
      it installs the newest stable release that the constraints allow. On
      the day of the run, check:
      `curl -s https://pypi.org/pypi/docstring-parser/json | jq -r .info.version`
      prints `0.18.0`, and `grep -n -A1 'name = "docstring-parser"' uv.lock`
      shows `0.18.0`. If PyPI shows a newer stable version, change the tag
      in `.github/ddla/upstream-mirrors.json` to the tag of that version,
      and do step 9 again.
   5. **Other cloned repositories.** The `Cloning into` lines have the form
      `Cloning into '<cache>/<timestamp>/<owner>-<repo>/<branch>'...`. Each
      line is one repository that ScanCode cloned at its default branch.
      Do the 4-step check of the design for each one, except airedale. Use
      a script (sketch in "Mapping check script" below). Record each result
      for step 10. Add an entry to the mirror file only where the check
      says so. If you add an entry, do step 9 again.
10. **Pull request description.** Add: each changed CSV row with old
    value, new value and reason; each cloned repository with the result of
    the mapping check; which proof shows the tag clone (Git lines or CSV
    row); and 1 sentence on why the mirror URLs have no token. Reply to the
    open Copilot comment on scanned versions with a link to this plan.
11. **Remove the design and plan files** at the step of the workflow that
    says so, before the pull request leaves draft.

## Tests

There is no unit test for a workflow file. These commands check the change.

Local, after step 8:

```bash
uv lock --check --project .github/ddla
python3 -m json.tool .github/ddla/upstream-mirrors.json > /dev/null
# SC2086 is on the unquoted ${FLAGS}, which must split into words. main has
# the same warning.
actionlint -ignore SC2086 .github/workflows/license-3rdparty.yml
grep -n 'name = "datadog-license-attribution"' -A2 .github/ddla/uv.lock
grep -c 'dd-license-attribution.git' .github/ddla/uv.lock         # must print 0
grep -n -A1 'name = "pluggy"' .github/ddla/uv.lock
grep -nE 'git:|@github\.com' .github/workflows/license-3rdparty.yml  # must print nothing
grep -c -- '--log-level' .github/workflows/license-3rdparty.yml     # must print 0
```

CI: the `verify LICENSE-3rdparty.csv` job of the `LICENSE-3rdparty`
workflow on [DataDog/airedale#81](https://github.com/DataDog/airedale/pull/81)
(step 9). The jobs of `.github/workflows/ci.yml` do not read these files,
but they must stay green.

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
| `[config]` The mirror file exists, is valid JSON, and maps `rr-/docstring_parser` `branch:main` to the tag of the scanned version | `python3 -m json.tool .github/ddla/upstream-mirrors.json`; step 9 scanned-version check shows `0.18.0` |
| `[ci]` `mirrors.json` has the airedale entry first, then the mirror file entries, for all 3 events | Reviewer reads both Python snippets; the pull request run shows it for `pull_request`; the `push` and `merge_group` snippets use the same code |
| `[ci]` The scan reads `rr-/docstring_parser` at tag `0.18.0` | Step 9 tag check: `From https://github.com/rr-/docstring_parser` and `[new tag]` `0.18.0` lines, and no `Cloning into` line for it; or the CSV proof. The run link and the proof used are in the pull request description |
| `[ci]` (plan) No mirror URL in the workflow has a credential | `grep -nE 'git:|@github\.com' .github/workflows/license-3rdparty.yml` prints nothing |
| `[ci]` (plan) `GITHUB_TOKEN` stays in the environment of the generate step | `grep -n 'GITHUB_TOKEN: \${{ secrets.GITHUB_TOKEN }}' .github/workflows/license-3rdparty.yml` prints 1 line |
| `[ci]` (plan) The license job log has no credential | Step 9 credential check: both commands print nothing |
| `[ci]` (plan) The final workflow has no `--log-level` | `grep -c -- '--log-level' .github/workflows/license-3rdparty.yml` prints `0` |
| `[csv]` `verify LICENSE-3rdparty.csv` passes on the pull request | The license run of the last head commit ends with `LICENSE-3rdparty.csv is up to date.` |
| `[csv]` `LICENSE-3rdparty.csv:16` says `Marcin Kurczewski` | `sed -n 16p LICENSE-3rdparty.csv` |
| `[csv]` The description lists each changed CSV row with its reason | Reviewer reads the pull request description; `git diff origin/main -- LICENSE-3rdparty.csv` matches it (line 16 at least) |
| `[config]` The description lists each cloned repository, and the reason for each mapping | Reviewer compares it with the `Cloning into` lines of the step 9 run |
| `[docs]` `CONTRIBUTING.md` has no manual `rev` instruction, and says Dependabot updates the tool | `grep -n 'Update that commit by hand' CONTRIBUTING.md` prints nothing; `grep -n 'Dependabot' CONTRIBUTING.md` shows the new sentence |
| `[docs]` The `CONTRIBUTING.md` command and the printed command are the same, with `--no-rust-strategy` and `--use-mirrors=.github/ddla/upstream-mirrors.json` | Reviewer compares the command in `CONTRIBUTING.md` with the `echo "  uv run ..."` line after `FLAGS` expansion |
| `[docs]` `CONTRIBUTING.md` says to update the tag when the scanned version of a mapped package changes | Reviewer reads the paragraph from step 5 |

## Risks

- **The Git lines for the tag fetch are not in the log.** Step 9 uses the
  CSV proof instead, and says so in the pull request.
- **The scanned version is newer than the tag.** Step 9 checks PyPI on the
  day of the run, and changes the tag before the final run.
- **A credential in the log.** Step 6 removed the token from the only
  values that the tool logs with a credential. Step 9 checks the log first,
  and deletes the run log if the check fails.
- **The tool upgrade changes other CSV rows.** Step 9 takes the CSV from CI,
  and step 10 lists each changed row with its reason.
- **The debug commit stays in the pull request.** Step 7 removes it, and an
  acceptance criterion checks that `--log-level` is not in the workflow.
- **`main` changes the CSV again before the merge.** Merge `main` again, and
  do step 9 again.
- **A mapped tag goes stale.** Not fixed here. The `CONTRIBUTING.md`
  paragraph (step 5) tells contributors what to do.

## Out of scope

- Changes to `.ddla-overrides`.
- An automatic check that compares the mapped tags with the scanned versions.
- A change in `dd-license-attribution` so that it removes credentials from
  the URLs that it logs.

<details>
<summary>Mapping check script (sketch for step 9)</summary>

Inputs: `license.log` and `LICENSE-3rdparty.csv` (columns `component`,
`origin`). For each row whose `origin` is `https://github.com/<owner>/<repo>`:

1. Make the key `<owner>-<repo>`. Find the line
   `Cloning into '.../<key>/<branch>'...` in `license.log`. No line: the
   repository was not cloned. Skip it.
2. Version: `curl -s https://pypi.org/pypi/<component>/json | jq -r .info.version`.
3. Tag: the first of `v<version>` and `<version>` for which
   `gh api repos/<owner>/<repo>/git/ref/tags/<tag>` succeeds. No tag: record
   "no tag", and do not add a mapping (design rule).
4. Files: the preset files that ScanCode reads (`config/cli_configs.py` at
   `v0.10.1`): `LICENSE`, `LICENSE.code`, `LICENSE.txt`, `LICENSE.md`,
   `COPYING`, `LICENCE`, `LICENCE.md`, `license/LICENSE.txt`, `NOTICE`,
   `NOTICE.md`, `NOTICE.txt`, `AUTHORS`, `AUTHORS.md`, `AUTHORS.txt`,
   `CONTRIBUTORS`, `CONTRIBUTORS.md`, `CONTRIBUTORS.txt`. For each file, get
   `gh api 'repos/<owner>/<repo>/contents/<file>?ref=<ref>' --jq .sha` at the
   tag and at `<branch>`.
5. All blob SHAs are the same (or the file is missing at both refs): no
   mapping. A SHA is different: compare the license and copyright lines of
   that file at the 2 refs. Add a mapping only if those lines are
   different.

Keys that do not match a CSV row: record them as "not matched" in the pull
request description.

</details>

<details>
<summary>Credential audit (from revision 2, unchanged)</summary>

Source: `dd-license-attribution` tag `v0.10.1`, every `logger.*` call in
`src/dd_license_attribution/`, and the logging setup.

Paths that print the mirror URL, with its credential if it has one:

| Location | Level |
|---|---|
| `artifact_management/source_code_manager.py:708`, `:737`, `:852`, `:894`, `:959` | `DEBUG` |
| `artifact_management/source_code_manager.py:721`, `:951` | `ERROR` |
| `artifact_management/source_code_manager.py:848`, `cli/generate_sbom_command.py` `logger.error(str(e))` (exception text from `:726-728`) | `ERROR` |

Paths that do not print a credential:

- `GITHUB_TOKEN` goes only into the GitHub API client
  (`cli/generate_sbom_command.py:660-663`, `agithub` 2.2.2). No log call
  prints it. `utils/logging.py` keeps the root logger at `INFO`, so
  `DEBUG` messages of `agithub`, `urllib3` and `requests` are not printed.
- `adaptors/os.py` runs Git with `subprocess` and does not log the
  arguments. Git writes its own messages (`Cloning into`, `From`) to the job
  log. With step 6, the URLs in them are public.

</details>
