# Plan — revision 3

### Changes from revision 2

- Step 5 checks the signature with `git verify-commit --raw` on the commit
  SHA before `jj git push`. Reason: the `jj log` signature template failed
  with `Operation not permitted` in the agent sandbox. The new command printed
  `1` on the signed head `9b7e045`.
- Step 5 gets the commit SHA with `jj log -T commit_id`, which does not read
  the signature, so it does not start GPG.
- The check after the push (GitHub `verified: true`) does not change.
- The brief and risk 4 now name the new check. No other step changes.

## Brief

- **Outcome:** `LICENSE-3rdparty.csv:16` changes from `Marcin Kurczewski` to
  `Laura Kurczewska`, and the `verify LICENSE-3rdparty.csv` check on
  [DataDog/airedale#80](https://github.com/DataDog/airedale/pull/80) is green.
  This is the only change to the repository.
- **First action (Implementer):** find the newest failed license-check run on
  the PR head (step 2), and download its `ddla-output` artifact (step 3).
- **Main risk:** the fresh scan shows more than the `docstring-parser` row.
  Then the Implementer stops and does not commit (step 4).
- **Effort:** about 10 minutes for the Implementer. CI then takes about 3
  minutes, and the Implementer does not wait for it. About 5 minutes for the
  Reviewer.
- **Already checked (2026-12-01):**
  - The read-only `gh` commands of steps 1 to 4 ran against the head
    `c781504`. The artifact of run `46692587780` differs from the committed
    CSV on line 16 only, and it has CRLF endings on all 55 lines.
  - The step 3 fallback and the Reviewer checks ran against the earlier head
    `58f3f4c`.
  - `jj config get signing.behavior` prints `drop`.
  - On the signed head `9b7e045`, the step 5 command
    `git verify-commit --raw <sha> 2>&1 | grep -c '^\[GNUPG:\] GOODSIG'`
    printed `1`. GitHub reports `verified: true` for that head.
  - The `jj sign`, `jj git push` and `gh pr edit` commands did not run.

## Goal

Make the `verify LICENSE-3rdparty.csv` check pass on `main` and on pull
requests. Copy the CSV that a fresh CI scan generated. Do not change the
workflow or the overrides.

## Approach

Chosen (from the approved design, revision 1): copy the `ddla-output` artifact
of the newest failed license check on the PR over `LICENSE-3rdparty.csv`.
Reason: it is the exact output that the check compares with `cmp -s`, and it
keeps the CRLF line endings.

Rejected:

- A `.ddla-overrides` `replace` entry: rejected in the design, because an
  override hides later changes to this package.
- A manual edit of line 16: only a fallback, because an editor can change the
  CRLF line endings, and then `cmp -s` fails.
- A local scan: rejected in the design, because the tool cannot install on
  macOS arm64, and CI runs the same pinned tool and Python 3.14.
- `gh run download` for the artifact: not used, because it failed in the agent
  sandbox (it writes to a blocked temporary directory). `gh api .../zip`
  worked.

## Steps

Run all steps in the jj checkout of `DataDog/airedale`. Put downloaded files in
the parent directory (`..`), not in the checkout. Reason: jj records each new
file in the checkout in the working-copy commit.

1. **Prepare the working copy.**
   - Run `jj git fetch`.
   - Run `jj new romain.marcadier/fix-docstring-parser-attribution -m "wip: regenerate LICENSE-3rdparty.csv for docstring-parser"`.
   - Check: `jj log -r romain.marcadier/fix-docstring-parser-attribution --no-graph -T commit_id`
     prints the same SHA as
     `gh pr view 80 -R DataDog/airedale --json headRefOid --jq .headRefOid`.
   - Check: `gh api "repos/DataDog/airedale/compare/main...$(gh pr view 80 -R DataDog/airedale --json headRefOid --jq .headRefOid)" --jq .behind_by` prints `0`.
   - If it prints a number other than `0`: update the branch from `main` with a
     merge commit (skill `jj-pr-update`), sign it and push it as in step 5,
     and continue from step 2 with the new head. Reason: the scan must use the same dependencies as `main`
     (design constraint "Base the PR branch on the current `main`").
2. **Find the newest failed run, and check its log.** Commands are in the
   `Step 2 commands` block below. They must show:
   - `completed failure` for the run;
   - `1` for the count of `##[error]LICENSE-3rdparty.csv is out of date.`;
   - exactly 2 diff lines, both for `docstring-parser`: the `-` line with
     `Marcin Kurczewski`, and the `+` line with `Laura Kurczewska`.

   If the run status is not `completed`, stop, and hand off to the Delivery
   Lead with `RUN_ID`. Do not wait. Reason: the runtime brief does not permit
   a wait for CI here.

   Write down `RUN_ID`. The Reviewer needs it.
3. **Download the artifact.** Commands are in the `Step 3 commands` block. The
   file is `../ddla-artifact/ddla-output.csv`.
   - Fallback, only if the download fails (design decision "Source of the new
     CSV"): run
     `perl -i -pe "s/'Marcin Kurczewski'/'Laura Kurczewska'/ if \$. == 16" LICENSE-3rdparty.csv`.
     This keeps the CRLF endings: on a copy of the `main` file, the result was
     byte-identical to the artifact of run `46673304969`. Then skip the `diff`
     and `cp` lines of step 4, and do its other checks.
4. **Compare, then copy.**
   - Run `diff LICENSE-3rdparty.csv ../ddla-artifact/ddla-output.csv`. The
     output must be exactly 4 lines, and the first line is `16c16`.
   - If the output differs: **stop**. Do not copy or commit. Send the diff to
     the Delivery Lead (design constraint "stop on other changed lines").
   - Run `cp ../ddla-artifact/ddla-output.csv LICENSE-3rdparty.csv`.
   - Check: `grep -c $'\r$' LICENSE-3rdparty.csv` prints `55`, and
     `wc -l < LICENSE-3rdparty.csv` prints `55`.
   - Check: `jj diff --stat` shows only `LICENSE-3rdparty.csv`, with 1 line
     added and 1 line removed.
5. **Commit, sign, and push.**
   - Write the commit message (in the `Commit message` block) to
     `../commit-msg.txt`.
   - Run `jj describe --stdin < ../commit-msg.txt`, then `jj new`.
   - Run `jj sign -r @-`. Reason: the local setting
     `signing.behavior = "drop"` does not sign commits, and `jj git push` does
     not sign them.
   - Check the signature before the push. `git verify-commit` is read-only,
     so it is permitted in a jj repository:
     1. Run `SHA=$(jj log -r @- --no-graph -T commit_id)`. This template does
        not read the signature, so it does not start GPG.
     2. Run `git verify-commit --raw "$SHA" 2>&1 | grep -c '^\[GNUPG:\] GOODSIG'`.
        It must print `1`. Reason for `--raw`: the `GOODSIG` status line does
        not change with the GPG language setting.
     3. If it prints `0`, do not push.
   - If `jj sign` fails: the GPG agent signs only when Romain is at the
     machine. Run `pmset -g assertions | grep UserIsActive`.
     - If the value is `1`: run `jj sign -r @-` again, for 3 attempts in total.
     - If the value is `0`, or 3 attempts fail: stop. Do not push. Tell the
       Delivery Lead that the commit cannot be signed now.
   - Run `jj bookmark set romain.marcadier/fix-docstring-parser-attribution -r @-`.
   - Run `jj git push --bookmark romain.marcadier/fix-docstring-parser-attribution`.
   - Check: `gh api "repos/DataDog/airedale/commits/$(gh pr view 80 -R DataDog/airedale --json headRefOid --jq .headRefOid)" --jq .commit.verification.verified`
     prints `true`.
   - Update the PR description. Reason: its sentence "The draft records the
     proposed approach for review; the CSV update will follow after approval."
     is false after this commit.
     1. Run `gh pr view 80 -R DataDog/airedale --json body --jq .body > ../pr-body.md`.
     2. In `../pr-body.md`, replace that sentence with "This PR copies the
        `ddla-output` artifact of the failed check. Only the
        `docstring-parser` row changes, and the license stays MIT." Keep the
        other paragraphs.
     3. Run `gh pr edit 80 -R DataDog/airedale --body-file ../pr-body.md`.
6. **Read the CI state once. Do not wait.**
   - Run `gh pr checks 80 -R DataDog/airedale` one time. `pending` is a normal
     result at this point.
   - Reason: the runtime brief does not permit `gh run watch` or a polling
     loop. `gh pr checks --watch` does not end either, because the required
     status `devflow/mergegate` has been `pending` on the draft since the PR
     opened (`gh pr checks 80 -R DataDog/airedale --required`).
7. **Hand off to the Delivery Lead.** Give these values in the reply:
   - `RUN_ID` from step 2, and the artifact ID from step 3;
   - the new head SHA;
   - the outputs of the step 4 checks and of the step 5 signature checks;
   - the output of step 6.
8. **Verify CI (Reviewer, and the PR readiness gate).** Run the checks in
   `## Acceptance criteria` on the current head SHA. The license check and
   the other CI checks must be completed and green before
   `Readiness: READY`. `devflow/mergegate` is not one of the criteria; the
   ship step handles it. If the license check is red with a new diff, the
   Implementer repeats steps 2 to 7.
9. **Before merge (workflow step "Remove the design and plan files").** After
   the removal of `_docs/`, the license check runs again on the new head. Step
   8 applies to that head too.
10. **After merge (ship step, Delivery Lead).** Run the check of the
    criterion "Main is green after merge" in `## Acceptance criteria`.

File that the work changes: `LICENSE-3rdparty.csv:16`, and no other file.

<details>
<summary>Step 2 commands</summary>

```sh
HEAD_SHA=$(gh pr view 80 -R DataDog/airedale --json headRefOid --jq .headRefOid)
RUN_ID=$(gh run list -R DataDog/airedale --workflow license-3rdparty.yml \
  --commit "$HEAD_SHA" --limit 1 --json databaseId --jq '.[0].databaseId')
echo "RUN_ID=$RUN_ID"
gh run view "$RUN_ID" -R DataDog/airedale --json status,conclusion \
  --jq '"\(.status) \(.conclusion)"'
JOB_ID=$(gh run view "$RUN_ID" -R DataDog/airedale --json jobs --jq '.jobs[0].databaseId')
gh api --allow-escape-sequences "repos/DataDog/airedale/actions/jobs/${JOB_ID}/logs" \
  | sed -E 's/^[0-9TZ:.-]+ //' > ../ddla-job.log
grep -cx '##\[error\]LICENSE-3rdparty.csv is out of date.' ../ddla-job.log
grep -E '^[-+]"' ../ddla-job.log
```

</details>

<details>
<summary>Step 3 commands</summary>

```sh
ART_ID=$(gh api "repos/DataDog/airedale/actions/runs/${RUN_ID}/artifacts" \
  --jq '.artifacts[] | select(.name == "ddla-output") | .id')
gh api "repos/DataDog/airedale/actions/artifacts/${ART_ID}/zip" > ../ddla-output.zip
unzip -o ../ddla-output.zip -d ../ddla-artifact
```

</details>

<details>
<summary>Commit message</summary>

```text
fix(ci): `LICENSE-3rdparty.csv` drifted for `docstring-parser`

The upstream docstring-parser project updated the copyright holder name
in its `LICENSE.md` on its default branch (rr-/docstring_parser commit
aba4f61). dd-license-attribution reads that branch for this package, so
the "verify LICENSE-3rdparty.csv" check failed on every pull request.

This commit copies the `ddla-output` artifact of the failed check. Only
the docstring-parser row changes, and the license stays MIT.
```

</details>

## Tests

- No unit test changes. Reason: no code reads `LICENSE-3rdparty.csv`. Only the
  workflow, `.github/ddla/` and `.github/dependabot.yml` mention it
  (`grep -rn LICENSE-3rdparty --include=*.py --include=*.toml --include=*.yml .`).
- The test of this change is the CI check `verify LICENSE-3rdparty.csv`
  (verified in step 8). It compares the committed file with a fresh scan,
  byte for byte.
- The other CI jobs (`checks (format, lint)`, `test (py3.11)` to
  `test (py3.14)`, `test-windows (py3.13)`) run on each push. No local run is
  necessary, because no Python file changes.

## Acceptance criteria

Each item is one criterion of the approved design, with its check and the step
that makes it true. The Reviewer runs each check on the current PR head
(`<head>` in the commands).

- [ ] **One-line CSV change.** The CSV diff against `main` is 1 line removed
  and 1 line added on line 16, with the exact new value and a CRLF ending.
  Steps 4 and 5. Checks:
  - `gh api "repos/DataDog/airedale/compare/main...<head>" --jq '.files[] | select(.filename == "LICENSE-3rdparty.csv") | "\(.additions) \(.deletions)"'`
    prints `1 1`.
  - `gh pr diff 80 -R DataDog/airedale` has the added line
    `"docstring-parser","https://github.com/rr-/docstring_parser","['MIT']","['Laura Kurczewska']"`.
  - `gh api "repos/DataDog/airedale/contents/LICENSE-3rdparty.csv?ref=<head>" -H 'Accept: application/vnd.github.raw' | grep -c $'\r$'`
    prints `55`.
- [ ] **Fresh scan changed only this row.** The scan before the fix shows only
  the `docstring-parser` row. Step 2. Check: set `RUN_ID` to the value from
  the Implementer hand-off, and run the `Step 2 commands` from the `JOB_ID=`
  line. The last command prints only the 2 `docstring-parser` lines.
- [ ] **CSV equals a fresh scan.** The committed CSV is the same, byte for
  byte, as a fresh scan of the PR branch. Step 5 pushes the file; steps 8
  and 9 check it. Check:
  `gh run list -R DataDog/airedale --workflow license-3rdparty.yml --commit <head> --limit 1 --json conclusion --jq '.[0].conclusion'`
  prints `success`.
- [ ] **Value matches upstream.** The copyright value matches upstream, and
  the license stays MIT. Step 4. Check:
  `gh api repos/rr-/docstring_parser/contents/LICENSE.md -H 'Accept: application/vnd.github.raw' | sed -n 1,3p`
  prints `The MIT License (MIT)` and `Copyright (c) 2018 Laura Kurczewska`,
  and the CSV row has `['MIT']`.
- [ ] **No other files.** No file other than `LICENSE-3rdparty.csv` changes,
  apart from the temporary `_docs/` files. Steps 4 and 9. Check:
  `gh api "repos/DataDog/airedale/compare/main...<head>" --jq '.files[].filename'`
  prints `LICENSE-3rdparty.csv`, plus `_docs/design.md` and `_docs/plan.md`
  only before step 9.
- [ ] **Other CI checks green.** Format, lint, type check and tests pass.
  Step 8. Check: `gh pr checks 80 -R DataDog/airedale` shows `pass` for
  `checks (format, lint)`, the 4 `test (py3.11)` to `test (py3.14)` jobs and
  `test-windows (py3.13)`.
- [ ] **Main is green after merge.** The `push` run on `main` passes. Step 10,
  by the Delivery Lead. Check:
  `gh run list -R DataDog/airedale --workflow license-3rdparty.yml --branch main --event push --limit 1 --json conclusion,headSha`
  shows `success` for the merge commit SHA.

Review requirements (from the design): the Reviewer does a standard review of
the current head SHA, and posts `### PR readiness` with `Readiness: READY` for
that SHA. No adversarial review. Romain approves this plan and merges.

## Risks

1. **Upstream edits its default branch again**, and the check is red with a
   new diff. Reduction: step 2 uses the newest run, and steps 8 and 9 check
   the final head. If the new diff is again 1 `docstring-parser` line, repeat
   steps 2 to 7. If not, step 4 stops the work.
2. **The scan output is not usable for this fix:** another package has a new
   release, or the scan itself failed and the file is empty or incomplete.
   Reduction: step 2 requires the `out of date` line, and step 4 requires a
   4-line diff on line 16 and exactly 55 lines. Otherwise step 4 stops the
   work before any commit.
3. **jj records the downloaded files in the commit.** Reduction: all downloads
   go to `..`, and step 4 checks `jj diff --stat`.
4. **The commit is pushed without a signature.** Reduction: step 5 signs with
   `jj sign`, checks `GOODSIG` with `git verify-commit` before the push, and
   checks that `verification.verified` is `true` after the push.
5. **Open pull requests stay red after merge.** Reduction: the PR description
   already says that each open pull request must update from `main`, and that
   a re-run is not sufficient. Step 5 keeps that paragraph.

## Out of scope

- Changes to `.ddla-overrides`, `.github/workflows/license-3rdparty.yml`,
  `.github/ddla/`, `pyproject.toml` or `uv.lock`.
- Pushes to the branches of other open pull requests
  ([DataDog/airedale#77](https://github.com/DataDog/airedale/pull/77),
  [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78),
  [DataDog/airedale#79](https://github.com/DataDog/airedale/pull/79)).
- The 3 follow-up items of the design. Each one already has its own backlog
  issue.
