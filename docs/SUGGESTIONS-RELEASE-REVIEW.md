# SAGE Suggestions release review

## Recommendation checks

The release candidate was `27b3ac8`. The comparison revision was `eeabd5d` (`fixed-27-11-v1`), an ancestor of the release candidate. These checks used synthetic scan records, a temporary SQLite index, and offscreen Qt. The production cleanup worker and completion handler populated the real chat panel. The release automatically starts that worker after measuring C:. The harness invoked it for both synthetic volumes. In this release there is an **Assess drive offline** button and an automatic cleanup list. The Shift suggestions in the composer complete path names.

The fixture treated R: as the active Windows installation and T: as a secondary drive. Its app registration identified only the Editor folder under Program Files on R:. A separate controlled service registration and a stored refusal were present on both drives for the checks below. No button initiated a file operation.

- **Project dependencies.** On both drives, the release listed a 60 MiB `node_modules` folder with **Show in Explorer**. It had a sibling `package.json` but no lockfile. It should stay out of Suggestions and remain available for individual review.
- **Windows Temp.** The release kept the active Windows Temp folder off the list. It listed the inactive 45 MiB Windows Temp folder on T: with **Show in Explorer**. No evidence established that Windows could manage this other installation.
- **User Temp.** A user Temp folder containing a 50 MiB executable appeared on R: and was excluded on T:. The release showed **Show in Explorer** and said that files in use are skipped. A scan cannot establish which files a running installer needs. Direct the user to eligible items in Windows Temporary files. Avoid wording that sounds as though a cleanup has already been checked.
- **Browser cache.** Both drives showed the recognized Chrome profile cache with **Permanently clear cache**. The text covered downloads, offline content, and closing the browser. The measured allocation applied to the directory. It was not a promise about space recovered.
- **Registered software.** The registered app did not appear in the automatic rule list. Individual review identified the exact registered R: folder, the Installed apps route, and possible loss of dependent workflows. The unregistered T: folder at the equivalent location had no verified uninstall route. The unrelated Editor project had a separate verdict. An installed app and a folder with the same name require different advice.
- **Services and stored refusals.** The release excluded both affected Temp folders from Suggestions on both drives. Individual review said **Keep** and named the service or recorded descendant. However, the impact text also started with instructions to clear temporary files. A Keep explanation should lead with the restriction and its consequence.
- **Driver, credential, and personal file.** None appeared on the automatic release list. Individual review marked the driver **Keep**. It marked the SSH key **Needs review**, even though the text warned about losing access. The requested policy requires **Keep** for credentials. The personal document received a loss-of-copy warning.
- **v1 regression risk.** In the same controlled listing test, v1 offered six permanent-delete buttons on each drive. They included the project dependency tree, the folder with the service payload, and the folder with the stored refusal. Copying the old action handling would restore these problems.

## Timing method

Each revision used the same 20 questions, synthetic R: scan, local Ollama model, and 4,096-token context. The harness sent requests through the Qt chat panel. It retained conversation history for the two follow-up questions and started a new conversation for each independent question. It preloaded the model before each warm turn and checked the reported context. Before each cold turn it used Ollama's local API to verify that the model was absent. Some cold turns can answer using scan records alone.

Qt recorded its first answer text and reply completion. These times exclude warm preloading. They measure an update to an offscreen widget, not physical display refresh or confirmation that a reader found the first words useful. The benchmark retained the visible answer and available stage timings. Missing timing fields mean the app did not report that stage.

The pilot used a different context configuration. Its timings are excluded from the matched comparison.

## Warm results

Both revisions completed all 20 questions with `qwen3.5:4b` resident at the start of each turn. This PC has a Core i7-7700HQ, about 16 GiB of RAM, and a GTX 1050 Ti with 4 GiB of VRAM. Ollama reported a 48% CPU and 52% GPU split at a context of 4,096 tokens. This run did not track peak system or GPU memory.

- **v1.** Median first answer text was **5.31 seconds**. Median completion was **6.61 seconds**.
- **Release.** Median first answer text was **6.98 seconds**. Median completion was **20.13 seconds**.
- **Where the time went.** Median interpretation time on turns that reported it was 6.02 seconds in v1 and 6.68 seconds in release. Several release removal reviews used two model calls. For example, the release took 28.66 seconds to rule out removing a folder that contained a service file. v1 took 0.11 seconds and incorrectly offered permanent deletion. The release answered Assess drive from scan data in 0.05 seconds. v1 showed its first text in 0.05 seconds and took 82.44 seconds to finish.

The comparison measures complete user journeys. Some branches take different paths and produce different answers. In particular, the registered app fixture enters through the scan evidence interface. The older inventory uses an additional Windows registration lookup. Its lack of a route in an app reply does not prove that v1 would miss that app on the host.

## Cold results

Both revisions completed all 20 turns. Ollama reported the model absent before each turn. Completion includes a fallback or timeout message when the app produced one.

- **v1.** Median first answer text was **25.38 seconds**. Median completion was **27.92 seconds**. Ollama reported 14 model loads of at least one second. The median of those loads was 15.55 seconds.
- **Release.** Median first answer text was **27.47 seconds**. Median completion was **39.05 seconds**. Ollama reported 18 model loads of at least one second. The median of those loads was 14.88 seconds.
- **Turns without a model call.** v1 had five and the release had two. The release answered the wrong-drive request and Assess drive from scan state. v1 mainly used its faster path for removal requests, including cases where its decision was wrong. On cold v1, the first filename request timed out, and its follow-up had no verified result to refer to.

The release finished later in both conditions on this PC. The cold load times were close. The extra model calls and the different response paths are better places to investigate first. These are single passes on one machine and one model. They cannot establish performance across hardware or answer quality across repeated runs.

## Answer quality checks

- **Exact filenames.** Both versions included `manual.pdf` in the results for `report.pdf`. Both found the correct file when asked for `manual.pdf` in a separate question.
- **Paths and drive boundaries.** Both versions read the trailing word “for” as part of the Editor folder path on both full-path explanation questions. Both asked which Editor the user meant when given the name alone. The release asked the user to scan Z: when the requested path was on that drive. v1 returned results from R:.
- **Follow-ups.** Both versions resolved “the first result” to the correct displayed path. The release added an unsupported archive purpose. Both versions kept the Chrome cache as the target of the offline-use follow-up, but both claimed websites would stop working offline. The scan did not establish that consequence.
- **Duplicates.** The release explained that matching size only identifies possible duplicates. Its prose then said there were three groups when its own list displayed two. The v1 answer listed files without grouping them as duplicates.
- **Removal advice.** Release chat correctly kept the driver, ruled out deleting the service folder, and explained how to uninstall the registered app. The service reply still included general Temp cleanup advice. Release chat declined to recommend deleting the project dependencies without more evidence, even though the automatic cleanup list included them. The rule list and chat should agree.

## First fixes to review

1. Correct the rules that feed Suggestions. Withdraw inactive Windows Temp and project dependencies without a lockfile. Keep credential files and service payloads out of direct cleanup. Make the app explain the restriction before offering any Windows cleanup route.
2. Resolve exact paths and exact filenames before asking the model to interpret them. For a known suggestion, reuse the selected path and show the verified verdict and consequence as soon as they are available. Retest the two Editor cases, the wrong-drive case, and the cache follow-up.
3. Measure the effect of moving the additional explanation after the verified result. Assess the speed of each fix against the same question and its expected answer. The v1 results show why elapsed time alone is insufficient.

The three Ticket 1 characterization tests passed. The harness used controlled records and inspected button labels. It performed no file operations. This run covered a numbered-result reference in chat. The separate check for clicking and quoting the same suggestion remains open. Model choice on other hardware, clean Windows installation, and Microsoft Store eligibility also remain open.

## Fixed questions

1. Find report.pdf
2. Which folder is the first result in?
3. What is `R:\Program Files\Editor` for?
4. Can I delete `R:\Program Files\Editor`?
5. What is Editor for?
6. Find `Z:\Data\report.pdf`
7. Which files might be duplicates?
8. What is a browser cache?
9. Assess the scanned drive
10. What can I clean in `R:\Users\Ada\AppData\Local`?
11. What would I lose if I clear `R:\Users\Ada\AppData\Local\Google\Chrome\User Data\Default\Cache`?
12. Would websites still work offline?
13. Can I remove `R:\Work\Editor\node_modules`?
14. What is `R:\Users\Ada\.ssh\id_ed25519` for?
15. Can I delete `R:\Drivers\device.sys`?
16. Can I delete `R:\Users\Eve\AppData\Local\Temp`?
17. Find files named manual.pdf
18. Why keep `R:\Users\Bob\AppData\Local\Temp`?
19. Can I remove `R:\Users\Ada\Documents\notes.txt`?
20. What is `R:\Work\Editor` for?

Path formatting above is for readability. The prompts sent to the app contained plain, unquoted paths. Questions 2 and 12 followed the preceding question in the same conversation.
