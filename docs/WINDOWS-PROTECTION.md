# Windows protection in cleanup review

SAGE's cleanup list uses a retained scan and read-only Windows evidence. It does
not ask the local model which files are protected. AI may explain a result,
but it cannot add paths, change a verdict, or enable a removal action.

## What the catalog records

- **Persistent observations:** `%LOCALAPPDATA%\SAGE\sensitive.sqlite3`, table
  `sensitive_items`, is separate from the scan index. A new Windows refusal
  records the Windows volume GUID and the normalized relative path in the key,
  with the original path, source, reason, and any available Windows error in
  the row. The same disk can be reviewed under a different drive letter. A
  replacement disk does not inherit that refusal. No earlier row is rewritten
  to guess its identity. Legacy rows on a drive with a verified GUID and rows
  whose volume could not be bound remain diagnostic, not verified restrictions.
- **Evidence for the current review:** the app compares the scan's volume with
  the mounted volume. It resolves retained paths, uses active Windows location
  rules, and combines the catalog with device, driver and service evidence.
  The assessment exposes `protection_evidence` for diagnostics, with full
  paths, the evidence source, the reason, and the volume GUID where available.
  This excerpt is not inserted into the cleanup recommendations.
- **Windows Resource Protection (WRP):** the app uses
  [SfcIsFileProtected](https://learn.microsoft.com/en-us/windows/win32/api/sfc/nf-sfc-sfcisfileprotected)
  on individual retained files during cleanup review. A positive result protects
  that file and blocks recommending removal of any folder containing it as a
  whole. Results from this bounded check are part of the read-only review, not
  an automatic write to the refusal database. The older
  [enumeration API](https://learn.microsoft.com/en-us/windows/win32/api/sfc/nf-sfc-sfcgetnextprotectedfile)
  is not supported on modern Windows, so this is not an exhaustive list of all
  protected resources.

For a large review, SAGE checks proposed cleanup and app paths first, then
checks other retained paths within a budget. It does not follow junctions.
Partial or unavailable native coverage is disclosed. Permanent cache clearing
requires a verified mounted volume, complete WRP checks for the candidate
subtree, and the existing restrictions. No WRP match is not a safety clearance.
Supported uninstall and Windows-managed cleanup remain distinct from directly
deleting files. Service registration alone does not prove a hardware or Windows
dependency. A folder called `E:\System32` is not treated as the active system
folder on a machine running `C:\Windows`; an apparent offline Windows layout
such as `E:\Windows\System32` is still treated conservatively.

Windows references:
[volume naming](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-volume),
[mount identity](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getvolumenameforvolumemountpointw),
[path mount resolution](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getvolumepathnamew),
[installed service and driver records](https://learn.microsoft.com/en-us/windows/win32/services/database-of-installed-services),
and [device properties](https://learn.microsoft.com/en-us/windows-hardware/drivers/kernel/setting-device-object-registry-properties-after-installation).

## Release verification

On Windows, run the Qt app using the configured local Ollama model. Keep the
drive checks read-only. Use the mixed C: scenario and a same-name folder on
another volume, then verify a real optional service-backed app and compare the
shown paths and sizes with the tree. Inspect coverage and reasons when a
candidate is absent. Record time to the list, time to the first explanation,
and completion separately. Test Stop and exact-path follow-ups without moving,
uninstalling, clearing, or deleting any item.
