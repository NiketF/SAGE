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
