<p align="center">
  <img src="https://github.com/NiketF/SAGE/blob/main/SAGE_Banner.jpeg?raw=true" alt="SAGE Banner" width="100%">
</p>

# SAGE

**Explore your Windows drive, find what takes up space, and understand what you could lose by removing it.**

SAGE is a free Windows desktop app for exploring NTFS drives. Browse a folder tree by disk usage, search across a scan, or ask a local AI assistant about a file or folder. You can scan and explore your drive offline. The optional assistant runs on your PC through Ollama.

[Quick start](#quick-start) · [Local AI setup](#optional-local-ai) · [Report an issue](https://github.com/NiketF/SAGE/issues)

## What you can do

- **Trace disk usage.** Follow large folders down to individual files. Compare file sizes, disk allocation, and item counts.
- **Find files.** Search by name, location, type, or size. Optional semantic search uses filenames and paths to find related items.
- **Ask about the scan.** Choose a suggested question based on folder sizes, press **Alt** in the assistant to bring up path suggestions, or right-click an item and choose **Ask SAGE**.
- **Review cleanup options.** See nested folders ranked by measured disk usage, including unregistered software, application data, and personal projects. SAGE describes what removal could affect.
- **Act on a finding.** Open a location in Explorer, follow an available uninstall route, or confirm permanent clearing of a verified browser cache.

## Quick start

You’ll need Windows 10 or 11, a local NTFS drive, and Python 3.11 or newer. Windows asks for administrator approval so SAGE can read the NTFS Master File Table, which records file and folder metadata.

This source preview uses the `sage/prototype-1` branch. With Git and 64-bit Python 3.11 installed, run these commands in PowerShell.

```powershell
git clone --branch sage/prototype-1 https://github.com/NiketF/SAGE.git
cd SAGE
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -B .\run_sage.py
```

Select a drive and start a scan. Once sizes are available, expand a large folder to see where its space goes. Search indexing continues in the background.

The repository includes compiled NTFS parsers for 64-bit Windows CPython 3.11 and 3.15. SAGE can use its Python parser on other supported builds.

## Optional local AI

Install and start [Ollama for Windows](https://ollama.com/download/windows). Download the chat model in PowerShell.

```powershell
ollama pull qwen3.5:4b
```

For semantic search, download the embedding model too.

```powershell
ollama pull all-minilm:22m
```

Open SAGE, scan a drive, and try a question.

- “Which folders take up the most space on this drive?”
- “What can I remove from `C:\Users`, and what would I lose?”
- “What does the second item do?”
- “Show me the largest videos in Downloads.”

## How to read a cleanup review

SAGE uses the scanned folder tree, Windows service records, device associations, and available application information to check for dependencies. It excludes identified Windows and hardware dependencies from cleanup suggestions. If a folder contains a protected component, SAGE can still review other folders inside it.

**Review before removal** means the item deserves a closer look. For example, a large folder may hold a project's only local copy or settings an app needs to start. SAGE can show that folder even when Windows has no registered uninstaller for it. Check the impact and your backups before making a change.

**Folder sizes overlap.** If a 10 GB folder contains an 8 GB subfolder, the 10 GB already includes those 8 GB. Hard links can also share storage. The space you recover may differ from the displayed allocation.

## Privacy and scan coverage

SAGE stores its local search index at `%LOCALAPPDATA%\SAGE\index.sqlite3`. Search uses scanned metadata, including filenames and paths. The assistant sends questions and relevant scan details to Ollama on the same computer at `127.0.0.1:11434`. No cloud API key is required.

Skipped records, incomplete size measurements, and changes made after a scan can affect results. Rescan after moving or removing files to refresh the figures.

## Contributing

Bug reports and pull requests are welcome. For a scan discrepancy, include your Windows version, Python version, Git revision, and the steps to reproduce it. For an assistant issue, include the question, expected behavior, and actual response. Replace private paths and filenames with examples before posting.

[Open an issue](https://github.com/NiketF/SAGE/issues) · [View pull requests](https://github.com/NiketF/SAGE/pulls)

## License

SAGE is available as a free source preview. An open-source license has yet to be selected for this repository.
