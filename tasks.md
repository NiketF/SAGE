# SAGE Finder, streaming and waiting display

- [x] Preserve the NLP baseline, Finder filters/counts/paging, scope, conversation target and numbered duplicate choices.
- [x] Stream verified prose incrementally; buffer incomplete paths, metadata, Unicode escapes and rejected claims.
- [x] Show verified Finder results before the accompanying explanation finishes.
- [x] Preserve exact final answer/history text, retries, cancellation and stale-scan controls.
- [x] Rotate real scan facts in the existing status area; keep them out of chat and AI context.
- [x] Use O(1) retained counts/sizes only; label incomplete, skipped and unavailable measurements; suppress stale totals.
- [x] Stop fact rotation on completion/cancellation and cancel panel timers when the widget closes.
- [x] Preserve the existing AI prompts, complete evidence payload, routing, RAG, model settings and dependencies in this pass.
- [x] Pass 381 tests on Python 3.11 and Python 3.15 (359 previous + 22 streaming/status checks).
- [x] Verify real local-model streaming and the real Tk worker/event queue/transcript on Python 3.15.

Warm live samples: ordinary explanation first text 39.2 -> 34.3 s; mixed Finder results 80.0 -> 12.5 s.
Total mixed generation remained about 80 s. Streaming reduces visible waiting; model speed is unchanged.
The native UI check produced 94 progressive updates; facts stayed outside the transcript and final text matched history.
Scanner, native parser, file actions and existing features remain unchanged. No fresh privileged full-drive scan was run.
Existing Tk ThemeChanged teardown warnings remain. Model advice accuracy still requires wider review.
Changes remain uncommitted on new-benchmark. Diagnostics: C:/workspace/SAGE-streaming-validation-20261113/.


## Conversation boundaries follow-up, 2026-11-13 (in progress)

- [x] Shared verified normalization and conservative spelling suggestions; retain all exact duplicate choices.
- [x] Preserve original requests through numbered, corrected-name and full-path clarification replies.
- [x] Ground search scope and retain saved pagination independently of explanation focus/selection.
- [x] Remove automatic skipped-record notices while preserving scanner accounting.
- [x] Add verified target labels and normal-handler choice/Show more buttons; preserve streaming and waiting facts.
- [x] Fix orphaned render timers and consolidate panel teardown.
- [x] Pass 406 tests on Python 3.11 and Python 3.15.
- [ ] Resolve remaining live semantic routing failures; current automated passes do not establish AI accuracy.
- [ ] Obtain the user's decision about a separate intent-only call before changing model call flow.
- [ ] Complete the full end-to-end live matrix and native UI acceptance check after the routing decision.

Live testing used real Ollama with synthetic scan metadata. The compact classifier prototype passed 25/26 initially and 31/36 on a wider, changed test set; it is not installed or accepted as complete. Current implementation remains uncommitted. Full status and traces: C:/workspace/SAGE-routing-validation-20261113/STATUS.md.


## Approved intent split: user-requested stop, 2026-11-13

- [x] Install the separate semantic gate using the existing client/module; no new dependency.
- [x] Reuse tool-specific contracts and preserve the complete planner/explanation context.
- [x] Prevent invalid retrieval plans from becoming unrelated scalar answers.
- [x] Pass 417 automated tests on Python 3.11; installed gate passed 36/36 live classification checks.
- [ ] Resolve remaining live duplicate presentation/detection, unrelated context in a general reply, and one Show more sequence.
- [ ] Rerun final Python 3.15 suite, complete end-to-end matrix, and run the prepared native UI acceptance harness.

Stopped at the user's explicit request: "finish with whatever has been completed. I'll check with the rest". Current source is uncommitted on new-benchmark. Latest authoritative status: C:/workspace/SAGE-routing-validation-20261113/STATUS.md.


## Review and manual-selection update — 2026-11-14

Confirmed findings, ordered by severity:

- [P1] Allow scoped analysis of a newly verified folder — src/sage/services/conversation.py:1557. A previous Finder area rejected scoped read-only tools for an explicitly named folder elsewhere. Fixed by allowing verified folder targets while retaining the saved Finder scope; unrelated areas remain rejected.
- [P2] Preserve meaningful punctuation in normalized identities — src/sage/services/retrieval.py:780. The previous normalization could silently equate env with .env. Queries and candidates now share punctuation-preserving normalization; spaces/case still normalize.
- [P2] Avoid resolving a whole question as a literal name — src/sage/services/conversation.py:861. Ordinary questions triggered unnecessary full metadata name passes before intent planning. The bare-folder shortcut now checks the cached folder index first.

The user's requested UI change is also applied: AI answers no longer populate the Selected chip. Manual selection remains available and backend conversation focus remains independent. Worker event tuple compatibility is preserved.

Verification: 421 Python 3.11 unittest cases passed; targeted boundary/UI tests passed after the final normalization correction. Existing Tk ThemeChanged teardown warnings still occur.

Visible real-AI integration used the actual SageApplication composer, Ask and Show more controls, worker/event loop and renderer with controlled retained metadata and a temporary index. Pagination and unsent-draft preservation passed. The ProgramData response streamed over 72 progressive UI updates; facts remained outside history/transcript. However, the conversation target stayed empty, so the folder-focus assertion failed. Subsequent general-definition and file-impact steps were not reached. The app was closed by its own test teardown.

Measured requests: first page 41.063 s; next page 29.859 s; ProgramData reply 66.984 s, first displayed prose 41.812 s. Metadata lookup <=16 ms; AI routing/planning/generation dominate this run. The first PDF plan selected the broad documents category in a PDF-only fixture, so these counts do not prove exact-type semantic correctness on mixed files.

Residual risks: folder-target retention, broad category vs requested exact format, prior duplicate detection/presentation and general-answer contamination require further live validation. No fresh privileged C-drive assessment or successful OS-level mouse/keyboard acceptance test was completed. The native controller could not capture the restored Tk window reliably. Current Python 3.15 suite was not rerun. Changes remain uncommitted; no model, dependency, scanner or file-operation changes were made in this pass.

Artifacts: review-visible-ui.json and review-visible-ui.py in C:/workspace/SAGE-routing-validation-20261113/.


## Latest verification and hierarchy preference — 2026-11-14

User confirmed: use hierarchy internally and show it when relevant; do not add an always-visible hierarchy or automatically populate Selected.

Additional small changes: keep verified nearby identity evidence salient in the existing explanation planner; promote the existing current-response contract to the generation system prompt; repeat the current question after the unchanged evidence/history payload on the interpreted path; clarify that resolving an explicit explanation target is not a requested Finder search. No new model call, dependency or scanner/file-operation change.

Both Python 3.11 and Python 3.15 full suites passed 422 tests. The final route-example escape correction also compiled with warnings treated as errors under both runtimes. Existing Python 3.11 Tk ThemeChanged teardown warnings persist.

Read the live artifacts rather than treating automated passes as semantic acceptance:
- review-target-plan.json: previously subject=null/conversation; after salience correction, ProgramData resolves to a local overview/assessment.
- review-target-ui.json: folder target retained and Selected stayed empty; general reply still appended E:/Pages scan details; explicit-file impact was misclassified mixed and prefixed with an unrelated empty search. Narrow initial assertions missed the Pages leak.
- review-hierarchy-ui.json: final current-response contract improved the direct/nested distinction, but still added unasked removal advice and overstated deletion restrictions.
- review-final-ui.json: stricter general-answer check failed on ProgramData leakage even after question-recency improvement; later file-impact step was not reached.
- review-context-prototype-ui.json: isolated diagnostic relevant-context selection (not installed) removed the named local-data leakage; same general question took 56.609 s vs 70.937 s in the full-context check. It still appended an unasked no-local-files statement, so this is not complete answer-quality acceptance or a statistical speed claim. All stored engine history/focus remained intact.
- review-final-gate.json: final semantic gate retest, including explicit-file impact, is recorded separately.

Relevant-context selection changes what is sent to AI. Approval has been requested because the user's earlier constraint forbade changing context. Production still sends the full evidence/history. Do not silently install the diagnostic wrapper; it contains a single fixed test question and is solely a comparison harness. A proper implementation would select context using the validated current plan and preserve stored state.

Current residual risks: general-answer local-context leakage, unasked/overstated advice, exact-format versus broad-category selection, prior duplicate detection/presentation, latency. Latest visible general replies remain around 57–71 s. No fresh privileged C-drive scan or successful OS-level acceptance test. Changes remain uncommitted on new-benchmark.


## Approved relevant-context selection installed — 2026-11-14

The user approved relevant-context selection for general-knowledge replies. The previous approval question is resolved.

- A validated conversation plan now uses the current question, explicit quote and up to six consecutive general-history messages. Local scan data, local-chat history and tool catalogues are omitted from this generation prompt.
- Existing general style/command rules are retained. General replies cannot invoke local tools or declare a local target. Illustrative paths in general explanations need not exist in the scan; local-assessment path verification is unchanged.
- Successful general exchanges carry internal history metadata. Stored history retains local exchanges under its existing retention limit; the planner continues to see retained context. Focus, scope, saved Finder search, pagination and manual Selected state remain available for returning to local questions.
- General turns avoid unnecessary local inspection/cleanup enrichment. Existing streaming, UI request/event handling and rotating scan facts remain in place. No new model call, model change or dependency was introduced.

Verification: 427 tests pass on both Python 3.11 and Python 3.15. Existing Python 3.11 Tk ThemeChanged teardown warnings persist. Visible application tests use real local AI, actual composer/Ask controls, worker/events, rendering and temporary controlled scan/index data; they are not privileged real-drive or OS-level mouse/keyboard acceptance.

The general PDF answer and its simpler follow-up no longer included ProgramData, earlier search results or a no-local-files notice; the folder focus stayed ProgramData. The subsequent explicit-file impact question routed as explain and retained the requested file, without an unrelated Finder prefix. General-path and permissions questions are recorded in the broader check.

Important residual: the local file-impact prose still claimed no wider file/system effects despite unverified dependencies. The context change does not establish advice safety, production readiness, exact-format accuracy or duplicate presentation correctness. Larger real-drive assessment remains pending. The earlier generic comparison was a sample, not a performance guarantee; response generation still takes tens of seconds.

Latest app checks:
[
  {
    "question": "general definition after folder explanation",
    "seconds": 43.094,
    "context_mode": "general",
    "status": "model_answer",
    "focus": [
      "E:\\ProgramData"
    ]
  },
  {
    "question": "general follow-up",
    "seconds": 36.282,
    "context_mode": "general",
    "status": "model_answer",
    "focus": [
      "E:\\ProgramData"
    ]
  },
  {
    "question": "specific file impact and conclusion",
    "seconds": 60.828,
    "context_mode": "local",
    "status": "model_answer",
    "focus": [
      "E:\\Work\\letter.docx"
    ]
  },
  {
    "question": "What are file permissions in general? Explain in two sentences.",
    "seconds": 45.094,
    "context_mode": "general",
    "status": "model_answer",
    "focus": [
      "E:\\ProgramData"
    ]
  },
  {
    "question": "What is an absolute file path? Give one clearly fictional Windows example.",
    "seconds": 43.797,
    "context_mode": "general",
    "status": "model_answer",
    "focus": [
      "E:\\ProgramData"
    ]
  }
]

Artifacts: approved-context-ui.json, approved-context-broad-ui.json, verify_approved_context_ui.py, verify_broad_context_ui.py in C:/workspace/SAGE-routing-validation-20261113/. Changes remain uncommitted on new-benchmark.


## Engine-led workflow implementation — 2026-11-14

- Added semantic capability routes for general knowledge, file retrieval, local explanations, duplicates, overall drive assessment and explicit mixed requests. Broad questions retain the existing bounded tool-investigation path.
- General requests skip local planning; answer-only structured generation releases prose without generating redundant intent/subject/scope/purpose fields. An initial string-only experiment returned labels, was rejected, and was replaced before acceptance. No model/dependency/scanner/native parser/file-operation changes.
- Added engine-owned evidence-first drive assessment using existing Windows capacity, hierarchy and cleanup tools. The user can invoke Assess drive; broad drive questions also reach this capability. Wrong-drive, stale-scan and missing-scan requests are rejected without substituting current-drive findings.
- Existing duplicate detection now supplies numbered full-path groups before model prose. Exact-format labels show every intersecting filter rather than hiding suffixes behind a broad category.
- Show more reuses validated saved pagination without an AI call. Conversation focus, manual Selected state and saved search remain independent. General chat works before a scan.
- Added Stop with worker acknowledgement, separate actual backend progress and rotating scan facts. Removed the Task dropdown following user feedback. Preserved the pre-existing `_on_tree_selected` no-op and other unrelated changes.
- Rules: docs/AI_WORKFLOW_RULES.md. Real-drive/manual checks: docs/TESTING_WORKFLOW.md. Reproducible visible GUI check: scripts/verify_live_workflow.py.

Verification used the visible app, real local AI, normal composer/buttons, worker queue and rendered transcript. The 18-case broad live matrix passed, followed by targeted checks for numbered continuation, exact-format labels, stale/missing scans, no-scan general chat, spelling correction preserving the original question, Windows capacity and wrong-drive rejection. Detailed assertions/transcripts/timings are in C:/workspace/SAGE-engine-workflow-20261114/. No CLI query/unittest suite was run as requested; an outdated route-schema assertion was updated by review.

Known limits: controlled scan metadata is not a privileged real C-drive scan; capacity readings were live Windows measurements. Native Windows capture repeatedly timed out, so OS-level/manual visual acceptance remains pending. Cold startup is separate from warm latency. Some local overview replies still add unasked removal advice; generated impact wording needs human review for unsupported certainty. Do not declare full deployment readiness until actual C-drive acceptance and remaining release gates pass. Changes remain uncommitted on new-benchmark. Backup of the four source files before this pass: C:/workspace/SAGE-engine-workflow-20261114/before.zip.


## Reported fixes and built-in semantic search — 2026-11-14

Implemented real local embeddings with sqlite-vec hybrid retrieval over metadata, hierarchy and existing approved text only. Automatic preparation/status replaces the rejected setup option. Chat model, scanner, file operations, manual Selected state and existing C assessment are preserved. Broad C deletion design is deferred.

Fixed typed-count handling, drive-letter scope identity, normalized folder names including trailing question vocabulary, exact-format over-broadening, reference self-matches, saved semantic pagination and repeat-filter clarification. Local responses use a unified validated prose/tool envelope. The independent intent check preserves advice intent and receives bounded referential context. Folder overviews use explicitly approved relevant evidence selection; full history/evidence remains retained. Applied the requested concise ASD-STE100-style writing target and compact hierarchy cards; no query rewrite is needed. Rejected and removed character caps that could cut sentences short. Reviewed and fixed automatic-index restart after overlapping refresh.

Actual GUI/real local-model evidence combines targeted runs in C:/workspace/SAGE-semantic-validation-20261114/final-evidence.json. Passed query checks were not restarted after the user's request; only failed/affected checks continued. Real vectors and approved-text exclusions were verified. No CLI query/unittest suite was run. Final code compiles and git diff whitespace checks passed. Backup before this pass: C:/workspace/SAGE-semantic-validation-20261114/before.zip. The unused trial embedding model was removed; active all-minilm:22m and the existing chat models remain installed.

Limits: controlled metadata is not the actual C drive; native Windows mouse/screenshot acceptance and large-drive indexing/resource checks remain pending. AI prose needs broader human review before release. Do not claim formal ASD certification, guaranteed response times, deletion safety or full deployment readiness. Changes remain uncommitted on new-benchmark; no reset/stash/commit/push was performed.


## Response-speed pass — 2026-11-15

Authorized workflow optimizations implemented and checked through the real app with controlled metadata: compact evidence/tool guide, sparse target/search plans, reused plain-name proof, direct missing-target clarification, exact type/namespace validation, indexed normalized parent lookup and smaller routine generation budgets. Original advice history retained; explicit paths stay on the planner for source/destination roles. No new model/dependencies/runtime context or C assessment changes. No UI character truncation. Fixed duplicate routing metrics and strengthened user-need/backup logic after manual review. No CLI AI-query/unittest suite was run.

Evidence combines targeted runs in the workspace work/sage-speed-20261115/final-evidence.json. Native app window verified; screenshot capture failed (FrameArrived timeout), so native visual/mouse acceptance remains open. Syntax and git whitespace checks completed. Current GPU: GTX 1050 Ti 4 GB; Ollama reported partial GPU placement and roughly three generated tokens/sec. Current controlled examples remain about 12–18 sec for typed search, 31 sec for Config.Msi and 41 sec for advice with prior need. Do not claim overall speed/deployment readiness or compare directly with earlier full-GPU samples.

Those explicit decisions were subsequently approved and implemented; see the 2026-11-16 follow-up. Full history/evidence, scanner, semantic content-reading policy, manual Selected behavior and existing C assessment remain intact. Before moving to C assessment, resolve the runtime/performance decision. All changes remain uncommitted; no reset/stash/commit/push.


## Approved response profile follow-up — 2026-11-16

Retained same-model verified 4096-token preferred context with larger-input 8192 fallback and explicit over-budget refusal. Full retained state is not trimmed for fitting. Added validated local tokenizer dependency/cache; unsupported verification preserves legacy 8K. Intent classification can return a supplied scanned-name reference; name ambiguity and source-role planning remain engine verified. Fixed stale result-number substitution and destination/source confusion found by live checks. Advice retains prior user need; background embedding startup waits for chat warm-up.

Real app/real local-model samples improved to roughly 7–12 seconds for the checked general/search/overview requests and 16–18 seconds for advice. The current 4K runtime fit fully on the test GPU. These are controlled samples, not a guarantee or full C scan. Evidence combines targeted runs in work/sage-profile-20261115/final-evidence.json; rejected early wrong-target false passes remain recorded. No CLI AI-query/unittest tests. Native mouse/visual, full C assessment and broad human advice review remain pending. No reset/stash/commit/push; existing features and C assessment policy retained.


## Removal verdicts and local AI response - 2026-11-27

- [x] Check the named item on the scanned drive. Require a scan of the requested drive first.
- [x] Separate delete access, Windows protection, registered dependencies, and removal impact.
- [x] Show inventory items once and show temporary progress inside the taller assistant composer flow.
- [x] Separate startup, first output, and generation. Keep the chat model resident during the session.
- [x] Check native Windows protection and access read-only. Verify streaming past the initial deadline in a controlled test.
- [x] Verify the Qt composer, model states, and in-reply progress with the installed PySide6 runtime offscreen.
- [ ] Verify live Ollama generation on the main machine. The available server stalled even on a direct generation request.

## Local AI cold start

- [x] Preload once with Ollama's automatic placement and retain the model for the app session.
- [x] Cache a missing tokenizer off the startup path. Keep the existing 8K fallback for that session.
- [x] Record tokenizer verification and model load separately.

## Natural-language drive cleanup

- [x] Use the local model to distinguish assessing one item from reviewing a folder or drive.
- [x] Verify the target against the scan and preserve scope through numbered clarification.
- [x] Show verified desktop apps and eligible cleanup items inside the scanned area. Check registered services, drivers, and managed components.
- [x] Verify missing install locations only when the scan confirms both the app executable and its uninstaller in the same folder.
- [x] Keep Windows and Recycle Bin folders protected from direct removal.

- [x] Offer a read-only folder or contents review if the local model cannot interpret a verified folder request.

- [x] Check cleanup against directory metadata from five local NTFS drives. Explain nested install folders and show program-file examples for unregistered software.
- [x] Allow 180 seconds for cold preload. A local first-output probe took 115 seconds.

## Native Windows acceptance started — 2026-11-28

- [x] Verified E:/Niket/Projects/SAGE is on new/benchmark-27-11 at f439b0c. Eight tracked files already have local modifications; no reset, stash, checkout, commit or patch application performed.
- [x] Preserved existing edits in C:/Users/fulad/.codex/.chatgpt-projects/g-p-6abadb17ba7c819192f5367d3eb7c995/work/sage-windows-20261128/before-local-edits.patch (69,204 bytes; SHA256 D35251B9FB844EC29D9A2263AEA46482ED807E7578102A0FF2551BF5E19046E1). Saved tasks-before.md beside it.
- [x] Verified project virtual environment has Python 3.11 and PySide6 6.12.0. Default system Python lacks PySide6. Local Ollama responds at localhost:11434; initially no models loaded.
- [x] Started .venv/Scripts/python.exe run_sage.py --qt --scan-timings --ai-timings. Startup log confirms both arguments and request for normal UAC elevation. Awaiting user approval; no native scan or response timings measured yet.
- [ ] Obtain sage-cumulative-windows-test.patch. Referenced chat exposes only an old sandbox link, with no accessible attachment; local git object 8116f07 is absent. Cannot verify cumulative changes through that commit.
- [ ] Reconcile patch with preserved local edits. Source inspection identifies a mismatch: REMOVAL_PAGE_SIZE is 16, while requested acceptance is pages of 10. Separate folder-review action also remains unverified. These are source findings, not observed UI defects.
- [ ] Complete real C: scan, live installed-app/protection checks and live Ollama UI acceptance. Measure native scan, click-to-first-visible-answer, click-to-complete, Show more and folder review separately. Check deep Program Files, Program Files (x86), Users and ProgramData; optional app, driver/runtime, personal/synced file, Ollama model folder and target-retaining follow-ups.
- [ ] Record actual outputs, reproduce/fix confirmed defects and retest affected behavior. No deletion or uninstall authorized or performed. Prior Linux/synthetic test counts have not been rerun or claimed as current Windows results.

Current source git diff --check passed. Native app window was not yet exposed while UAC remained pending.

### Windows follow-up

- [x] User approved UAC. SAGE 0.6.0 opened elevated with both timing flags, and the drive picker showed C: Windows.
- [x] The app reached Local AI: Online with live Ollama and qwen3.5:4b. A cold startup sample measured 51.640 s through warmup, 48.453 s for model preload, and 51.687 s through the Qt status update. Evidence: work/sage-windows-20261128/qt-ollama-startup.json in the Codex project workspace.
- [ ] Windows restricts the automation helper's access to the elevated SAGE window. The Scan drive click from the helper had no effect. The UI still showed Ready to scan and a retained index, and the existing scan timing file predates this run. Use the visible Scan drive control with C: Windows selected to start the fresh scan. The live startup log contains no chat replies yet.

### Cumulative patch and first native scan attempt

- [x] Received E:/Downloads/sage-cumulative-windows-test.patch and applied it to an isolated copy of f439b0c. Verified the patch supplies pages of 10 and separate folder-review action wiring in source. The focused deletion-review and removal-inventory suites passed on Windows (35 and 41 tests respectively).
- [x] Checked a three-way application of the existing local edits in a separate clone. Five files conflict: conversation.py, deletion_review.py, driver_protection.py, tool_registry.py and test_removal_inventory.py. known_folders.py, qt_application.py and test_deletion_review.py merge cleanly. Original source edits remain in the original checkout and backup. The isolated app test uses the complete supplied patch on its intended baseline.
- [x] Reached the native scanner on C: using the original checkout. The scan report recorded OSError after obtaining NTFS geometry and before reading bytes or parsing records. The report does not contain a Win32 error code. No successful scan time is available from this attempt.
- [x] Launched the cumulative build with the standard Qt and timing flags. Windows elevation and the ready window were observed. Waiting for the user to initiate the read-only C: retry with Scan drive, since the unelevated automation helper cannot operate that window.
- [x] The isolated build completed live Ollama startup in 53.810 s. All 32 focused MFT unit tests also passed on Windows. Native scan and chat replies remain separate acceptance checks.

### Native C: scanner fix and retest

- [x] Reproduced WinError 50 in ReadFile on the raw C: handle. The probe succeeded in obtaining NTFS geometry and seeking to record 0. ReadFile failed with the current open flags, default flags, and explicit no-buffering flags, each with ordinary and aligned buffers. DeviceIoControl with FSCTL_GET_NTFS_FILE_RECORD returned a valid first record.
- [x] Added a fallback for WinError 50 on the initial raw ReadFile. The fallback obtains NTFS records from Windows, validates their order and length, and uses the existing Python record parser. Optional timing reports now retain the failing API and Win32 error code. Applied the scanner-only fix to the original checkout after verifying a clean application. The cumulative cleanup patch remains in the isolated test copy because of existing conflicts.
- [x] Retested through the actual Qt Scan drive action with native C: data. The scan completed with 981,919 retained records, including 963,875 direct NTFS record reads. The scanner took 123.902 s, Qt reached its first idle state after 126.375 s, and cleanup became ready after 131.187 s. The report recorded 4,329 skipped records. Evidence: work/sage-windows-20261128/native-c-scan-timing.json in the Codex project workspace.
- [x] The 33 MFT-focused tests passed on the original checkout after applying the fix, including the new descending-record regression test. Git diff --check passed.
- [ ] Finish live Assess drive, Show more, separate folder review and the four explanation and follow-up cases. No removal or uninstall was performed.
- [ ] Investigate C: allocation accounting. The live Qt view displayed 106 GB Windows used capacity and 182 GB retained scan allocation after the fallback completed. The older retained view already showed $BadClus at 76.4 GB scan allocation and 0 B file size. Verify sparse and NTFS metadata accounting before interpreting the retained figure as reclaimable space.

## Deletion impact explanations — 2026-11-28

- [x] Answer what could stop working or be lost for verified files, folders and removal follow-ups.
- [x] Explain scoped C: cleanup and whole-drive impact from retained scan evidence and existing protection rules.
- [x] Check the Qt Send and Assess drive flows offscreen with synthetic scan data, capacity and model responses.
- [ ] Verify generated prose with live Ollama and a native Windows C: scan.

## Scoped deletion verdicts — 2026-11-28

- [x] Classify verified review rows as Keep, Needs review, or Removable with conditions, with item-level impacts and supported routes.
- [x] Check mixed vendor installs, driver and service evidence, shared packages, Steam library clues, Windows cleanup, browser caches, model stores and personal data.
- [x] Keep new vendor and launcher advice read-only and distinguish possible duplicates from verified copies.
- [ ] Validate installed-app discovery, Steam library coverage and generated prose with a real Windows scan and live Ollama.

## Plain-language deletion answers — 2026-11-28

- [x] Start with yes or no, explain the consequence, and name the supported action where available.
- [x] Separate emptying a container from removing the folder itself. Preserve the full review behind Show deletion details.
- [x] Verify concise replies and the details action in Qt using a controlled scan and model transport.

## Tree v1 purpose and deletion assessment — 2026-11-28

- [x] Use the actual parent path and file name to explain the role of recognized files in the short deletion reply.
- [x] Compare before and after on 12 controlled C: paths, including deep user and application files, and check the expected guidance against published documentation.
- [x] Check the Qt conversation and Assess drive flows with controlled inputs.
- [ ] Validate live model interpretation and machine-specific Windows dependencies on a native scan.

## Ranked deletion assessment listings — 2026-11-28

- [x] Include recognized deep cleanup routes in ranked drive and scoped assessments.
- [x] Keep candidate rows ranked by measured allocation and show 10 per page with stable numbering.
- [x] Keep the ranked list, protected hardware notes, and folder review independently navigable.
- [x] Check 26 candidates in Qt across 10, 10, and 6 rows using a controlled C: scan.
- [ ] Check native Windows C: scan performance and real installation inventory coverage.

## Ranked assessment performance check — 2026-11-28

- [x] Compare pre-ranking, ranked, and optimized assessment latency on up to 409,003 synthetic retained records.
- [x] Reuse cleanup route locations within a scan while rechecking sizes, protection and stale paths. Use bounded hierarchy examples for scoped cleanup lists.
- [x] Check 370 candidates across 37 pages, stable ordering, stale-scan rejection, and the Qt assessment flow.
- [ ] Measure native NTFS scanning, actual Windows inventory and live Ollama response times.

## Cumulative Windows readiness check — 2026-11-28

- [x] Reproduce and exclude catalog-protected candidates when combining ranked cleanup and uninstall options.
- [x] Reproduce and exclude legacy cleanup suggestions inside or below a junction.
- [x] Run cumulative Qt checks on retained C: data, including the detailed folder view, deep candidates, yes/no impact replies, and pages of ten.
- [x] Run the full Linux-side suite. The two new regression cases pass and the previous failure list is unchanged.
- [ ] Verify UAC, native C: MFT scanning, installed applications, and live Ollama in the actual Windows environment.

- [x] Installed the cumulative patch in the Windows checkout. Preserved the native C: scan fallback and unrelated local Qt edits.
- [x] Verified the installed merge on Windows: 35 deletion review, 41 removal inventory, 33 MFT, and 1 offscreen Qt shutdown test passed. The cleanup suite passed 12 of 13. Its permanent-delete test reproduced the same WinError 5 on f439b0c.

## Qt default and response delivery — 2026-11-28

- [x] Made Qt the default desktop app and removed Tk imports from its startup path. Historical Tk test scripts still use their compatibility view.
- [x] Deliver completed work and the first visible reply text without waiting for the old UI poll. Drain worker events in bounded slices so large bursts yield to the UI. Keep the remaining stream updates batched.
- [x] Verified default startup and signed hard-link selection offscreen. On a synthetic 26-candidate fixture, seven paired runs measured median first assessment results of 172 ms before and 141 ms after, first paging at 78 ms and 16 ms, and folder review at 63 ms and 31 ms. Complete assessment was roughly 188 ms in both builds. Paging and folder review made zero model calls.
- [ ] Measure native scanning, indexing and live Ollama separately when live benchmarking resumes. The offscreen comparison used simulated scan and model inputs.

## Optional software review and personal storage exclusion — 2026-11-30

- Scoped cleanup now distinguishes a service-backed application from recognized Windows, driver, shared component, and catalog protection. Product names used in this review come from retained service paths and executable version metadata. A service with incomplete identity stays protected in the full review. Software advice names the impact and requires a verified registration to offer an uninstall route.
- Cleanup proposals skip known personal storage, redirected Known Folders, OneDrive paths and the Recycle Bin. Downloads installers and archives no longer qualify by extension. The full folder review and explicit path explanations remain available.
- The offscreen Qt replay reconstructed 113,282 records from the retained C: index and used readable Windows registrations and simulated Ollama routing. EA and SafeExamBrowser appeared for software review. WindowsApps and the Windows SYSTEM registry file remained protected. The sampled ZIP had no removal route. Windows service coverage was incomplete.
- Qt cleanup cards now open Installed apps or reveal the item in Explorer. These cards do not execute deletion or uninstall commands.
- 93 focused checks passed. The separate permanent-delete test still hits the existing Windows permission restriction in the sandbox.
- Public release still needs a clean Windows installer and uninstall check, native C: and live local model acceptance, and a decision on release signing and distribution. The space accounting discrepancy, curated reference retrieval, incremental scan refresh, and privilege separation remain open.

### Cleanup quick actions

- Post-scan cache suggestions remain. The Qt review can open Windows Storage settings or Installed apps, and reveal a reported cache or verified software service in Explorer. Service review names the registered executable location. The action reveals the file without launching it.
- The 113,282-record retained C: replay confirmed the EA service link in the rendered Qt transcript. 94 focused tests passed. Exact Installed apps navigation for desktop apps requires an OS-supported app identity and was not assumed from the folder name.

## V1 explanation integration and cross-drive acceptance — 2026-11-30

- [x] Port the concise, evidence-grouped explanation style from fixed-27-11-v1 (eeabd5d) into local purpose and removal explanations. Give examples their actual parent paths. Aim for roughly 70% ASD-STE100 style.
- [x] Separate purpose-only replies from removal advice. Bound the hierarchy walk for broad requests and show purpose alongside recognized items in the C: assessment.
- [x] Apply the verified prior cleanup changes. Secondary-drive recommendations exclude registered services, registered apps and cleanup folders containing executable or installer payloads. Keep C: cache suggestions and optional software review. Assess drive now renders its verified result once without Ollama.
- [x] Pass all 131 focused checks. The mixed Finder/streaming test now uses the current planner response schema. Replay 113,282 retained C: records in Qt and verify the synthetic secondary-drive assessment shows the single eligible 64 MB candidate once.
- [x] Exercise actual bounded filesystem metadata from C:, E:, F: and G: in offscreen Qt, with technical and nontechnical questions. The model-free E:, G: and C: purpose replies took 0.16–0.25 seconds but lacked some wanted details. F: Git timed out on the live model. The live C: Windows Update impact reply was correct and took 101.83 seconds.
- [ ] Retest the separately staged fallback improvements for recognized Windows locations and project manifests, and for exact purpose questions when the routing model stalls. They were prepared after the two verification rounds and were not copied into the live checkout.
- [ ] Diagnose Ollama residency and context reload latency. Verify a stable warm purpose run, including F: Git, before release. A full native NTFS scan needs an elevated Windows session. This validation used selected real paths and the retained C: index.
- [ ] Validate install/uninstall on clean Windows and signing/packaging for the chosen distribution. The wheel smoke attempt could not run with the available offline build dependencies.
- [ ] Earlier roadmap remains open: reconcile attributed versus reclaimable space, verify more managed cleanup routes, add exact app settings links where identity is supported, curate documentation retrieval, expand dependency evidence, and validate privilege separation and incremental scans before release.

## Live transcript follow-up: scope, cleanup review and chat layout — 2026-11-30

- Corrected scope substitution across unrelated and similarly named folders. A verified explicit target overrides an inferred scope. A separately named child stays anchored inside its explicit container. Topic search uses the existing semantic index, with a verified literal scope.
- Updated scoped reviews to show all eligible entries in one response. Each row includes the full path and size, verdict, observed contents, purpose and impact where the evidence supports them. Protected and personal entries stay out of the recommendation list.
- Moved the jump arrow and offline assessment into the chat header. Shift triggers path suggestions, Ctrl+V pastes, and the chat footer has no rotating facts or indexing notice.
- Restored the confirmation action for permanently clearing recognized browser cache contents. Ambiguous cache locations still open for review. Verification used a callback fixture and did not remove live cache files.
- The Qt replay used 114,162 retained C: records and passed the explicit and bare Program Files checks with intentionally wrong model scopes. The split still rendered at 574/822 in offscreen Qt. The next layout correction remains staged for verification.
- 128 checks passed in the wider run. The two affected failures passed in the targeted follow-up. A full native Windows UI run and measured live Ollama accuracy are still pending.

## Pane, folder evidence and local AI recovery — 2026-11-30

- [x] Fix the balanced splitter. Offscreen Qt measured 698 px for each pane, including after the scoped conversation replay on 114,164 C: records.
- [x] Provide Start AI when Ollama is reachable without a loaded model. Show Retry AI after a failed start, retain the reason in the tooltip, and show Ready only when Ollama reports a resident model. Drive assessment remains usable offline.
- [x] Enrich remaining folder entries with registered child installations and bounded executable metadata from retained paths when available. This information explains the contents and does not grant a cleanup or uninstall route.
- [x] Use the detailed Windows and project purpose data in the evidence-only reply, including when the model times out. Keep purpose questions free of removal advice.
- [x] Validate live Ollama with explicit Program Files, bare Program Files and explicit Program Files (x86), with the opposite folder as prior scope. All three stayed in scope. This earlier candidate took 63.3, 45.3 and 16.8 seconds. The final verified fast path handled an explicit Program Files request in 1.50 seconds without Ollama in the retained replay. Other phrasing and semantic searches still use NLP and the local index.
- [x] Pass 134 focused tests. The worker state and retry controls were checked in Qt, and no live cache files were deleted.
- [ ] Remaining release work: additional live intent and semantic search coverage, faster model responses for complex and unqualified requests, a fresh elevated NTFS acceptance pass, clean Windows installer validation and distribution signing. Keep the earlier roadmap for reclaimable-space accuracy, documented app cleanup routes, verified package navigation, curated references and incremental scanning.
