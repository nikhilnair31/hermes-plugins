# Converts immich-photo-day to a junction (same pattern as tv-remote).
$src = "D:\X\Dev\Other\hermes-plugins\immich-photo-day"
$dst = "C:\Users\nikna\AppData\Local\hermes\plugins\immich-photo-day"

if (-not (Test-Path "$src\desktop\plugin.js")) { Write-Host "Source missing on D:"; exit 1 }

# 1. Point the plugins door at D: (junction). Remove the real folder if present.
if (Test-Path $dst) {
    if ((Get-Item $dst).LinkType -ne 'Junction') {
        Remove-Item -Recurse -Force $dst
        New-Item -ItemType Junction -Path $dst -Target $src | Out-Null
        Write-Host "plugins\immich-photo-day -> junction to $src"
    } else { Write-Host "already a junction" }
} else {
    New-Item -ItemType Junction -Path $dst -Target $src | Out-Null
    Write-Host "plugins\immich-photo-day -> junction created"
}

# 2. Replace the standalone desktop-plugins copy with a junction too.
$dst2 = "C:\Users\nikna\AppData\Local\hermes\desktop-plugins\immich-photo-day"
if (Test-Path $dst2) {
    if ((Get-Item $dst2).LinkType -ne 'Junction') {
        Remove-Item -Recurse -Force $dst2
        New-Item -ItemType Junction -Path $dst2 -Target "$src\desktop" | Out-Null
        Write-Host "desktop-plugins\immich-photo-day -> junction to $src\desktop"
    } else { Write-Host "desktop-plugins copy already a junction" }
} else {
    New-Item -ItemType Junction -Path $dst2 -Target "$src\desktop" | Out-Null
    Write-Host "desktop-plugins\immich-photo-day -> junction created"
}
Write-Host "Done. Ctrl+K -> Reload desktop plugins."
