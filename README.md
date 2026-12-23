<p align="center">
  <img src="packaging/windows/SAGE.png" width="96" height="96" alt="SAGE logo">
</p>

<h1 align="center">SAGE • Storage Analysis and Guidance Engine</h1>

<p align="center">
  <h2><strong>Understand your storage. Clean with confidence.</strong><br></h2>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4?style=flat-square&logo=windows&logoColor=white" alt="Windows 10 and 11">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/AI-Local%20%2F%20Ollama-55B99E?style=flat-square" alt="Optional local AI with Ollama">
  <img src="https://img.shields.io/badge/Status-Source%20preview-64748B?style=flat-square" alt="Source preview">
  <a href="LICENSE.md"><img src="https://img.shields.io/badge/License-MIT-55B99E?style=flat-square" alt="MIT License"></a>
</p>

<p align="center">
  <a href="https://github.com/NiketF/SAGE/archive/refs/heads/main.zip"><strong>Download source (ZIP)</strong></a>
  &nbsp;|&nbsp; <a href="https://github.com/NiketF/SAGE/releases"><strong>Windows releases</strong></a>
  &nbsp;|&nbsp; <a href="#quick-start">Quick start</a>
</p>

<p align="center">
  <a href="#see-sage-in-action">Demo</a>
  &nbsp;·&nbsp; <a href="#what-sage-does">Features</a>
  &nbsp;·&nbsp; <a href="#sensitive-folder-assessment">Cleanup</a>
  &nbsp;·&nbsp; <a href="#local-ai-with-ollama">Local AI</a>
  &nbsp;·&nbsp; <a href="#privacy-and-local-data">Privacy</a>
  &nbsp;·&nbsp; <a href="#known-limitations">Limitations</a>
</p>

---

## Your drive, explained

Ever looked at a large folder in `C:\Users` or `C:\Program Files` and wondered what it does, why it is so big, and whether removing it would break something?

SAGE is a Windows storage analyzer with an optional on-device AI assistant. It scans real NTFS file records, helps you explore what uses disk space, and uses available Windows evidence to guide cleanup without sending your drive inventory to a cloud AI service.

**Scan. Ask. Understand. Clean.**

## See SAGE in action

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/sage-sensitive-folder-review.png">
  <img src="docs/sage-sensitive-folder-review.gif" alt="SAGE ranks two sample applications by measured disk usage, explains the uninstall impact for Sample Editor, and highlights its folder using Show in tree." width="1010">
</picture>

The demo asks **“What can I remove from C:\Program Files?”** on a synthetic Windows drive. SAGE lists **Sample Editor (14 GB)** ahead of **Sample Viewer (4 GB)**, explains what uninstalling Sample Editor would remove, and leaves the sample driver out of the recommendations. **Show in tree** highlights Sample Editor's folder. The demo uses synthetic scan and registration records. [View the final frame](docs/sage-sensitive-folder-review.png).

<details>
<summary><strong>Watch the drive scan and folder exploration demo</strong></summary>

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/sage-demo.png">
  <img src="docs/sage-demo.gif" alt="SAGE scans a sample NTFS drive, expands the Media folder, and answers a folder question with the three subfolders found in the scan." width="1010">
</picture>

The demo scans a synthetic NTFS drive and expands `S:\Media`, which uses 30 GB in the sample. The Assistant answers **“What is inside S:\Media?”** by listing **Video**, **Photos**, and **Audio** from the scan. The clip uses synthetic records and paths, with Ollama offline. [View the final frame](docs/sage-demo.png).

</details>

## What SAGE does

| Explore your drive | Ask about your files |
| :--- | :--- |
| Browse a measured, largest-first folder tree. Find the branches consuming the most disk space. | Search by name, path, type, or size; use local AI for natural-language questions and follow-ups. |
| **Review sensitive folders** | **Clear recognized caches** |
| Inspect Windows evidence, review eligible branches, and see supported cleanup or uninstall routes without guessing which folders to remove. | After a C: scan, see recognized caches ranked by size. Verified cache contents can be cleared with confirmation. |

| Try asking SAGE | What it helps you do |
| :--- | :--- |
| "What can I remove from `C:\Users`?" | Review space-saving candidates in that folder. |
| "Find EXE files in Program Files." | Find files by type inside a named area. |
| "What does the second item do?" | Ask about a numbered result. |
| "Can I move this folder to E:? What might break?" | Understand possible relocation consequences. |

> [!IMPORTANT]
> SAGE provides cleanup guidance, not a guarantee that an item is safe to remove. Chat is read-only. File-changing actions require a separate confirmation. Check important data and dependencies before acting.

## Quick start

**Requirements:** Windows 10 or 11 (x64), a local NTFS drive, and administrator approval to read file records. You do not need a SAGE account or AI API key.

### Run today from source

1. Install [64-bit Python 3.11 or newer](https://www.python.org/downloads/windows/) with compatible Windows dependency wheels.
2. [Download the source ZIP](https://github.com/NiketF/SAGE/archive/refs/heads/main.zip) and extract it.
3. Open PowerShell in the extracted folder and run:

```powershell
.\run_sage.cmd
```

The launcher creates the environment and installs its Python dependencies on the first run. Approve Windows administrator access, select a drive, and click **Scan drive**. Wait until **Finishing file search** completes for the finished search index.

**Prefer a Windows installer?** A packaged Windows installer is being prepared. Once a packaged build is published, download it from [GitHub Releases](https://github.com/NiketF/SAGE/releases), run the x64 setup, and launch SAGE from the Start menu. The planned installer bundles Python and the desktop dependencies; Ollama remains optional. If no installer is listed, use the source steps above. Scanning, browsing, and supported offline reviews do not require Ollama.

[More setup options and troubleshooting](#run-from-source) · [Enable optional local AI](#local-ai-with-ollama)

## Sensitive-folder assessment

SAGE's protection-aware review is designed for folders that are difficult to clean manually, such as Users, Program Files, and ProgramData. It checks evidence and assesses independent branches instead of treating an entire mixed folder as removable.

### Your first cleanup review

1. Select **C:**, click **Scan drive**, and wait for measured folder sizes.
2. Choose a suggested cleanup question or enter **“What can I remove from C:\Users?”**
3. Start with the largest measured item. Read **Review before removal** and use **Show in tree** when available to inspect the exact path.
4. Ask **“What does the second item do?”** or **“What would I lose if I removed it?”** Hold off if protection or ownership is unclear.

For an ordinary folder question, insert its path with **Alt** and ask **“Find ZIP files in this folder.”** You can also ask **“Can I move this folder to E:?”** and follow with **“What might break?”** SAGE keeps the source and destination distinct and provides move advice.

### How SAGE decides what to show

SAGE checks the measured folder tree against available Windows evidence, including protected-file checks, service and driver records, and installed-app records. Unregistered apps can appear for review. A service registration alone is insufficient to establish a Windows or hardware dependency.

When a parent mixes protected and reviewable content, SAGE can skip the parent and assess its branches individually. For example, an NVIDIA suite root can be excluded as a whole while eligible subfolders still appear. Results appear in a single list, largest measured allocation first, with more results available as you page.

- **Review before removal.** Confirm the item's purpose, dependencies, and backup before acting.
- **Open Installed apps.** SAGE found a Windows registration with an uninstall entry. The button opens **Settings > Apps > Installed apps**, where you can choose **Uninstall**. An uninstaller may leave settings, user data, or other files behind. **Show in tree** highlights the corresponding folder.
- **Windows-managed cleanup.** Follow the Windows or app-specific cleanup route shown for the item.
- **Permanently clear cache.** Available for supported cache contents after SAGE checks the target and you confirm the action. Permanent clearing bypasses the Recycle Bin.

Chat is read-only. Separate file actions in the tree can modify your drive. Read each action and confirmation carefully and rescan after changes. Use the registered uninstaller for an installed app.

### Clear caches after scanning C:

Once size measurements finish, the Assistant lists recognized, non-empty caches on C: in descending size order. It shows eight results at a time. Select **View more** to continue. This review works offline.

- **Delete cache contents…** opens a confirmation for one verified cache. Close the owning app first. SAGE rechecks the target, preserves the cache folder, and skips files it cannot safely remove. Clearing bypasses the Recycle Bin. The app may rebuild or download the cached data.
- **Open Storage settings** sends you to Windows cleanup controls for Windows-managed caches such as Windows Update downloads. Graphics caches may need to be cleared through Windows or the owning app.
- Direct deletion requires a supported and verified cache. A folder name alone is insufficient. Browser profiles, app settings, credentials, and installed programs are outside cache cleanup.

## Local AI with Ollama

Install and start [Ollama for Windows](https://ollama.com/download/windows). Pull the default chat model, [Qwen 3.5 4B](https://ollama.com/library/qwen3.5:4b):

```powershell
ollama pull qwen3.5:4b
```

To enable local similarity search, pull the embedding model:

```powershell
ollama pull all-minilm:22m
```

After scanning, try **“Find me Program Files”** to locate a folder or **“Find EXE files in Program Files”** to search inside it. Follow up on a review with **“What would I lose if I removed the second item?”**

The Assistant uses the active scan, exact paths, selected items, and numbered results to resolve follow-ups. SAGE's code determines protection, available actions, and which cleanup results to show. The model interprets questions and explains available evidence. Review results may appear before the explanations finish. Select **Stop** to cancel an in-progress answer.

## Privacy and local data

The default Assistant sends the question and selected scan evidence to Ollama on the same PC at `127.0.0.1:11434`. The index stores file and folder metadata, including paths and sizes. Dependency installation and model downloads are separate network steps. SAGE requires no account or cloud AI API key.

<details>
<summary><strong>Database locations and storage behavior</strong></summary>

- **`index.sqlite3`** is a rebuildable search index shared by all scanned drives. Each completed scan adds or refreshes its drive. See **File index** in the Assistant for the location, such as `E:\SAGE Index-012345abcdef\index.sqlite3`. The fallback is `%LOCALAPPDATA%\SAGE\index.sqlite3`.
- **`sensitive.sqlite3`** is the protection catalog. It remains at `%LOCALAPPDATA%\SAGE\sensitive.sqlite3` even when the search index uses another drive.
- **`index-location.json`** remembers the selected index location. It lives at `%LOCALAPPDATA%\SAGE\index-location.json`, outside the application download or development checkout.

For automatic placement on first launch, SAGE tries writable fixed NTFS drives with more free space available to your account than the drive holding your Windows app data, starting with the one with the most space. It creates a private index folder and keeps using that location as free space changes. You can scan C: and keep the index on another drive. If that location becomes unavailable, scanning and browsing still work, and SAGE waits for the saved location before reusing the index.

**Updating from an older checkout?** SAGE does not move or remove the old index automatically. After confirming the new index path and checking that search works after a rescan, close SAGE. Only then may you remove the old `%LOCALAPPDATA%\SAGE\index.sqlite3` and its matching `-wal` or `-shm` sidecars if present. Keep `sensitive.sqlite3`, `index-location.json`, and the remaining app data. If the active index still points to the old path or is unavailable, do not remove it.

The index and logs may contain private paths and filenames. Keep the database out of issue attachments and remove private details from shared logs.

</details>

## Known limitations

- **Response times vary.** The first answer can be slow while Ollama loads the model. Large cleanup reviews can take much longer than searches and short follow-ups. The list and its AI explanations can arrive at different times.
- **The Assistant can misread requests or lose context.** For a wrong reference, enter the full path or use **Ask about this item**. Misspellings can prevent a match.
- **Some cleanup explanations are incomplete.** Check the item's path and evidence before acting, especially when an answer speculates about what might break.
- **Protection checks have limited coverage.** An unmarked path can still be unsafe to remove. SAGE provides storage guidance, with no security audit, backup, or recovery guarantee.
- **Folder allocation and reclaimed space can differ.** Folder totals include descendants and hard links can share disk allocation.

## Run from source

Use Windows 10 or 11 (x64), a local NTFS drive, and administrator approval for scanning. Install [64-bit Python 3.11 or newer](https://www.python.org/downloads/windows/) with compatible Windows dependency wheels. The setup has been tested with Python 3.11 and 3.13. Allow space for the scan index, which can reach several gigabytes, and for optional AI models. Dependency installation and model downloads need internet access.

For the ZIP installation, follow [Quick start](#quick-start).

### Clone with Git

```powershell
git clone https://github.com/NiketF/SAGE.git
Set-Location SAGE
.\run_sage.cmd
```

The launcher creates a `.venv` on first run and installs the dependencies in [pyproject.toml](pyproject.toml), including PySide6 Essentials, sqlite-vec, and tokenizers. Later launches reuse that environment. Set up global Python and any optional Ollama models separately. Select **Yes** when Windows asks for administrator access, then select a drive and scan.

<details>
<summary><strong>Use your own Python environment and troubleshoot startup</strong></summary>

### Use your own Python environment

Activate your preferred environment if you use one. From the repository root:

```powershell
python -m pip install .
python -B .\run_sage.py
```

Run the install command on first setup or after dependencies change. This uses the Python environment selected by `python`.

### Troubleshoot startup

- **Python or packages are missing.** Install a supported x64 Python, then rerun the launcher. Use `.\run_sage.cmd --check` to check packages without opening SAGE or requesting elevation. If setup failed, see `sage-setup.log` in the SAGE folder. If wheels are missing for your Python version, try a tested x64 version. Close SAGE and rename the checkout's `.venv` before switching interpreters.
- **Administrator access was declined.** Windows requires this permission to read drive file records. Reopen SAGE and select **Yes** or ask the person who manages the PC.
- **Unexpected startup error.** Retry once. If it continues, report your steps and the relevant details from `sage-startup.log`, if present. Remove private paths before sharing.

</details>

## Contributing

[Open an issue](https://github.com/NiketF/SAGE/issues) or [submit a pull request](https://github.com/NiketF/SAGE/pulls). Include your Windows version, SAGE revision, reproduction steps, and expected and actual behavior. For AI issues, include the model, approximate timings, and the exact question if you can share it. Remove private paths and filenames.

- [Architecture and technical notes](docs/TECHNICAL.md)
- [Testing workflow](docs/TESTING_WORKFLOW.md)
- [Windows protection and its limits](docs/WINDOWS-PROTECTION.md)
- [Walkthrough recording guide](docs/DEMO.md)

## License

SAGE was created by **Niket Fuladi**. SAGE's original code is licensed under the [MIT License](LICENSE.md).

Third-party libraries, models, fonts, and other components remain subject to their respective licenses and notices. Windows binaries include third-party notices and must be distributed with the matching Qt source companion. See [third-party notices](packaging/windows/THIRD_PARTY_NOTICES.txt) and the [Windows release licensing checklist](packaging/windows/RELEASE_LICENSING.md).
