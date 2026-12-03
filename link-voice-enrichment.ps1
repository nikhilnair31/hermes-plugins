# Creates the voice-enrichment junctions (same pattern as immich-photo-day).
$src = "D:\X\Dev\Other\hermes-plugins\voice-enrichment"
$dst = "C:\Users\nikna\AppData\Local\hermes\plugins\voice-enrichment"

if (-not (Test-Path "$src\desktop\plugin.js")) { Write-Host "Source missing on D:"; exit 1 }

# 1. Point the plugins door at D: (junction). Remove the real folder if present.
if (Test-Path $dst) {
    if ((Get-Item $dst).LinkType -ne 'Junction') {
        Remove-Item -Recurse -Force $dst
        New-Item -ItemType Junction -Path $dst -Target $src | Out-Null
        Write-Host "plugins\voice-enrichment -> junction to $src"
    } else { Write-Host "already a junction" }
} else {
    New-Item -ItemType Junction -Path $dst -Target $src | Out-Null
    Write-Host "plugins\voice-enrichment -> junction created"
}

# 2. Replace the standalone desktop-plugins copy with a junction too.
$dst2 = "C:\Users\nikna\AppData\Local\hermes\desktop-plugins\voice-enrichment"
if (Test-Path $dst2) {
    if ((Get-Item $dst2).LinkType -ne 'Junction') {
        Remove-Item -Recurse -Force $dst2
        New-Item -ItemType Junction -Path $dst2 -Target "$src\desktop" | Out-Null
        Write-Host "desktop-plugins\voice-enrichment -> junction to $src\desktop"
    } else { Write-Host "desktop-plugins copy already a junction" }
} else {
    New-Item -ItemType Junction -Path $dst2 -Target "$src\desktop" | Out-Null
    Write-Host "desktop-plugins\voice-enrichment -> junction created"
}
Write-Host "Done. Ctrl+K -> Reload desktop plugins."