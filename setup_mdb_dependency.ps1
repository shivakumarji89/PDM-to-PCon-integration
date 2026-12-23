[CmdletBinding()]
param(
    [switch]$Install,
    [string]$InstallerPath
)

$ErrorActionPreference = "Stop"
$ProviderProgId = "Microsoft.ACE.OLEDB.16.0"
$PowerShell32 = Join-Path $env:WINDIR "SysWOW64\WindowsPowerShell\v1.0\powershell.exe"
$Probe = @'
$t = [Type]::GetTypeFromProgID("Microsoft.ACE.OLEDB.16.0")
if (-not $t) { exit 3 }
try {
    $o = [Activator]::CreateInstance($t)
    [void][Runtime.InteropServices.Marshal]::ReleaseComObject($o)
} catch {
    exit 4
}
exit 0
'@

function Test-AceProvider {
    if (-not (Test-Path -LiteralPath $PowerShell32 -PathType Leaf)) {
        return @{ Available = $false; Reason = "32-bit Windows PowerShell was not found." }
    }
    try {
        $result = Start-Process -FilePath $PowerShell32 -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $Probe) -Wait -PassThru -WindowStyle Hidden
        switch ($result.ExitCode) {
            0 { return @{ Available = $true; Reason = "ACE OLEDB 16.0 initialized successfully in 32-bit PowerShell." } }
            3 { return @{ Available = $false; Reason = "ACE OLEDB 16.0 is not registered for 32-bit applications." } }
            4 { return @{ Available = $false; Reason = "ACE OLEDB 16.0 is registered but could not be initialized." } }
            default { return @{ Available = $false; Reason = "ACE provider probe failed with exit code $($result.ExitCode)." } }
        }
    } catch {
        return @{ Available = $false; Reason = "ACE provider probe could not run: $($_.Exception.Message)" }
    }
}

function Get-OfficePlatform {
    $keys = @(
        "HKLM:\SOFTWARE\Microsoft\Office\ClickToRun\Configuration",
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Office\ClickToRun\Configuration"
    )
    foreach ($key in $keys) {
        if (Test-Path $key) {
            $platform = (Get-ItemProperty -LiteralPath $key -Name Platform -ErrorAction SilentlyContinue).Platform
            if ($platform) { return ([string]$platform).ToLowerInvariant() }
        }
    }
    return $null
}

Write-Host "Checking the 32-bit MDB database provider..." -ForegroundColor Cyan
$check = Test-AceProvider
if ($check.Available) {
    Write-Host $check.Reason -ForegroundColor Green
    exit 0
}
Write-Host $check.Reason -ForegroundColor Yellow

$officePlatform = Get-OfficePlatform
if ($officePlatform -eq "x64") {
    Write-Error "64-bit Microsoft Office was detected. Do not install the 32-bit ACE package automatically; ask IT to provide a supported ACE/Office configuration for this machine."
    exit 3
}
if ($officePlatform -and $officePlatform -ne "x86") {
    Write-Error "Microsoft Office architecture could not be identified safely (reported '$officePlatform'). Ask IT to validate the Office/ACE architecture before installing."
    exit 3
}

if (-not $InstallerPath) {
    $candidate = Join-Path $PSScriptRoot "AccessDatabaseEngine.exe"
    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        $InstallerPath = $candidate
    }
}

if (-not $Install) {
    Write-Host ""
    Write-Host "No installation was attempted." -ForegroundColor Yellow
    Write-Host "To install an IT-approved 32-bit Microsoft Access Database Engine 2016 redistributable, run this script from an elevated PowerShell window with -Install."
    Write-Host "Example: .\setup_mdb_dependency.ps1 -Install -InstallerPath .\AccessDatabaseEngine.exe"
    exit 2
}

if (-not $InstallerPath -or -not (Test-Path -LiteralPath $InstallerPath -PathType Leaf)) {
    Write-Error "The approved 32-bit Access Database Engine installer was not found. Place it beside this script as AccessDatabaseEngine.exe or supply -InstallerPath. Obtain the installer from Microsoft/your IT software repository."
    exit 2
}

$installer = (Resolve-Path -LiteralPath $InstallerPath).Path
Write-Host "Starting the approved 32-bit ACE installer. Administrative approval may be required..." -ForegroundColor Cyan
$process = Start-Process -FilePath $installer -ArgumentList "/quiet" -Wait -PassThru
if ($process.ExitCode -notin @(0, 3010)) {
    Write-Error "ACE installer failed with exit code $($process.ExitCode). Ask IT to review the installer log and Office compatibility."
    exit $process.ExitCode
}

Start-Sleep -Seconds 2
$after = Test-AceProvider
if (-not $after.Available) {
    Write-Error "The installer completed, but the Workbench's 32-bit ACE provider check still fails: $($after.Reason) Ask IT to verify the installation and Office architecture."
    exit 4
}

Write-Host "MDB dependency is ready. $($after.Reason)" -ForegroundColor Green
if ($process.ExitCode -eq 3010) {
    Write-Host "Windows requested a restart before all applications can use the provider." -ForegroundColor Yellow
}
exit 0
