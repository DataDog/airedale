# Design — revision 1

## Brief

- **Outcome:** the `verify LICENSE-3rdparty.csv` check is green again on
  `main` and on pull requests. The fix changes 1 line of 1 file:
  `LICENSE-3rdparty.csv:16`, the copyright holder of `docstring-parser`, from
  `Marcin Kurczewski` to `Laura Kurczewska`.
- **Decision:** regenerate `LICENSE-3rdparty.csv` from a fresh CI scan. Do not
  add a `.ddla-overrides` entry.
- **First action:** on the draft PR, download the `ddla-output` artifact of the
  failed license check, and use it as the new `LICENSE-3rdparty.csv`.
- **Main risk:** the row still follows the default branch of
  `rr-/docstring_parser`. A later upstream change can make the check red again.
  We accept this risk: the general fix (scan the release tag) needs a tool
  upgrade, which is out of scope.
- **Effort:** about 15 minutes of work for the Implementer, plus about 3
  minutes for each CI run of the license check.

## Decisions

### Regenerate the CSV, do not add an override

Chosen: regenerate `LICENSE-3rdparty.csv`. The table compares the 3 possible
fixes.

| | Regenerate the CSV (chosen) | `replace` override with the former name | `replace` override with the new name |
|---|---|---|---|
| CSV change | line 16 only | none | line 16 only |
| Name in the CSV | name that upstream uses now | name that upstream replaced | name that upstream uses now |
| Matches the documented repo process | yes | no | no |
| New config to maintain | none | 1 entry | 1 entry |
| CI fails when upstream changes this package later | yes, with a diff | no, the override hides it | no, the override hides it |
| Stable when upstream edits its default branch again | no | yes | yes |

Reasons:

1. The scanner output is correct. Upstream commit
   [`aba4f61`](https://github.com/rr-/docstring_parser/commit/aba4f61698639b2a00655919d20990543c6e9626)
   has the message "pyproject: update the author's name and email. Also update
   the name in the copyright line of the license." The license stays MIT. The
   upstream author made this change, so the CSV must use the new name.
2. An override with the former name goes against the author's own update. It
   also becomes wrong at the next upgrade: upstream tag `1.0.0a1` already points
   at `aba4f61`, so the next release has the new name.
3. The repository documents regeneration as the fix for drift
   (`CONTRIBUTING.md:181-191`, and the failure message at
   `.github/workflows/license-3rdparty.yml:134-137`).
   [DataDog/airedale#55](https://github.com/DataDog/airedale/pull/55) used the
   same path for the `pydantic` row, and changed only `LICENSE-3rdparty.csv`.
4. The existing overrides (`.ddla-overrides:1-130`) correct rows where the
   scanner output is wrong. Here the scanner output is correct. A `replace`
   entry freezes the row values. After that, a license change in
   `docstring-parser` does not make CI fail, so the check loses its value for
   this package.
5. An override with the new name gives the same CSV as regeneration. Its only
   gain is stability for 1 row of 54. The same drift can occur for each package
   whose PyPI metadata has no Git ref, so this gain is small.

### Source of the new CSV: the CI artifact, not a local scan

Chosen: the `ddla-output` artifact of the license check on the draft PR.

Reasons:

1. The tool cannot install on macOS arm64 (`CONTRIBUTING.md:193-194`). A
   `linux/amd64` container on an arm64 Mac is slow, and it gives no more
   evidence: CI uses the same pinned tool (`.github/ddla/uv.lock`), Python 3.14
   and flags.
2. The artifact is the exact output that the check compares with `cmp -s`
   (`.github/workflows/license-3rdparty.yml:133`). The committed file uses
   CRLF line endings on all 55 lines. A manual edit can change these bytes, and
   then `cmp -s` fails.
3. `CONTRIBUTING.md:186-191` tells contributors to use this artifact for a pull
   request.

Fallback, only if the artifact download fails: replace line 16 with the exact
`+` line of the CI diff, and keep the CRLF ending. The next CI run is the proof,
because the check compares bytes.

### Do not update the other open pull requests

Chosen: this work does not push to
[DataDog/airedale#77](https://github.com/DataDog/airedale/pull/77),
[DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78) or
[DataDog/airedale#79](https://github.com/DataDog/airedale/pull/79). Reason:
those branches carry other work in progress, and a push from this work can
conflict with it.

Each of those pull requests gets a green check after its next push or "Update
branch" from `main`. A re-run is not sufficient: a re-run uses the merge commit
of the original event
([GitHub docs: re-running workflows](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)).
The fix PR is itself a pull request, so its green check proves the pull request
path.

### Review: standard review, no adversarial review

Chosen: Reviewer only. Reasons: the change is 1 data line, CI compares it byte
for byte, and the triage did not classify the issue as risky (the triage
hand-off sets only the size `Small`).

## Constraints

1. Change only `LICENSE-3rdparty.csv`, plus the temporary `_docs/` files of
   this process. Do not change `.ddla-overrides`,
   `.github/workflows/license-3rdparty.yml`, `.github/ddla/`, `pyproject.toml`
   or `uv.lock`. Reason: issue scope.
2. Base the PR branch on the current `main` (`70deee5` or newer). Reason: the
   scan reads the dependency closure of the PR branch, and it must be the same
   as on `main`.
3. Use the artifact only from a run whose log prints
   `LICENSE-3rdparty.csv is out of date.` Reason: without that line the scan
   itself failed, and the artifact can be empty or incomplete
   (`CONTRIBUTING.md:188-191`).
4. Use the newest failed run on the PR head. Reason: the scan must be fresh.
5. If the artifact differs from the committed CSV on any line other than line
   16, stop. Do not commit. Send the diff to the Delivery Lead. Reason: other
   rows have their own cause, and they are out of scope.
6. In the commit message and the PR text, describe the cause in plain terms:
   "upstream updated the copyright holder name". Do not write internal tracker
   IDs.

## How the fix works

1. The draft PR (with `_docs/design.md`) runs the license check. The check
   fails with the `docstring-parser` diff. This failure is expected.
2. Download the artifact:
   `gh run download <run-id> -R DataDog/airedale -n ddla-output -D ./ddla-artifact`.
3. Compare: `diff LICENSE-3rdparty.csv ./ddla-artifact/ddla-output.csv` shows
   only line 16.
4. Copy the artifact over `LICENSE-3rdparty.csv`, commit, and push. The next
   license check is green.

The plan gives the exact commands, including the `jj` commands.

## Acceptance criteria

Each criterion has its verification method in brackets.

- [ ] The diff of `LICENSE-3rdparty.csv` against `main` is 1 removed line and
  1 added line, both on line 16. The new line is
  `"docstring-parser","https://github.com/rr-/docstring_parser","['MIT']","['Laura Kurczewska']"`,
  with a CRLF ending. [Command:
  `git diff --numstat origin/main -- LICENSE-3rdparty.csv` prints
  `1	1	LICENSE-3rdparty.csv`; the Reviewer reads the diff.]
- [ ] The fresh scan changed only the `docstring-parser` row. [CI: the log of
  the failed run on the PR head, before the fix commit, shows a diff with only
  the 2 `docstring-parser` lines.]
- [ ] The committed CSV is the same, byte for byte, as a fresh scan of the PR
  branch. [CI check: `verify LICENSE-3rdparty.csv` is green on the PR head
  SHA.]
- [ ] The new copyright value matches upstream, and the license stays MIT.
  [Command:
  `gh api repos/rr-/docstring_parser/contents/LICENSE.md -H 'Accept: application/vnd.github.raw' | sed -n 1,3p`
  prints `The MIT License (MIT)` and `Copyright (c) 2018 Laura Kurczewska`.]
- [ ] No file other than `LICENSE-3rdparty.csv` changes, apart from the
  temporary `_docs/` files, which are removed before merge. [Command:
  `git diff --name-only origin/main...HEAD`; the Reviewer checks it.]
- [ ] The other CI checks on the PR are green (format, lint, type check,
  tests). [CI checks on the PR head SHA.]
- [ ] After merge, the `push` run on `main` is green. [CI check on `main`:
  `gh run list -R DataDog/airedale --workflow license-3rdparty.yml --branch main --limit 1`.]

## Review requirements

1. Romain approves this design, then the plan, and merges the PR.
2. The Reviewer does a standard review on the current head SHA. The Reviewer
   checks each acceptance criterion except the post-merge one, and posts a
   `### PR readiness` report with `Readiness: READY` for that SHA.
3. The Adversarial Reviewer is not required (see the decision "Review: standard
   review, no adversarial review").

## Risks

1. Upstream edits its default branch again before merge, and the check goes
   red with a new diff. Reduction: use the newest run (constraint 4). If the new
   diff is still only line 16, regenerate again; if not, constraint 5 applies.
2. Another package publishes a release, and the fresh scan has more changed
   rows. Reduction: constraint 5 stops the work, and the Delivery Lead gets the
   diff.
3. The artifact comes from a failed scan, and it is empty or incomplete.
   Reduction: constraint 3.
4. A manual edit breaks the CRLF line endings, and `cmp -s` fails. Reduction:
   copy the artifact, do not edit by hand (decision "Source of the new CSV").
5. Open pull requests stay red after merge. Reduction: the PR description says
   that each open pull request must update from `main`, and that a re-run is not
   sufficient.

## Out of scope

- Upgrade of `dd-license-attribution`, `docstring-parser` or `anthropic`.
- Changes to `.github/workflows/license-3rdparty.yml` or `.ddla-overrides`.
- Pushes to the branches of other open pull requests.

## Follow-up

- Upgrade `dd-license-attribution` to a version that accepts tag targets
  ([DataDog/dd-license-attribution#302](https://github.com/DataDog/dd-license-attribution/pull/302)),
  so the scan reads release tags. Why: this stops drift from upstream default
  branches for all packages. Evidence: the pinned version accepts only branch
  targets (`source_code_manager.py:310-334` at `3dc4323`, from the Researcher
  findings).
- Correct the workflow header comment. Why:
  `.github/workflows/license-3rdparty.yml:17-19` says ScanCode is disabled, but
  the flags at line 79 leave it on. Evidence: Researcher findings; the job log
  clones `rr--docstring_parser/main`.
- Remove the unused `distro` override (`.ddla-overrides:83-94`). Why: the tool
  warns `Unused targets: [... 'distro']. Consider removing them.` Evidence: log
  of [job 142663159703](https://github.com/DataDog/airedale/actions/runs/46653361215/job/142663159703).

<details>
<summary>Evidence</summary>

- The same 2-line diff (only `docstring-parser`) is in the failed license check
  of each open pull request:
  [run 46656208188 on DataDog/airedale#78](https://github.com/DataDog/airedale/actions/runs/46656208188/job/142673252095),
  [run 46658671907 on DataDog/airedale#78](https://github.com/DataDog/airedale/actions/runs/46658671907/job/142681952614),
  [run 46653361215 on DataDog/airedale#79](https://github.com/DataDog/airedale/actions/runs/46653361215/job/142663159703),
  [run 46652427674 on DataDog/airedale#77](https://github.com/DataDog/airedale/actions/runs/46652427674/job/142659860362).
  Command: `gh api --allow-escape-sequences repos/DataDog/airedale/actions/jobs/<job-id>/logs`.
- The scan clones the upstream default branch: the log has
  `Cloning into '.../rr--docstring_parser/main'`.
- Upstream `LICENSE.md` at tag `0.18.0` has `Copyright (c) 2018 Marcin Kurczewski`.
  On the default branch it has `Copyright (c) 2018 Laura Kurczewska`. Commands:
  `gh api 'repos/rr-/docstring_parser/contents/LICENSE.md?ref=0.18.0' -H 'Accept: application/vnd.github.raw'`
  and the same command without `?ref=`.
- Upstream tags: `1.0.0a1` points at `aba4f61`, `0.18.0` points at `87dca55`.
  Command: `gh api repos/rr-/docstring_parser/tags`.
- `LICENSE-3rdparty.csv` has 55 lines (1 header and 54 rows), all with CRLF
  endings, and the repository has no `.gitattributes`. Commands:
  `wc -l LICENSE-3rdparty.csv`, `grep -c $'\r$' LICENSE-3rdparty.csv`.
- [DataDog/airedale#55](https://github.com/DataDog/airedale/pull/55) ("fix(ci):
  LICENSE-3rdparty.csv drifted, fails every PR") changed only
  `LICENSE-3rdparty.csv`. Command:
  `gh api repos/DataDog/airedale/pulls/55/files --jq '.[].filename'`.
- `replace` override format and matching rules:
  [`docs/overrides.md` at `3dc4323`](https://github.com/DataDog/dd-license-attribution/blob/3dc43233d9752e0be4f1cdcf92f4b0bc5cc638ac/docs/overrides.md).

</details>
