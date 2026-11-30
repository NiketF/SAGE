# Testing the SAGE workflow

Launch SAGE normally with `python run_sage.py` from the project folder. Qt is the default desktop app. The main composer is automatic; there is no Task dropdown. Wait for local AI startup to complete when comparing warm response times.

Run the isolated Qt smoke checks with `python -m unittest discover -s tests -p "test_qt*.py"`. These run Qt offscreen and use synthetic records. They do not request administrator access or start a native drive scan.

## Real C-drive acceptance — required before deployment

1. Approve SAGE's normal administrator prompt yourself and scan C:. Let size measurement and indexing finish. The assistant does not bypass Windows security prompts.
2. Select **Assess drive**. Verify that the findings name C:, distinguish live Windows capacity from retained file allocation, show the actual largest direct items and preserve existing cleanup ordering. The explanation must identify uncertainty and avoid guaranteed deletion safety/reclaimed space.
3. Ask a broad question such as “Why might this drive fill up, and what does this scan establish?” It should assess the drive, without inventing historical growth or replacing the question with a document search.
4. Ask about a specific actual folder and its removal/move impact. Verify identity, hierarchy, direct versus nested contents, conditional impact and conclusion. Missing ownership, dependencies or backups remain unknown.

## Conversation and Finder checks

- Ask a general computing question before and after local-folder discussion. It should answer directly without appending earlier scan results; a general follow-up should retain the general explanation.
- Find PDFs, documents, presentations, pictures and videos in a verified mixed folder. Check counts/types against retained scan data; document families include PDF, word processing, spreadsheets, presentations, text and ebooks.
- Check largest-first ordering and numbered results. Click **Show more**: it uses saved filters without another AI call and preserves an unsent draft. Typed pagination remains a normal semantic request.
- Ask about a folder with spaces/case variations, a misspelling, an unknown name and a genuinely shared name. Verify confirmation and numbered choices. Choosing a result resumes the original question.
- Request possible duplicates in an actual folder. Numbered full-path groups must come from the detector; equal size is not proof of equal contents.
- Ask for capacity: it must use the live Windows measurement. Request an unscanned drive: it should ask for that scan, never substitute C:.
- During an answer, press **Stop**, then ask another question. The cancelled request should not become completed conversation history. Manual Selected state must not change automatically.
- After file changes, assessment must require a refresh. With no scan, general knowledge remains available while local requests require a scan.

## Reproducible developer live check

`pythonw scripts/verify_live_workflow.py` is a historical Tk compatibility check. It opens the old view with controlled C: metadata, a temporary index and the real local AI. It drives the composer, Ask, assessment, choice, pagination and Stop controls through the Tk event loop. It performs no file deletion/move operations. Repository test-data helpers must be present.

Results go to `%TEMP%/sage-live-workflow-checks/`. This is a live UI integration check, not an OS-level mouse/keyboard acceptance test or a privileged real C-drive scan. The Windows capture controller timed out in this session, so screenshots/manual visual acceptance were not established.

Performance samples from controlled warm checks: general replies about 4–6 seconds, file retrieval about 10–15 seconds, folder/impact/duplicate explanations about 16–28 seconds, and drive narratives about 24–31 seconds. Verified drive findings appeared before the narrative, around 0.2 seconds in the small fixture. Real full-drive timing must be measured separately. Cold model initialization can add substantial startup time.

These measurements and functional checks do not certify all model prose. Review unasked advice and unsupported certainty before deployment. No CLI query test suite was run in this implementation pass, as requested.

## Built-in semantic search and reported fixes — 2026-11-14

Similarity search prepares automatically after scan metadata is indexed. The first use downloads a local embedding model of about 46 MB; subsequent runs reuse unchanged vectors. Exact searches and general replies do not call the embedding model. sqlite-vec 0.1.6 is declared in pyproject.toml; this checkout also has the isolated .deps fallback for its Python 3.11 installation. The chat model is unchanged.

`pythonw scripts/verify_live_semantic.py` opens the actual GUI with controlled metadata and real local models. Optional case names select only affected checks. It saves JSON transcripts, assertions, model timings and vector proof to a fresh temporary directory. It never deletes/moves the named fixture files or performs a privileged C scan. Native Windows screenshot/mouse acceptance remains pending.

Evidence from this implementation is saved in `C:/workspace/SAGE-semantic-validation-20261114/final-evidence.json`. Topic search, folder restrictions, similarity to a supplied file (excluding itself), saved pagination, exact PDF specificity, image requests with a bare drive letter, broad document families, mixed media, spaced folder names, shared-name local overviews, conditional deletion explanations and local follow-ups were checked through the app. Real vectors numbered 142; a deliberately cached disallowed spreadsheet excerpt was excluded. The refresh-overlap check resumed automatic vector indexing successfully in about 5.5 seconds without chat calls.

Passed checks were retained; later runs targeted failed/affected cases. The evidence combines those runs and does not claim an exhaustive final-version suite. No CLI query/unittest suite was run. Current source syntax and whitespace were checked separately.

Observed warm samples: exact/semantic retrieval about 9–12 seconds, general replies about 6 seconds, overviews about 16–20 seconds, and concise deletion/follow-up replies about 19–24 seconds. Hierarchy facts appeared before prose. These are small controlled-data samples, not full-drive benchmarks or latency guarantees. Complex investigations may take longer.

The C-drive deletion redesign remains deferred. Existing C assessment/policy stays in place. Before release, complete real-drive acceptance, native UI acceptance, large-index resource measurements and broader human review of AI explanation accuracy. Similarity candidates are approximate, not verified semantic matches or deletion-safety evidence.


Approved profile verification: pythonw scripts/verify_live_profile.py config named_target company images_c ambiguous budget_guard. Advice/reference cases include delete_document, advice_memory, numbered_reference, move_source and move_named. Select only failed/affected cases; do not repeatedly run passed cases. The GUI uses labelled controlled scan metadata and real Ollama, with a fresh temporary database/output directory. budget_guard checks input sizing through the GUI event loop without an AI query. Confirm default 4096, full-GPU placement where hardware permits, 8192 fallback for larger fitting input, refusal for oversized input without modifying messages, preserved source/focus and no automatic Selected changes. Latest combined evidence is workspace work/sage-profile-20261115/final-evidence.json. Native visual/mouse and full C-drive acceptance remain separate.
