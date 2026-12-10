# SAGE release readiness

Status: development preview. Do not publish an installer until the acceptance checks below pass.

## 1. C: cleanup and explanations

- Automatic cleanup cards and scoped chat show purpose, scan evidence, exact scope and possible impact. A path match and attributed allocation are not a live deletion check or a promise of reclaimed space.
- If a Windows-managed child qualifies, keep the containing folder protected. Windows decides which files it can clear through Storage settings. A browser cache is not permission to remove the profile. Installed apps use their supported uninstall route, not direct folder or service deletion.
- The focused fixture run covers ranked Windows and browser examples, protected and credential exclusions, changed-path handling, and the real Qt widget without running file mutations.
- Live C: acceptance uses the normal Windows prompt, metadata only, a disposable index, and no delete, move, recycle, uninstall, or cleanup-setting actions. Compare whole-drive and scoped answers; check protected parents, eligible children, no-candidate results, and equivalent paraphrases. Keep uninstall advice separate from the cleanup shortlist.

## 2. Local AI and waiting experience

- Keep scan, search, measurements and verified cleanup usable without Ollama. Keep the existing 4B model; no smaller default. Fix move/removal paraphrases and unsupported claims before optimizing more latency.
- Show verified results early, with a truthful phase and Stop during extended interpretation or generation. Audit existing progress and wait facts before changing Qt presentation. Put user-configurable extras after the usable default and a working cancel flow.
- Compare the same read-only questions on CPU-only, the reference GTX 1050 Ti, and a newer GPU, with warm and cold model conditions separated. Record time to first useful text and completion, correctness, and the exact model and context configuration. The suggested target on the reference PC is five seconds to useful text and fifteen seconds to a complete short answer; it is not a support claim.

## 3. Windows installer candidate

- Reconcile the package version (0.3.0 at review) and runtime version (0.6.0). Choose the public license and include dependency notices before publication. Normal builds must not depend on a developer Python or machine-local paths.
- Add a reproducible Windows x64 build recipe and explicitly include and test the native MFT parser. Test fallback when it is missing. Resolve the More Windows options subprocess in a frozen app; currently it treats the running executable as Python.
- Test install, launch, normal UAC accept/decline, offline scan and assessment, absent Ollama/model, model retry, cancellation, upgrade and uninstall on clean Windows. Save diagnostics outside the installation folder. Verify no unnecessary elevation of model processes.
- Produce a downloadable local installer candidate only after the core checks pass. Verify artifact version and integrity, review signing requirements for the selected distribution channel, and get separate approval before public distribution or store submission.


## Latest verification

- 161 focused cleanup, guarded-action, Qt, and release-fixture tests passed.
- Full automated suite: 611 tests, 33 failures and 15 errors. Most outstanding failures are in chat routing and Finder. Do not treat the focused pass as a full release pass.
- A real Qt run scanned 1,017,522 C: records with complete sizes and no size errors. Thirty questions covered 19 child folders plus parent scopes and paraphrases. The initial run found two empty diagnostic folders in recommendations, mixed unverified items into whole-drive replies, and exposed a Common Files paraphrase rejection. The follow-up code filters the shortlist and clarifies exact scope. The focused cleanup, scope, and Qt checks passed (186 tests). A non-elevated Qt retest used a bounded sample of real Windows metadata: both whole-C: phrasings listed only the supported candidate, empty crash folders disappeared, and the Common Files paraphrase returned Keep after the last planner fix. A full post-fix C: scan is still pending.
- No installer was built or published.

### 7 December 2026: live C: cleanup gate

- The local Qt app completed a read-only full C: scan: 1,017,765 records, complete sizes, and zero size errors. The 29-question run covered Windows and hardware paths, Program Files, Program Files (x86), profile data, direct deletion, scoped cleanup, and natural-language ranking and uninstall requests. The local QA report contains the replies and timings; it is stored outside the repository.
- The same scan produced 12 automatic cache cards. All 12 dispatched to Explorer review, not deletion. Two whole-drive paraphrases produced the same 37 supported cleanup rows ranked by attributed allocation, with no unverified rows. Windows-managed rows were limited to Windows Storage. Installed apps were listed separately.
- An independently collected but partial service and driver inventory found no overlap with the shortlist. This is not a claim that direct deletion is safe. No deletion, cleanup, or uninstall was run.
- Baseline: no-model questions completed in 0.08-2.69s (median 0.55s); questions using the existing Qwen 3.5 4B completed in 9.52-21.83s (median 13.95s). Two exceeded 20s. Planner time accounted for most of the slower replies.
- The run led to explicit protection for whole AppData containers and a richer, size-ranked app uninstall explanation with an Installed apps route. 188 focused checks passed. The second elevated scan was not launched; any subsequent bounded Qt sample is not a substitute for full post-fix acceptance.

### Direct deletion shortlist

Use **What can I delete here?** on a selected folder, or ask a natural-language direct-deletion question. This view only shows supported direct actions with measured, scan-backed contents, consequences, and exact scope. On this version that means recognized Chrome and Edge disk-cache entries in the current Windows profile. It does not promote arbitrary Cache folders, Windows-managed cleanup, or uninstall guidance. Broader free-space and uninstall questions remain separate.

For acceptance, try a browser profile with a recognized disk cache, an unrelated nested program folder, and a Windows-managed folder. Check the listed paths and confirm that Cancel performs no operation. Measure model interpretation separately from the selected-folder shortcut. The fixture tests do not validate deletion on the live drive.
