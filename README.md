<p align="center">
  <img src="SAGE_Banner.jpeg" alt="SAGE" width="100%">
</p>

# SAGE · Storage Analysis and Guidance Engine

**See what takes up space on Windows, ask questions about your drives, and review what you could clean up without guessing.**

SAGE is a local Windows desktop app for browsing NTFS drives. Its main feature is **sensitive-folder assessment**: ask what you can remove from a large or unfamiliar folder, get a ranked review grounded in the scan, and see what a change could affect. An optional local AI assistant helps explain the results and answer follow-up questions.

**Status: source preview.** Run SAGE from this repository using the instructions below. A packaged Windows installer has not yet been validated.

[Quick start](#quick-start) · [Sensitive-folder assessment](#sensitive-folder-assessment) · [Local AI assistant](#local-ai-assistant) · [Known limitations](#known-limitations)

## What SAGE does

- **Scan and browse NTFS drives.** Expand a folder tree, compare measured sizes, and see which branches use the most space.
- **Find files.** Search by name, path, type, or size. Optional local similarity search uses file and folder metadata to find related items.
- **Review sensitive folders on C:.** Ask about locations such as `C:\Users`, `C:\Program Files`, or `C:\ProgramData`. Start with a suggested question after a scan, or ask in your own words.
- **Ask about a specific item.** Type part of the name and press **Alt** to insert the path, or right-click the item and select **Ask SAGE**. Ask what it contains, why it is large, or what might happen if you move or remove it.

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

## Quick start

Use 64-bit Windows 10 or 11 on x64, a local NTFS drive, Git, and a compatible 64-bit Python installation (3.11 or newer; the dependencies must have Windows wheels for your version). You do not need to activate a virtual environment or select Python 3.11 specifically.

**After cloning, run one command from the SAGE folder:**

```powershell
.\run_sage.cmd
```

For a fresh clone:

```powershell
git clone https://github.com/NiketF/SAGE.git
Set-Location SAGE
.\run_sage.cmd
```

On first launch, the launcher uses your installed Python to create a private `.venv` and installs the dependencies from `pyproject.toml`. This needs internet access unless the packages are already available to pip. Later launches reuse the environment. Git tracks the launcher and dependency configuration, not `.venv`. The launcher does not install Python globally or download an Ollama model.

Approve the Windows administrator prompt so SAGE can read the NTFS Master File Table. Select a drive, start the scan, and wait for folder sizes to appear. Scanning, the tree, and supported offline reviews do not require Ollama.

To check dependency setup without opening the app or prompting for elevation, run `.\run_sage.cmd --check`. If your Python version has no compatible wheels, use another supported x64 Python. If changing a checkout's base Python, close SAGE and rename its `.venv` before running the launcher again.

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

Install and start [Ollama for Windows](https://ollama.com/download/windows), then download the default chat model:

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
- “Find ZIP files in Downloads.”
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

- **AI latency varies.** The first answer can be slow while Ollama loads the model. A cleanup assessment can take much longer than a search or short follow-up, especially on a large scan. The list and any AI explanations may arrive at different times.
- **AI explanations can be wrong.** Treat them as guidance. Check the path and the underlying evidence before changing files, particularly when an explanation speculates about what might break.
- **Protection checks are not exhaustive.** Windows records and scan coverage can be incomplete. An item not marked protected is not necessarily safe to remove. SAGE is not a security audit, backup tool, or guarantee of recovery.
- **Measured size is not promised savings.** Folder totals include descendants; hard-linked files can share storage. The amount reclaimed after a change may differ from the displayed size.

## Privacy and local data

SAGE stores its scan index on your PC at `%LOCALAPPDATA%\SAGE\index.sqlite3`. The index includes metadata such as paths and sizes. The default assistant sends your question and selected scan evidence to the local Ollama endpoint at `127.0.0.1:11434`. No cloud AI API key is required. Installing dependencies or downloading models requires an internet connection.

## Contributing

[Open an issue](https://github.com/NiketF/SAGE/issues) or [submit a pull request](https://github.com/NiketF/SAGE/pulls). For a reproducible report, include your Windows version, SAGE revision, steps, and expected versus actual behavior. For AI issues, add the model, approximate timings, and exact question if you can share it. Remove private paths and filenames before posting.

- [Technical notes](docs/TECHNICAL.md)
- [Testing workflow](docs/TESTING_WORKFLOW.md)
- [Windows protection and its limits](docs/WINDOWS-PROTECTION.md)

## License

The source is visible here, but an open-source license has not yet been added.
