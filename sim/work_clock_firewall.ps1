# The work clock (sim/start_clock.py dev) reachable from the home network (the user, 2026-12-12).
# Needs administrator rights: run it normally, Windows asks for permission (UAC) once.
#
#   powershell -ExecutionPolicy Bypass -File sim\work_clock_firewall.ps1          # allow
#   powershell -ExecutionPolicy Bypass -File sim\work_clock_firewall.ps1 -Undo    # remove the rule again
#
# What it changes: Windows' firewall rules for the work clock's program (C:\pio3\jc_clean\sim\dev\clock\jcclock.exe)
# only - any rule Windows made for it (a "Block" one is made when its "Allow access?" question is closed) is
# replaced by one that lets in TCP port 80 from the home network only: private networks, the local subnet.
# Nothing from outside the house; no other program, port or clock.
param([switch]$Undo)

$me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $a = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit", "-File", "`"$PSCommandPath`"")
    if ($Undo) { $a += "-Undo" }
    Start-Process powershell -Verb RunAs -ArgumentList $a
    exit
}

$ErrorActionPreference = "Stop"
trap { Write-Host "FAILED: $_" -ForegroundColor Red; exit 1 }

$program = "C:\pio3\jc_clean\sim\dev\clock\jcclock.exe"
$name = "JewishClock work clock (home network)"

# Every rule for that program (Windows' own Block/Allow ones and ours)
Get-NetFirewallApplicationFilter | Where-Object { $_.Program -eq $program } | Get-NetFirewallRule | Remove-NetFirewallRule
Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
if ($Undo) { Write-Host "Removed: the work clock is reachable from this PC only."; exit }

New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Program $program -Protocol TCP -LocalPort 80 `
    -RemoteAddress LocalSubnet -Profile Private | Out-Null
Write-Host "Done: phones and computers on the home network open the work clock at this PC's address (no port)."
Write-Host "This window can be closed."
