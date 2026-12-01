<p align="center">
  <img src="https://github.com/NiketF/SAGE/blob/main/SAGE_Banner.jpeg?raw=true" alt="SAGE Banner" width="100%">
</p>


**A fast Windows storage explorer with an AI assistant that runs locally.**

See what uses space on an NTFS drive. Find and inspect files and folders, then ask what they do and what could happen if you move or remove them.

- Windows 10 or 11
- Python 3.11 or newer. The included native parsers target standard 64-bit CPython 3.11 and 3.15.
- An NTFS fixed drive
- Administrator approval for raw volume access

### Team testing from GitHub

Use a standard **64-bit Windows CPython 3.15** build compatible with the included parser. Install the project's dependencies as shown in Quick start, then run from the repository folder:

```powershell
py -3.15 -B .\run_sage.py --scan-timings --mft-parser=c
```

The included `_mft_fast.cp315-win_amd64.pyd` targets CPython 3.15 x64. The
existing CPython 3.11 x64 parser remains available for comparison with
`py -3.11`. The explicit `c` option reports an incompatible or missing parser
instead of silently using the slower Python fallback. Team members do not need
a compiler when the correct binary is present. See [parser details](scripts/C-PARSER.md).

## What SAGE does

A large folder tells you where your storage went. It does not tell you what the folder does or what you would lose by removing it.

**SAGE brings the file tree and the conversation together.** Its Storage Analysis and Guidance Engine reads NTFS metadata, builds a navigable drive tree, and gives the assistant access to evidence from that scan.

- **Find the space:** browse logical sizes, allocated space, file counts and folder totals.
- **Find and understand items.** Ask by name, type, size, or date, or ask about an item’s role and contents.
- **Keep the context.** Follow up about the same item or folder, or name a new area to search.
- **Stay in control:** use explicit file actions and review cleanup suggestions before confirming a destructive operation.

SAGE is an **actively developed source preview**. The source download requires Python and a separate Ollama installation for chat. This README describes the checkout it ships with. See [Distribution](#distribution) for the GitHub and Microsoft Store release status.

## The SAGE workflow

### 01 — Scan your drive

Choose an NTFS drive and start a scan. SAGE reads the Master File Table directly instead of opening every folder for its initial scan. A compatible C batch parser handles record processing when available. If Windows rejects the raw MFT read with an unsupported-request error, SAGE can fall back to Windows NTFS file-record requests.

The tree appears with the retained file metadata and calculated folder totals. The Qt drive browser can also show previously indexed metadata while no fresh scan is active for that drive. Local search indexing runs in the background; on C:, cleanup suggestions are prepared separately so their calculation does not hold up tree interaction.

### 02 — Explore what occupies the space

Expand folders, change the sort order and inspect individual items. The tree shows file size, attributed disk allocation, item counts and file attributes.

The right-click menu includes **Ask SAGE**, Open, Show in Explorer, Properties, and common file actions such as Copy, Move, Rename, and Recycle Bin. Use **More Windows options** for the Windows menu. Drive roots have additional restrictions.

### 03 — Ask SAGE

Type a question in the assistant pane, use **Ask SAGE** on a specific item, or hold Shift in the composer to bring up path suggestions.

> Which folders use the most space on this drive?
>
> What is this folder used for?
>
> Can I remove this application, and what features would I lose?
>
> Find large ZIP files on this drive.
>
> What can I clean up on C:?

For natural-language questions, the local model interprets the request, including the target, search area, and any filters. SAGE checks paths and measurements against the current scan. It can inspect an item, its parent, and relevant parts of its tree, or search indexed text excerpts. When several exact names match, SAGE shows numbered full paths. Reply with a number to continue the original question about that item. Follow-up questions can use the current folder or item as context. When local embeddings are available, semantic search can rank matches by meaning using names, paths, hierarchy and eligible indexed excerpts.

### 04 — Review, then act

SAGE distinguishes system-managed items, application-removal options, managed cleanup, personal data and items that need more evidence. Explanations aim to cover purpose, consequences, conditions and an appropriate removal method.

Use **Assess drive offline** for space distribution and ranked cleanup options without waiting for the chat model. Drive assessments show the first page of options and let you continue through the list. You can also ask what to clean in a particular folder to review its entries.

On C:, suggestions can include selected caches, temporary files, crash reports, development caches, downloaded installers and optional applications with supporting evidence. Folder reviews explain each entry's purpose, removal impact and available action using scan and software evidence. An identified service can include its product, function and what would stop working. SAGE flags gaps when it cannot verify an item's purpose.

Items classified **Keep** and identified personal storage stay out of cleanup recommendations. A folder review reports a fully protected hierarchy when the scan supports that conclusion. On other drives, cleanup suggestions apply stricter rules to detected software and services. Use the reported Windows or application removal method where available.

> [!WARNING]
> **The permanent-clear action for recognized cache folders bypasses the Recycle Bin after confirmation.** Tree recycle actions are separate. Review the exact path and consequences before confirming.

The chat model uses read-only tools. You control file changes through the app. After deletion, SAGE marks affected items in the existing tree and shows the change count. You can continue working and start a new scan when ready. Until then, measurements may reflect the earlier scan.


## Quick start

### What you need

- Windows 10 or 11 and an NTFS fixed drive.
- Administrator approval for raw volume access.
- **64-bit CPython 3.11 or 3.15** to use the included compiled parser.
- [Ollama for Windows](https://ollama.com/download/windows) and the `qwen3.5:4b` model for conversational AI.

Python 3.11 or newer can run the source application. The included binaries target **CPython 3.11 and 3.15 on Windows x64**. Other Python versions use the Python parser unless you build a matching compiled parser.

### Get the source and launch

Download and extract the [source ZIP](https://github.com/NiketF/SAGE/archive/refs/heads/main.zip), open PowerShell in the extracted folder, and run:

```powershell
python -m pip install .
python -B .\run_sage.py
```

Or clone the repository:

```powershell
git clone https://github.com/NiketF/SAGE.git
cd SAGE
python -m pip install .
python -B .\run_sage.py
```

SAGE opens in Qt by default. Approve the administrator prompt, select a drive, and scan. The default parser selection uses the compiled component when it is installed and the Python parser when it is absent.

### Enable the local AI assistant

Install [Ollama](https://ollama.com/download/windows), then download SAGE's configured model:

```powershell
ollama pull qwen3.5:4b
```

For semantic search, you can also download the local embedding model with `ollama pull all-minilm:22m`.

Launch SAGE after installing Ollama and downloading the model. SAGE can start the installed Ollama runtime when needed and load the model in the background. **Ready** means Ollama reports the chat model loaded. Use **Start AI** or **Retry AI** when the app offers it. Scanning, tree browsing and offline drive assessment are available while the model loads.

The model download needs internet access. Local inference speed depends on model readiness and CPU/GPU resources. The model is installed separately from SAGE; see the [model page](https://ollama.com/library/qwen3.5).

## Local by design

SAGE's current AI client communicates with Ollama at `127.0.0.1:11434`. There is no integrated cloud AI API or API-key requirement.

The local SQLite index stores scan metadata under `%LOCALAPPDATA%\SAGE`. FTS5 searches limited excerpts from eligible text files, and sqlite-vec supports local embedding retrieval. MFT scanning itself does not read every file's contents. Text indexing is bounded by format, size, time and location rules; it is not a complete content audit.

## Know the boundaries

SAGE helps you investigate and decide. It does not establish every application's dependencies or know which personal files matter to you.

- **Scan coverage:** skipped records and live filesystem changes can affect results. A missing search hit is not proof that a file does not exist.
- **Space accounting:** logical size, attributed allocation and recoverable space differ. Allocated totals still need validation on some volumes; a scan total is not a promise of space that deletion will recover.
- **Hard links:** multiple paths can share physical storage. Removing one path may free no file data.
- **Duplicate candidates:** equal measured sizes identify possibilities. File contents are not compared to prove duplicates.
- **AI coverage:** retrieved hierarchy samples and text searches can be partial. Search uses scan metadata, eligible text excerpts, and local embeddings where available. An item can be found by filename or metadata even when its document contents were never indexed. Review cleanup advice before acting.
- **NTFS support:** this preview does not provide deleted-file forensics or network/non-NTFS scanning. MFT layouts requiring additional mapping records beyond the supported root mapping are rejected rather than reported as complete.

<details>
<summary><strong>Under the hood: the scan and assistant pipeline</strong></summary>

```text
NTFS drive
  → Existing raw MFT reader
  → C batch parser, or Python compatibility parser
  → Hard-link and extension-record reconciliation
  → Parent–child hierarchy + combined counts and sizes
  → Interactive file tree
      ├─ Background local search indexing
      ├─ Background C: cleanup preparation
      └─ Selected item / question
          → Validated read-only evidence tools
          → Local Ollama model
          → Streamed explanation
```

The diagram summarizes the evidence flow. For natural-language requests, the assistant first interprets the question, then retrieves the evidence it needs. Python coordinates the application and retains the existing `ScanResult` contract. The C extension accelerates record processing. Qt updates stay on the UI thread, and worker results are checked against the active scan so stale results cannot replace a newer drive's view.

Relevant code: [MFT reader](src/sage/platform/windows/mft.py), [C parser](src/sage/platform/windows/_mft_fast.c), [hierarchy](src/sage/services/hierarchy.py), [conversation](src/sage/services/conversation.py), [tool validation](src/sage/services/tool_registry.py), and [cleanup rules](src/sage/services/cleanup.py).

The engineering reference, including the full change timeline, is [docs/TECHNICAL.md](docs/TECHNICAL.md).

</details>

<details>
<summary><strong>Development, validation and timing</strong></summary>

Run the checks from the repository root:

```powershell
$env:PYTHONPATH = 'src;tests'
python -B -m unittest discover -s tests
```

The development checks cover scan parsing, file operations, search, conversation scope, duplicate choices, and model startup. Compiled-parser checks need the matching extension. Use the running app to verify drive timings and live answer quality.

Capture a local timing report with an explicit parser selection:

```powershell
python -B .\run_sage.py --scan-timings --mft-parser=c
```

Use `--mft-parser=python` for comparison. Timings are saved locally to `%LOCALAPPDATA%\SAGE\scan-timing-last.json`. Check the active parser, record count and skipped records alongside duration. See [timing definitions](scripts/SCAN-TIMING.md) and [compiled-parser build instructions](scripts/C-PARSER.md).

</details>

For AI diagnostics, add `--ai-timings` to the launch command. The app writes startup, model-call, lookup, and reply timings to `%LOCALAPPDATA%\SAGE\ai-timing-last.json`. When SAGE starts Ollama in timing mode, it also saves a separate local Ollama server log. Compare cold and warm runs separately.

## Distribution

### GitHub and open-source release

SAGE is currently distributed as a source preview. This checkout has no repository license file. An open-source release needs a maintainer-selected license, dependency notices, and a review of redistribution terms for any bundled runtime or model. Pair the release with a tagged source revision, versioned Windows artifacts, checksums and release notes. [Open Source Definition](https://opensource.org/osd)

### Microsoft Store release

The Store release is planned for the native Qt desktop app. Before submission, validate install, update and uninstall on clean Windows systems. Check administrator approval and raw NTFS access in the chosen packaging format, offline assessment, and the optional Ollama setup. Prepare the listing, privacy disclosures and support information.

Microsoft supports MSIX and a Win32 MSI/EXE submission route. The MSI/EXE route requires a standalone signed installer, silent installation and a versioned HTTPS download for Partner Center. Packaging, signing and certification remain release work. [Windows distribution paths](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/choose-distribution-path) · [MSI/EXE package requirements](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msi/app-package-requirements)

## Help improve SAGE

Found a scan mismatch, an unclear answer or a performance issue? [Open an issue](https://github.com/NiketF/SAGE/issues) with your Windows version, app revision, parser selection and anonymized timings. For AI issues, include a reproducible question and expected behavior without sharing private files.

---

**See the space. Ask the question. Make an informed choice.**

[**Get the SAGE source**](https://github.com/NiketF/SAGE/archive/refs/heads/main.zip) · [Explore the code](https://github.com/NiketF/SAGE) · [Report an issue](https://github.com/NiketF/SAGE/issues)

