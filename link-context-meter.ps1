# One-time: link context-meter into both desktop plugin doors (same pattern
# as link-immich-photo-day.ps1). Run once per machine:
#   powershell -File D:\X\Dev\Other\hermes-plugins\link-context-meter.ps1
# Then: Ctrl+K -> "Reload desktop plugins".
$ErrorActionPreference = 'Stop'

$src = "D:\X\Dev\Other\hermes-plugins\context-meter"
$srcDesktop = "$src\desktop"

if (-not (Test-Path "$srcDesktop\plugin.js")) { Write-Host "Source missing on D: ($srcDesktop)"; exit 1 }

# 1. plugins door: C:\Users\...\hermes\plugins\context-meter -> whole source folder
$dst1 = "C:\Users\nikna\AppData\Local\hermes\plugins\context-meter"
if (Test-Path $dst1) {
    if ((Get-Item $dst1).LinkType -ne 'Junction') {
        Remove-Item -Recurse -Force $dst1
        New-Item -ItemType Junction -Path $dst1 -Target $src | Out-Null
        Write-Host "plugins\context-meter -> junction to $src"
    } else { Write-Host "plugins\context-meter already a junction" }
} else {
    New-Item -ItemType Junction -Path $dst1 -Target $src | Out-Null
    Write-Host "plugins\context-meter -> junction created"
}

# 2. desktop-plugins door: ...\hermes\desktop-plugins\context-meter -> desktop folder
$dst2 = "C:\Users\nikna\AppData\Local\hermes\desktop-plugins\context-meter"
if (Test-Path $dst2) {
    if ((Get-Item $dst2).LinkType -ne 'Junction') {
        Remove-Item -Recurse -Force $dst2
        New-Item -ItemType Junction -Path $dst2 -Target $srcDesktop | Out-Null
        Write-Host "desktop-plugins\context-meter -> junction to $srcDesktop"
    } else { Write-Host "desktop-plugins\context-meter already a junction" }
} else {
    New-Item -ItemType Junction -Path $dst2 -Target $srcDesktop | Out-Null
    Write-Host "desktop-plugins\context-meter -> junction created"
}

Write-Host "Done. Ctrl+K -> Reload desktop plugins."