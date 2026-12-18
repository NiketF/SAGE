<p align="center">
  <img src="SAGE_Banner.jpeg" alt="SAGE" width="100%">
</p>

# SAGE

**See what takes up space on your Windows drives and understand what you can do about it.**

SAGE is a Windows desktop app for exploring NTFS storage. It shows where disk space goes, helps you find files, and explains what a cleanup action could affect. The optional AI assistant runs on your PC through Ollama.

**Status · Source preview.** Run SAGE from this repository on Windows. The desktop app and local assistant have been tested, but a production installer has yet to be validated. Use disposable files if you want to try permanent removal.

[Quick start](#quick-start) · [Local AI](#optional-local-ai) · [Report an issue](https://github.com/NiketF/SAGE/issues)

## What you can do

- **Explore disk usage.** Browse drives and expand folders to see which files and subfolders use the most space.
- **Find files.** Search by name, location, file type, or size. Optional similarity search uses filenames, paths, and folder structure to find related items.
- **Ask about a file or folder.** Ask what it contains, how much space it uses, what might happen if you move or remove it, or what you could review for cleanup. Type part of an item's name and press **Alt** to insert its path. You can also right-click an item and choose **Ask SAGE**.
- **Review cleanup options.** See why a candidate appeared, what could be affected, and what options Windows or the app supports. SAGE can open a location in Explorer, point you to an uninstall route, or ask for confirmation before permanently clearing eligible cache contents.

## Quick start

Use 64-bit Windows 10 or 11, a local NTFS drive, Git, and 64-bit Python 3.11. Open PowerShell and run the following commands.

```powershell
git clone --branch main https://github.com/NiketF/SAGE.git
Set-Location SAGE
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -B .\run_sage.py
```

Approve the Windows administrator prompt so SAGE can read the NTFS Master File Table. Select a drive, start a scan, then expand a folder in the tree. Search becomes available as the local index is prepared. Drive scanning and browsing work without Ollama.

## Optional local AI

Install and start [Ollama for Windows](https://ollama.com/download/windows). Download SAGE's default chat model.

```powershell
ollama pull qwen3.5:4b
```

For similarity search, download the embedding model as well.

```powershell
ollama pull all-minilm:22m
```

Scan a drive, then try one of these questions. Use a real folder on your scan or insert its path with **Alt**.

- “Which folders take up the most space on this drive?”
- “What files and folders are directly inside Downloads?”
- “Find PDFs inside Documents.”
- “What can I remove from this folder, and what would I lose?”
- “What does the second item do?”

The first answer can take longer while Ollama loads the model. Response times vary with your hardware and the question.

## Cleanup reviews

SAGE checks the scanned folder tree and available Windows records when it assesses a cleanup option. It excludes identified Windows and hardware dependencies from recommendations and uses supported Windows or application procedures where available.

**Review before removal** means SAGE found an item worth checking. The scan may be unable to tell whether it is in use, what depends on it, or whether you have a usable backup. Confirm those details before making a change. Permanently cleared items do not go to the Recycle Bin.

Folder sizes include their descendants, and hard links can share storage. The displayed allocation can differ from the amount of space you recover. Scan again after moving or removing files to refresh the results.

## Privacy

SAGE stores the search index locally at `%LOCALAPPDATA%\SAGE\index.sqlite3`. The drive index uses file and folder metadata such as names, paths, and sizes. When you use the assistant, SAGE sends your question and relevant scan details to Ollama on the same PC at `127.0.0.1:11434`. No cloud API key is required. Downloading dependencies and models requires an internet connection.

## Contributing

Bug reports and pull requests are welcome. Include your Windows version, Python version, Git revision, and steps to reproduce the issue. For assistant issues, include the question you asked and the answer you received. Replace private paths and filenames before posting.

[Open an issue](https://github.com/NiketF/SAGE/issues) · [View pull requests](https://github.com/NiketF/SAGE/pulls) · [Technical notes](docs/TECHNICAL.md)

## License

An open-source license has yet to be selected for this repository.
