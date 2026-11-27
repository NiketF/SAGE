# SAGE technical reference

Storage Analysis and Guidance Engine. Windows-only desktop application that reads an NTFS Master File Table, keeps a navigable evidence tree, and answers questions about that scan with a local model. Destructive file changes stay on confirmed UI actions. The model never deletes.

This document describes the tree at `864ab09` on branch `fixed-27-11-v1`. That commit sits on `fixed/benchmark-25-11` (`60b77ba`). Runtime version is `sage.__version__ == "0.6.0"`. The setuptools package name is `sage-ntfs` and its declared version in `pyproject.toml` is still `0.3.0`. Those two numbers are not kept in lockstep.

The product README is the operator page. This file is the engineering record: process model, data contracts, control flow, invariants, and every commit from the first prototype through this branch.

## 1. What the program is responsible for

SAGE does four jobs, and it keeps them in separate layers.

1. Read NTFS metadata for one fixed volume without walking the directory tree for the initial census.
2. Turn that census into a parent-child tree with logical size, allocated size, and counts.
3. Answer questions about the retained scan. Paths, measurements, and identities come from the scan or from Windows registration. The local model interprets language and explains evidence. It does not invent delete targets.
4. Perform file operations only after a person confirms an action the engine already described.

A scan is a snapshot. Later deletes are marked on that snapshot. Totals stay the scan's totals until the next scan.

## 2. Process and trust boundary

`run_sage.py` calls `sage.__main__.main`.

Startup writes `sage-startup.log` in the repository root. Each line is a local timestamp, pid, cwd, interpreter, argv, and whether the process is elevated.

On a non-Windows host, startup raises `RuntimeError` and shows a message box when the UI libraries allow it.

On Windows, raw MFT access needs an elevated process. If the process is not an administrator, `platform.windows.admin.relaunch_as_admin` starts an elevated child with `ShellExecute` `runas` and the unelevated parent returns 0. That exit code means the child was launched, not that the UI exited. The elevated child imports the UI. The Tk path logs `UI created`. The Qt path does not log that line. An elevated process cannot be stopped from a non-elevated shell.

Command-line flags are copied into the environment before elevation so they survive UAC. Environment overrides set only in the parent may not.

| Flag | Effect |
| --- | --- |
| `--qt` | PySide6 interface. Absent: Tk interface. |
| `--scan-timings` | `SAGE_SCAN_TIMINGS=1`. Writes `%LOCALAPPDATA%\SAGE\scan-timing-last.json`. |
| `--ai-timings` | `SAGE_AI_TIMINGS=1`. Writes `%LOCALAPPDATA%\SAGE\ai-timing-last.json`. |
| `--mft-parser=auto\|python\|c` | Parser selection. `c` fails closed if the matching extension is missing. `auto` uses the compiled parser when it loads. |
| `--mft-read-ahead=auto\|on\|off` | Sequential read-ahead for the MFT reader. |

There is no cloud AI client and no API key. Chat goes to Ollama at `http://127.0.0.1:11434/api/chat`. The chat model is `qwen3.5:4b`. Embeddings use a second local model, `all-minilm:22m`, and do not replace the chat model.

## 3. Repository map

```text
run_sage.py                  process entry
src/sage/__main__.py         elevation, flags, UI selection
src/sage/config.py           window size, MFT buffer, attribute masks
src/sage/models.py           FileRecord, VolumeInfo, ScanResult
src/sage/platform/windows/
    admin.py                 UAC relaunch
    drives.py                NTFS volume list
    mft.py                   raw \\.\X: $MFT reader
    _mft_fast.c              optional C batch parser
    sizes.py                 allocated-size helpers
    delete_access.py         delete probe, known personal folders, packaged apps
    file_operations.py       copy, move, rename, recycle, permanent delete
    shell_menu.py            native Explorer menu
src/sage/services/
    scanner.py               scan orchestration
    hierarchy.py             parent links, counts, directory sizes
    retrieval.py             ScanEvidence: inspect, resolve, assess_path
    local_database.py        SQLite metadata + FTS5 excerpts
    semantic_search.py       sqlite-vec hybrid retrieval
    local_ai.py              Ollama client, prompts, verification
    conversation.py          DriveAssistant request state machine
    tool_registry.py         read-only tools and Windows assessment
    cleanup.py               rule-matched cleanup suggestions
    removal_inventory.py     registered-install delete inventory
    sensitive_store.py       Windows refusal database
    suggestions.py           scan-backed path completion
    known_folders.py         conventional path descriptions
    profile.py               installed-app and folder profiles
    scan_changes.py          post-scan removal marks
    action_policy.py         what an item may be asked to do
src/sage/ui/
    application.py           Tk shell and SageController
    qt_application.py        Qt shell
    assistant_panel.py       Tk chat, including Left Ctrl suggestions
    tree_panel.py            Tk drive tree
```

Python coordinates everything. The C extension only accelerates MFT record parsing. UI updates stay on the UI thread. Worker results are dropped when they belong to a scan that is no longer current.

## 4. In-memory scan contract

`ScanResult` is the object every later layer reads.

| Field | Meaning |
| --- | --- |
| `volume` | Drive letter, label, filesystem. |
| `records` | `frn -> FileRecord`. One retained MFT record. |
| `children` | `parent_frn -> [child frn, ...]`. |
| `root_frn` | The volume root. `path_for` returns `X:\`. |
| `stats` | Per-directory `(items, files, folders)` after aggregation. |
| `directory_sizes` | Per-directory `(logical, allocated)` after aggregation. |
| `sizes_complete` | False until aggregation finishes. Cleanup rules and some rankings refuse to run before this. |
| `skipped_records` | Records the parser could not accept. |
| `unresolved_frns` | Records whose path cannot be built. `path_for` returns `None` for them and does not invent a path. |
| `scanned_at` | UTC timestamp of the snapshot. |

`FileRecord` keeps the file reference number, parent FRN, name, attribute bitmask, logical size, allocated size, size-error text, a ready flag, and a Unix modification time from `$STANDARD_INFORMATION` (`0` when unknown). `hardlink_to` points an alias at the NTFS file id that owns the bytes. `link_count` greater than 1 means storage is shared. `is_directory` is attribute bit `0x10`.

`path_for` walks parent FRNs and stops on a cycle, a missing record, or an unresolved FRN. It does not call the filesystem.

Attribute bits the rest of the app treats as structural:

| Mask | Meaning in SAGE |
| --- | --- |
| `0x10` | Directory. |
| `0x200` | Sparse file. |
| `0x400` | Reparse point. Not traversed as a normal folder. Not a delete target. |
| `0x20000000` on the reparse tag | Name surrogate (junction or symlink). OneDrive, WOF compression, and dedup do not set this bit. |

Logical size, allocated size, and space a delete will free are three different numbers. Hard-link aliases can show a path whose removal frees nothing. A folder total is attributed allocation, not a recovery guarantee.

## 5. Scan pipeline

The reader opens `\\.\X:` and reads `$MFT` sequentially. Buffer size is 4 MiB (`MFT_BUFFER_SIZE`). There is no `os.walk` fallback. A failed native scan stays visible.

Record parsing uses the compiled batch parser when `SAGE_MFT_PARSER` allows it, otherwise the Python parser. The shipped binaries target CPython 3.11 x64 and CPython 3.15 x64 (`_mft_fast.cp315-win_amd64.pyd`). Another interpreter uses the Python parser unless a matching extension is built. `scripts/C-PARSER.md` and `scripts/build_mft_parser.py` cover that build. `--mft-parser=c` reports a missing or incompatible extension instead of falling back.

The reader understands the NTFS attributes it needs for a census:

| Attribute | Type | Use |
| --- | --- | --- |
| `$STANDARD_INFORMATION` | `0x10` | Times and basic attributes. |
| `$FILE_NAME` | `0x30` | Name and parent. |
| `$DATA` | `0x80` | Logical and allocated size, including compression and sparse flags. |
| `$REPARSE_POINT` | `0xC0` | Link versus ordinary folder. |
| End marker | `0xFFFFFFFF` | Stop the attribute list. |

In-use records are flag `0x0001`. Directory records are flag `0x0002` at the MFT header, distinct from the Win32 directory attribute. Multi-sector update sequences are applied on a 512-byte stride. Records that need an unsupported extra mapping are rejected and counted as skipped, not reported as a complete scan.

After the census, hierarchy code links children, reconciles hard-link names, and computes directory counts and sizes in one pass. `sizes_complete` becomes true only after that pass. Progress is reported every 10,000 MFT records and every 1,000 size-aggregation units. The tree then becomes interactive. Local search indexing and, on `C:`, cleanup preparation continue in the background so they do not block the tree.

A recorded local measurement, not a controlled benchmark, is in the product README: 981,208 records, C: scan completion 7.12 seconds on an i7-7700HQ with 16 GB RAM and a Samsung SSD, against an earlier 36.33 second run on a drive whose contents had changed. Scan timings are not AI latency.

## 6. Evidence, indexes, and models

`ScanEvidence` is the read API over one `ScanResult`. `inspect` resolves one path on the scanned volume and returns kind, sizes, child count, up to six child names, reparse state, hard-link sharing, and `assess_path`. `resolve_name` is an exact case-folded name match across the scan. A partial name is a clarification candidate, not a verified target. `within` is a path-prefix test used for scope.

`assess_path` is a path-role heuristic. It classifies drive roots, NTFS metadata files, user-profile containers, Program Files, Windows, AppData, personal folders, and unknown paths. It does not prove that a file is unused or that deleting it is safe. `known_folders.describe` is a separate conventional-path table. The first full match from the path itself outward to the nearest ancestor wins. A match carries `what`, `advice`, and an explicit limit: ownership, use, dependencies, and deletion eligibility were not checked. An ancestor match sets `inside` to that ancestor and must not be spoken as if the child were the ancestor.

### Local SQLite index

`%LOCALAPPDATA%\SAGE\index.sqlite3`.

Metadata for conversational retrieval, plus an FTS5 index of short excerpts. Excerpt eligibility is an allow-list of text suffixes (`.txt`, `.md`, `.py`, `.js`, `.ts`, `.json`, `.yaml`, `.yml`, `.toml`, `.xml`, `.html`, `.csv`, `.log`), a size bound, and a path-segment denylist (`appdata`, `credentials`, `secrets`, `private`, `token`, `tokens`, `password`, `passwords`, `.ssh`, `.aws`, `.azure`). MFT scanning does not read every file. A missing search hit is not proof of absence. PDF and Office bodies are not extracted.

### Semantic index

Same machine, Ollama embeddings, model `all-minilm:22m`, 384 dimensions, profile id `metadata-approved-text-v2`. Vectors live in a sqlite-vec `vec0` table (`sqlite-vec==0.1.6`) with cosine distance. The embedded text is names, paths, hierarchy, suffix metadata, and only excerpts the FTS policy already approved. Background batches pause while a chat question runs. Exact name lookup does not call the embedding model. A similarity hit does not prove identity or deletion safety. Fingerprints let an unchanged scan reuse vectors.

### Chat model

`qwen3.5:4b` through Ollama. The tokenizer profile in `context_budget.py` accepts only that model. Time limits:

| Constant | Value | Meaning |
| --- | --- | --- |
| `OLLAMA_TIMEOUT_SECONDS` | 30 | Connection or read inactivity. A healthy stream may run longer. |
| `OLLAMA_RESPONSE_TIMEOUT_SECONDS` | 120 | Hard ceiling for one reply. Not a target. |
| `OLLAMA_MODEL_LOAD_TIMEOUT_SECONDS` | 90 | One load wait. |
| `OLLAMA_STARTUP_WAIT_SECONDS` | 190 | Two load waits plus 10 seconds. |
| `MODEL_TARGET_SECONDS` | 15 | Guidance for a short complete answer. Not a cutoff that slices text in the UI. |

The assistant status is Loading, Online, or Offline. Online means Ollama reports the model loaded. Scanning and the tree work while it loads. SAGE can start a local Ollama process. In AI-timing mode it also keeps a separate Ollama server log.

## 7. How a question is answered

`DriveAssistant.ask` in `conversation.py` owns the turn. `SageController` in `ui/application.py` owns request ids, worker threads, and cancellation. Both the Tk and Qt shells use that controller.

The turn, in order:

1. A numeric reply, or a pasted absolute path, can continue a pending disambiguation. The original question is restored. Scope choices clear the chosen path so the name is not searched again inside the chosen folder. Clarification rows are ordered folder-or-drive first, then fewer backslashes, then shorter path.
2. A removal question that already contains exactly one verified path, and no other name token, becomes a direct removal plan. The model is not asked to reinterpret it. Impact questions ("what would deleting this affect", lose, break, consequence) are not removal inventories.
3. Otherwise one structured interpretation call extracts goal, subject, scope, and filters. The engine then checks every path and measurement against the scan. An unverified path, a missing `goal`, or an exhausted scripted test response is rejected rather than shown as an answer.
4. If the subject name matches more than one folder, the user gets a numbered list of full paths. Choosing a number continues the original question. A removal choice inventories that folder instead of searching the name again inside it.
5. Retrieval, explanation, drive assessment, duplicate listing, and cleanup listing are separate routes. Facts and retrieval render engine results. Explanations describe verified hierarchy. Advice states conditions. The model cannot turn an arbitrary path into a delete button.
6. General conversation uses the current question, its quote, and a short recent general history. Scan facts stay out of that history. A fallback failure is written to `%LOCALAPPDATA%\SAGE\assistant-last-error.json` and is not taught back to the model as a successful answer.

History retained for the planner is capped at eight messages. Stop cancels the active reply and waits for the worker to acknowledge before another question starts. Embedding work yields to the foreground question.

`tool_registry.py` is the only way the model sees the scan: inspect, search, largest, cleanup candidates, installed-app evidence, and a Windows assessment built from known location plus registration. Tools are read-only.

## 8. Two different delete offers

These must not be collapsed into one list.

### Cleanup rules

`cleanup.py`. A path is offered only when a compiled rule matches the drive-relative path, the scan sizes are complete, and allocated size is at least 20 MiB. Cap is 12 suggestions. Nested matches are dropped. Rules cover the Recycle Bin, previous Windows installs, Windows Update download cache, Delivery Optimization, temp, crash dumps, a small set of browser and developer caches, a top-level `node_modules` beside `package.json`, and installer-like files directly in Downloads. A rule match is a location to review. It is not proof the contents are regenerable. Most of these actions delete contents only. `windows.old` and a qualifying `node_modules` delete the folder. The Recycle Bin action empties the bin.

Buttons from this list are re-checked against the current cleanup list at click time.

### Removal inventory

`removal_inventory.py`. Runs only when the question asks what can be deleted, removed, uninstalled, or erased, including a direct "delete this". It does not run for impact questions.

Candidates come from three Windows-backed sources, not from the model:

| Source | What it contributes |
| --- | --- |
| `profile.installed_apps` | Classic uninstall registrations. `system_component` and `no_remove` are policy refusals. A child or update registration is skipped unless it is itself a policy refusal. |
| `delete_access.package_roots` | Packaged apps from `HKCU\...\AppModel\Repository\Packages`, using `PackageRootFolder` and `DisplayName`. Display names that start with `@` fall back to the folder name. |
| Direct children with `AppxManifest.xml` | A package folder the registry walk did not have to return. The manifest is `lstat`'d. A reparse point on that file is ignored. |

A candidate is dropped when it is outside the asked folder, is a reparse point, is a hard-link alias whose allocation is counted elsewhere, or is a drive root. Nested registrations keep the outermost folder. Vendor folders are not offered. The registered child is. If the asked path itself is a non-policy registration, only that path is offered. If the asked path itself is a policy registration, it is recorded as refused and is not offered. Removable registrations inside it can still be offered.

Each remaining candidate is probed, up to 48 probes and 12 buttons. The probe opens the path with `DELETE` access, share read/write/delete, `OPEN_EXISTING`, and `FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT`, then closes the handle. It does not delete. Win32 errors 5, 32, and 33 are refusals (access denied, sharing violation, lock violation). `SfcIsFileProtected` is a Windows Resource Protection refusal. Any other open error is not recorded as a refusal. A successful probe forgets an older sensitive row for that path.

Cleanup-rule hits inside the same folder are merged when they do not nest with an offered install and the probe succeeds.

Personal folders come from `SHGetKnownFolderPath` for Desktop, Documents, Downloads, Pictures, Music, and Videos. A missing folder (this machine's Pictures GUID can return `0x80070002`) is skipped. Personal files are not offered. A registered install inside a personal folder can be offered. The reply says the personal files stay.

The reply is specific to the path:

| Situation | What the answer says |
| --- | --- |
| The path itself may be deleted | Yes, then the item and the Windows-allowed reason. |
| Registered items inside it may be deleted | The container itself is not deleted. |
| Nothing is registered and nothing was refused | No uninstall record exists, so deleting the folder would remove its contents without an uninstall. Largest direct children are listed and marked not offered. |
| Windows refused the path | The refusal reason, owner when known, and the sensitive-database note. |
| Known location | The conventional description for that path. A child does not inherit the ancestor's instruction. |
| File | An ordinary file is not an uninstall target. |
| Empty folder | The scan shows no direct items, and there is still no registration. |
| Drive root | The drive is not deleted. |
| Sizes not finished | Cleanup locations were not checked. |
| More than 200 direct children | Only the 200 largest were checked for a package manifest. Registered programs were still matched by their recorded location. |
| Shared storage | Deleting this path may free no space. |
| Link | SAGE does not delete through a reparse point. Stated before the inventory. |
| Removed since the scan | Refresh before reviewing it again. |

Clicking a `delete_allowed` button calls `confirm_removable`, which runs the inventory again for that path. A miss tells the user Windows refused or the registration is gone. Permanent delete then records failures back into the sensitive store, capped by the caller's list.

### Sensitive-item database

`%LOCALAPPDATA%\SAGE\sensitive.sqlite3`. This is not the scan index.

Table `sensitive_items`: `path_key` (normcase primary key), `path`, `name`, `reason`, `source`, `owner`, `attributes`, `win_error`, `metadata_json`, `recorded_at`. WAL mode. A drive root is never inserted. A recorded parent does not hide children. Sources in use: `access_denied`, `sharing`, `delete_rejected`, `wrp`, `install_policy`.

## 9. Path suggestions

`suggestions.py`. Used by both composers. Suggestions are scan-backed. No folder name is hard-coded.

They appear only while Left Ctrl is held and the composer is in completion mode. Ordinary typing does not open the list. Right Ctrl keeps copy, paste, and undo.

Qt on Windows delivers both Ctrl keys as virtual key `0x11` (`VK_CONTROL`). The side is `nativeModifiers` bit `0x2` (`ControlLeft`). Right is `0x20`. Comparing `nativeVirtualKey()` to `0xA2` (`VK_LCONTROL`) never matches Qt 6.12, so an earlier build could not insert letters while Left Ctrl was held: Qt treats Ctrl+letter as a shortcut and inserts no visible character. The composer now reads the `ControlLeft` bit, and also accepts virtual key `0xA2` if a keyboard reports it. It inserts the plain character itself. Alt and Meta do not take that path, so AltGr is not double-inserted.

The fragment is the caret token (the longest of the last one to four tokens that matches) or a trailing path. Trailing punctuation stays outside the replacement, so `Users?` can still match. A message that is only one to four digits is a choice reply and produces no suggestions.

Ranking: exact name, then prefix, then contains (only when the fragment is at least 3 characters, and only on shallow names). Shallow means at most three backslashes. Shallower paths win. Directories beat files. Larger allocated size breaks ties. Cap is 8. Hard-link aliases, reparse points, removed paths, and the drive root as a name match are skipped. The index is built once per `ScanResult` on a daemon thread at scan finish. Scans of 8,000 records or fewer build during the first suggestion call. `ScanResult` is a slots dataclass, so the cache is a list of the last two results rather than a weak-key dictionary.

Accepting a suggestion replaces only the fragment with the full path. If that path is the only verified target of a removal question, the inventory runs and the model is not called. Extra name tokens that are not grammatical stopwords keep the model in charge. If the user never accepts a suggestion, the numbered disambiguation list is unchanged.

Tk detects Left Ctrl with the `Control_L` keysym. That is a different stack from Qt and is not the Qt virtual-key bug.

## 10. Interfaces

Both shells share `SageController`, the scan, the assistant, and the file operations.

Tk is the default. `SageApplication` is the main loop. The tree batches 500 rows. Window size is 1440×860, minimum 1050×650. The tree's right-click menu includes Ask SAGE, Open, Show in Explorer, Properties, Copy, Move, Rename, and Recycle Bin, plus More Windows options for the real Explorer menu. Drive roots are restricted. Copy, cut, and paste shortcuts are on the tree, not on the question box.

Qt is `python run_sage.py --qt` and needs `PySide6-Essentials>=6.12,<7`. The question box is a `QTextEdit`. The suggestion popup is a no-focus child placed above the composer. Arrow keys arm a row. Enter or Tab accepts only an armed row. Plain Enter submits. Escape hides the list. Focus loss hides it after 180 ms so a click can land. Tree shortcuts use `WidgetWithChildrenShortcut` on the tree only, so they do not steal Ctrl from the question box.

After a delete, affected paths are marked on the current tree and a change count is shown. Measurements still describe the scan. A new scan replaces the snapshot.

## 11. File operations

`file_operations.py` implements copy, move, rename, Recycle Bin, and permanent delete. Permanent delete refuses a drive root, a relative path, and a path containing NUL. Symlinks and junctions are removed and not followed. Files in use are skipped. `delete_permanently` returns the failure count and, when the caller passes a list, appends `(path, winerror)` for each failure so the sensitive store can record it.

Cleanup buttons and `delete_allowed` buttons both skip the Recycle Bin after confirmation. Tree recycle is a different action. A suggestion whose path was changed after the scan is refused until refresh.

## 12. Local files

| Path | Contents |
| --- | --- |
| `%LOCALAPPDATA%\SAGE\index.sqlite3` | Scan metadata, FTS excerpts, semantic documents. |
| `%LOCALAPPDATA%\SAGE\sensitive.sqlite3` | Paths Windows did not allow SAGE to delete. |
| `%LOCALAPPDATA%\SAGE\scan-timing-last.json` | Last `--scan-timings` report. |
| `%LOCALAPPDATA%\SAGE\ai-timing-last.json` | Last `--ai-timings` report. |
| `%LOCALAPPDATA%\SAGE\assistant-last-error.json` | Last rejected or failed answer, not shown as a chat success. |
| `<repo>\sage-startup.log` | Elevation and startup trace. Append-only. |

## 13. Checks

From the repository root:

```powershell
$env:PYTHONPATH = 'src;tests'
python -B -m unittest discover -s tests
```

Suites that lock the current removal and suggestion behavior:

| Suite | What it holds |
| --- | --- |
| `tests.test_removal_inventory` | Registration, policy refusal, personal files, nested installs, choice continuation, typed path, and the per-situation reply. |
| `tests.test_suggestions` | Ranking, path fragments, replacement, hard links, reparse points, removed paths. |
| `tests.test_cleanup` | Rule matches and the 20 MiB floor. |
| `tests.test_mft_fast`, `tests.test_mft_parser` | Parser behavior. The compiled tests need the matching extension. |
| `tests.test_drive_conversation`, `tests.test_conversational_intents` | Routing that does not depend on a live model. |

Live checks are separate scripts: `scripts/verify_live_workflow.py`, `verify_live_speed.py`, `verify_live_semantic.py`, `verify_live_profile.py`. A unit test with a synthetic `E:` volume does not validate a real `C:` scan. `docs/TESTING_WORKFLOW.md`, `docs/AI_WORKFLOW_RULES.md`, `docs/RESPONSE_PERFORMANCE.md`, and `scripts/SCAN-TIMING.md` are the older procedure notes. Where they disagree with this file about removal inventory or Left Ctrl suggestions, this file describes the code at `864ab09`.

## 14. Invariants

These are the rules a later change has to preserve.

- The model does not choose delete targets. Buttons come from cleanup rules or from a Windows registration plus a successful delete probe.
- A drive root is never a delete target and never a sensitive-store row.
- Reparse points are not walked as folders and are not deleted through.
- Hard-link aliases are not offered as if their bytes were unique.
- A recorded sensitive parent does not condemn its children.
- Personal known folders are not bulk-deleted. A registered install inside one can be.
- Name resolution is exact. Partial input is a suggestion or a clarification, not a silent match.
- A removal question with one verified path does not get a second model interpretation that can talk the user out of the inventory.
- Choosing a numbered path continues the original question. It does not search that name again inside the chosen folder.
- Suggestions do not appear on ordinary keystrokes. Left Ctrl is detected by side, not by the generic Control virtual key.
- Accepting a suggestion replaces the fragment only.
- Stale worker results cannot replace a newer scan.
- Skipped MFT records are counted. They are not filled in.

## 15. Change timeline

Dates are the commit dates. Subjects are the commit subjects. The note is the capability that line of work put into the tree, as the current code and the commit subjects support it. Merge commits are listed because they are part of the history. They do not each add a new subsystem.

### 2026-09-30 — prototype

| Commit | Subject | What it established |
| --- | --- | --- |
| `d2b9c53` | Initial SAGE proptotype | First repository snapshot of the storage explorer. |

### 2026-10-02 to 2026-10-12 — scan, local assistant, cleanup buttons

| Commit | Subject | What it established |
| --- | --- | --- |
| `edf29e8` | Update Working NTFS scanning and Local AI assistant | A working MFT scan plus a local assistant, replacing the prototype stub. |
| `a5d304e` | Improve AI clarification, scoped cleanup guidance, and file protection | Clarification when a name is ambiguous, cleanup scoped to the asked area, and protection of paths that must not be bulk-deleted. |
| `b96fff4` | Speed up NTFS scans and add cleanup suggestions with chat delete buttons | Faster census, rule-based cleanup suggestions, and confirmed delete buttons in chat. |
| `fa9bdd0` | Office-style UI, fix quote Clear button, safer node_modules rule, consistent AI cleanup answers | Denser UI, quote clearing, `node_modules` limited to a project next to `package.json`, cleanup answers kept consistent with the rules. |
| `b585036` | Update SAGE AI context and cleanup suggestions | Tighter evidence passed to the model and updated cleanup categories. |
| `6e80b97` | Merge updates into main | Integration onto `main`. |
| `4c13ee4` | Integrate SAGE updates and restore assistant features | Restored assistant behavior that the merge had to keep. |
| `1879fb6` | Fix f-string syntax error for Python <3.12 and improve style robustness | Source runs on the supported interpreters below 3.12. The current floor is 3.11. |
| `0febe03` | Updated GUI and Response Quality | UI and answer-quality pass. |

### 2026-10-15 to 2026-10-22 — evidence instead of free-form answers

| Commit | Subject | What it established |
| --- | --- | --- |
| `6b71f14` | Ground assistant answers in folder profiles and keep-or-move verdicts | Answers tied to folder profiles, with an explicit keep-or-move conclusion instead of an unbounded paragraph. |
| `96e22a7` | Updated AI architechture and GUI | Assistant architecture and UI revision. |
| `615c927` | Merge kratwish into main using incoming versions | Branch integration, incoming versions kept. |
| `6b4db63` | Initial plan | Planning checkpoint. |
| `f375939` | Add local conversational index and validated retrieval tools | SQLite index and tools that return scan evidence the model must use, rather than paths the model invents. |
| `450592a` | Changed conversation AI layer | Conversation layer rewritten around that evidence. |
| `557386e` | Updated AI Layer with better reesponses | Response-quality follow-up on the new layer. |
| `e25b21b` | Updated Version | Version bump recorded in history. Runtime is now `0.6.0`. The package metadata was not brought to the same number. |
| `ce65af2` | Add SAGE improvements and tests | Broader tests around the assistant and scan. |
| `151f31c` | Improve scan accounting and AI conversation reliability | Size accounting and fewer conversational failures. Hard-link and unresolved-path behavior in the current `ScanResult` comes from this line of work. |

### 2026-10-27 to 2026-10-29 — parser speed, public README, deletion tracking

| Commit | Subject | What it established |
| --- | --- | --- |
| `8f49083` | Speed up MFT parsing and folder aggregation | Combined count and size aggregation. |
| `1d3a49d` | Reduce MFT parsing overhead and buffer copies | Fewer allocations and copies in the parser. The product README records the later 7.12 second measurement against this work. |
| `2c2cea5` | Revise README content and formatting | Public README rewritten as an operator document. |
| `74bf2ee` | Add files via upload | Asset upload. |
| `87a9537` | Add banner image and remove hero image from README | `SAGE_Banner.jpeg` becomes the README banner. |
| `3aed49d` | Improve scan speed and support Python 3.15 | CPython 3.15 x64 parser binary and another speed pass. |
| `6c923f3` | Merge branch `feature/fast-scan` | Fast-scan work onto the main line. |
| `cda6333` | Refactor README and update Ollama requirements | README and the `qwen3.5:4b` requirement aligned. |
| `9eb40b8` | Add Deletion tracking and compact file context menu | Post-scan change marks and a shorter tree menu. `scan_changes.py` is the current form of the tracking. |
| `5626e4b` | Merge branch `feature/delete` | Deletion tracking onto the main line. |

### 2026-11-05 to 2026-11-09 — startup, language, README

| Commit | Subject | What it established |
| --- | --- | --- |
| `7850799` | Fix SAGE regressions and improve local AI startup | Startup wait, and regressions from the October assistant work. |
| `6c77a4d` | Added NLP in SAGE | Natural-language interpretation in front of the evidence tools. |
| `ecea2bd` | Revise README for clarity and detail | Current shape of the public README: scan, explore, ask, review, measurements, boundaries. |

### 2026-11-25 to 2026-11-26 — semantic search and the Qt shell

| Commit | Subject | What it established |
| --- | --- | --- |
| `52d2ad4` | New benchmark with Semantic Search, and Response fixes | `all-minilm:22m` embeddings, sqlite-vec, hybrid retrieval, and response fixes. GPU use for the local models is an Ollama runtime choice. SAGE still talks only to `127.0.0.1:11434`. |
| `7efac8f` | Merge branch `new-benchmark` | Semantic-search branch merged. The commit message records the intent to run inference on GPU rather than a split. |
| `b6f63c6` | Fixed Responses | Follow-up on answer correctness after that merge. |
| `60b77ba` | Add Qt UI prototype and live verification updates | `qt_application.py`, `--qt`, and the live verification scripts. Tk remains the default. This is the tip of `fixed/benchmark-25-11`. |

### 2026-11-27 — this branch

| Commit | Subject | What it established |
| --- | --- | --- |
| `864ab09` | Offer registered deletions and explain why other paths are refused. | `fixed-27-11-v1`. Removal inventory, the sensitive-item database, delete-probe and packaged-app lookup, choice continuation into an inventory, scan-backed suggestions gated on Left Ctrl, and replies that state the specific reason a path is or is not offered. |

The work inside `864ab09` landed as one commit. The sequence inside that commit, which matters if you bisect behavior rather than git history, was:

1. Registered installations and packages that Windows allows to delete become `delete_allowed` buttons. Refusals and system components go to `sensitive.sqlite3`. Personal files, links, drive roots, and unregistered folders are not offered.
2. Choosing a numbered folder, or pasting one verified path, continues a removal question into that inventory. The name is not resolved a second time inside the chosen folder. A different subject in the same question is not replaced by the chosen container.
3. Path suggestions are built from the scan for any question, ranked by exact name, prefix, then contains, and replace only the typed fragment.
4. The suggestion list was then limited to Left Ctrl, because showing it on every keystroke obscured ordinary typing. Qt's generic Control virtual key hid the left key. Detection uses the `ControlLeft` modifier bit, and the composer inserts the character Qt would otherwise swallow.
5. An empty inventory no longer repeats a policy paragraph. The reply names the path's kind, size, known location or containing location, the missing registration or the Windows refusal, and the largest contents that were not offered.

## 16. How to run this tree

```powershell
python -B .\run_sage.py
python -B .\run_sage.py --qt
python -B .\run_sage.py --scan-timings --mft-parser=c
```

Approve the elevation prompt. Close older SAGE windows before judging a new build. An elevated process keeps the code it imported at start. Select a drive and scan. Suggestions need a finished scan in that window. Removal answers need the same scan. Ollama must be installed and `ollama pull qwen3.5:4b` completed before conversational answers. Semantic search additionally needs `all-minilm:22m`, which SAGE requests from the local Ollama when indexing starts.

Qt dependencies:

```powershell
python -m pip install "PySide6-Essentials>=6.12,<7"
```

Declared runtime dependencies are `sqlite-vec==0.1.6` and `tokenizers==0.22.1`. Python requirement is `>=3.11`. The interpreters with a shipped parser binary are 3.11 x64 and 3.15 x64.
