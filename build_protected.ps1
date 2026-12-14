[CmdletBinding()]
param(
    [ValidateSet("standalone", "onefile")]
    [string]$Mode = "standalone"
)

$ErrorActionPreference = "Stop"
# Protected release build: generated binaries are validated by the dedicated GitHub Actions workflow.
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

if (-not (Test-Path "main.py")) {
    throw "Run this script from the repository checkout; main.py was not found."
}
if (-not (Test-Path "resources/millerknoll.ico")) {
    throw "Application icon is missing: resources/millerknoll.ico"
}

$Python = Get-Command python -ErrorAction SilentlyContinue
if (-not $Python) { throw "Python 3.12 x64 is required." }

python -c "import sys; assert sys.version_info >= (3, 12) and sys.version_info < (3, 13), 'Use Python 3.12.x for release builds'"
if ($LASTEXITCODE -ne 0) { throw "Unsupported Python version. Use Python 3.12.x." }

python -c "import nuitka, PySide6, pyodbc"
if ($LASTEXITCODE -ne 0) {
    throw "Build dependencies are missing. Run: python -m pip install -r requirements.txt -r requirements-protected-build.txt"
}

$OutputDir = Join-Path $Root "build/nuitka/$Mode"
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

$Arguments = @(
    "--enable-plugin=pyside6",
    "--include-qt-plugins=platforms",
    "--windows-console-mode=disable",
    "--windows-icon-from-ico=resources/millerknoll.ico",
    "--include-data-dir=resources=resources",
    "--include-data-dir=assets=assets",
    "--include-package=ai",
    "--include-package=core",
    "--include-package=data_centre",
    "--include-package=models",
    "--include-package=repositories",
    "--include-package=services",
    "--include-package=ui",
    "--include-package=utils",
    "--include-package=workflow",
    "--include-package=repo_sync_agent",
    "--include-module=pyodbc",
    "--output-dir=$OutputDir",
    "--output-filename=MK_Product_Workbench.exe",
    "--assume-yes-for-downloads",
    "main.py"
)

if ($Mode -eq "standalone") {
    $Arguments = @("--standalone") + $Arguments
} else {
    $Arguments = @("--onefile") + $Arguments
}

Write-Host "Building MK Product Workbench ($Mode) with Nuitka..." -ForegroundColor Cyan
& python -m nuitka @Arguments
if ($LASTEXITCODE -ne 0) {
    throw "Nuitka build failed with exit code $LASTEXITCODE."
}

if ($Mode -eq "standalone") {
    $Exe = Join-Path $OutputDir "main.dist/MK_Product_Workbench.exe"
} else {
    $Exe = Join-Path $OutputDir "MK_Product_Workbench.exe"
}
if (-not (Test-Path $Exe)) {
    $Candidates = @(Get-ChildItem -Path $OutputDir -Filter "MK_Product_Workbench.exe" -File -Recurse -ErrorAction SilentlyContinue)
    if ($Candidates.Count -eq 1) { $Exe = $Candidates[0].FullName }
    else { throw "Build completed without one unambiguous executable under: $OutputDir" }
}
if ((Get-Item $Exe).Length -le 0) {
    throw "The generated executable is empty."
}

Write-Host "Build verified: $Exe" -ForegroundColor Green
Write-Host "Note: Microsoft ODBC Driver for SQL Server must be installed on target PCs."
