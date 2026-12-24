[CmdletBinding()]
param(
    [switch]$Install,
    [string]$InstallerPath
)

$ErrorActionPreference = "Stop"
$ProviderProgId = "Microsoft.ACE.OLEDB.16.0"
$PowerShellHosts = @(
    @{ Bits = 32; Path = (Join-Path $env:WINDIR "SysWOW64\WindowsPowerShell\v1.0\powershell.exe") },
    @{ Bits = 64; Path = (Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe") }
)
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
    $results = @()
    foreach ($hostInfo in $PowerShellHosts) {
        if (-not (Test-Path -LiteralPath $hostInfo.Path -PathType Leaf)) { continue }
        try {
            $result = Start-Process -FilePath $hostInfo.Path -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $Probe) -Wait -PassThru -WindowStyle Hidden
            if ($result.ExitCode -eq 0) {
                return @{ Available = $true; Bits = $hostInfo.Bits; Reason = "ACE OLEDB 16.0 initialized successfully in $($hostInfo.Bits)-bit PowerShell." }
            }
            $detail = if ($result.ExitCode -eq 3) { "not registered" } elseif ($result.ExitCode -eq 4) { "could not be initialized" } else { "probe exit code $($result.ExitCode)" }
            $results += "$($hostInfo.Bits)-bit: $detail"
        } catch {
            $results += "$($hostInfo.Bits)-bit: probe failed: $($_.Exception.Message)"
        }
    }
    return @{ Available = $false; Bits = $null; Reason = ($results -join "; ") }
}

Write-Host "Checking ACE OLEDB 16.0 in both PowerShell architectures..." -ForegroundColor Cyan
$check = Test-AceProvider
if ($check.Available) {
    Write-Host $check.Reason -ForegroundColor Green
    exit 0
}
Write-Host "ACE provider is unavailable: $($check.Reason)" -ForegroundColor Yellow

if (-not $Install) {
    Write-Host ""
    Write-Host "No installation was attempted." -ForegroundColor Yellow
    Write-Host "Install the Microsoft Access Database Engine redistributable matching the Office/ACE architecture approved by your IT team."
    Write-Host "Then rerun this check. Do not force-install a different architecture over an existing Office installation."
    exit 2
}

if (-not $InstallerPath) {
    $candidate = Join-Path $PSScriptRoot "AccessDatabaseEngine.exe"
    if (Test-Path -LiteralPath $candidate -PathType Leaf) { $InstallerPath = $candidate }
}
if (-not $InstallerPath -or -not (Test-Path -LiteralPath $InstallerPath -PathType Leaf)) {
    Write-Error "The approved Microsoft Access Database Engine installer was not found. Supply its path with -InstallerPath."
    exit 2
}

$installer = (Resolve-Path -LiteralPath $InstallerPath).Path
Write-Host "Starting the IT-approved ACE installer. Administrative approval may be required..." -ForegroundColor Cyan
$process = Start-Process -FilePath $installer -ArgumentList "/quiet" -Wait -PassThru
if ($process.ExitCode -notin @(0, 3010)) {
    Write-Error "ACE installer failed with exit code $($process.ExitCode). Ask IT to review Office compatibility and the installer log."
    exit $process.ExitCode
}

Start-Sleep -Seconds 2
$after = Test-AceProvider
if (-not $after.Available) {
    Write-Error "The installer completed, but ACE could not initialize in either PowerShell architecture: $($after.Reason)"
    exit 4
}
Write-Host "MDB dependency is ready. $($after.Reason)" -ForegroundColor Green
if ($process.ExitCode -eq 3010) {
    Write-Host "Windows requested a restart before all applications can use the provider." -ForegroundColor Yellow
}
exit 0
