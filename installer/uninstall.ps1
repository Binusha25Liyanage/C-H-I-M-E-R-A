# Chimera — uninstall. Settings > Apps > Chimera > Uninstall runs this (the setup puts it in the install folder).
# Removes the program, its shortcuts and its Windows scheduled tasks. Your data in %USERPROFILE%\Chimera stays
# unless you choose to delete it too (the second question; the safe answer, No, is the default).
param([string]$Install = "")

Add-Type -AssemblyName System.Windows.Forms
$ErrorActionPreference = "SilentlyContinue"
$title = "Uninstall Chimera"
if (-not $Install) { $Install = Split-Path -Parent $MyInvocation.MyCommand.Path }

# run from a temporary copy, so the install folder (where this file is) can be deleted
if ($MyInvocation.MyCommand.Path -notlike "$env:TEMP*") {
    $copy = Join-Path $env:TEMP "chimera_uninstall.ps1"
    Copy-Item $MyInvocation.MyCommand.Path $copy -Force
    Start-Process powershell.exe -WindowStyle Hidden -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$copy`"", "-Install", "`"$Install`"")
    exit
}

function Ask($text, $buttons = "YesNo", $icon = "Question", $default = "Button1") {
    return [System.Windows.Forms.MessageBox]::Show($text, $title, $buttons, $icon, $default)
}

$dataDir = Join-Path $env:USERPROFILE "Chimera"
if ((Ask "Remove Chimera from this PC?`n`nYour data (databases, settings, SFA login, WhatsApp session, reports) is kept unless you choose otherwise next.") -ne "Yes") { exit }

# an open Chimera closes itself when its runs finish (backend/self_update.py), like for an update
$beat = Join-Path $dataDir "data\running.json"
function ChimeraOpen {
    try {
        $r = Get-Content $beat -Raw | ConvertFrom-Json
        $now = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000
        if (($now - $r.at) -lt 8 -and (Get-Process -Id $r.pid -ErrorAction SilentlyContinue)) { return $r.pid }
    } catch {}
    $p = Get-Process | Where-Object { $_.MainWindowTitle -eq "C H I M E R A" } | Select-Object -First 1
    if ($p) { return $p.Id }
    return $null
}
$pid0 = ChimeraOpen
if ($pid0) {
    $now = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000
    @{ at = $now; by = "uninstall"; to = "" } | ConvertTo-Json | Set-Content (Join-Path $dataDir "data\close_request.json") -Encoding UTF8
    $t = Get-Date
    while ((ChimeraOpen) -and ((Get-Date) - $t).TotalSeconds -lt 120) { Start-Sleep -Milliseconds 800 }
    if (ChimeraOpen) {
        if ((Ask "Chimera is still open (it may be finishing a run). Close it now and carry on uninstalling?") -ne "Yes") { exit }
        Stop-Process -Id (ChimeraOpen) -Force
        Start-Sleep -Seconds 2
    }
}

# Windows scheduled tasks
Get-ScheduledTask -TaskPath "\Chimera\" -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false
# shortcuts
Remove-Item (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Chimera.lnk") -Force
Remove-Item (Join-Path ([Environment]::GetFolderPath("Desktop")) "Chimera.lnk") -Force
# the program
for ($i = 0; $i -lt 10 -and (Test-Path $Install); $i++) { Remove-Item $Install -Recurse -Force; if (Test-Path $Install) { Start-Sleep -Seconds 1 } }
Remove-Item "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Chimera" -Recurse -Force

if (Test-Path $dataDir) {
    $a = Ask "Chimera is removed.`n`nAlso DELETE your Chimera data in $dataDir ?`n(databases, settings, SFA login, WhatsApp session, reports, backups)`n`nChoose No to keep it - a reinstall then carries on where you left off." "YesNo" "Warning" "Button2"
    if ($a -eq "Yes") { Remove-Item $dataDir -Recurse -Force }
}
if (Test-Path $Install) {
    Ask "Chimera is removed, but some files in $Install were in use and stayed. Delete that folder after restarting the PC." "OK" "Information" | Out-Null
} else {
    Ask "Chimera has been removed from this PC." "OK" "Information" | Out-Null
}
