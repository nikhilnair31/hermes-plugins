# Copy each plugin's desktop half from the D: package into the desktop app's
# LIVE scan root (%LOCALAPPDATA%\hermes\desktop-plugins\<id>\plugin.js).
# Run after a sync from nitro. Then Ctrl+K -> "Reload desktop plugins".
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File push-live.ps1
$ErrorActionPreference = 'Stop'
$src = 'D:\X\Dev\Other\hermes-plugins'
$dst = Join-Path $env:LOCALAPPDATA 'hermes\desktop-plugins'
$ids = @('context-meter', 'immich-photo-day', 'tv-remote', 'voice-enrichment')

foreach ($id in $ids) {
  $file = Join-Path $src "$id\desktop\plugin.js"
  if (-not (Test-Path $file)) { Write-Host "skip $id (no source)"; continue }
  $dir = Join-Path $dst $id
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  Copy-Item -LiteralPath $file -Destination (Join-Path $dir 'plugin.js') -Force
  $h = (Get-FileHash (Join-Path $dir 'plugin.js') -Algorithm MD5).Hash.Substring(0, 8)
  Write-Host "copied $id  $h"
}
