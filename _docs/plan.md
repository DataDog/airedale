# Plan: Windows workspace capture with an NT handle-relative reader

## Execution brief

- **Outcome:** workspace capture works on Windows (local NTFS, build 17763 or later) in files mode and git mode, as the approved design describes. Each design success criterion has a named check below. The plan treats each design decision as closed.
- **Order:** first a throw-away probe of the design premises on `windows-latest`. Then a POSIX-only refactor, then the NT primitives with Linux layout tests, then the NT reader, then the Windows helpers, storage and child processes, then the switch that enables capture, then the documentation. Capture stays refused on Windows until the last code step, so each commit keeps CI green.
- **Riskiest step:** step 5 (NT reader backend). A wrong `ctypes` prototype or layout can crash the test process instead of raising. Step 4 checks each layout on Linux before step 5 makes any call, and step 2 checks the kernel behavior before any reader code exists.
- **Stop rule:** a false design premise stops the work and goes back to the Delivery Lead with the evidence (see "Safe stop and recovery"). The plan does not change a design decision.
- **Design rules that the plan follows closely:** a false premise of the writable mapped view or of 8.3 name uniqueness stops the work and returns to design; operator files need a local disk (`FILE_REMOTE_DEVICE` clear); `stop_child` uses the Job Object, then `taskkill /T /F`, then `kill`.
- **Where the work goes:** the branch of the draft PR `DataDog/airedale#92` (`romain.marcadier/windows-workspace-capture-nt`), one commit for each step from step 3, in `jj`. Only step 2 uses a separate throw-away draft PR.

## Starting conditions

- Assumed: the Adversarial Reviewer finds no blocking objection in the revised design, and Romain approves `_docs/design.md` with `sha256` `9439df2e0cbf0d856d52850ef8f8b6f11a5f1135aff7850437a226121b022afe` before this plan is reviewed (issue thread). This meets design criterion 27. If false: this plan waits, and the Planner updates it to the design that Romain approves.
- Verified: `origin/main` is `ae71a3e` (`git ls-remote origin refs/heads/main`, 2026-12-09). The PR is a draft with head `b710341` and only `_docs/design.md` (`gh pr view 92`).
- Verified: on that head, the `checks (format, lint)` job fails at `uv run ruff format --check .`, because ruff formats the Python block of the earlier `_docs/design.md` (job 148276243485, log line `--> _docs/design.md:95:14`). The revised design file passes `ruff format --check` with ruff 0.17.6 (the version in `uv.lock`) and the repository configuration (checked on 2026-12-09). `test (py3.11)` to `test (py3.14)` and `test-windows (py3.13)` pass (run 48296230771). So a draft PR push runs every job, also `test-windows`.
- Verified: ruff formats Python code blocks in Markdown files (same job log). This plan has no Python code block for that reason.
- Verified: earlier throw-away Windows runs used closed draft PRs: `DataDog/airedale#65`, `DataDog/airedale#66` and `DataDog/airedale#70`.
- Verified: CI jobs (`.github/workflows/ci.yml`): `checks` runs `ruff format --check`, `ruff check --no-fix` and `pyright`; `test` runs `uv run pytest -rs` on Linux, Python 3.11 to 3.14; `test-windows` runs `uv run pytest -rs` on `windows-latest`, Python 3.13 (`:82-100`).
- Verified: code to reuse: `WINDOWS_REQUIRED_NAMES` (`src/airedale/agent_env.py:45`), `WindowsJob` (`src/airedale/windows_job.py`), the strict-test pattern for a Windows-only module (`tests/test_env_launcher_windows.py:20`).
- Assumed: the design premises in its "Assumptions and risks" section hold on `windows-latest`: the five handle-fact queries work with `FILE_READ_ATTRIBUTES`; the case-flag query works and the flag is clear; NTFS refuses a deny-write open while a writable mapped view exists; the listing `FileId` equals `IndexNumber`; `EaSize` holds the reparse tag; a relative open needs no access on the `RootDirectory` handle; the runner can make links, junctions and mount points. Step 2 checks each one. If one is false, "Safe stop and recovery" gives the action.
- Assumed: NTFS refuses a long name that equals an existing 8.3 name in the same directory (design "Assumptions and risks"). Step 2 checks it. If false, the work stops and returns to design.
- Assumed: `windows-latest` has build 17763 or later and Git for Windows 2.32 or later. Step 2 checks the build; the `real_git` fixture (`tests/test_workspace_capture.py`) checks Git in steps 6 and 7.

## Steps

Each command that waits for CI is one blocking call: `gh pr checks <number> --repo DataDog/airedale --watch`. To read a `test-windows` result, take the job link from `gh pr checks <number> --repo DataDog/airedale --json name,link`, then run `gh api repos/DataDog/airedale/actions/jobs/<job-id>/logs --allow-escape-sequences | grep -E "SKIPPED|passed|failed|error"`.

Allowed skip reasons on Windows in `tests/test_workspace_reader.py`, `tests/test_workspace_capture.py`, `tests/test_nt_files.py` and `tests/test_workspace_nt.py`:

- `POSIX only: <feature>; Windows: <test name>`, when a named Windows test checks the same rule;
- `POSIX only: <feature>; Windows: not applicable, <reason>`, only for file mode bits (Git for Windows sets `core.filemode=false`) and for the `O_*` and `dir_fd` capability tests (the NT check is `test_root_scope_refused`);
- `private reports are not written on Windows`, for the report-writing tests of `TestPrivateReport` (out of scope);
- `fsutil cannot set the case flag on this runner`, only for `test_case_flag_set_with_fsutil`;
- the current `sys.platform` reasons `Linux filename semantics required` and `macOS filename semantics required`.

Any other `SKIPPED` line from these modules is a failed check.

1. Prepare the PR branch when `_docs/plan.md` is committed. Targets: `_docs/plan.md` (add), with `_docs/design.md` at the approved revision. Run `uv run ruff format --check .` and `uv run ruff check --no-fix .`. Commit: `docs: add the Windows capture implementation plan`. → expect both commands to pass, because the design file is already formatted and the plan has no Python block.
   Proves: the `checks` job is green before any code changes, so a later format or lint failure comes from real code.

2. Probe the design premises on a throw-away draft PR. Target: a branch from `main` with only `tests/test_nt_probe.py` (raw `ctypes`, `pytestmark` skip unless `os.name == "nt"`, each probe is one test that prints its facts). Title: `DO NOT MERGE: probe of NT file API behavior on windows-latest`. Probe tests:
   - `test_probe_platform`: build 17763 or later from `sys.getwindowsversion().platform_version`; the temporary directory volume is `NTFS`, device type disk, remote flag clear; the runner user is an administrator;
   - `test_probe_handle_facts`: an attribute-only handle (`FILE_READ_ATTRIBUTES`, `SYNCHRONIZE`, `FILE_OPEN_REPARSE_POINT`) on a file, a directory, a junction and a file symbolic link gets `STATUS_SUCCESS` from `FileAttributeTagInformation`, `FileBasicInformation`, `FileStandardInformation`, `FileInternalInformation` and `FileFsVolumeInformation`; a directory handle gets `STATUS_SUCCESS` from `FileCaseSensitiveInformation` with the flag clear;
   - `test_probe_listing_ids_and_tags`: for each child, the listing `FileId` equals the `IndexNumber` of its handle; `EaSize` equals `0xA0000003` for the junction and `0xA000000C` for the symbolic link;
   - `test_probe_relative_open_access`: a child open and a `FILE_CREATE` directory relative to a handle with only `FILE_READ_ATTRIBUTES` and `SYNCHRONIZE` get `STATUS_SUCCESS`;
   - `test_probe_deny_write_sharing`: a data open that shares read and delete gets `STATUS_SHARING_VIOLATION` when a write handle exists, and when a writable view exists after `CreateFileMappingW`, `MapViewOfFile` and the close of the file and mapping handles; a writer that opens the file while the data handle is open gets `PermissionError` with `winerror` 32;
   - `test_probe_short_name_unique`: when the volume makes 8.3 names (`GetShortPathNameW` differs from the long name), a `FILE_CREATE` of a long name equal to the short name of `sensitive_data` gets `STATUS_OBJECT_NAME_COLLISION`;
   - `test_probe_security_descriptor`: a `FILE_CREATE` directory with the self-relative private security descriptor succeeds, and `NtQuerySecurityObject` gives the user owner and the three allow entries;
   - `test_probe_posix_delete_read_only`: a read-only file opened with `DELETE` and `FILE_WRITE_ATTRIBUTES` is deleted with `FileDispositionInformationEx` flags `0x13`, and its name is gone after the close;
   - `test_probe_links_and_mount_point`: `os.symlink` for a file and a directory, `mklink /J`, then `mountvol <dir> <volume of the system drive>` and `mountvol <dir> /D` all succeed;
   - `test_probe_worker_environment`: `sys.executable -I -c "print(1)"` with only the present `WINDOWS_REQUIRED_NAMES` exits with 0.

   Push, run `gh pr checks <number> --repo DataDog/airedale --watch`, read the `test-windows` log, post the run link to the issue, then run `gh pr close <number> --repo DataDog/airedale --delete-branch`. → expect each probe test passed and none skipped.
   Proves: each premise of the design holds on the CI runner before any NT code is written.

3. Refactor the reader behind the platform-neutral interface, POSIX only. Depends on step 1. Targets: `src/airedale/workspace_reader.py` (change: `Meta`, `Directory`, `File`, `Listed` and the methods of the design interface; the current code becomes the POSIX backend with no behavior change); `src/airedale/workspace_capture.py` (change: `FilesCapture._walk`, `GitCapture._read_record`, `codex_fingerprint` and the walk of `CopyGuard.remember_write_target` call only the neutral methods); `tests/test_workspace_reader.py` and `tests/test_workspace_capture.py` (mechanical renames only). Commit: `refactor(capture): read workspaces through a platform-neutral reader`. Run `uv run pytest tests/test_workspace_reader.py tests/test_workspace_capture.py -q`, `uv run ruff format --check . && uv run ruff check --no-fix . && uv run pyright`, `jj diff --git tests/ | grep -E '^[-+] *assert'` and `jj diff --git src/airedale/config/experiment.py`. → expect every test to pass, every changed `assert` line to be a rename of a reader call, and no diff in `src/airedale/config/experiment.py`. Then push and expect `test (py3.11)` to `test (py3.14)` green.
   Proves: design criterion 7 (POSIX tests pass with mechanical changes only, `CAPTURE_REASONS` and `CAPTURE_TEXT_OMISSIONS` unchanged) before any NT code exists.

4. Add the NT primitives with pure parts that Linux tests. Depends on steps 2 and 3. Targets: `src/airedale/nt_files.py` (add: constants, `ctypes` structures, prototypes behind `sys.platform == "win32"`, status classes, listing parser, name rules, security descriptor builder and policy, relative open, query, set, listing and delete helpers); `tests/test_nt_files.py` (add, all platforms); `.github/workflows/ci.yml` (change: a `checks` step `uv run pyright --pythonplatform Windows src/airedale/nt_files.py`). Tests:
   - `test_record_layouts`: `FILE_ID_BOTH_DIR_INFORMATION` has `FileId` at 96 and `FileName` at 104; `FILE_BASIC_INFORMATION` is 40 bytes; `FILE_STANDARD_INFORMATION` is 24 bytes; `FILE_INTERNAL_INFORMATION` and `FILE_ATTRIBUTE_TAG_INFORMATION` are 8 bytes; `VolumeSerialNumber` is at offset 8 of `FILE_FS_VOLUME_INFORMATION`; `UNICODE_STRING`, `OBJECT_ATTRIBUTES` and `IO_STATUS_BLOCK` sizes match `ctypes.sizeof(ctypes.c_void_p)` (design criterion 1);
   - `test_listing_page_parser`, with one case each for: several records, `.` and `..`, a last record with offset 0, an odd name length, a name past `Information`, a next offset past the end, success with `Information` equal to 0 (design criterion 2);
   - `test_status_classes`, one case for each status of the design table and one unknown status that gives the "other" class (design criterion 3);
   - `test_name_rules`: `CON`, `nul.txt`, `COM¹`, `CONIN$`, `a:b`, `a\b`, `x.`, `x ` and a 256-unit name are refused before a backend spy sees a call; `aux_file.c`, ` lead` and an unpaired surrogate pass (design criterion 4);
   - `test_security_descriptor_policy`: the built descriptor passes; an `Everyone` allow entry, a null DACL, another owner, an object entry type and cut bytes are refused (design criterion 5).

   Commit: `feat(capture): add NT file primitives for Windows`. Run `uv run pytest tests/test_nt_files.py -q` and `uv run pyright --pythonplatform Windows src/airedale/nt_files.py`, then push and wait for CI. → expect the tests to pass on macOS and Linux, 0 `pyright` errors on both platforms, and the same tests passed (not skipped) in `test-windows`.
   Proves: design criteria 1 to 5, and the Windows `pyright` part of design criterion 25, before the reader makes any NT call.

5. Add the NT reader backend. Depends on step 4. Capture stays refused on Windows (`capture_supported` does not change). Targets: `src/airedale/workspace_reader.py` (change: NT backend with the root anchor and probe, the four open kinds, listing, identity binding, kinds, case flag, name rules, marker and status mapping of the design); `tests/support/windows_links.py` (add: `make_junction`, `make_symlink`, `mount_volume_at`; each one calls `pytest.fail` when creation fails and `GITHUB_ACTIONS` is `true`); `tests/test_workspace_reader.py` (change: remove the module skip; POSIX-only tests get an allowed skip reason); `tests/test_workspace_nt.py` (add: `pytestmark` skip unless `os.name == "nt"`, reason `Windows NT API required`). Windows checks:
   - `tests/test_workspace_reader.py`: `test_link_before_stat`, `test_link_between_stat_and_open`, `test_directory_between_stat_and_open`, `test_swap_after_open`, `test_moved_in_directory_is_content`, `test_swap_under_load`, `test_root_replaced`, `test_root_removed`, `test_part_with_slash_refused` (the spy watches the NT open helper on Windows), `test_final_link_refused`, `test_hash_and_diff_limits`, `test_one_read_per_file`, `test_binary_prefix_when_text_is_not_retained`, `test_same_size_change_during_read_is_refused` and `test_file_grows_and_shrinks_during_read` run on both platforms, with Windows links from `windows_links`, and give the same results as on POSIX (design criterion 9);
   - `tests/test_workspace_nt.py::test_unreadable_file_with_deny_entry`: a file with a deny entry for the user gives `unreadable` (design criterion 9; Windows check of `test_unreadable_file`);
   - `test_other_volume_not_entered`: a forced volume serial mismatch gives `changed_during_capture` (Windows check of `test_other_device_not_entered`);
   - `test_offline_file_is_other`: a file with the offline attribute gives kind `other` and no bytes (Windows check of `test_fifo_not_read`);
   - `test_root_probe_plain_directory`: a reader opens on a plain temporary directory, each handle-fact query and the case-flag query succeed, and the flag is clear (design criterion 8, reader part);
   - `test_change_during_read_writer_opens`: the writer gets `PermissionError` with `winerror` 32, and the entry has the original bytes; `test_change_during_read_writer_holds_handle` and `test_change_during_read_mapped_view` give `changed_during_capture` (design criterion 12);
   - `test_case_flag_set_with_fsutil` and `test_case_flag_forced`, with cases for a set flag and for `STATUS_NOT_SUPPORTED`, each on a subdirectory and on the root: the subdirectory is refused with `changed_during_capture` and no name in it is opened; the root gives `unsafe_platform` (design criterion 14);
   - `test_short_and_long_names_unique`: a long name equal to the short name of `sensitive_data` in the same directory gets `STATUS_OBJECT_NAME_COLLISION`; on a volume with no 8.3 names, `GetShortPathNameW` gives the long name and the test records it (design criterion 24);
   - `test_root_scope_refused`, with cases for a root query that fails with `STATUS_ACCESS_DENIED` and with `STATUS_INVALID_INFO_CLASS`, a file system name other than `NTFS`, the remote flag and build 17762: each gives `unsafe_platform` with no listing (design criterion 15).

   Commit: `feat(capture): read Windows workspaces with NT handle-relative opens`. Push and wait for CI. → expect every job green, each check above passed with its stated result, and only allowed skip reasons in the `test-windows` log.
   Proves: design criteria 8 (reader part), 9, 12, 14, 15 and 24 on the real Windows API.

6. Port the capture helpers, the private storage and the child processes to Windows. Depends on step 5. Capture stays refused on Windows. Targets in `src/airedale/workspace_capture.py`:
   - `operator_fingerprint`: the NT open and checks of the design section "Operator files on Windows", with device type disk and `FILE_REMOTE_DEVICE` clear;
   - `codex_fingerprint`: `lookup`;
   - `CopyGuard.remember_write_target`: a reparse attribute counts as a link; `target.as_posix()` in both `self.matches(...)` and `self.write_targets.add(...)`;
   - `_inside` (paths on different drives are "not inside") and `refused_storage_roots` (Windows roots);
   - `prepare_private_storage`, `PrivateStorage`, `_private_write`, `PrivateGitDirectory._make_layout` and `_copy_private_index`: the nine opens of the design table, the security descriptor and policy, the time copy, the removal;
   - `PrivateGitDirectory._checked_command`: refuse a reparse attribute; on Windows the private configuration sets `core.longpaths=true` and the snapshot check expects it;
   - `PatchWorker._start`: the environment from a pure helper `patch_worker_environment(environ, *, windows)`;
   - `run_git_process` and `PatchWorker._start`: `WindowsJob.attach(pid, role="workspace capture child")`; `stop_child`: `job.terminate()`; with no job or a failed terminate, `taskkill /PID <pid> /T /F` from `%SystemRoot%\System32\taskkill.exe`, waited at most `CHILD_STOP_LIMIT_SECONDS` and killed if it does not end; then `transport.kill()` if the child still runs; then the same drain and wait, then `job.close()`.

   Other targets: `src/airedale/windows_job.py` (change: `role` keyword, default text unchanged); `tests/support/processes.py` (add: `assert_reaped(pid)` with `os.waitpid` on POSIX and the process exit code on Windows); `tests/support/fake_exe.py` (add: a fake executable from Python code, a shebang file on POSIX and a `.cmd` wrapper on Windows). Checks:
   - `tests/test_workspace_capture.py::TestPatchWorkerEnvironment::test_windows_environment_keeps_required_names`: a fake `os.environ` with secrets and the required names gives only the required names that are present (design criterion 6, environment part, Linux);
   - `test_worker_isolation` expects `env == {}` on POSIX and only required names, with `SYSTEMROOT`, on Windows (design criteria 7 and 20);
   - `TestPrivateGitDirectory`, `TestPatchWorker`, `TestCopyGuardRules` and `TestStorageLocation` (except `test_git_mode_unsafe_storage_no_git_command`, which needs step 7) run on Windows, with `assert_reaped` and `fake_exe`, and pass with their POSIX assertions; `test_stop_child_order` and `test_stop_child_signal_permission_error_still_drains` keep a POSIX skip with the Windows check `test_stop_child_order_windows`;
   - `tests/test_workspace_nt.py::test_git_runner_stop_windows`, with cases for closed stdout, paused stdout, and a grandchild that holds stdout after its parent exits: both processes end within `CHILD_STOP_LIMIT_SECONDS`, and the log has no "did not stop" line (design criterion 20; Windows checks of `TestGitRunnerStop`);
   - `test_private_storage_acl`: the owner is the user SID, and the protected DACL has only the user, `SYSTEM` and `Administrators` (design criterion 19);
   - `test_private_storage_refusals`, with cases for an `airedale` with an `Everyone` allow entry, a junction at `airedale`, and storage inside the temporary directory: each gives `unsafe_storage` and runs no Git command (design criterion 19; Windows checks of `test_airedale_child_bad_mode_refused` and `test_airedale_child_other_owner_refused`);
   - `test_private_storage_removal`: `close()` removes read-only object files and a planted junction (the link only, its target stays), and releases each handle when the removal fails (design criterion 19);
   - `test_operator_fingerprint_crlf`: the fingerprint of an operator file with CRLF line ends equals the fingerprint of the same bytes computed in Python (design criterion 22);
   - `test_git_runner_stop_without_job`: with `WindowsJob.attach` forced to return `None`, a timed-out fake Git that starts a grandchild ends with its grandchild within the stop limits, a spy sees `taskkill` started from `%SystemRoot%\System32`, and the log has no "did not stop" line (design criterion 23);
   - `test_stop_child_taskkill_times_out`: a fake `taskkill` that sleeps is killed after `CHILD_STOP_LIMIT_SECONDS`, and `transport.kill()` then stops the child;
   - `test_operator_link_to_directory` and `test_operator_link_to_remote` (the device query forced to the remote flag) give `guard_incomplete` (Windows checks of `test_operator_fifo_refused_without_blocking`);
   - `test_write_target_posix_path`: a setup file under a subdirectory with bytes equal to a fingerprint gives its `/` path in `write_targets` (design criterion 18, guard part).

   Commit: `feat(capture): port capture storage and child processes to Windows`. Push and wait for CI. → expect every job green, and only allowed skip reasons in the `test-windows` log.
   Proves: design criteria 6 (environment part), 18 (guard part), 19, 20, 22 and 23, and the operator-file local-disk test.

7. Enable workspace capture on Windows. Depends on step 6. Targets: `src/airedale/workspace_capture.py` (change: `capture_supported` returns `reader_supported(os_name)`); `tests/test_workspace_capture.py` (change: remove the `nt` skips of the capture classes; POSIX-only tests get an allowed skip reason; `TestPlatform.test_windows_refused` becomes `test_nt_capability_on_linux`, which expects `capture_supported("nt")` to be `False` off Windows, and `test_nt_capability_on_windows`, which expects `capture_supported()` to be `True` on Windows); `tests/test_workspace_nt.py` (add capture-level tests). Windows checks:
   - the files-mode classes `TestFilesMode`, `TestExclusions`, `TestCopyGuard`, `TestCaptureSwap`, `TestSwapUnderLoad`, `TestRootIdentity`, `TestCaptureTime`, `TestLimits` and `TestCopyGuardRules`; `test_files_mode_swap` expects `changed_during_capture` for the `before_stat` case on Windows (design section "Identity binding"); `test_files_mode_fifo_is_other` has the Windows check `test_offline_file_is_other_in_capture` (design criterion 16);
   - the git-mode classes `TestPrivateGitDirectory`, `TestGitBaseline`, `TestAgentView`, `TestGitCapture`, `TestChangesAndTexts`, `TestGitExclusions`, `TestGitCaptureSwap`, `TestGitCaptureTime`, `TestVerifiedBytes`, `TestConfigurationCheck`, and `test_git_mode_unsafe_storage_no_git_command`, with `fake_exe` for fake Git programs (design criterion 17);
   - `test_links_not_followed`, with cases for files mode and git mode, and for a junction, a directory symbolic link, a file symbolic link and a mount point of the system volume, each with a marker file behind it: kind `symlink`, no bytes, no entry below the link, no marker bytes in the output (design criterion 10);
   - `test_listing_replacement_refused`, with cases for a file and a directory replaced between the listing and the open: `changed_during_capture` and no bytes of the new object (design criterion 11);
   - `test_unsafe_names_refused`: `CON`, `nul.txt`, `COM¹`, `trail.` and `trail ` made with `\\?\` paths give status `partial` with `changed_during_capture`, and the open spy shows no open of these names (design criterion 13);
   - `test_operator_link_in_capture`: an operator `auth.json` that is a link to a directory makes the baseline report `guard_incomplete` (design criterion 16);
   - `test_long_path_git_mode`: a changed file with a path longer than 260 characters is in the output (design criterion 17);
   - `test_write_target_credential_copy`: the setup file of step 6 is hidden as `credential_copy` (design criterion 18, capture part);
   - `test_handle_count_stable`: the process handle count (`GetProcessHandleCount`) is the same before and after 20 files-mode captures of a tree with files, directories, links, refused names and a held write handle (design criterion 21).

   Commit: `feat(capture): enable workspace capture on Windows`. Push and wait for CI. → expect every job green, `test_nt_capability_on_windows` passed, and only allowed skip reasons in the `test-windows` log.
   Proves: design criteria 6 (Linux capability part), 8 (`capture_supported()` part), 10, 11, 13, 16, 17, 18 (capture part) and 21.

8. Document Windows capture. Depends on step 7. Targets: `README.md` (workspace capture section, private reports Windows bullet, Windows support section) and `AGENTS.md` (capture bullet). Commit: `docs: describe workspace capture on Windows`. Run `grep -nE "NTFS|17763|LOCALAPPDATA|not_written|alternate data streams|case-sensitive" README.md AGENTS.md`. → expect a match for each fact of the design section "Documentation", and no text that still says that Windows capture returns `unsafe_platform` for every workspace.
   Proves: design criterion 26.

9. Collect the delivery evidence on the final head. Depends on step 8. Run `gh pr checks 92 --repo DataDog/airedale --watch`, then the `test-windows` log command above. → expect `checks (format, lint)`, `test (py3.11)` to `test (py3.14)` and `test-windows (py3.13)` green on the head commit, and a `test-windows` skip list with only the allowed reasons. Post the run link and the head commit to the issue for the Reviewer, who runs the ABI and handle checklist of design criterion 28 on the PR diff and reports PR readiness for design criterion 29.
   Proves: design criteria 7 and 25 on the head commit, and the CI evidence that design criteria 28 and 29 need.

## Safe stop and recovery

- Probe results (step 2) and their action:
  - writable mapped view not refused, listing `FileId` not equal to `IndexNumber`, or a long name equal to an 8.3 name not refused: stop, and send the probe log to the Delivery Lead to return to design. Reason: an approved criterion or an inference of the design is false.
  - a handle-fact query or the case-flag query fails: stop, and send the class, the status and the build to the Delivery Lead (design "Assumptions and risks").
  - `EaSize` does not hold the tag: continue. In files mode, the NT backend takes the tag of a reparse record from an attribute-only open with `FileAttributeTagInformation` (the design's kind rule allows both sources).
  - a relative open needs access on the `RootDirectory` handle: continue, and add `FILE_TRAVERSE` to the directory handles (design "Assumptions and risks").
  - links, junctions, mount points, the security descriptor create, the POSIX delete or the worker start fail: stop, and send the probe log to the Delivery Lead.
- In steps 3 to 9, a failure that needs another API, class, access mask, share mode, option or output reason than the design states is a design question: stop, and send the failing job log line to the Delivery Lead. Any other failure is fixed in a new commit on the same step.
- A crash of the test process (access violation) is an ABI defect. Reproduce it with `test_record_layouts` and the prototypes of `nt_files.py`. Do not hide it with a broad `except`.
- A POSIX regression after step 3 stops the work until it is fixed. No NT code goes in before the POSIX suites pass.
- Do not enable capture on Windows (step 7) before steps 5 and 6 are green in `test-windows`.
- Recovery: each step from step 3 is one `jj` change. A failed change that is not pushed is abandoned with `jj abandon`. A pushed change is fixed with a new commit. The throw-away probe PR is closed with its branch deleted, also when a probe fails.
