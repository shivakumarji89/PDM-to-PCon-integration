[CmdletBinding()]
param(
    [ValidateSet("standalone", "onefile")]
    [string]$Mode = "standalone"
)

$ErrorActionPreference = "Stop"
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

# Nuitka places standalone executables inside the generated .dist directory.
# Onefile executables are written directly into the configured output directory.
if ($Mode -eq "standalone") {
    $Exe = Join-Path (Join-Path $OutputDir "main.dist") "MK_Product_Workbench.exe"
} else {
    $Exe = Join-Path $OutputDir "MK_Product_Workbench.exe"
}

if (-not (Test-Path -LiteralPath $Exe -PathType Leaf)) {
    throw "Build completed without the expected executable: $Exe"
}
if ((Get-Item -LiteralPath $Exe).Length -le 0) {
    throw "The generated executable is empty: $Exe"
}

Write-Host "Build verified: $Exe" -ForegroundColor Green
Write-Host "Note: Microsoft ODBC Driver for SQL Server must be installed on target PCs."
