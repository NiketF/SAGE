param([string]$Compiler = "ISCC.exe")
$ErrorActionPreference = "Stop"
Push-Location (Join-Path $PSScriptRoot "../..")
try {
    python -B -c "import sys; sys.exit(sys.prefix == sys.base_prefix)"
    if ($LASTEXITCODE) { throw "Activate a clean release virtual environment before building." }
    $version = python -c "import tomllib; print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])"
    if ($LASTEXITCODE) { throw "Could not read the project version." }
    python -m PyInstaller --noconfirm --clean --windowed --onedir --uac-admin --noupx --name SAGE --paths src --icon (Resolve-Path packaging/windows/SAGE.ico) --collect-all sqlite_vec --hidden-import sage.platform.windows._mft_fast --exclude-module tkinter.test --distpath dist --workpath build/freezer --specpath build run_sage.py
    if ($LASTEXITCODE) { throw "Application packaging failed." }
    python -B packaging/windows/collect_licenses.py dist/SAGE build/freezer/SAGE dist/installer/SAGE-Qt-Corresponding-Source.zip
    if ($LASTEXITCODE) { throw "License collection or source archive preparation failed." }
    $compilerPath = (Get-Command $Compiler -ErrorAction Stop).Source
    $innoLicense = Join-Path (Split-Path $compilerPath) "LICENSE.TXT"
    if (-not (Test-Path -LiteralPath $innoLicense)) { throw "Inno Setup license file not found." }
    Copy-Item -LiteralPath $innoLicense -Destination dist/SAGE/licenses/Inno-Setup-LICENSE.txt
    & $compilerPath "/DAppVersion=$version" packaging/windows/setup.iss
    if ($LASTEXITCODE) { throw "Installer compilation failed." }
} finally {
    Pop-Location
}
