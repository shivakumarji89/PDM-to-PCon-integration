[CmdletBinding()]
param(
    [string]$SigningKey = "$env:USERPROFILE\MKReleaseKeys\mk_workbench_ed25519_private.pem",
    [string]$ExpiryDate = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

if (-not (Test-Path "main.py")) { throw "Run this script from the repository root; main.py was not found." }
if (-not (Test-Path "MK_Workbench_Phase4.spec")) { throw "PyInstaller spec is missing." }
if (-not (Test-Path "resources/millerknoll.ico")) { throw "Application icon is missing." }

$Python = Get-Command python -ErrorAction SilentlyContinue
if (-not $Python) { throw "Python 3.12 x64 is required." }
python -c "import sys, struct; assert sys.version_info[:2] == (3, 12) and struct.calcsize('P') * 8 == 64"
if ($LASTEXITCODE -ne 0) { throw "Use 64-bit Python 3.12." }

python -c "import PyInstaller, cryptography, PySide6, pyodbc"
if ($LASTEXITCODE -ne 0) {
    throw "Install requirements.txt, requirements-build.txt and requirements-protected-build.txt first."
}

if (-not (Test-Path -LiteralPath $SigningKey -PathType Leaf)) {
    throw "Signing private key not found: $SigningKey. Generate it once with scripts/package_expiry.py generate-key and keep it outside the repository."
}
if (-not (Test-Path "release_keys/release_public_key.pem")) {
    throw "Public verification key missing: release_keys/release_public_key.pem. Generate the key pair before building."
}

if ([string]::IsNullOrWhiteSpace($ExpiryDate)) {
    $ExpiryDate = (Get-Date).Date.AddYears(1).ToString("yyyy-MM-dd")
}
try { [DateTime]::ParseExact($ExpiryDate, "yyyy-MM-dd", [Globalization.CultureInfo]::InvariantCulture) | Out-Null }
catch { throw "ExpiryDate must use YYYY-MM-DD." }

Write-Host "Signing package expiry: $ExpiryDate" -ForegroundColor Cyan
python scripts/package_expiry.py sign --private-key "$SigningKey" --expiry-date "$ExpiryDate" --output "release/package_expiry.json"
if ($LASTEXITCODE -ne 0) { throw "Could not sign package expiry metadata." }

$Scratch = Join-Path ([System.IO.Path]::GetTempPath()) ("MK_Workbench_Release-" + [Guid]::NewGuid().ToString("N"))
$Work = Join-Path $Scratch "work"
$Dist = Join-Path $Scratch "dist"
New-Item -ItemType Directory -Force -Path $Work, $Dist | Out-Null

Write-Host "Building the previous PyInstaller single-file EXE process..." -ForegroundColor Cyan
& python -m PyInstaller --noconfirm --clean --workpath $Work --distpath $Dist ".\MK_Workbench_Phase4.spec"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

$Exe = Join-Path $Dist "MK_Product_Workbench_Phase6.exe"
if (-not (Test-Path -LiteralPath $Exe -PathType Leaf)) { throw "Expected executable was not produced: $Exe" }
if ((Get-Item -LiteralPath $Exe).Length -le 0) { throw "Generated executable is empty." }

$PublishDir = Join-Path $Root "dist"
New-Item -ItemType Directory -Force -Path $PublishDir | Out-Null
$Published = Join-Path $PublishDir "MK_Product_Workbench.exe"
Copy-Item -LiteralPath $Exe -Destination $Published -Force

Write-Host "BUILD COMPLETE: $Published" -ForegroundColor Green
Write-Host "Package expires after $ExpiryDate. Microsoft ODBC Driver for SQL Server remains a machine-level dependency." -ForegroundColor Yellow
