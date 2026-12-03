# Link all tv-remote + immich desktop plugin copies to the D: share (one-time fix).
# After this, updates to D:\X\Dev\Other\hermes-plugins\... appear in the app instantly (hot-reload).
$ErrorActionPreference = 'Stop'

$links = @(
    @{ link = "C:\Users\nikna\AppData\Local\hermes\desktop-plugins\tv-remote";        target = "D:\X\Dev\Other\hermes-plugins\tv-remote\desktop" },
    @{ link = "C:\Users\nikna\AppData\Local\hermes\desktop-plugins\immich-photo-day"; target = "D:\X\Dev\Other\hermes-plugins\immich-photo-day\desktop" }
)

foreach ($l in $links) {
    if (Test-Path $l.link) {
        $item = Get-Item $l.link -Force
        if ($item.LinkType -eq 'Junction') {
            Write-Host "already junction: $($l.link)"
            continue
        }
        Remove-Item -Recurse -Force $l.link
    }
    New-Item -ItemType Junction -Path $l.link -Target $l.target | Out-Null
    Write-Host "junction: $($l.link) -> $($l.target)"
}
Write-Host "Done. Ctrl+K -> Reload desktop plugins once."
