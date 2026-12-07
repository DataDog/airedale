# Capture the workspace changes of each run before cleanup

## Problem statement

### Current behavior

- Each run gets a new workspace. `WorkspaceManager.workspace()` applies the setup steps (`restore`, `remove`, `write`), yields the path, and deletes the directory in a `finally` block. This occurs on success, on error and on timeout (observed: `src/airedale/workdir.py:107-140`).
- `_task_body` runs the agent inside that block. It returns `result.to_output_data()` only after the block ends (observed: `src/airedale/experiment.py:355-386`). Thus the directory is deleted before ddtrace stores the output and before the evaluators run.
- The output has exactly four keys: `answer`, `usage`, `tool_calls` and `harness` (observed: `src/airedale/types.py:259-266`). The rubric judge reads only `answer` (observed: `src/airedale/scoring/rubric.py:248-253`).
- When the task raises, ddtrace records `output = None` for the row (observed: `ddtrace/llmobs/_experiment.py:2781-2809` at [ddtrace v4.17.2](https://github.com/DataDog/dd-trace-py/blob/v4.17.2/ddtrace/llmobs/_experiment.py)).
- Airedale writes two harness-managed items into the workspace during a run: the Codex home `.dd-ai-devx-codex-home/` with a copy of the operator `auth.json` (observed: `src/airedale/harness/codex.py:381-390`), and staged scenario skills in `.claude/skills/<name>/` or `.codex/skills/<name>/` (observed: `src/airedale/skills.py:418-449`). Git `info/exclude` hides them only in a git workspace (observed: `src/airedale/skills.py:84-130`). Pi writes its private agent directory outside the workspace (observed: `src/airedale/harness/pi.py:1174-1197`).

### Impact

The file changes of a coding or remediation run are lost. Only the text that the agent writes about its changes is stored and scored. Benchmarks that must inspect or score real file changes cannot run. Two planned features need this evidence: the judge input of [DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38) and the local export of [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36).

### Goals

1. Record bounded evidence of the file changes of each run before the workspace is deleted.
2. In a git worktree, record status, diff and untracked files relative to the state after the setup steps, not relative to `ref`.
3. In a workspace without a repo, record a file listing with sizes, hashes and small text contents, relative to the state after the setup steps.
4. Never record a harness-managed path or a credential, in both kinds of workspace.
5. Let each scenario turn the capture on and set limits that fit LLM Observability.
6. Also capture failed and timed-out runs, with no change to the failure behavior.

### Non-goals

- Judge input from the capture ([DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38)).
- A command evaluator in the live workspace ([DataDog/airedale#37](https://github.com/DataDog/airedale/issues/37)).
- Local JSONL export and `--keep-workdirs` ([DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36)).
- Sandbox policy and writable Codex modes ([DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41), [DataDog/airedale#87](https://github.com/DataDog/airedale/pull/87)).
- A scan for secrets in content that the agent writes.
- Files that git ignores in a git workspace, the git commit history, and changes outside the workspace.

### Constraints

- **Isolation.** The capture must not change what the agent sees: `HEAD`, the real index, the files of the workspace and `info/exclude` stay as they are today. The capture must never write in the user checkout. `repo = "self"` is already an independent `--no-hardlinks` clone in a cache (observed: `src/airedale/workdir.py:15-24`, `tests/test_workdir.py:184`).
- **Compatibility.** A scenario without capture configuration keeps the same output, spans, logs and exit codes. Unknown TOML keys stay a `ConfigError`. The design must work on Python 3.11 to 3.14, on Linux, macOS and Windows (CI matrix: `.github/workflows/ci.yml:50-107`), with no new dependency (`CONTRIBUTING.md:60-71`).
- **Security.**
  - No credential goes to an output, a span, a log or a report.
  - The raw text of a failed run stays out of LLM Observability and goes only to a private local file. This rule exists today for pi and Claude (observed: `AGENTS.md:763-765`, `README.md:67-99`). This design applies it to the workspace content of a failed run (inference: that content is raw text that the model wrote about the run).
  - No raw git stderr and no raw exception text goes to an output, a span or a log.
  - No command from the repository or agent git configuration runs during the capture.
  - The trust model does not change: model commands already run as the operator OS user (observed: `AGENTS.md:394-399`, "So trust covers the model's commands too").

## Proposed solution

### Flow

The capture runs in `_task_body`, inside the `workspace()` block. It is the only place that knows the run outcome and the scenario. The baseline is recorded after the setup steps and before the runner is created. The changes are captured after the runner stops and before the block deletes the directory.

```mermaid
flowchart TD
    A["workspace(): setup steps applied, path yielded"] --> B{"capture on for this scenario?"}
    B -- no --> R["create_runner + runner.run (same as today)"]
    B -- yes --> C["record baseline: git temporary index tree, or file map"]
    C --> D["create_runner + runner.run under the run deadline"]
    D -- success --> E["capture changes"]
    D -- "runner error" --> F["capture changes"]
    D -- timeout --> F
    D -- cancellation --> X["no capture; the cancellation continues"]
    E --> G["output.workspace = capture object; span metadata = summary"]
    F --> H["private report file (mode 0600); span metadata = summary; fixed log line"]
    H --> I["raise the original error (same object, same text)"]
    G --> J["workspace() ends: directory deleted"]
    I --> J
    X --> J
```

### Components

- **Add** `src/airedale/workspace_capture.py`. It holds the capture settings, the exclusion rules, the baseline recorder, the capture of changes, the output schema and the private report writer. A recorder is an async context manager: it records the baseline when it starts, gives `capture()`, and deletes its temporary files when it ends. The temporary files are in a new temporary directory outside the workspace.
- **Change** `src/airedale/config/experiment.py`. `WorkdirConfig` gets a `capture` field (`None` when off). The parser reads the `capture` key, with a new check for `exclude` entries. The `write` path check does not change.
- **Change** `src/airedale/experiment.py`. `_task_body` opens the recorder when capture is on, and routes the result by run outcome.
- **Change** `src/airedale/types.py`. `HarnessResult` gets an optional `workspace` field (default `None`). `to_output_data()` adds the `workspace` key only when the field is set, so the four-key output stays the same without capture.
- **Reuse with no change:** `src/airedale/workdir.py` (`workspace()` keeps its `Path` yield), `airedale.private_report.open_private_report`, `airedale.skills.STAGED_MARKER` and `_derive_skill_name`, `airedale.harness.codex.ISOLATED_CODEX_HOME_DIRNAME` and `CodexRunner._operator_codex_home`, `airedale.harness.pi._operator_agent_dir`, `airedale.harness.runner_engine`, `airedale.safe_log.exception_summary`.
- **Change** the docs: `README.md` (Working directories, Private report of a failed run) and `AGENTS.md` (workdir contract, `HarnessResult` contract, LLM Observability reporting contract).

The recorder is not in `WorkspaceManager`, because `workspace()` does not know the run outcome or the engine. This keeps the `workspace()` API and its tests unchanged.

### Configuration

The capture is part of the `workdir` table. A scenario without a repo can also use it: `[scenarios.<name>.workdir]` with only `capture` gives an empty directory, the same as no `workdir` (observed: `src/airedale/workdir.py:112-118`).

```toml
[scenarios.fix-bug.workdir]
repo = "self"
capture = true            # on, with the default limits

# Or, to set limits (all keys optional):
[scenarios.fix-bug.workdir.capture]
max_bytes = 262144        # size of the whole workspace object (default 256 KiB)
max_files = 200           # number of listed changed entries (default 200)
max_file_bytes = 65536    # size of one patch or one content text (default 64 KiB)
exclude = ["node_modules", "dist"]   # extra workspace-relative paths that are never captured
```

- `capture` is `true`, `false` or a table. `true` and a table turn the capture on. Another type, an unknown key or a value out of range is a `ConfigError` (exit code `2`, also with `--dry-run`). One line covers the common case, and the table is only for limits.
- **Default: off.** Reasons: an existing scenario keeps its output shape; the content of the repository goes to LLM Observability only when the config owner asks for it; and a run without capture does no extra git work.
- Ranges: `max_bytes` from 4,096 to 2,000,000; `max_files` from 1 to 10,000; `max_file_bytes` from 1 to `max_bytes`. The 4,096 minimum makes sure that the object without file entries always fits. The 2,000,000 maximum keeps at least 3,000,000 of the 5,000,000 event limit for the answer, the tool calls and the input (see the limits section below).
- `exclude` entries are literal paths. An entry excludes that path and all paths below it. Wildcards are not supported, because git pathspec globs and Python globs have different rules, and the two kinds of workspace must exclude the same paths.
- `exclude` validation is new, and it is stricter than the `write` path check, because that check accepts `.`, `./x` and backslashes (observed on 2026-12-07: `_validate_workspace_relative_path`, `src/airedale/config/experiment.py:321-331`, accepts `.`, `./x`, `foo\bar` and `a//b`, because `PurePosixPath` gives `.` no parts and keeps `\` as a normal character). The parser removes one leading `./` and one trailing `/`. Then the entry must be a non-empty relative path with `/` as separator, with no empty, `.` or `..` part, and with no backslash and no NUL character. Otherwise it is a `ConfigError`. For example, `./node_modules/` becomes `node_modules`, and `.`, `./`, `a//b`, `a/./b`, `foo\bar` and `/abs` are refused. Thus git pathspecs and the Python prefix match see the same path on Linux, macOS and Windows.
- `[defaults.workdir]` can hold `capture`. A scenario that sets its own `workdir` replaces the default entirely, as today (observed: `src/airedale/config/experiment.py:546-548`).

### Baseline after setup

The kind of workspace comes from the config, not from the disk: **git mode** when `workdir.repo` is set, **files mode** when it is not. The agent can run `git init` in an empty directory, so a check of the disk is not reliable.

**Git mode.** The recorder:

1. records the absolute git directory of the worktree (`git rev-parse --absolute-git-dir`, run in the workspace root with the clean environment of "Git hardening"). Later git commands get it through `GIT_DIR` and `GIT_WORK_TREE`, so an agent that changes the `.git` file of the worktree cannot redirect the capture;
2. copies the real index of the worktree to a temporary file outside the workspace. The copy keeps the file stat data of the checkout, so git hashes only the files that changed;
3. runs `git add -A -- . <exclusions>` with `GIT_INDEX_FILE` set to the copy, then `git write-tree`, with the rules of "Git hardening". The result is the baseline tree id.

The real index, `HEAD` and the files do not change. `git status` shows the setup changes to the agent as uncommitted changes, as today. The new blob and tree objects go into the object store of the cached clone, which is deleted at the end of the matrix (observed: `src/airedale/workdir.py:88-102`). This was observed in a local experiment with git 2.54 on 2026-12-07: after the baseline, `git status --porcelain` still showed ` M a.txt` and `?? setup.txt` from the setup steps, and the later diff did not show them.

**Files mode.** The recorder walks the directory after the setup steps. It records, for each path: the kind (file, symbolic link, other), the size and the `sha256` of each regular file. The map stays in memory. The directory holds only the files of the `write` steps, so the map is small.

### Exclusions

The same exclusion set applies in both modes, at the baseline and at the capture. All entries are workspace-relative path prefixes, compared with no difference between upper and lower case. The default file systems of macOS and Windows ignore letter case, so a rule that depends on case is not safe.

1. `.dd-ai-devx-codex-home` and all below it, always. It holds the copy of `auth.json`.
2. `<root>/<name>` for each staged scenario skill, where `<root>` is `.claude/skills` for the Claude engine and `.codex/skills` for the Codex engine. The engine comes from `runner_engine`. The name comes from the same `_derive_skill_name` that staging uses. Pi stages nothing (observed: `AGENTS.md:648`).
3. Each direct child directory of `.claude/skills` or `.codex/skills` that holds the staged marker `.dd-ai-devx-staged` (observed: `src/airedale/skills.py:21-24, 447`). This covers a staged skill that the name rule does not find.
4. The `exclude` entries of the scenario.
5. In files mode only, each directory named `.git` at any depth. In git mode, git never adds `.git`.

The whole `.claude/skills/` and `.codex/skills/` trees are **not** excluded. A cloned repository can ship its own skills there, and an agent change to them is a real change. Staged skill names cannot be the same as repo skill names, because staging raises on a collision (observed: `src/airedale/skills.py:435-443`). The Claude runner already excludes only the staged names from git (observed: `src/airedale/harness/claude.py:269-273`).

Mechanism:

- **Git mode:** each exclusion is a pathspec `:(exclude,icase,literal)<path>` on `git add`. Thus git never reads an excluded file. The listing is also filtered in Python with the same rule. This was observed in the local experiment of 2026-12-07: `:(exclude,icase,literal).DD-ai-devx-codex-home` kept `.dd-ai-devx-codex-home/auth.json` out, and `:(exclude,icase,literal)we[ir]d` kept out only the directory `we[ir]d`, not `wei` or `wer`.
- **Files mode:** the walk does not go into an excluded directory and does not open an excluded file.
- **Copy guard:** a file outside the excluded paths can be a byte-identical copy of a credential, for example `cp $CODEX_HOME/auth.json leak.json` or a hard link. The capture computes the `sha256` of these known credential files, when they exist: `.dd-ai-devx-codex-home/auth.json` in the workspace, `<operator CODEX_HOME>/auth.json`, and `<operator pi agent dir>/auth.json`. A captured regular file with the same size and the same `sha256` is listed with `text_omitted: "credential_copy"`. It has no patch or content, and its `size`, `sha256` and `binary` are `null` (see the schema notes). The hashes of the credential files are never written to an output, a span, a log or a report. This guard finds only exact copies. It is not a secret scanner.

### Git hardening

Each git command of the baseline and of the capture runs with these rules:

- **Clean environment.** The capture removes every inherited variable whose name starts with `GIT_` (for example `GIT_DIR`, `GIT_INDEX_FILE`, `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`, `GIT_EXTERNAL_DIFF`, `GIT_OBJECT_DIRECTORY`). Then it sets only its own: `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, the configuration overrides below, `GIT_PAGER=cat` and `GIT_TERMINAL_PROMPT=0`. Each command also gets `--no-pager`. Thus an ambient `GIT_DIR` cannot point the baseline to another repository, and an ambient variable cannot add a filter or an external diff. The global and system configuration files still apply, because a setting such as `core.autocrlf` changes how git reads the files of the checkout.
- **Configuration overrides.** They go through `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>` and `GIT_CONFIG_VALUE_<n>`, not through `-c`, because `-c` splits at the first `=` and a driver name can hold `=`. The overrides are `core.fsmonitor=false`, `gc.auto=0` and `advice.addEmbeddedRepo=false`, plus four keys for each filter driver: `filter.<name>.clean`, `filter.<name>.smudge` and `filter.<name>.process` set to empty values, and `filter.<name>.required=false`.
- **Filter driver names.** The capture lists the effective keys with `git config -z --name-only --get-regexp '^filter\.'`, with the clean environment. For each key, `<name>` is the text between the leading `filter.` and the last `.`. The name keeps its letter case and its dots: git lowercases the section and the variable name, but a subsection name is case-sensitive and can hold dots (observed: the key `filter.Ev.il.process` lists as `filter.Ev.il.process`). The list is read again before each `git add`, because the agent can add a driver during the run.
- **Check of the overrides (fail closed).** Before each `git add`, the capture reads the effective value of each overridden key, with the same environment. It continues only when each key has the override value. Otherwise it runs no `git add`, and the capture is `status: "error"`, `reason: "git_unsafe"`. Reason: a wrapper around git can drop environment variables. This was observed on 2026-12-07: the sandbox shim of `git` on the planner machine dropped all `GIT_CONFIG_*` variables, so the planted filter ran. The git binary of the Apple command line tools (git 2.54), called directly, applied the same overrides: the dotted, mixed-case driver `filter.Ev.il.process` did not run with them, and ran without them. A git that does not support `GIT_CONFIG_COUNT` also fails this check.
- **Diff options.** `--no-ext-diff`, `--no-textconv` and `--no-renames` on each diff command.
- **Pathspecs.** `git add -A -- . <exclusions>`: the positive pathspec `.` always comes first, then each exclusion as `:(exclude,icase,literal)<path>`. The command runs in the workspace root. A per-file patch call uses `:(literal)<path>`, so no character of a path is read as a glob.

### Capture and output schema

**Git mode.** The capture runs these steps:

1. It copies the baseline index to a second temporary file, and runs `git add -A --ignore-errors` on it (see "Git hardening").
2. **Listing.** It runs `git diff-index --cached --raw -z <baseline tree>` and reads the output as a stream. Each record gives the status, the old and new modes and the path. The status gives `change`. The mode gives `kind` (`120000` is a symbolic link, `160000` is a git link). The Python exclusion filter and the path check run on each record. The capture keeps the first `max_files` entries in path order and only counts the rest. Thus a large listing cannot use memory or fail the capture.
3. **Facts for each kept regular file.** `size` and `sha256` come from the file in the workspace. The binary rule (see "Limits, binary files and truncation") reads the first 8,000 bytes of the new file, or of the old blob for a deleted file (`git cat-file blob`, which applies filters only with `--filters` or `--textconv`, per the git documentation). The copy guard runs here, before any patch request.
4. **Texts.** In path order, for each kept regular file that is not binary, not a credential copy and not stopped by a read bound, the capture runs **one patch call for that path only** (`git diff-index --cached -p -- ':(literal)<path>'`). It reads at most `max_file_bytes + 1` bytes. When the output is longer, it stops that call, and only that file gets `text_omitted: "too_large"`. All output of a call belongs to its one path, so a type change, which git writes as two `diff --git` blocks for one path, is one patch (observed on 2026-12-07 with git 2.54: a symbolic link replaced by a file gave `deleted file mode 120000`, then `new file mode 100644`, in one call). When git writes `Binary files ... differ`, the entry gets `binary: true` and `text_omitted: "binary"`.

Thus the git status of a path is its `change`, its diff is its `patch`, and untracked files that git does not ignore are `added` entries with a full patch.

**Files mode.** The capture walks the directory again. It does not follow symbolic links. It does not open a path that is not a regular file. It opens a file with `O_NOFOLLOW` and checks with `fstat` that it is a regular file. It compares the result with the baseline map. A file is `modified` when its kind, size or `sha256` is different. For a file above the hash limit (see the schema notes), the size and the modification time are compared instead. Each added or modified text file that fits the limits gets its full `content`. A deleted file has no content.

**Output.** On success, `output["workspace"]` holds this object. The same object goes into the private report of a failed run.

```json
{
  "schema_version": 1,
  "mode": "git",
  "status": "ok",
  "reason": null,
  "truncated": false,
  "total_files": 4,
  "omitted_files": 0,
  "limits": {"max_bytes": 262144, "max_files": 200, "max_file_bytes": 65536, "exclude": []},
  "files": [
    {"path": "assets/logo.png", "change": "added", "kind": "file", "size": 5120, "sha256": "…", "binary": true,
     "text_omitted": "binary"},
    {"path": "leak.json", "change": "added", "kind": "file", "size": null, "sha256": null, "binary": null,
     "text_omitted": "credential_copy"},
    {"path": "old.txt", "change": "deleted", "kind": "file", "size": null, "sha256": null, "binary": false,
     "patch": "diff --git a/old.txt b/old.txt\ndeleted file mode 100644\n…"},
    {"path": "src/app.py", "change": "modified", "kind": "file", "size": 1234, "sha256": "…", "binary": false,
     "patch": "diff --git a/src/app.py b/src/app.py\n…"}
  ]
}
```

- `mode`: `git` or `files`. In files mode, an entry has `content` (the full text) instead of `patch`.
- `status`: `ok`; `partial`; or `error` (no `files`). `reason` is `null` for `ok`. For `partial` it is `unreadable_paths` (git reported an error for some paths with `--ignore-errors`, or the walk could not read a path) or `timeout` (the time limit came during the text step). For `error` it is `baseline_failed`, `git_unsafe`, `git_failed`, `timeout` or `internal_error`. When there is more than one cause, the first one found is used. The reasons are fixed codes. Raw git stderr and raw exception text are never used.
- `change`: `added`, `modified`, `deleted` or `type_changed`. `kind`: `file`, `symlink`, `submodule` (git link) or `other`.
- `size` and `sha256` are set only for a regular file that exists after the run and is not a credential copy. Otherwise they are `null`. `sha256` is also `null` for a file above a fixed 64 MiB hash limit, so that one large file cannot use the capture time.
- `binary` is set for a regular file: from the new content, or from the old content for a deleted file in git mode. It is `null` for a credential copy, for another kind, and for a deleted file in files mode.
- **Credential copy.** An entry with `text_omitted: "credential_copy"` has values only in `path`, `change`, `kind` and `text_omitted`. Its `size`, `sha256` and `binary` are `null`, and no patch call runs for it. Thus no value that comes from the credential goes to the output or the report.
- `text_omitted` is set when an entry has no text. The values are `binary`, `not_utf8`, `too_large`, `budget`, `timeout`, `credential_copy`, `deleted` (files mode) and `not_a_file`. Symbolic links never get text, in both modes. Thus a link target is not followed, and git mode does not differ from files mode.
- `total_files` counts the changed entries after exclusions. `omitted_files` counts the entries that are not in `files`.
- A path that is not valid UTF-8 (Unicode text encoding) is not listed, and is counted in `omitted_files`. A changed text that is not valid `UTF-8` gets `text_omitted: "not_utf8"`. JSON cannot hold raw bytes, and a lossy name can mislead.

**Span metadata.** When capture is on and LLM Observability is enabled, `_task_body` annotates the active experiment span with `metadata.workspace_capture`. On success and on failure, it holds only fixed codes and numbers: `mode`, `status`, `reason`, `truncated`, `total_files`, `omitted_files`, `run_failed`, and, after a failure, `report` (`written`, `not_written` when the file could not be written, or `none` when the capture has no entries). ddtrace adds metadata to the metadata that is already on the span, and does not replace it (observed: `ddtrace/llmobs/_utils.py:801-805` at v4.17.2). This gives one field to filter runs by capture status, whether the run failed or not.

### Limits, binary files and truncation

- **Measure.** `max_bytes` and `max_file_bytes` count the characters of `json.dumps(value, ensure_ascii=True)`. ddtrace measures the event size the same way (`len(safe_json(event))`, with `ensure_ascii=True`; observed: `ddtrace/llmobs/_writer.py:1204-1218`, `ddtrace/llmobs/_utils.py:331-343` at v4.17.2). Experiment spans store the output as a structured value, not as a second JSON string (observed: `ddtrace/llmobs/_llmobs.py:3401-3402, 3536-3546`).
- **Why the limits are small.** ddtrace replaces both input and output of a span event with a "dropped" text when the event reaches 5,000,000 bytes (observed: `ddtrace/internal/evp_proxy/constants.py`, `DEFAULT_EVP_EVENT_SIZE_LIMIT = 5_000_000`; `_truncate_span_event` in `ddtrace/llmobs/_writer.py:1235-1240`). The answer and the tool calls share that event, and tool call results have no limit today (observed: `src/airedale/harness/base.py:108-116`). The default of 262,144 is about 5% of the limit. The evaluators get the output in process, so a dropped span output does not change the score.
- **Binary rule.** A file is binary when its first 8,000 bytes hold a NUL byte. This is the default rule of git (observed: `buffer_is_binary`, `xdiff-interface.c:194-200` in [git v2.43.0](https://github.com/git/git/blob/v2.43.0/xdiff-interface.c)). Both modes use it. In git mode, a file is also binary when its patch call gives `Binary files ... differ` (for example from a `-diff` attribute). A binary file is listed with `size`, `sha256` and `binary: true`, and never gets text.
- **Read bounds.** The encoded length of a text is never smaller than its byte length (JSON escapes only add characters), so these bounds never skip a text that fits:
  - Files mode reads a file for text only when its byte size is at or below `max_file_bytes`.
  - Git mode skips the patch call of an `added` file whose new size is above `max_file_bytes`, and of a `deleted` file whose old blob size is above it, with `text_omitted: "too_large"`. The patch of an added or deleted file holds the whole file, so its size is a lower bound of the patch size.
  - Git mode never skips a `modified` or `type_changed` file because of its size. Its patch can be small even when the file is large: a one-line fix in a 100 KiB file gives a patch of a few hundred bytes. The read cap of `max_file_bytes + 1` bytes on its patch call is the only bound.
- **Fill order.** The capture sorts entries by path (byte order of the `UTF-8` path). Then:
  1. it adds the object without entries;
  2. it adds listing entries without text, up to `max_files`, while the total stays at or below `max_bytes`. The remaining entries go into `omitted_files`;
  3. in path order, it gets each eligible text and adds it when its encoded length is at or below `max_file_bytes` and it fits the remaining budget. A text that does not fit gets `text_omitted: "too_large"` or `"budget"`, and the capture continues with the next file. When the remaining budget cannot hold even an empty text field, the capture stops the text step, and each remaining file gets `text_omitted: "budget"` with no git call.

  Names come before texts, so each listed change has at least its name. Texts are complete or absent, never cut: a cut patch cannot be applied and can mislead a judge about the end of a file. `truncated` is `true` when a limit removed an entry or a text. A large total of patches fills the budget and sets `truncated`; it never makes the capture fail.
- **Capture time.** The whole capture (baseline excluded) has a fixed 60-second limit. When the limit comes during the listing, Airedale stops its git processes and the walk, and the capture is `status: "error"`, `reason: "timeout"`. When the limit comes during the text step, the listing stays, each file without text gets `text_omitted: "timeout"`, and the capture is `status: "partial"`, `reason: "timeout"`. The text step makes one git call for each file, at most `max_files` calls, so it is the step that can be slow on a repository with a large index. The limit is fixed and not a setting: with the file limits, a capture that needs more time is far beyond what the output can hold. The capture time is not part of the run limit (`timeout_seconds`, `--run-timeout`). That limit is for the agent run.

### Success, error, timeout and cancellation paths

| Run outcome | Capture | Where the capture goes | Run result |
|---|---|---|---|
| Success | Yes | `output["workspace"]` and the metadata summary | Same answer, usage and tool calls. A capture failure gives `status: "error"` and never fails the run. |
| Runner error (`Exception`) | Yes | Private report and metadata summary | The same error object is raised again. `experiment_task` makes it safe as today. Row output stays `None`. |
| Timeout (`RunTimeoutError`) | Yes, after the runner has stopped | Private report and metadata summary | The same `RunTimeoutError`, with the same text. `elapsed` is measured before the capture. |
| Cancellation, `KeyboardInterrupt`, `SystemExit` | No | Nothing | The same exception continues. |

- **Why not in the output for a failed run.** To return an output for a failed run, the task must not raise. Then the row has no error, and the summary, the score gate and `--fail-fast` change (observed: `AGENTS.md:692-694`). The span metadata of a failed run must not hold raw text (see Constraints).
- **Private report.** The report is `workspace-run-<time>-<id>.json` (mode `0600`). It is written only when the capture has at least one entry, as the pi report is written only when it has something to say (observed: `AGENTS.md:763`). It is created through `open_private_report`, with the same directory rules as the pi and Claude reports (`$AIREDALE_OUTPUT_DIR`, else `airedale-<uid>` in the system temporary directory). Airedale logs one fixed line with the file path. On Windows, or when the directory is refused, no file is written, and Airedale logs a fixed warning. The capture is then discarded.
- **Why no capture on cancellation.** The matrix discards partial results after an interrupt (observed: `src/airedale/experiment.py:316-318`). A capture would also delay the shutdown by up to 60 seconds, and the cell cleanup grace is 30 seconds (observed: `src/airedale/experiment.py:97`). A cancellation during the capture stops the git processes and continues.
- **Error object.** The capture runs outside any `except` block. Thus no capture exception becomes the `__context__` of the run error, in the same way as in `experiment_task` (observed: `src/airedale/experiment.py:388-399`).
- **Baseline failure.** The run continues, and the capture is `status: "error"`, `reason: "baseline_failed"`. The capture is evidence about the run, and a fault in the evidence collector must not cost a full agent run.

### Workspace retention

Retention of whole workspaces (`--keep-workdirs` or a config key) is **not in scope**. [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36) already proposes `--keep-workdirs` together with `--out DIR`. Retention changes the cleanup contract of `WorkspaceManager`: `aclose()` deletes the whole cache root (observed: `src/airedale/workdir.py:88-102`), so a kept worktree must move out of the cache or stop the cleanup. The bounded capture covers the inspection need of this issue.

## Edge cases and invariants

### Invariants

- No path under an exclusion is listed, read for content, or put into a patch, in both modes. The only exception is the copy guard, which hashes the known `auth.json` files and never writes the hash.
- No value that comes from a credential copy (content, patch, size, `sha256` or binary flag) goes to the output or the report.
- The baseline and the capture do not change `HEAD`, the real index, `info/exclude` or the files of the workspace.
- The capture does not change the run outcome. A success stays a success. A failure raises the same error object with the same text.
- Without capture configuration, the output has the same four keys, and the spans and logs do not change.
- The `json.dumps(workspace, ensure_ascii=True)` length is never above `max_bytes`.
- The size of the patches never makes the capture fail. It only sets `truncated` and `text_omitted`.
- No command from the repository or agent git configuration runs during the capture through the blocked keys (`core.fsmonitor`, filter drivers, external diff, textconv). No `git add` runs when the check of the overrides fails.
- No inherited `GIT_*` variable reaches a git command of the capture.
- No raw git stderr and no raw exception text goes to the output, the metadata or a log. The log lines use fixed text and `exception_summary`.
- The content of a failed run goes only to the private report.

### Edge cases

- **Agent commits, resets or switches branches.** The capture compares the final files with the baseline tree, so committed changes are captured as file changes. The commit history is not captured. A change that the agent puts in `git stash` is not in the files, so it is not captured.
- **Agent changes `.gitignore`.** Git ignore rules are read at the capture. A file that a new rule hides is not captured. The `.gitignore` change itself is captured.
- **Agent breaks the worktree** (deletes the git directory or damages the index copy). Git fails, and the capture is `status: "error"`, `reason: "git_failed"`. The run result does not change.
- **Nested repository.** A nested repository with a commit is one `submodule` entry with no text. A nested repository with no commit makes `git add` report an error for that path. With `--ignore-errors`, git adds the other paths, and the capture is `partial`. This was observed in the local experiment of 2026-12-07 (exit code 1, other paths staged).
- **Type change** (for example a symbolic link replaced by a file). The entry is `type_changed`. Its one patch call returns two `diff --git` blocks, and both go into its `patch`.
- **Large file with a small change.** A `modified` file is never skipped because of its size. A one-line fix in a 100 KiB file gets its patch under the default limits.
- **Mode change only** (for example `chmod +x`). Git mode lists `modified` with a mode-only patch. Files mode does not compare modes, so it does not list the file.
- **FIFO, socket or device file.** Files mode lists it as `kind: "other"` and never opens it. Git mode does not add such files, so it does not list them (observed for a FIFO in the local experiment of 2026-12-07).
- **Repository with a clean filter** (for example Git LFS). The capture turns filters off. A file that the run touches is hashed without its filter, so it can show as `modified` with its raw content. A file that the run does not touch keeps its index entry and does not show.
- **Symbolic link to a credential.** It is never followed. It is listed as `kind: "symlink"` with no text.
- **Hard link or copy of `auth.json`.** The copy guard removes the text.
- **Large generated trees** (for example `node_modules` in files mode). Entries after `max_files` are counted in `omitted_files`. The `exclude` setting removes such trees.
- **Agent processes that continue after the run** (for example a background command). They can change files during the capture. The result can then mix two states, and read errors give `partial`. Pi stops its process group (observed: `AGENTS.md:385-386`). Airedale has no process-group code for Claude or Codex (observed: no `killpg`, `start_new_session` or `terminate` in `src/airedale/harness/claude.py` and `codex.py`), so their tool children can continue (inference).
- **Concurrent runs on one clone.** Each run uses its own index copies and only adds objects to the shared object store, which git does safely (inference). The capture does not take the clone lock, so `--jobs` runs do not wait on each other.

## Alternatives considered

- **Temporary commit as git baseline.** Rejected. The agent would see an extra commit in `git log`, and the setup changes would stop showing as uncommitted changes. A commit also runs the commit hooks and the signing configuration of the repository (for example `commit.gpgSign`).
- **`git stash create` as git baseline.** Rejected. It does not include untracked files, so a file from a `write` step would be missing from the baseline.
- **Diff against `ref`.** Rejected. The setup steps would show as agent changes.
- **Python walk in git mode.** Rejected. It would not apply the git ignore rules, so it would walk build and dependency trees. It would also need its own diff code.
- **A private git repository for files mode.** Rejected. Empty-directory runs do not need git today, and this would add that need. Git ignore rules would also apply to a workspace that has no repository.
- **Capture in span metadata only.** Rejected. The evaluators get only `output_data`, so the future judge input of [DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38) could not read it.
- **An output for failed runs** (catch the error and return a dictionary). Rejected. It changes failure behavior: the row error, the summary, the score gate and `--fail-fast`.
- **Full capture in span metadata for failed runs.** Rejected. It breaks the rule that keeps the raw text of a failed run out of LLM Observability.
- **A local artifact file for every run instead of the output.** Rejected. Local export belongs to [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36), and LLM Observability readers and evaluators need the capture in the output.
- **Exclude all of `.claude/skills/` and `.codex/skills/`.** Rejected. It hides agent changes to skills that the repository ships. The only harness content there is the staged skills, which are excluded by name and by marker.
- **Exclusion through git `info/exclude` only.** Rejected. It has no effect in files mode, and the harness writes it during the run.
- **Glob patterns in `exclude`.** Rejected. Git pathspec globs and Python globs have different rules, so the two modes would exclude different paths.
- **Capture on by default.** Rejected. It changes the output of all scenarios, sends repository content to LLM Observability without a request, and adds git work to every run.
- **Cut texts that are too large.** Rejected. A cut patch cannot be applied and can mislead a judge.
- **One patch call for all paths.** Rejected. A type change gives two `diff --git` blocks for one path, so a split by header gives patches to the wrong files. One large output would also need a cap that fails the whole capture instead of filling the budget.
- **Skip a modified file when its old and new sizes together are above `max_file_bytes`.** Rejected. With the default limit, it skips a one-line fix in each file above 32 KiB. In Airedale itself, six Python modules are above 32 KiB (observed on `025265f`; for example `src/airedale/harness/pi.py` has 105,547 bytes).
- **`--numstat` for the binary flag.** Rejected. It computes the diff of every changed file, also of large files that get no text. One fixed NUL rule, with the git `Binary files ... differ` answer added, costs at most 8,000 bytes of reading for each listed file.
- **`-c` for the configuration overrides.** Rejected. `-c` splits at the first `=`, and a driver name can hold `=`.
- **Overrides without a check.** Rejected. A wrapper around git can drop the override variables, and then the filter runs (observed on the planner machine).
- **The `write` path check for `exclude`.** Rejected. It accepts `.` (the whole workspace), `./x`, `a//b` and backslashes, so git and Python could read the same entry in different ways.
- **Capture time as a setting.** Rejected. It adds a setting with little use, because the file limits already bound the useful result.
- **Capture on cancellation.** Rejected. The results are discarded, and the capture would delay the shutdown.
- **Workspace retention in this change.** Rejected and deferred to [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36), as explained in the retention section.

## Assumptions and risks

### Assumptions

- **The agent CLIs write no other harness files into the workspace.** Observed: the Airedale code writes only the Codex home and the staged skills there (a search for write calls in `src/airedale/harness/*.py` and `src/airedale/skills.py` on `025265f`). Not verified: what Claude Code, the Codex app-server and pi write in `cwd` themselves. Check: one live run for each engine with an empty task and capture on; expect an empty `files` list. If it is false: a new harness path that holds a credential is added to the exclusion list in the same change; any other path stays visible as a change and is documented. This cannot reverse the design.
- **The git of CI and of the users supports `GIT_CONFIG_COUNT`** (git 2.31 and later, per the [2.31.0 release notes](https://github.com/git/git/blob/master/Documentation/RelNotes/2.31.0.adoc)). Observed: git 2.54 on the planner machine. Not verified: the git of `ubuntu-latest` and `windows-latest`. Check: `git --version` in the CI log. If it is false: the check of the overrides fails, and the capture is `status: "error"`, `reason: "git_unsafe"`. No unprotected `git add` runs.
- **ddtrace keeps the same size rule and output handling.** Observed at the pinned `ddtrace==4.17.2` (`pyproject.toml:22`). A ddtrace upgrade must check the size limit and the output path again.

### Risks

- **Agent-planted git configuration runs a command during the capture.** In a writable Codex sandbox ([DataDog/airedale#87](https://github.com/DataDog/airedale/pull/87)), the agent can write in the system temporary directories (observed: the README text of that pull request at `204343e`). The clone cache is in the system temporary directory (observed: `src/airedale/workdir.py:82`), so the agent can write the clone configuration. A command that runs during the capture runs outside that sandbox. Mitigation: the clean environment, the overrides of the known keys that run commands during `add`, `diff-index` and `write-tree`, the check of the overrides before each `git add`, and a time limit that stops the git processes of the capture. Residual risk: a git configuration key that runs a command and that is not known today. On `main`, Codex is read-only (observed: `src/airedale/harness/codex.py:323, 333`). The Claude and pi tools already run as the operator user with no OS sandbox, so the capture gives them no new power.
- **The LLM Observability event is too large.** The capture and large tool call results together can reach 5,000,000 bytes. Then ddtrace drops the span input and output. Mitigation: a 2,000,000 maximum and a 262,144 default. The score does not change, because the evaluators get the output in process.
- **Repository content goes to LLM Observability.** Mitigation: the capture is off by default and is turned on per scenario. The README says that `output.workspace` holds file content.
- **The agent writes a secret into a workspace file.** Only exact copies of the known `auth.json` files are blocked. The answer and the tool call results already carry the same risk. The README states this limit.
- **Capture cost on a large repository.** The text step makes one git call for each listed file, and each call reads the index. Mitigation: the index copy keeps the stat data, so git hashes only changed files; the text step stops when the budget is full; and the 60-second limit keeps the listing and gives `partial`, not a stuck run.
- **Escalation:** none. Each choice stays inside the current trust model and the current opt-in configuration model.

## Success criteria

Each check runs offline in `uv run pytest`, unless the check type says otherwise.

- **Git baseline** [unit test, real git]: a worktree with `write`, `restore` and `remove` steps, then agent edits, additions and deletions. Expect only the agent changes, with patches. Expect no setup change.
- **Agent view** [unit test, real git]: expect the same real index bytes, `HEAD` and `info/exclude` before and after the baseline and the capture. Expect the same `git status --porcelain` after the baseline as without capture.
- **Files mode** [unit test]: an empty workspace with a `write` step, then agent changes. Expect added and modified text files with `content`, `size` and `sha256`; a binary file with `binary: true` and no text; a deleted `write` file as `deleted`.
- **Exclusions** [unit test, both modes]: a Codex home with `auth.json`, staged skill directories (by name and by marker), an `exclude` entry, and a case variant of the Codex home name. Expect none of them in the capture. Expect an agent change to a repository-provided `.claude/skills/<other>` file in the capture.
- **Copy guard** [unit test, both modes]: a copy and a hard link of the Codex home `auth.json` elsewhere. Expect each listed with `text_omitted: "credential_copy"` and with `size`, `sha256` and `binary` set to `null`. Expect neither the credential bytes nor the hex `sha256` of `auth.json` anywhere in the serialized capture, in the output and in the private report.
- **Git hardening** [unit test, real git]: a repository with filter drivers (`clean` and `process`, one with a dotted, mixed-case name such as `Ev.il`), a matching `.gitattributes`, a `core.fsmonitor` command and a `diff.external` command. Expect no marker file from these commands after the capture.
- **Clean environment** [unit test, real git]: the test process sets `GIT_DIR`, `GIT_INDEX_FILE`, `GIT_CONFIG_PARAMETERS` (with a filter) and `GIT_EXTERNAL_DIFF` to wrong or hostile values. Expect the same capture as without them, and no marker file.
- **Override check** [unit test, POSIX]: a `git` wrapper first on `PATH` that removes the `GIT_CONFIG_*` variables. Expect `status: "error"`, `reason: "git_unsafe"`, and no marker file from the planted filter.
- **Patch bounds** [unit test, real git]: a one-line change in a tracked 100 KiB text file under the default limits. Expect its `patch`. A symbolic link replaced by a file, next to a modified file. Expect a `type_changed` entry whose `patch` holds both blocks, and the right patch on the next file. A patch above `max_file_bytes`. Expect only that file with `text_omitted: "too_large"`, and the others with patches.
- **Limits** [unit test]: changes above `max_files`, one text above `max_file_bytes`, and many texts whose total is above `max_bytes` (for example 200 patches of 10 KiB to 64 KiB). Expect `status: "ok"`, correct `omitted_files`, `text_omitted` and `truncated`, whole texts only, and a `json.dumps(..., ensure_ascii=True)` length at or below `max_bytes`, also with non-ASCII text.
- **Capture time** [unit test]: a time limit that comes during the text step. Expect the listing, `status: "partial"`, `reason: "timeout"`, and `text_omitted: "timeout"` on the files without text.
- **Config** [unit test]: `capture = true`, a table, `false` and no key. Expect a `ConfigError` for another type, an unknown key, an out-of-range value, `max_file_bytes` above `max_bytes`, and each of these `exclude` entries: `""`, `.`, `./`, `/abs`, `a/../b`, `a//b`, `a/./b`, `foo\bar` and a NUL character. Expect `./node_modules/` to become `node_modules`. Expect a scenario `workdir` to replace `[defaults.workdir]` with its `capture`.
- **Success path** [integration test, real ddtrace `Experiment.run` through the `run_cell` fixture]: expect `output["workspace"]` in the row. Without capture, expect exactly the four keys of today.
- **Runner error path** [integration test, real ddtrace]: a runner that writes a file and raises. Expect row output `None`, the same error type and text as without capture, a private report with mode `0600` that holds the capture, a metadata summary with numbers and fixed codes only, and a fixed log line.
- **Timeout path** [integration test, real ddtrace]: a runner that writes a file and then blocks. Expect the same `RunTimeoutError` text, a capture after the runner was cancelled, and a private report.
- **Cancellation** [unit test]: an outside cancellation. Expect no capture and the same `CancelledError`.
- **Capture failure** [unit test]: a broken worktree on a successful run. Expect a successful row with `status: "error"`, `reason: "git_failed"`, and no git stderr in the output or the logs.
- **Windows** [CI, `test-windows (py3.13)`]: the suite passes. Expect no private report and a fixed warning. Symbolic-link tests are skipped where links cannot be created.
- **Docs** [review]: the README and `AGENTS.md` describe the `capture` setting, the output schema, the metadata summary, the private report name and the limits of the copy guard.
- **Harness files** [manual live run, one per engine]: an empty task with capture on. Expect an empty `files` list, or only paths that the docs list.
