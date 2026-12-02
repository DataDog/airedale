# Design — revision 1

Tier: **Small**.

## Brief

- **Outcome:** the LICENSE-3rdparty workflow uses
  `datadog-license-attribution` 0.10.1 from PyPI, and it scans
  `docstring-parser` at its release tag `0.18.0`, not at the upstream default
  branch. The `verify LICENSE-3rdparty.csv` check is green again, and an edit
  on the upstream default branch can no longer make it red for this package.
- **Decisions:** install the tool from PyPI with a lower bound of `0.10.1`
  (the lock file is the exact pin). Add `--no-rust-strategy`. Keep ScanCode
  on. Put the upstream tag mappings in a new committed file,
  `.github/ddla/upstream-mirrors.json`, that CI and the local command both
  use. This pull request replaces
  [DataDog/airedale#80](https://github.com/DataDog/airedale/pull/80).
- **First action for the Implementer:** edit `.github/ddla/pyproject.toml`,
  then run `uv lock --project .github/ddla`.
- **Main risk:** a tag mapping does not follow a version bump. When Dependabot
  updates `docstring-parser` to a new version, the mapping still points to
  `0.18.0`, and no check fails. The CSV then shows the license of the older
  release. `CONTRIBUTING.md` will tell contributors to update the tag with
  the version bump.
- **Effort:** about 1 hour of work for the Implementer, plus about 3 minutes
  for each CI run of the license check.

## Verified facts

- The repository pins `dd-license-attribution` 0.5.0 at Git commit
  `3dc43233d9752e0be4f1cdcf92f4b0bc5cc638ac`
  (`.github/ddla/pyproject.toml:33`, `.github/ddla/uv.lock:395-397`).
- Tag targets (`tag:<name>` in a mirror `ref_mapping`) exist since
  [v0.9.0](https://github.com/DataDog/dd-license-attribution/releases/tag/v0.9.0)
  ([DataDog/dd-license-attribution#302](https://github.com/DataDog/dd-license-attribution/pull/302)).
  [v0.10.1](https://github.com/DataDog/dd-license-attribution/releases/tag/v0.10.1)
  is the newest stable release.
- The PyPI distribution is `datadog-license-attribution`. The command is still
  `dd-license-attribution`. PyPI metadata for 0.10.1 declares
  `requires_python >=3.11` and `pluggy<1.7`
  (`https://pypi.org/pypi/datadog-license-attribution/0.10.1/json`).
- The flags that the workflow uses, the `.ddla-overrides` format, and the
  mirror file format did not change between 0.5.0 and 0.10.1.
  `--no-rust-strategy` and `--no-scancode-strategy` exist in 0.10.1
  (`src/dd_license_attribution/cli/generate_sbom_command.py:422,430` at
  `v0.10.1`).
- 0.10.1 does not get a Git tag from a PyPI version. A GitHub URL without a
  ref still uses the default branch, unless a mirror `ref_mapping` replaces it.
- ScanCode is on today: the workflow does not pass `--no-scancode-strategy`
  (`.github/workflows/license-3rdparty.yml:79`). The comment at
  `.github/workflows/license-3rdparty.yml:17` says that it is off. That comment
  is wrong.
- The workflow builds 1 mirror entry, for `DataDog/airedale` itself
  (`.github/workflows/license-3rdparty.yml:96-98` and `:118-120`).
- `docstring-parser` is locked at `0.18.0` (`uv.lock:369-370`). The default
  branch of `rr-/docstring_parser` is `main`. Its `LICENSE.md` says
  `Copyright (c) 2018 Marcin Kurczewski` at tag `0.18.0`, and
  `Copyright (c) 2018 Laura Kurczewska` on `main`
  (`gh api repos/rr-/docstring_parser/contents/LICENSE.md?ref=0.18.0`).
  The committed CSV row (`LICENSE-3rdparty.csv:16`) says
  `Marcin Kurczewski`. Thus, with the tag mapping, line 16 does not change.

## Decisions

### Install the tool from PyPI, with a lower bound

Chosen: in `.github/ddla/pyproject.toml`, replace `"dd-license-attribution"`
with `"datadog-license-attribution>=0.10.1"`, and remove the
`[tool.uv.sources]` Git entry. Then regenerate `.github/ddla/uv.lock`.

- `uv.lock` already pins the exact version with hashes (the file header says
  so). Thus a lower bound is sufficient, and the same pattern as the other
  entries is kept.
- The lower bound states the feature that we need: tag targets need 0.9.0 or
  later, and 0.10.1 is the version that we test.
- A PyPI source lets the Dependabot entry for `.github/ddla`
  (`.github/dependabot.yml:22-30`) update the tool. A Git `rev` cannot be
  updated by Dependabot
  ([dependabot-core#16129](https://github.com/dependabot/dependabot-core/issues/16129)).
- Remove the local `pluggy<1.7` cap and its comment. Reason: 0.10.1 declares
  the same cap in its own metadata, so the lock stays the same and there is
  one less entry to maintain. The acceptance criteria check that the lock
  still selects a `pluggy` version below 1.7.

Not chosen:

- `==0.10.1` in `pyproject.toml`: it adds a second exact pin that must change
  together with the lock, with no extra safety.
- A Git `rev` on the `v0.10.1` tag: Dependabot cannot update it, which is the
  problem that we remove.

`CONTRIBUTING.md:106-124` changes: remove the paragraph that tells
contributors to update the `rev` by hand, and say that Dependabot updates the
tool. Remove "`setuptools` and `wheel` for the Git source of
`dd-license-attribution`" from the list of build dependencies that are not
locked, because the tool is now a wheel.

### Workflow flags: add `--no-rust-strategy`, keep ScanCode on

Chosen: `FLAGS="--no-github-sbom-strategy --no-gopkg-strategy
--no-npm-strategy --no-rust-strategy"`.

- `--no-rust-strategy`: airedale has no Rust code. The flag keeps the scan
  Python-only and the same as before the upgrade, which is the reason that
  npm and GoPkg are off.
- Keep ScanCode on: ScanCode supplies the license and copyright for packages
  whose PyPI metadata does not have them. If we turn it off, those CSV rows
  lose data. Wrong attribution is worse than a red check.

Also change the comment at `.github/workflows/license-3rdparty.yml:16-18`,
because this change touches it. It must say that npm, GoPkg and Rust are off,
and that ScanCode is on. It must also say that ScanCode clones the upstream
repository, and that `.github/ddla/upstream-mirrors.json` maps a clone to
its release tag. This removes the wrong statement about ScanCode.

Add `--no-rust-strategy` to the regenerate command that the workflow prints
(`.github/workflows/license-3rdparty.yml`, the `echo "  uv run ..."` line) and
to the command in `CONTRIBUTING.md:191-196`.

### Tag mappings: a committed file, only for packages that drift

Chosen: create `.github/ddla/upstream-mirrors.json`, with the same format as
the `--use-mirrors` file. Its first entry is:

```json
[
  {
    "original_url": "https://github.com/rr-/docstring_parser",
    "mirror_url": "https://github.com/rr-/docstring_parser",
    "ref_mapping": {"branch:main": "tag:0.18.0"}
  }
]
```

The workflow reads this file, and adds its entries to the list that it
writes to `mirrors.json`, after the airedale entry. Both Python snippets
(`.github/workflows/license-3rdparty.yml:93-105` and `:115-127`) change in the
same way. For example:

```python
with open(".github/ddla/upstream-mirrors.json") as f:
    upstream = json.load(f)
json.dump([airedale_entry, *upstream], sys.stdout)
```

The local command in `CONTRIBUTING.md` and the command that the workflow
prints add `--use-mirrors=.github/ddla/upstream-mirrors.json`.

- A committed file, not entries written in the workflow: a local
  regeneration must use the same mappings as CI, otherwise the two give
  different CSV files.
- The file is in `.github/ddla/`, because it is configuration of the tool,
  next to its locked environment.
- The tag has no `v` prefix: the upstream tag is `0.18.0`.

Other repositories that ScanCode clones: add a mapping only when the scan of
the default branch gives a different CSV row than the scan of the release tag
of the locked version. Reason: each mapping adds a manual step to each
version bump of that package, and no check catches a missed step. Thus we add
this cost only where drift exists. To find these repositories, the
Implementer runs the scan once with `--log-level debug`, and reads the
`Effective repository URL` log lines. For each cloned repository:

1. Find the release tag for the locked version
   (`gh api repos/<owner>/<repo>/tags`).
2. Compare the license file and the copyright lines at that tag with the
   default branch.
3. If they are different, add an entry. If they are the same, do not add one.
4. If no tag exists for the version, do not add an entry, and list the
   package under "Follow-up" in the pull request description.

The pull request description lists each cloned repository and the result of
this check.

Not chosen:

- Turn ScanCode off: see the decision above.
- Map all cloned repositories: more stale tags to maintain, for packages that
  do not drift.
- Get the tag from `uv.lock` in the workflow: the tool does not support this.
  A script that guesses tag names (`0.18.0`, `v0.18.0`, `release-0.18.0`) is
  not reliable, and is more work than a Small change allows.

### `LICENSE-3rdparty.csv`: commit the CI output, this PR replaces airedale#80

Chosen: use the `ddla-output` artifact of the CI run on this pull request as
`LICENSE-3rdparty.csv`. Do not write the file by hand.

- Expected result: no change to line 16, because the tag `0.18.0` has the
  same copyright holder as the committed row (see "Verified facts"). The
  tool upgrade can change other rows (0.10.1 always uses the three-phase
  collector). The pull request description must show each changed row, with
  the old value, the new value, and the reason.
- If a row changes because of the tool upgrade and the new value is wrong,
  do not add a `.ddla-overrides` entry in this pull request. Stop, and report
  it in the pull request, because an override hides future changes.

Coordination with
[DataDog/airedale#80](https://github.com/DataDog/airedale/pull/80):

- This pull request replaces #80. Recommendation: close #80 without a merge
  when this pull request merges. Reason: #80 changes line 16 to the name on
  the upstream default branch (`Laura Kurczewska`). With the tag mapping, the
  scan gives `Marcin Kurczewski` again. Thus, if #80 merges first, this pull
  request must change line 16 back.
- If #80 merges first, this pull request takes the CSV from its own CI run
  again, after a merge with `main`. No other step changes.
- Closing #80 is for Romain, because he owns that pull request.

## Constraints

- Do not change `.ddla-overrides` (other work handles the unused `distro`
  entry).
- Do not change the scan target or the airedale mirror entry: the PR,
  push and merge-group logic stays the same.
- Python stays `==3.14.*` in `.github/ddla/pyproject.toml`.
- `uv sync --locked` must stay in the workflow, so a lock that does not match
  `pyproject.toml` fails.
- The tool does not install on macOS arm64. Local runs use Linux x86-64
  (`docker run --platform linux/amd64`), as `CONTRIBUTING.md` says.

## Acceptance criteria

Each criterion has a tag that tells what it checks: `[deps]` the tool
environment, `[ci]` the workflow, `[config]` the mirror file, `[csv]` the
generated file, `[docs]` `CONTRIBUTING.md`.

- [ ] `[deps]` `.github/ddla/pyproject.toml` has
  `datadog-license-attribution>=0.10.1`, and no `[tool.uv.sources]` entry
  for the tool.
- [ ] `[deps]` `.github/ddla/uv.lock` has `datadog-license-attribution`
  version `0.10.1` from `https://pypi.org/simple`, and no
  `dd-license-attribution` Git source.
- [ ] `[deps]` `.github/ddla/uv.lock` selects a `pluggy` version below
  `1.7`.
- [ ] `[ci]` `FLAGS` in `.github/workflows/license-3rdparty.yml` has
  `--no-rust-strategy`, and does not have `--no-scancode-strategy`.
- [ ] `[ci]` The workflow header comment says that ScanCode is on, and that
  npm, GoPkg and Rust are off.
- [ ] `[config]` `.github/ddla/upstream-mirrors.json` exists, is valid JSON,
  and maps `https://github.com/rr-/docstring_parser` `branch:main` to
  `tag:0.18.0`.
- [ ] `[ci]` On `pull_request`, `push` and `merge_group`, `mirrors.json` has
  the airedale entry first, then all entries of
  `.github/ddla/upstream-mirrors.json`.
- [ ] `[ci]` The debug log of the CI run shows the `docstring_parser` clone
  at `tag:0.18.0`.
- [ ] `[csv]` The `verify LICENSE-3rdparty.csv` check passes on the pull
  request.
- [ ] `[csv]` `LICENSE-3rdparty.csv:16` says `Marcin Kurczewski`.
- [ ] `[csv]` The pull request description lists each changed CSV row with
  its reason, or says that no row changed.
- [ ] `[config]` The pull request description lists each repository that
  ScanCode cloned, and if it got a mapping, with the reason.
- [ ] `[docs]` `CONTRIBUTING.md` does not tell contributors to update a `rev`
  by hand. It says that Dependabot updates the tool.
- [ ] `[docs]` The regenerate command in `CONTRIBUTING.md` and the command
  that the workflow prints are the same, and both have
  `--no-rust-strategy` and
  `--use-mirrors=.github/ddla/upstream-mirrors.json`.
- [ ] `[docs]` `CONTRIBUTING.md` tells contributors to update the tag in
  `.github/ddla/upstream-mirrors.json` when a mapped package gets a new
  version.

## Review requirements

- The standard Reviewer reviews the pull request. The change is not risky:
  it touches CI configuration only, not product code.
- Romain reviews this design before the plan.
- The reviewer checks the CI log of the license check, not only its status,
  to confirm the `tag:0.18.0` clone.
- The reviewer compares the regenerate command in `CONTRIBUTING.md` with the
  command that the workflow prints.

## Risks

- **A tag mapping does not follow a version bump.** No check fails, and the
  CSV shows the license of the older release. Mitigation: the instruction in
  `CONTRIBUTING.md`, and few mappings (only packages that drift).
- **The tool upgrade changes other CSV rows.** Mitigation: the CSV comes from
  CI, and each changed row is listed with its reason in the pull request.
- **The upstream tag is deleted or moved.** A deleted tag makes the clone
  fail. A moved tag can silently change the scanned source; the CSV check
  detects it only if the resulting attribution changes.
- **Conflict with airedale#80 on `LICENSE-3rdparty.csv`.** Mitigation: close
  #80, or take the CSV from CI again after a merge with `main`.

## Out of scope

- Cleanup of `.ddla-overrides`.
- A check that compares the tags in `.github/ddla/upstream-mirrors.json`
  with the versions in `uv.lock`.
- Automatic tag selection from PyPI versions in `dd-license-attribution`.
