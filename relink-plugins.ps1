# relink-plugins.ps1 - re-point the Hermes desktop plugin junctions after the
# hermes-plugins folder moved to D:\X\Dev\Other\hermes-plugins.
# Safe to re-run. Run it as:
#   powershell -ExecutionPolicy Bypass -File D:\X\Dev\Other\hermes-plugins\relink-plugins.ps1
$ErrorActionPreference = 'Stop'
$root  = 'D:\X\Dev\Other\hermes-plugins'
$local = Join-Path $env:LOCALAPPDATA 'hermes'

$pairs = @(
    @{ link = "$local\plugins\context-meter";            target = "$root\context-meter" },
    @{ link = "$local\desktop-plugins\context-meter";    target = "$root\context-meter\desktop" },
    @{ link = "$local\plugins\immich-photo-day";         target = "$root\immich-photo-day" },
    @{ link = "$local\desktop-plugins\immich-photo-day"; target = "$root\immich-photo-day\desktop" },
    @{ link = "$local\desktop-plugins\tv-remote";        target = "$root\tv-remote\desktop" }
)

foreach ($p in $pairs) {
    $link   = $p.link
    $target = $p.target
    if (-not (Test-Path -LiteralPath $target)) { Write-Host "MISSING TARGET: $target"; continue }

    $item = $null
    try { $item = Get-Item -LiteralPath $link -Force } catch { $item = $null }

    if ($item -ne $null -and $item.LinkType -eq 'Junction') {
        $cur = @($item.Target) | ForEach-Object { "$_".TrimEnd('\') }
        if ($cur -contains $target.TrimEnd('\')) { Write-Host "OK       : $link"; continue }
        Write-Host "RE-POINT : $link"
        cmd /c rmdir "$link" | Out-Null
    }
    elseif ($item -ne $null) {
        Write-Host "SKIPPED  : $link (not a junction - left alone, check by hand)"
        continue
    }
    else {
        # absent, or a dangling junction left over from the move
        cmd /c rmdir "$link" 2>$null | Out-Null
    }
    if (Test-Path -LiteralPath $link) { Write-Host "STUCK    : $link still exists, remove it by hand and re-run"; continue }
    New-Item -ItemType Junction -Path $link -Target $target | Out-Null
    Write-Host "LINKED   : $link  ->  $target"
}

Write-Host ''
Write-Host 'Done. In Hermes press Ctrl+K and pick "Reload desktop plugins".'