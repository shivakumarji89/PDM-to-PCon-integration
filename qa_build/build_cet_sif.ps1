$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python was not found on PATH."
}

python -m pip install --upgrade pyinstaller
if ($LASTEXITCODE -ne 0) { throw "PyInstaller installation failed." }

$arguments = @(
    "--noconfirm",
    "--clean",
    "--windowed",
    "--onefile",
    "--name", "CET_SIF_Validation",
    "--add-data", "resources;resources",
    "--additional-hooks-dir", "qa_build/hooks",
    "--hidden-import", "pyodbc",
    "cet_sif_main.py"
)

if (Test-Path "resources/millerknoll.ico") {
    $arguments = @(
        "--noconfirm", "--clean", "--windowed", "--onefile",
        "--name", "CET_SIF_Validation",
        "--icon", "resources/millerknoll.ico",
        "--add-data", "resources;resources",
        "--additional-hooks-dir", "qa_build/hooks",
        "--hidden-import", "pyodbc",
        "cet_sif_main.py"
    )
}

python -m PyInstaller @arguments
if ($LASTEXITCODE -ne 0) { throw "CET SIF executable build failed." }

Write-Host ""
Write-Host "Build complete: dist/CET_SIF_Validation.exe" -ForegroundColor Green
