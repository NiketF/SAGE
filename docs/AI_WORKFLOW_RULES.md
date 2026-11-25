# SAGE AI workflow rules

These rules record the user's requirements and the implemented controller boundaries. They do not authorize file operations or replace existing project instructions.

- C-drive assessment is a required product feature. Use the actual scanned volume; never substitute another drive or invent capacity, file counts or reclaimable space.
- Keep the main composer automatic. No Task dropdown. A dedicated Assess drive action and contextual Show more/choice controls are allowed.
- Interpret free-form questions semantically. Capability routes are general knowledge, retrieval, local explanation, duplicate checks, overall drive assessment and explicitly mixed requests. Do not add phrase-to-answer patches for individual folders or test questions.
- The engine owns verified identity, paths, hierarchy, scope, filters, numbered results, pagination and scan-change checks. The LLM interprets requests and explains evidence; it cannot execute file operations.
- Resolve shared names with numbered choices. Treat approximate spelling as a suggestion requiring confirmation. Preserve the original question during clarification.
- Keep manual Selected state, conversation focus and saved Finder search independent. AI replies never populate Selected automatically.
- General replies use only the current question, its quote and the bounded recent general conversation. Keep retained local history/focus for the planner and later local follow-ups.
- General replies skip the local planner and generate only answer prose in a minimal structured envelope. Retrieval renders exact engine results without another prose-generation call. Show more uses saved validated search state without an AI call.
- Drive assessment gathers existing read-only capacity, hierarchy and cleanup evidence before generation. Show verified findings immediately and retain them if the model fails. Keep live used capacity distinct from measured retained allocation. Largest observed items do not establish the cause of all volume usage.
- Duplicate checks use the existing duplicate detector. Preserve numbered groups/full paths and state that equal measured size does not verify contents.
- Keep broad questions on the bounded existing tool-investigation path. Clarify unsupported scope or insufficient evidence; do not silently turn an explanation into Finder.
- Preserve existing cleanup ordering and operation restrictions. Missing dependency, ownership, active-use or backup evidence never proves safety. No guaranteed no-impact conclusions from metadata alone.
- Keep scan facts outside the transcript and AI history. Show real backend progress separately; no invented progress percentage/stages. Stop cancels the active request and waits for its worker to acknowledge before another request can start.
- Preserve the chat model, scanner, native parser, existing file operations and pre-existing uncommitted changes. The separately authorized semantic-search addition uses sqlite-vec 0.1.6 and the local all-minilm:22m embedding model; it does not change the chat model.
- Validate through the visible app and real local AI, including rendered results, context transitions, drafts, paging, choices and cancellation. Do not replace live checks with CLI query tests. Label controlled scan data clearly; it does not validate a real C-drive scan.
- Record cold startup separately from warm query latency. A measured sample is not an SLA. Deployment requires actual C-drive and native Windows acceptance, plus review of remaining explanation-quality risks.

Implementation: `services/conversation.py` owns request flow/state; `services/tool_registry.py` owns validated evidence; `ui/application.py` owns request IDs/workers; `ui/assistant_panel.py` owns presentation and normal submission controls.

Semantic search rules:

- Automatically prepare local embeddings after metadata indexing. Show status, without a setup button, task selector or separate search mode. Initial model download and indexing take time; exact searches and general chat remain usable.
- Embed names, paths, hierarchy, suffix metadata and only already-approved cached text excerpts. No new PDF/Office extraction, unrestricted content reads or remote embedding service.
- Use AI requirement extraction for match mode, requested type union, scope and measurements; let the engine choose validated tools. A typed count is a filtered search, not an unfiltered measurement.
- Check verified scanned literal names before treating shared-name questions as general knowledge. Explicit company/general questions remain general; approximate identities still require clarification.
- Similarity retrieval combines normalized vectors and existing keyword retrieval. Apply scope/type/date/size restrictions before ranking. Show indexed coverage and candidate status; similarity proves neither identity nor deletion safety.
- Persist model/profile fingerprints and reuse unchanged vectors. Pause background batches while a foreground question runs. Never add embedding calls to exact file searches or general replies. Semantic pagination uses the saved candidates with zero model calls.
- Local explanations describe the verified hierarchy. Advice includes impact and a conditional conclusion. Offer alternatives only when direct removal is inappropriate and existing evidence supplies a supported alternative. Do not force uninstall/registry/traces advice for ordinary or unresolved data.
- The broader C-drive deletion concept is deferred at the user's request. Existing assessment and cleanup policy remain in place.

Final refinements authorized on 2026-11-14:

- Use ASD-STE100 principles approximately 75%: common words, active voice, short sentences and one idea per sentence. This is a writing target, not formal ASD compliance certification. Defaults are concise; no user-query suffix such as "explain in short" is added.
- Keep folder hierarchy displays compact. Show up to three largest direct examples; retain full inspected rows and existing paged tools. Finder results keep their numbering, full paths and exact largest-first counts.
- Relevant-context selection also applies to local overviews, as explicitly approved. Keep full evidence/history internally; omit cleanup/advice fields from overview payloads and tool-result payloads. Change/deletion requests retain impact, policy and supported alternatives.
- For free text, one local model call extracts intent, target, scope and filters. Use the bounded recent exchange to resolve references. Validate the result before running a tool. Ask for clarification when the request cannot be verified. Structured actions such as Show more use their saved search directly.
- Use one local response envelope for prose or the existing read-only investigation calls; keep the same tool bounds and validation. No character truncation of explanation fields is shipped.
- Exact format names normalize through the existing taxonomy. Explicit registered suffixes constrain inferred type families; broad document requests keep all document families. A type-only request cannot become a fabricated vector query. Repeating a validated filter is idempotent.
- A scan refresh that cancels an embedding batch must resume automatic indexing after the old worker exits.
- Do not rerun passed query checks without an affected change or unresolved failure.


Response speed pass, 2026-11-15: use compact turn evidence and compact tool references without changing retained state or tool availability. Advice keeps its original bounded history, since earlier user needs/destinations matter. Generate only variable target/search fields; the engine supplies fixed defaults and verifies names, scope and ambiguous namespaces. Keep plain-name reuse separate from path-role planning. Do not invent lifecycle states from filenames or let a missing backup justify deletion. Generation budgets guide short complete output, never UI character cuts. Full drive assessment keeps its existing budget/policy. The user approved both follow-ups. Prefer the verified same-model 4,096-token profile with guarded 8,192-token fallback, without trimming retained state. The independent intent check may return only a supplied verified-name reference; global resolution still clarifies namesakes. Keep explicit source/destination roles separate and bind displayed numbers only when referenced in the current question. See docs/RESPONSE_PERFORMANCE.md for evidence and limitations.


Current workflow: replace the historical independent intent and target calls with one structured interpretation call. Apply the established engine evidence checks and use the measured result directly for facts and retrieval. A routine explanation displays verified facts first and uses a short local response request. Keep scoped read-only investigation available when evidence is incomplete.
