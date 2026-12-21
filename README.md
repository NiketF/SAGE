<p align="center">
  <img src="SAGE_Banner.jpeg" alt="SAGE" width="100%">
</p>

# SAGE · Storage Analysis and Guidance Engine

**See what takes up space on Windows, ask questions about your drives, and review what you could clean up without guessing.**

SAGE is a local Windows desktop app for browsing NTFS drives. Its main feature is **sensitive-folder assessment**: ask what you can remove from a large or unfamiliar folder, get a ranked review grounded in the scan, and see what a change could affect. An optional local AI assistant helps explain the results and answer follow-up questions.

**Status: source preview.** Download and run the source using the steps below. No Windows installer is published yet. Check [GitHub Releases](https://github.com/NiketF/SAGE/releases) for packaged builds when available.

[Download and quick start](#quick-start) · [Sensitive-folder assessment](#sensitive-folder-assessment) · [Local AI](#local-ai-assistant) · [Where data is stored](#privacy-and-local-data) · [Known limitations](#known-limitations)

## What SAGE does

- **Scan and browse NTFS drives.** Expand a folder tree, compare measured sizes, and see which branches use the most space.
- **Find files.** Search by name, path, type, or size. Optional local similarity search uses file and folder metadata to find related items.
- **Review sensitive folders on C:.** Ask about locations such as `C:\Users`, `C:\Program Files`, or `C:\ProgramData`. Start with a suggested question after a scan, or ask in your own words.
- **Ask about a specific item.** Type part of the name and press **Alt** to insert the path, or right-click the item and select **Ask about this item**. Ask what it contains, why it is large, or what might happen if you move or remove it.

## Sensitive-folder assessment

SAGE uses the measured folder tree and available Windows evidence, including protected-file checks, service and driver records, and installed-app records. An app does not have to be registered to appear for review. A service registration by itself does not establish a Windows or hardware dependency.

If a folder mixes protected and reviewable content, SAGE can skip the parent and show separately assessed branches instead. A graphics software suite folder, such as an NVIDIA suite root in an application location, is not suggested as a whole; eligible subfolders can still appear. Results use one list, ordered by measured disk space, with more items available as you page.

| What you see | What it means |
| --- | --- |
| **Review before removal** | This is worth checking, not a declaration that it is safe to delete. Confirm the item's purpose, dependencies, and backup before acting. |
| **Open Installed apps** | SAGE found a Windows registration with an uninstall entry for this app. The button opens **Settings > Apps > Installed apps**. To remove the app, find it there and choose **Uninstall** rather than deleting its folder by hand. The button itself does not uninstall anything, and the uninstaller may leave settings, user data, or other files behind. **Show in tree** beside it highlights the corresponding folder in SAGE. |
| **Windows-managed cleanup** | Use the Windows or app-specific cleanup route when one is shown. Do not delete an installation folder by hand. |
| **Permanently clear cache** | Available only for supported cache contents after the app's checks and a separate confirmation. Permanent clearing bypasses the Recycle Bin. |

The chat itself does not delete, move, or uninstall files. Separate file actions in the tree can modify your drive. Read the action and confirmation carefully, and rescan after changes.

### Clear caches after scanning C:

After size measurements finish, SAGE lists non-empty caches it recognizes across C:, largest first. The Assistant shows eight at a time; select **View more** to continue. This list does not require Ollama.

- **Delete cache contents…** opens a confirmation for one verified cache. Close the owning app first. SAGE rechecks the cache before removing anything, preserves the folder itself, and skips files it cannot safely remove. This bypasses the Recycle Bin; the app may need to rebuild or download cached data.
- **Open Storage settings** directs Windows-managed caches, such as Windows Update downloads, to Windows cleanup controls. SAGE does not clear them directly.
- A folder name alone does not make something a cache. Unsupported or unverified caches do not get a direct delete action. Graphics caches may require Windows or the owning app. Browser profiles, app settings, credentials, and installed programs are not cache cleanup targets.

## Quick start

### What you need

- **Windows 10 or 11 (x64)** and a local **NTFS** drive to scan.
- **Administrator approval** to read the drive's file records. Approving the prompt does not delete files or start a cleanup.
- **[64-bit Python](https://www.python.org/downloads/windows/) 3.11 or newer** with compatible Windows wheels for the dependencies. Setup has been tested with Python 3.11 and 3.13; you do not need to select 3.11 specifically.
- **Internet access** to install dependencies and download optional AI models. Allow space for the scan index, which can reach several gigabytes on large drives, and for any models you download.
- **Git is optional.** You do not need to provide personal information, create a SAGE account, or supply a cloud AI API key to run the source preview.

### Download and run

**Without Git:** On the [SAGE GitHub page](https://github.com/NiketF/SAGE), choose **Code > Download ZIP**. Extract it, open the extracted SAGE folder in PowerShell, and run:

```powershell
.\run_sage.cmd
```

**With Git:**

```powershell
git clone https://github.com/NiketF/SAGE.git
Set-Location SAGE
.\run_sage.cmd
```

The first run creates `.venv` and installs the dependencies declared in [pyproject.toml](pyproject.toml), including PySide6 Essentials, sqlite-vec, and tokenizers. Later launches reuse the environment. The launcher does not install Python globally or download Ollama or its models.

Select **Yes** when Windows asks for administrator access. Select a drive and click **Scan drive**. Folder sizes can appear before **Finishing file search** completes. Wait for that stage before checking the finished search index. Scanning, browsing, and supported offline reviews do not require Ollama.

Run `.\run_sage.cmd --check` to check dependency setup without opening SAGE or requesting elevation. If your Python version lacks compatible wheels, try a tested x64 version. Before switching Python in an existing checkout, close SAGE and rename its `.venv`.

### Use your own Python environment

If you don't want the launcher to create a `.venv`, use a compatible 64-bit Python you've already installed. Activate your preferred environment first, if you use one. From the SAGE folder in PowerShell:

```powershell
python -m pip install .
python -B .\run_sage.py
```

Run the install command on first setup or after dependencies change. It installs into the environment selected by `python`; the launch command does not create a `.venv`.

### If SAGE does not start

- **Python or packages are missing:** Install a supported 64-bit Python and rerun the launcher. Run `.\run_sage.cmd --check` to check packages without opening the app. If setup failed, see `sage-setup.log` in the SAGE folder.
- **Administrator access was not granted:** Windows requires this permission for SAGE to read the drive's file records and show what is using space. No scan runs if access is not granted. Reopen SAGE and select **Yes**, or ask the person who manages the PC.
- **Unexpected startup error:** Retry once. If it continues, report the steps and relevant details from `sage-startup.log`, if present. Remove private paths before posting.

## Local AI assistant

Install and start [Ollama for Windows](https://ollama.com/download/windows), then download [Qwen 3.5 4B](https://ollama.com/library/qwen3.5:4b), the default local chat model:

```powershell
ollama pull qwen3.5:4b
```

For local similarity search, the embedding model is `all-minilm:22m`:

```powershell
ollama pull all-minilm:22m
```

Try these after scanning:

- “What can I remove from `C:\Users`?”
- “What does the second item do? What would I lose if I removed it?”
- "Find me Program Files" locates a named folder.
- "Find EXE files in Program Files" searches inside that folder for a file type.
- With a file selected: “Can I move this to another drive?” Then ask, “What might break?”

The assistant uses the active scan, exact paths, selected items, and numbered results to resolve follow-ups. A move question keeps the source and destination separate. For cleanup, SAGE's code decides which results and actions to show. The local model interprets natural-language requests and explains the available evidence. It does not decide which files are protected or grant permission to remove them. The review can appear before AI explanations finish; use **Stop** to cancel an in-progress answer.

## Walkthrough: your first cleanup review

1. Select **C:** and click **Scan drive**. Wait for measured folder sizes.
2. Click a cleanup question under the assistant or type **“What can I remove from C:\Users?”**
3. Start at the top of the measured-size list. Read **Review before removal** before treating an item as a candidate. If a row has **Show in tree**, use it to inspect the exact folder without changing anything.
4. Ask **“What does the second item do?”** and **“What would I lose if I removed it?”** to learn about the same result. Check the path and hold off on any removal if protection or ownership is unclear.

For an ordinary drive question, type part of a known folder name, press **Alt**, and insert the matching path. Try **“Find ZIP files in this folder”** or **“Can I move this folder to E:?”**, then ask **“What might break?”** The assistant provides advice; it does not move the folder.

[Capture a short walkthrough for the README](docs/DEMO.md).

## Known limitations

- **Response times are not yet consistent across systems.** The first answer can be slow while Ollama loads the model. A cleanup assessment can take much longer than a search or short follow-up, especially on a large scan. The list and any AI explanations may arrive at different times.
- **The assistant can still misread a request or lose context.** If a follow-up points to the wrong item, give the full path or use **Ask about this item** on the exact item. Misspelled names may return no match.
- **Cleanup explanations are still improving.** Not every sensitive-folder suggestion has a complete explanation of its purpose and removal impact. Treat AI explanations as guidance. Check the path and the underlying evidence before changing files, particularly when an explanation speculates about what might break.
- **Protection checks are not exhaustive.** Windows records and scan coverage can be incomplete. An item not marked protected is not necessarily safe to remove. SAGE is not a security audit, backup tool, or guarantee of recovery.
- **Measured size is not promised savings.** Folder totals include descendants; hard-linked files can share storage. The amount reclaimed after a change may differ from the displayed size.

## Privacy and local data

### Where the databases are stored

| File | Location | Purpose |
| --- | --- | --- |
| `index.sqlite3` | See **File index** in the Assistant. Example: `E:\SAGE Index-012345abcdef\index.sqlite3`. If there is no better writable drive, the location is `%LOCALAPPDATA%\SAGE\index.sqlite3`. | A rebuildable search index with paths, sizes, and other scan metadata, not copies of the files. One index serves all scanned drives. Each finished scan adds or refreshes only the drive you scanned. |
| `sensitive.sqlite3` | `%LOCALAPPDATA%\SAGE\sensitive.sqlite3` | The protection catalog. It stays in the Windows profile even when the search index uses another drive. |
| `index-location.json` | `%LOCALAPPDATA%\SAGE\index-location.json` | Remembers the search index location. App data in this folder is separate from your SAGE download or VS Code checkout. |

On the first launch with automatic placement, SAGE checks writable fixed NTFS drives that have more space available to your account than the drive holding your Windows app data. It tries the one with the most free space first and creates a private folder. The chosen location stays the same as free space changes. You can scan C: and store its index on another drive. If the chosen location is unavailable, SAGE can still scan and browse, but it does not silently create a replacement index on C:.

### What stays on the PC

The default assistant sends the question and selected scan evidence to Ollama on the same PC at `127.0.0.1:11434`, not to a cloud model. The index and logs may contain private filenames or paths. Do not attach the database to an issue, and remove personal details from any log excerpt you share. Dependency installation and model downloads are separate network steps.

## Contributing

[Open an issue](https://github.com/NiketF/SAGE/issues) or [submit a pull request](https://github.com/NiketF/SAGE/pulls). For a reproducible report, include your Windows version, SAGE revision, steps, and expected versus actual behavior. For AI issues, add the model, approximate timings, and exact question if you can share it. Remove private paths and filenames before posting.

- [Technical notes](docs/TECHNICAL.md)
- [Testing workflow](docs/TESTING_WORKFLOW.md)
- [Windows protection and its limits](docs/WINDOWS-PROTECTION.md)

## License

The source is visible here, but an open-source license has not yet been added.
