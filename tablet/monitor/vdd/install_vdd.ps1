# Parsec Virtual Display Driver silent installer for NEXUS second-screen.
# Usage (as Administrator):
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File "<this dir>\install_vdd.ps1"
# If started without elevation it relaunches itself elevated (UAC prompt) unless -NoElevate.
# Log: <this dir>\install.log (ASCII).  Exit codes: 0 OK, 1 FAIL, 5 not elevated.
param(
    [switch]$NoElevate,
    [switch]$Elevated,
    [int]$WaitSec = 48
)
$ErrorActionPreference = 'Continue'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$log  = Join-Path $here 'install.log'
$exe  = Join-Path $here 'parsec-vdd-0.41.0.0.exe'

function Log([string]$m) {
    $line = "{0}  {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m
    try { Add-Content -LiteralPath $log -Value $line -Encoding UTF8 } catch {}
    try { Write-Output $line } catch {}
}

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$pr = New-Object Security.Principal.WindowsPrincipal($id)
$admin = $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

Log "=== install_vdd.ps1 start: user=$($id.Name) elevated=$admin host=$env:COMPUTERNAME ==="

if (-not $admin) {
    if ($NoElevate) {
        Log "RESULT=FAIL reason=not_elevated (run as Administrator; -NoElevate set)"
        exit 5
    }
    Log "not elevated: relaunching elevated via UAC (wait for the consent prompt) ..."
    try {
        $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $argLine = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Elevated' -f $PSCommandPath
        $p = Start-Process -FilePath $ps -Verb RunAs -ArgumentList $argLine -Wait -PassThru
        Log "elevated child exited with code $($p.ExitCode)"
        exit $p.ExitCode
    } catch {
        Log "RESULT=FAIL reason=elevation_failed detail=$($_.Exception.Message)"
        exit 5
    }
}

function Test-DevicePresent {
    try {
        $d = Get-PnpDevice -PresentOnly -ErrorAction Stop | Where-Object {
            $_.FriendlyName -match 'Parsec' -or $_.InstanceId -match 'PARSEC'
        }
        if ($d) { return @($d) }
    } catch {}
    return @()
}

$ifKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\DeviceClasses\{00b41627-04c4-429e-a26e-0265cf50c8fa}'
function Test-InterfacePresent {
    try {
        if (Test-Path $ifKey) {
            $n = @(Get-ChildItem $ifKey -ErrorAction SilentlyContinue).Count
            if ($n -gt 0) { return $true }
        }
    } catch {}
    return $false
}

function Get-DriverPackages {
    try {
        $txt = (& pnputil.exe /enum-drivers 2>&1 | Out-String)
        $hits = @()
        foreach ($ln in ($txt -split "`r?`n")) {
            if ($ln -match 'parsec') { $hits += $ln.Trim() }
        }
        return $hits
    } catch { return @() }
}

Log "pre-check: exe_exists=$(Test-Path -LiteralPath $exe) interface=$(Test-InterfacePresent) device=$(@(Test-DevicePresent).Count) driver_pkg=$((Get-DriverPackages).Count)"

if (-not (Test-Path -LiteralPath $exe)) {
    Log "RESULT=FAIL reason=installer_missing path=$exe"
    exit 1
}

try {
    $sig = Get-AuthenticodeSignature -LiteralPath $exe
    Log "installer signature: status=$($sig.Status) signer=$($sig.SignerCertificate.Subject)"
} catch { Log "signature check skipped: $($_.Exception.Message)" }

# Idempotent: if the virtual display adapter is already present, do not re-run setup.
if ((@(Test-DevicePresent).Count -gt 0) -and (Test-InterfacePresent)) {
    Log "already installed: Parsec device + interface present -> skip setup"
}

# Always run setup silently if the interface is not available yet.
if (-not ((@(Test-DevicePresent).Count -gt 0) -and (Test-InterfacePresent))) {
    Log "running: `"$exe`" /S  (NSIS silent, manifest requires admin)"
    $sw = [Diagnostics.Stopwatch]::StartNew()
    try {
        $p = Start-Process -FilePath $exe -ArgumentList '/S' -PassThru -Wait
        Log "installer exited code=$($p.ExitCode) after $([int]$sw.Elapsed.TotalSeconds)s"
    } catch {
        Log "installer launch error: $($_.Exception.Message)"
    }
}

# Wait for the device / device interface to show up.
$ok = $false
$loops = [int][Math]::Ceiling($WaitSec / 2.0)
for ($i = 0; $i -lt $loops; $i++) {
    $dev = @(Test-DevicePresent)
    $ifp = Test-InterfacePresent
    if (($dev.Count -gt 0) -and $ifp) { $ok = $true; break }
    # tolerate device present without interface check hit on some builds
    if ($dev.Count -gt 0 -and $i -ge 4) { $ok = $true; break }
    Start-Sleep -Seconds 2
}

Log "--- final state ---"
foreach ($d in @(Test-DevicePresent)) {
    Log ("device: status={0} class={1} name={2} instance={3}" -f $d.Status, $d.Class, $d.FriendlyName, $d.InstanceId)
}
try {
    foreach ($d in @(Get-PnpDevice -Class Display -PresentOnly -ErrorAction SilentlyContinue)) {
        Log ("display-class: status={0} name={1} instance={2}" -f $d.Status, $d.FriendlyName, $d.InstanceId)
    }
} catch { Log "Get-PnpDevice display list failed: $($_.Exception.Message)" }
$pk = @(Get-DriverPackages)
Log "driver packages mentioning parsec: $($pk.Count)"
foreach ($h in $pk) { Log ("  pkg: " + $h) }
Log "interface key present=$([bool](Test-InterfacePresent))"
Log "protocol interface guid key: $ifKey"

if ($ok) {
    Log "RESULT=OK  (Parsec Virtual Display Adapter installed; no reboot expected. Verify with: python monitor\vdd_ctl.py probe)"
    exit 0
} else {
    Log "RESULT=FAIL reason=device_not_detected_after_${WaitSec}s  (see installer exit code / setupapi.dev.log)"
    exit 1
}
