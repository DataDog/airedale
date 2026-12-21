# Plan: record the macOS DNS result of `openai-codex` 0.177.4

## Execution brief

- **Outcome:** [DataDog/airedale#102](https://github.com/DataDog/airedale/pull/102) changes only `README.md` and `AGENTS.md`. The 2 docs give the macOS DNS result of the approved design for `openai-codex` 0.177.4 on macOS 27.3. The PR description records the probe output of 3 runs on the PR head. No commit of the PR contains the probe. The `_docs/` files are removed, and the PR stays a draft at the end of this plan.
- **Not in this plan:** taking the PR out of draft. `gh pr ready 102 -R DataDog/airedale` runs only in a later, separate request, after the PR readiness review reports `READY` for the final head.
- **First action:** in the `jj` checkout, run `jj git fetch`, then create an empty, described change on the PR bookmark (step 1).
- **Riskiest step:** step 3, the probe runs. They depend on the host session, the host network and macOS. Any failed check or unexpected value stops the work before a doc edit.
- **Source of each text and rule:** the approved `_docs/design.md` in the PR. This plan does not repeat its reasons.
- **Version control:** the repository uses `jj` only, and no `git` command that changes a repository (`AGENTS.md:869-876`). Each `git` command in this plan only reads. Each scratch or work-in-progress change has a `wip:` description, and `jj` refuses to push a `wip:` change.
- **Before each push:** the commit is signed first, and the checks read that exact signed commit against the fork point of the PR. After the push, the PR head, base and file list must match the checked commit.
- **Time:** about 45 minutes of work, then 1 CI run (about 10 minutes, not waited for).

## Starting conditions

- Verified: `origin/main` is `cda14845a2270a06698ac5fba0eb6271cca4a4de`, and it pins `openai-codex==0.177.4` (`pyproject.toml:26`; `uv.lock:675-676`, `uv.lock:689-690`). Source: `jj git fetch` and `jj log -r 'main@origin'` on 2026-12-21.
- Verified: the PR is a draft with base `main`, head branch `romain.marcadier/codex-macos-dns`, head `3265658ae9fdb5cce40ce8126d37e1af5ddeb42e`, and 1 file, `_docs/design.md`. Source: `gh pr view 102 -R DataDog/airedale` on 2026-12-21.
- Assumed: the PR head has both `_docs/design.md` and `_docs/plan.md` before the work starts, because the plan is added to the PR as `_docs/plan.md` for its review. This is required: step 1 checks it, and if one of the 2 files is missing, the work stops before step 2.
- Verified: on `3265658`, the `checks (format, lint)` job fails and all 6 test jobs pass (GitHub Actions run `50778511961`). Cause: `ruff format --check .` also formats the Python code blocks of Markdown files, and it would reformat the block at `_docs/design.md:116`. `uv run ruff format --check` on the approved design gives the same result locally (ruff 0.17.7). The approved design does not change. The job passes again after step 10 removes `_docs/`.
- Verified: `README.md` and `AGENTS.md` pass `ruff format --check` now (the CI log says "104 files already formatted"). The edits change prose only.
- Verified: the reviewed probe file `test_codex_dns_probe.py` has sha256 `9210a99fdc89bbe8c4b1870cc1315e0e50f05d1a684c9c765e5c1d817fb507a6`. It is delivered with the approved design, outside the repository. Source: download and `shasum -a 256` on 2026-12-21.
- Verified: the scratch setup of step 2 works with `jj` only. On 2026-12-21, `jj git clone git@github.com:DataDog/airedale.git` took about 6 seconds, and `jj new 3265658ae9fdb5cce40ce8126d37e1af5ddeb42e` put `@-` on the PR head. Then `uv sync --locked` took less than 1 second, and the probe ended with `2 passed` with the values of the design table.
- Verified: the checks of steps 6, 7, 9 and 10 work. Source: runs on 2026-12-21 in scratch `jj` 0.48.0 repositories, with nothing pushed.
  - The text check found each of the 3 `text` blocks of the design 1 time in a copy of the docs with the edits made.
  - With the edits made, `jj diff --from 'main@origin' --to @ --git --context 0 -- README.md AGENTS.md` gave 2 hunk headers: `@@ -280,12 +280,16 @@` and `@@ -402,1 +402,1 @@`.
  - `jj commit -m "$(cat <file>)"` kept the wrapped message body, and `jj new` and `jj describe` on the bookmark worked for the removal change.
  - The fork-point commands of steps 7 and 10 ran on a scratch commit: `fork_point(main@origin | @-)`, `jj diff --name-only`, `jj file show` into a file, and the `gh pr diff --name-only` comparison. The comparison printed the difference when the scratch files were not the PR files.
  - `jj file show` of a path that is not in the revision prints `Error: No such path` and exits `1` (observed on the current PR head for `_docs/plan.md`). Thus the approved-copy check writes the file first, tests that exit status, and compares bytes with `cmp`. It never pipes `jj file show` into another command.
  - The history check printed `PASS` for a clean range. It printed `FAIL` in these cases:
    - a merged side branch that added and removed a renamed copy of the probe;
    - a head that does not exist, and an empty base;
    - a failed `jj git fetch`, and a failed `gh pr view`.
- Verified: a local `jj` commit is `unsigned` until it is signed. `jj git push` signs it ("Updated signatures of 1 commits"), and after the push the commit shows `signed`. Source: a push to a local scratch repository on 2026-12-21.
- Verified: the `jj` configuration of the host (`jj config list`, 2026-12-21):
  - `revsets.git-sign-on-push = "~signed() & mine()"`, so `jj git push` signs only commits that are not signed yet. A commit that `jj sign` signed is pushed with the same commit ID. The `jj` configuration docs say the same.
  - `signing.behavior = "drop"`, so a rewrite drops the signature. Thus `jj sign` runs after the last rewrite of the commit, just before the checks.
  - `git.private-commits` matches `wip:*`. Observed: `jj git push --dry-run` of a `wip:` change gives "Won't push commit ... since it is private".
- Verified: `jj sign -r <revision>` exists in `jj` 0.48.0 (`jj sign --help`), with the GPG backend of the configuration (`signing.backend = "gpg"`).
- Assumed: `jj sign` can use the GPG key when the push signing can, because both use the same configuration. If it fails, follow the signing rule in "Safe stop and recovery".
- Verified: on the PR head `3265658`, `fork_point(main@origin | @-)` is `cda14845a2270a06698ac5fba0eb6271cca4a4de`. `jj diff --from <fork point> --to @- --name-only` and `gh pr diff 102 -R DataDog/airedale --name-only` both give `_docs/design.md`. `_docs/design.md` in `@-` has sha256 `031bfb06947288e5b524a9db9ac4b655ec7dd3a762c50061db7e7a4489917560`, the sha256 of the approved design. Source: a scratch `jj` clone on 2026-12-21.
- Assumed: the tracker record of this change links an approved copy of the design and of the plan in its list of current documents, with their sha256 values. Step 2 gets these copies. If a copy is missing, steps 7 and 10 fail before the push.
- Assumed: the person who runs the plan uses the same macOS host as the design runs. If this is false, the probe checks fail in step 3, and the work stops.
- Unknown: `main` can move before the work starts. Check: in step 1, `jj log -r 'main@origin' --no-graph -T commit_id`. If it is not `cda14845a2270a06698ac5fba0eb6271cca4a4de`, run `jj diff --from cda14845a2270a06698ac5fba0eb6271cca4a4de --to 'main@origin' --summary -- README.md AGENTS.md pyproject.toml uv.lock`. If that prints nothing, continue. The PR does not need `main` merged in. Otherwise stop before step 2 and report: the pin or the edited text changed, so the approved design text can be wrong.

## Contracts of the check commands

The probe contract is in the approved design ("Contract of the temporary probe"). The PR description fields are in the design ("What the pull request records"). This plan adds 3 read-only shell checks:

- **Text check (step 6).**
  1. Shape: it reads the 3 `text` blocks of `_docs/design.md` into `../dns-check/edit-1.txt` to `edit-3.txt`. It prints `edit-<n> in <file>: <count>` for each block. Blocks 1 and 2 are for `README.md`, and block 3 is for `AGENTS.md`. Whitespace runs, line ends included, are compared as 1 space, so the rewrapped `AGENTS.md` text matches.
  2. Limits: exactly 3 blocks are expected. A different number of `edit-*.txt` files is a failed check.
  3. Errors: a count that is not `1` is a failed check. The docs and the repository do not change.
  4. Memory and size: 3 small files in `../dns-check/`, outside the working copy. Step 11 deletes them.
  5. Concurrency: none. Run it after the edits and before step 7.
- **Pre-push scope check (step 7 and step 10).**
  1. Shape: the inputs are `pre`, the commit ID of `@-` after `jj sign`, and `fork`, the commit of `fork_point(main@origin | @-)`. It prints:
     - the signature state of `pre`;
     - the files that the PR changes from `fork` to `pre`, also saved in `../dns-check/checked-files.txt`;
     - the files of the commit `pre` itself;
     - the hunk headers of the doc changes, and the count of removed doc lines that hold an HTML comment;
     - the full diff of the docs;
     - the `_docs/` summary from `fork` to `pre`, and for each `_docs/` file 1 line: `<name>: same as the approved copy`, or an `error:` line when `jj file show` fails or the bytes differ (`cmp`) (step 7 only; step 10 checks the copies before the deletion);
     - each line of the commit message that is longer than 72 columns.
  2. Limits: it reads 1 commit range of 1 repository, and 2 approved copies.
  3. Errors: an unsigned commit, an unexpected file, an unexpected hunk, a removed comment, an `error:` line, a `_docs/` file that is not byte for byte its approved copy, a long message line or a `jj` error is a failed check. Do not push after a failed check.
  4. Memory and size: output only, a few hundred lines for the full diff. 1 small file, `checked-files.txt`.
  5. Concurrency: read-only. Run it after `jj sign` and before `jj git push`, with no rewrite between them. After the push, the post-push check reads the PR: the commit ID of `@-` and the PR head are `pre`, the PR base is `main`, and `gh pr diff --name-only` gives the same files as `checked-files.txt`.
- **History check (step 9 and step 10).**
  1. Shape: it sets `fail=0`, runs `jj git fetch`, and takes `base` (the commit of `main@origin`) from `jj` and `head` (the PR head commit) from `gh`. The output is 1 line for each finding or error, then `files: <changed paths>`, then `history check: PASS (<n> commits)` or `history check: FAIL`.
  2. Limits: the range `base..head` must have 1 or more commits. An empty range is a failed check.
  3. Errors: each `jj`, `git` or `gh` error is a failed check, not an empty result. `git grep` exit `1` means "not found". Any other exit of `git grep` (`0` means found, `2` or more means a read error) is a failed check.
  4. Memory and size: it reads the tree of each commit of the range. That is a few commits of 1 repository, so it ends in seconds.
  5. Concurrency: read-only, except that `jj git fetch` updates the remote bookmarks. Run it after the last push of the step, so that `head` is the PR head.

## Steps

All commands run from the root of the `jj` checkout, unless the step says otherwise. Keep each file that is not part of the PR in `../dns-check/`, outside the working copy. Reason: `jj` adds each file of the working copy to the working-copy change.

1. Prepare the working copy → run:

   ```sh
   jj git fetch
   jj log -r 'main@origin' --no-graph -T 'commit_id ++ "\n"'
   jj bookmark track 'romain.marcadier/codex-macos-dns@origin'
   jj new 'romain.marcadier/codex-macos-dns@origin'
   jj describe -m "wip: record macOS DNS result for openai-codex 0.177.4"
   jj diff --summary
   jj log -r @- --no-graph -T 'commit_id ++ "\n"'
   gh pr view 102 -R DataDog/airedale --json isDraft,headRefOid,files --jq '[.isDraft, .headRefOid, [.files[].path]]'
   ```

   → expect: `main@origin` is `cda14845a2270a06698ac5fba0eb6271cca4a4de` (else follow the `main` starting condition). `jj bookmark track` succeeds, or it says that nothing changed or that the bookmark is already tracked. `jj diff --summary` prints nothing. `gh` shows `true`, the same commit ID as `@-`, and the files `_docs/design.md` and `_docs/plan.md`. If one of these 2 files is missing, stop before step 2: run `jj abandon @`, and report the `gh` output.
   Proves: the work starts from the PR head, with both review documents, in a described change with no other change.

2. Get the reviewed probe, and make a scratch `jj` clone at the PR head outside the working copy → run:

   ```sh
   mkdir -p ../dns-check/approved
   rm -rf ../dns-check/repo
   # First put the reviewed test_codex_dns_probe.py in ../dns-check/, and the
   # approved design.md and plan.md that the tracker record links in ../dns-check/approved/.
   shasum -a 256 ../dns-check/test_codex_dns_probe.py ../dns-check/approved/design.md ../dns-check/approved/plan.md
   head=$(gh pr view 102 -R DataDog/airedale --json headRefOid --jq .headRefOid)
   jj git clone git@github.com:DataDog/airedale.git ../dns-check/repo
   jj -R ../dns-check/repo new "$head"
   jj -R ../dns-check/repo describe -m "wip: run the DNS probe, never push"
   jj -R ../dns-check/repo log -r @- --no-graph -T 'commit_id ++ "\n"'
   cp ../dns-check/test_codex_dns_probe.py ../dns-check/repo/tests/
   (cd ../dns-check/repo && uv sync --locked)
   jj diff --summary
   ```

   → expect: the sha256 values are `9210a99fdc89bbe8c4b1870cc1315e0e50f05d1a684c9c765e5c1d817fb507a6` for the probe, `031bfb06947288e5b524a9db9ac4b655ec7dd3a762c50061db7e7a4489917560` for the design, and the sha256 that the tracker record gives for the approved plan. The clone, `jj new` and `jj describe` exit `0`, and `@-` of the scratch repository is the value of `head`. `uv sync` exits `0`. `jj diff --summary` in the PR checkout still prints nothing.
   The scratch repository is separate from the PR checkout. Its working-copy change holds the probe, and its `wip:` description makes `jj` refuse to push it. Never run `jj git push` or `jj bookmark` in it. Step 11 deletes it.
   Proves: the probe that runs is the reviewed probe, it runs on the PR head, and it is not in the PR checkout. The approved copies for steps 7 and 10 are the ones that the tracker record links.

3. Run the probe 3 times in the scratch repository → run:

   ```sh
   cd ../dns-check/repo
   jj log -r @- --no-graph -T 'commit_id ++ "\n"'
   for i in 1 2 3; do
     uv run pytest tests/test_codex_dns_probe.py -s -q -p no:cacheprovider > ../run-$i.log 2>&1
     echo "run $i exit=$?"
   done
   grep -hE '^(CONTROL|RESULT) |^[0-9]+ (passed|failed)|^E ' ../run-1.log ../run-2.log ../run-3.log
   cd -
   ```

   → expect: each run prints `exit=0`, and each log has the summary `2 passed`. Each run has 2 `CONTROL` lines and 2 `RESULT` lines with the values of the design section "Expected result and repeats":
   - `CONTROL`: `"sandbox_check": 0`, `"macos": "27.3"`, `"platform": "darwin"`, `"nested_sandbox_exit": 0`, `"host_dns_addresses"` 1 or more, `"codex_sandbox_env": null`.
   - `RESULT`, both cases: `"codex_server_versions": ["0.177.4"]`, `"model_requests": 2`, `"probe_lines": 1`, `"probe_error": null`.
   - With `true`: `"codex_sandbox": "seatbelt"`, `"network_disabled": null`, `"dns_addresses"` 1 or more, `"dns_error": null`, `"local_ok": true`, `"listener_paths": ["/probe-dns"]`.
   - With `false`: `"codex_sandbox": "seatbelt"`, `"network_disabled": "1"`, `"dns_addresses": 0`, a `"dns_error"` that starts with `gaierror:`, `"local_ok": false`, and `"listener_paths": []`.

   Write down the date and the commit ID of `@-` for step 8. If a value is different, stop (see "Safe stop and recovery").
   Proves: each of the 5 `[manual probe]` criteria of the design. No sandbox confined the session, macOS is 27.3, the launched app-server is 0.177.4, DNS and the local server work with network access, and both are blocked without it.

4. Edit `README.md:402` → in the `**macOS.**` paragraph, make the 2 replacements of the design section "Edit in `README.md:402`". Copy each new text from the `text` block of `_docs/design.md`. Change nothing else. Then run `jj diff --stat` → expect: only `README.md`, with 1 line removed and 1 line added (`2 +-`).
   Proves: the README edit has the scope that the design gives.

5. Edit the `AGENTS.md` bullet → replace the text from "macOS:" (`AGENTS.md:279`) up to and including "DNS was not checked again." (`AGENTS.md:288`) with the `text` block of the design section "Edit in the `AGENTS.md` bullet". Rewrap the paragraph from `AGENTS.md:279` up to the end of the sentence that ends "fail validation)." (`AGENTS.md:291`). Keep the 2-space indent, and make each changed line 80 columns or less. "Re-check on a Codex upgrade." stays on its own line. Then run `jj diff --stat` → expect: only `README.md` and `AGENTS.md`.
   Proves: the `AGENTS.md` edit has the scope that the design gives.

6. Run the text and format checks → run:

   ```sh
   rm -f ../dns-check/edit-*.txt
   awk '/^```text$/{f=1; n++; next} /^```$/{f=0} f{print > ("../dns-check/edit-" n ".txt")}' _docs/design.md
   ls ../dns-check/edit-*.txt | wc -l
   for n in 1 2 3; do
     f=README.md; [ "$n" = 3 ] && f=AGENTS.md
     t=$(tr -s '[:space:]' ' ' < ../dns-check/edit-$n.txt | sed 's/^ //; s/ $//')
     echo "edit-$n in $f: $(tr -s '[:space:]' ' ' < "$f" | grep -oF -- "$t" | wc -l | tr -d ' ')"
   done
   grep -n "0.174.0\|not checked again\|blocks DNS\|DNS blocked\|reproduce with" README.md AGENTS.md; echo "grep exit=$?"
   grep -c "Re-check on a Codex upgrade." AGENTS.md
   jj diff --git AGENTS.md | grep '^+[^+]' | awk 'length($0) > 81'; echo "long lines checked"
   uv run ruff format --check README.md AGENTS.md
   ```

   → expect: `3`, then `edit-1 in README.md: 1`, `edit-2 in README.md: 1` and `edit-3 in AGENTS.md: 1`. The `grep -n` prints no line and `grep exit=1`. "Re-check on a Codex upgrade." gives `1`. No line prints before `long lines checked`. `ruff` prints `2 files already formatted`.
   Proves: the `[diff check]` criteria about the doc text.
   - The 3 approved texts are in the docs.
   - The old 0.174.0 text, the "blocks DNS" and "DNS blocked" summaries and the "did not reproduce" claim are gone.
   - The 0.172.0 results are still there, because they are inside block 3.
   - "Re-check on a Codex upgrade." stays, and no changed line passes 80 columns.

7. Commit the doc edits, check the full PR scope of that commit, then push → write `../dns-check/commit-docs.txt` with this message. The body is wrapped at 72 columns (`AGENTS.md:871-876`):

   ```text
   docs(codex): record macOS DNS result for `openai-codex` 0.177.4

   The macOS notes gave the DNS result of `openai-codex` 0.174.0, and
   they described the upstream Codex sandbox issue as a DNS block.

   A manual check of airedale agent turns with 0.177.4 on macOS 27.3
   shows that commands resolve external host names and reach a local
   server with network access, and that both are blocked without it.

   The notes now give this result, describe the upstream issue as it
   reports itself, and tell maintainers to check DNS with the system
   resolver.
   ```

   Then run:

   ```sh
   jj commit -m "$(cat ../dns-check/commit-docs.txt)"
   jj sign -r @-
   pre=$(jj log -r @- --no-graph -T commit_id)
   fork=$(jj log -r 'fork_point(main@origin | @-)' --no-graph -T commit_id)
   jj log -r "$pre" --no-graph -T 'if(signature, "signed", "unsigned") ++ "\n"'
   jj diff --from "$fork" --to "$pre" --name-only | sort > ../dns-check/checked-files.txt
   cat ../dns-check/checked-files.txt
   jj diff -r "$pre" --summary
   jj diff --from "$fork" --to "$pre" --git --context 0 -- README.md AGENTS.md | grep '^@@'
   jj diff --from "$fork" --to "$pre" --git -- README.md AGENTS.md | grep '^-[^-]' | grep -c '<!--'
   jj diff --from "$fork" --to "$pre" --git -- README.md AGENTS.md
   jj diff --from "$fork" --to "$pre" --summary -- _docs
   for f in design plan; do
     if ! jj file show -r "$pre" "_docs/$f.md" > "../dns-check/pr-$f.md"; then
       echo "error: _docs/$f.md is not in $pre"
     elif cmp -s "../dns-check/pr-$f.md" "../dns-check/approved/$f.md"; then
       echo "$f: same as the approved copy"
     else
       echo "error: _docs/$f.md is not the approved copy (cmp exit $?)"
     fi
   done
   jj log -r "$pre" --no-graph -T description | awk 'length > 72'; echo "message checked"
   ```

   → expect, before the push:
   - `fork` is `cda14845a2270a06698ac5fba0eb6271cca4a4de`, and `pre` is `signed`.
   - The PR files from `fork` to `pre` are only `AGENTS.md`, `README.md`, `_docs/design.md` and `_docs/plan.md`.
   - The commit itself changes only `M AGENTS.md` and `M README.md`.
   - There are exactly 2 hunk headers. 1 is for `AGENTS.md`, with an old range inside lines 279 to 291 (observed in a scratch run on 2026-12-21: `@@ -280,12 +280,16 @@`). 1 is for `README.md`: `@@ -402,1 +402,1 @@`.
   - The comment count is `0`.
   - In the full diff, each removed line is in the 2 replaced passages, and each added line is approved text or its rewrap. No comment, code block or other text is deleted or shortened.
   - The `_docs/` summary is `A _docs/design.md` and `A _docs/plan.md`. The loop prints `design: same as the approved copy` and `plan: same as the approved copy`, and no `error:` line. This is the full `_docs/` diff check: each file is new and is the approved copy.
   - No line prints before `message checked`.

   If one of these is false, do not push: see "Safe stop and recovery". If all are true, push the exact commit `pre`, and check the PR → run:

   ```sh
   jj bookmark set romain.marcadier/codex-macos-dns -r "$pre"
   jj git push --bookmark romain.marcadier/codex-macos-dns
   jj log -r @- --no-graph -T 'commit_id ++ "\n"'
   gh pr view 102 -R DataDog/airedale --json baseRefName,headRefOid,isDraft --jq '[.baseRefName, .headRefOid, .isDraft]'
   gh pr diff 102 -R DataDog/airedale --name-only | sort | diff - ../dns-check/checked-files.txt && echo "PR files match"
   ```

   → expect: the push succeeds and signs nothing again. The commit ID of `@-` is `pre`. `gh` shows `["main", "<pre>", true]`. The `diff` prints nothing, then `PR files match`.
   Proves: the PR head is the exact signed commit that the checks read. It has the checked edits and only these edits, a valid message, the approved `_docs/` files, and the PR base `main`.

8. Update the PR description → write `../dns-check/pr-body.md` with these parts: why the change is necessary, what changed, and an evidence block. Follow the PR description rules of the repository (`CONTRIBUTING.md`, "Why" and "What"), and keep the PR title. The evidence block gives the date and the commit of step 3, and the lines that the step 3 `grep -hE` printed for each of the 3 runs. Put the evidence lines in a fenced `text` block, with no indent. Do not give the pytest header, a local path, the host name or a link to the internal tracker. Name the upstream issue only as "the upstream Codex issue", with no `owner/repo#number` and no URL. Reason: in a public repository, GitHub adds a cross-reference to that issue for each such reference in a PR description or a commit message. Then run:

   ```sh
   gh pr edit 102 -R DataDog/airedale --body-file ../dns-check/pr-body.md
   body=$(gh pr view 102 -R DataDog/airedale --json body --jq .body)
   printf '%s\n' "$body" | grep -c '^CONTROL '
   printf '%s\n' "$body" | grep -c '^RESULT '
   printf '%s\n' "$body" | grep -cE '^2 passed'
   printf '%s\n' "$body" | grep -inE '/Users/|multica|atlassian|linear\.app|pytest-|rootdir|openai/codex#|github\.com/openai/codex/issues'; echo "leak grep exit=$?"
   printf '%s\n' "$body" | grep -ciF "$(hostname -s)"
   jj log -r 'main@origin..romain.marcadier/codex-macos-dns' --no-graph -T 'description' | grep -inE '[a-z0-9_.-]+/[a-z0-9_.-]+#[0-9]+|github\.com/.+/issues/'; echo "message grep exit=$?"
   ```

   → expect: `6`, `6` and `3`. Then no line from the leak grep and `leak grep exit=1`. Then `0`. Then no line from the message grep and `message grep exit=1`.
   Proves: the `[review]` criterion. The PR description has the fields that the design lists, and no host name, local path or tracker link. The commit messages do not reference the upstream issue.

9. Run the history check on the PR head → run:

   ```sh
   fail=0
   jj git fetch || { echo "error: jj git fetch failed"; fail=1; }
   base=$(jj log -r 'main@origin' --no-graph -T commit_id) || { echo "error: jj log failed"; fail=1; }
   head=$(gh pr view 102 -R DataDog/airedale --json headRefOid --jq .headRefOid) || { echo "error: gh pr view failed"; fail=1; }
   [ -n "$base" ] && [ -n "$head" ] || { echo "error: base or head is empty"; fail=1; }
   git rev-parse --verify --quiet "${base:-none}^{commit}" >/dev/null || { echo "error: base not found"; fail=1; }
   git rev-parse --verify --quiet "${head:-none}^{commit}" >/dev/null || { echo "error: head not found"; fail=1; }
   commits=$(git rev-list "$base..$head") || { echo "error: git rev-list failed"; fail=1; }
   count=$(printf '%s\n' "$commits" | grep -c . || true)
   [ "$count" -ge 1 ] || { echo "error: no commit in the range"; fail=1; }
   for c in $commits; do
     found=$(git ls-tree -r --name-only "$c" -- tests/test_codex_dns_probe.py) || { echo "error: git ls-tree failed for $c"; fail=1; }
     [ -z "$found" ] || { echo "probe file in $c"; fail=1; }
     git grep -l -F AIREDALE_DNS_PROBE "$c" -- . ':(exclude)_docs'
     rc=$?
     [ "$rc" -eq 1 ] || { echo "marker found or git grep error (exit $rc) in $c"; fail=1; }
   done
   files=$(git diff --name-only "$base...$head") || { echo "error: git diff failed"; fail=1; }
   echo "files:" $files
   if [ "$fail" -eq 0 ]; then echo "history check: PASS ($count commits)"; else echo "history check: FAIL"; fi
   ```

   → expect: no `error:` line and no finding. Then `files: AGENTS.md README.md _docs/design.md _docs/plan.md`, then `history check: PASS (<n> commits)` with `n` 1 or more.
   Proves: the `[history check]` criterion and the `[diff check]` file list before the removal. No commit of the PR contains the probe, also on a merged side branch, and the PR changes only the 2 docs and the `_docs/` files.

10. Check the approved copies, remove the `_docs/` files in a described change, check the full PR scope, push, and keep the PR a draft → write `../dns-check/commit-remove.txt` with this message:

    ```text
    chore: remove review documents

    Remove the design and plan from the pull request because the approved
    documents are stored with the issue.
    ```

    Then run:

    ```sh
    jj new romain.marcadier/codex-macos-dns
    jj describe -m "wip: remove review documents"
    ls _docs
    for f in design plan; do
      if ! jj file show -r @- "_docs/$f.md" > "../dns-check/pr-$f.md"; then
        echo "error: _docs/$f.md is not in @-"
      elif cmp -s "../dns-check/pr-$f.md" "../dns-check/approved/$f.md"; then
        echo "$f: same as the approved copy"
      else
        echo "error: _docs/$f.md is not the approved copy (cmp exit $?)"
      fi
    done
    ```

    → expect: `_docs` holds only `design.md` and `plan.md`. The loop prints `design: same as the approved copy` and `plan: same as the approved copy`, and no `error:` line. Each approved copy is the one that the tracker record links in its list of current documents (step 2). If a file has no linked approved copy, or the loop prints an `error:` line, stop: do not delete the files. If all is true, run:

    ```sh
    rm -r _docs
    jj diff --summary
    jj commit -m "$(cat ../dns-check/commit-remove.txt)"
    jj sign -r @-
    pre=$(jj log -r @- --no-graph -T commit_id)
    fork=$(jj log -r 'fork_point(main@origin | @-)' --no-graph -T commit_id)
    jj log -r "$pre" --no-graph -T 'if(signature, "signed", "unsigned") ++ "\n"'
    jj diff --from "$fork" --to "$pre" --name-only | sort > ../dns-check/checked-files.txt
    cat ../dns-check/checked-files.txt
    jj diff -r "$pre" --summary
    jj diff --from "$fork" --to "$pre" --git --context 0 -- README.md AGENTS.md | grep '^@@'
    jj diff --from "$fork" --to "$pre" --summary -- _docs
    jj log -r "$pre" --no-graph -T description | awk 'length > 72'; echo "message checked"
    ```

    → expect, before the push: `jj diff --summary` lists only `D _docs/design.md` and `D _docs/plan.md`. `fork` is `cda14845a2270a06698ac5fba0eb6271cca4a4de`, and `pre` is `signed`. The PR files from `fork` to `pre` are only `AGENTS.md` and `README.md`. The commit itself changes only the 2 `_docs/` files (`D`). The hunk headers are the same 2 as in step 7. The `_docs/` summary from `fork` prints nothing. No line prints before `message checked`. If one of these is false, do not push: see "Safe stop and recovery". If all are true, run:

    ```sh
    jj bookmark set romain.marcadier/codex-macos-dns -r "$pre"
    jj git push --bookmark romain.marcadier/codex-macos-dns
    jj log -r @- --no-graph -T 'commit_id ++ "\n"'
    gh pr view 102 -R DataDog/airedale --json baseRefName,headRefOid,isDraft --jq '[.baseRefName, .headRefOid, .isDraft]'
    if pr_files=$(gh pr diff 102 -R DataDog/airedale --name-only); then
      printf '%s\n' "$pr_files" | sort | diff - ../dns-check/checked-files.txt && echo "PR files match"
      echo "review files in the PR: $(printf '%s\n' "$pr_files" | grep -cE '^_docs/(design|plan)\.md$')"
    else
      echo "error: gh pr diff failed"
    fi
    ```

    Then run the step 9 commands again.
    → expect: the push succeeds and signs nothing again. The commit ID of `@-` is `pre`. `gh` shows `["main", "<pre>", true]`. `gh pr diff` succeeds: there is no `error:` line, the `diff` prints nothing, then `PR files match` and `review files in the PR: 0`. Report the removal only after these lines. The step 9 check prints `files: AGENTS.md README.md` and `history check: PASS (<n> commits)`. Do not run `gh pr ready`.
    Proves: the final `[diff check]` file list and the `[history check]` on the final head, which is the exact signed commit that the checks read. Each removed `_docs/` file has an approved copy in the tracker record. The PR is still a draft for the PR readiness review.

11. Record the CI state, and clean up → run `gh pr checks 102 -R DataDog/airedale` 1 time, without waiting. Then run `rm -rf ../dns-check` and `jj diff --summary`.
    → expect: CI runs on the final head. The final result is read later: all checks pass, including the 7 jobs of the CI workflow. Among them, `checks (format, lint)` passes again because `_docs/design.md` is gone, and `test-macos (py3.13)` passes. `../dns-check` no longer exists, and `jj diff --summary` prints nothing.
    Proves: the `[CI]` criterion, when the PR readiness review reads a green result for the final head SHA. No probe, log or scratch repository stays on the host.

## Acceptance criteria map

| Design success criterion | Plan check |
|---|---|
| `[manual probe]` 3 runs exit `0` with `2 passed` | step 3 |
| `[manual probe]` `CONTROL` values (session, macOS, controls) | step 3 |
| `[manual probe]` launched Codex `0.177.4` | step 3 |
| `[manual probe]` `True` case: DNS and local server reachable | step 3 |
| `[manual probe]` `False` case: both blocked | step 3 |
| `[diff check]` old text gone, approved text present | step 6 |
| `[diff check]` 0.172.0 results kept, "Re-check" kept, lines of 80 columns or less | step 6, and the hunk check of step 7 |
| `[diff check]` PR changes only the 2 docs (and `_docs/` until removed) | steps 7 and 9, then step 10 (fork-point checks and `gh pr diff`) |
| `[history check]` no commit contains the probe | step 9, then step 10 |
| `[CI]` all jobs pass on the PR head | step 11 and the PR readiness review |
| `[review]` PR description fields and no host details | step 8 |

## Safe stop and recovery

- **A probe check fails, or a value is not the expected one (step 3):** stop. Do not edit the docs. Report the lines of the step 3 `grep -hE` for each run and the `exit=` lines. Then run `rm -rf ../dns-check` and `jj abandon @` (the change has only its description). Nothing was pushed. The design rule applies: the design goes back for a new version.
- **`main` moved and changed a checked file (step 1):** stop before step 2, and report the `jj diff --summary` output. Nothing was changed.
- **A check of step 6 fails:** fix the edit in the working copy, and run step 6 again. Nothing was pushed.
- **A pre-push check of step 7 or step 10 fails:** do not push. To change the commit, run `jj edit "$pre"`, fix the files, run `jj new`, and run the step again from `jj sign`. The fix drops the signature (`signing.behavior = "drop"`), so `jj sign` must run again before the checks. Nothing was pushed.
- **An approved copy is missing, or a `_docs/` file is not its approved copy (step 2, 7 or 10):** stop. Do not push, and do not delete a `_docs/` file. Report the file and the 2 values. The tracker record or the PR file must be corrected first.
- **The post-push check of step 7 or step 10 fails** (other head, other base, or other files): stop, and report the `gh` output and `checked-files.txt`. Do not push again before the cause is known.
- **`jj sign` or the push fails because the commit cannot be signed (step 7 or step 10):** do not turn off signing. Read `pmset -g assertions`. If `UserIsActive` is `1`, try again, up to 3 tries in total. Else stop, and report that a signature is necessary. The local commit stays and can be pushed later.
- **The history check prints `FAIL` (step 9 or step 10):** report the output, and do not ask for the readiness review. If the probe is in a commit of the PR, removing it needs a rewrite of the pushed branch. Report this, and do not rewrite the branch before the owner of the PR agrees.
- **CI fails on the final head (step 11):** a docs-only change cannot break the tests, so read the failed job log first. If the cause is in this PR, fix it in a new commit, with the pre-push checks of step 7, and run step 9 again. If the cause is not in this PR, report it as follow-up work, with the job link.
- **In each case:** the PR stays a draft. Only the later, separate request takes it out of draft.
