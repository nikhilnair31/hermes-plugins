# fix-plugin-links.ps1 - repoint the Hermes desktop-plugin doors at the CURRENT
# home of these sources (D:\X\Dev\Other\hermes-plugins).
#
# WHY THIS EXISTS
#   The desktop app loads desktop plugins from
#     %LOCALAPPDATA%\hermes\desktop-plugins\<id>\plugin.js
#   and it only follows REAL folders or NTFS junctions. Windows .lnk shortcuts
#   are plain files to the app - it never opens them - so "Create shortcut"
#   attempts can never work, and Rescan repeats the same scan.
#   The older link-*.ps1 scripts point at D:\X\Dev\hermes-plugins (this folder
#   moved under Other\), so links made from them are dead.
#
# RUN (no admin needed - junctions, not symlinks):
#   double-click fix-plugin-links.cmd,  or:
#   powershell -NoProfile -ExecutionPolicy Bypass -File "D:\X\Dev\Other\hermes-plugins\fix-plugin-links.ps1"
#
# THEN, in the Hermes desktop app:
#   Ctrl+K -> "Reload desktop plugins"   (or Settings -> Plugins -> Rescan)
#   and switch any plugin still showing OFF to ON.

$ErrorActionPreference = 'Stop'

$srcRoot = 'D:\X\Dev\Other\hermes-plugins'
$appRoot = Join-Path $env:LOCALAPPDATA 'hermes'
$ids     = 'context-meter', 'immich-photo-day', 'tv-remote'

if (-not (Test-Path -LiteralPath $srcRoot)) { Write-Host "ERROR: source folder not found: $srcRoot"; exit 1 }
if (-not (Test-Path -LiteralPath $appRoot)) { Write-Host "ERROR: app home not found: $appRoot"; exit 1 }

Write-Host "App home : $appRoot"
Write-Host "Source   : $srcRoot"
Write-Host ''

# 1) Remove leftover Explorer shortcuts from earlier attempts
#    ("<id> - Shortcut.lnk" files in the app's desktop-plugins folder).
foreach ($id in $ids) {
    $lnk = Join-Path $appRoot "desktop-plugins\$id - Shortcut.lnk"
    if (Test-Path -LiteralPath $lnk) {
        Write-Host "[fix]   removing leftover shortcut: $lnk"
        Remove-Item -LiteralPath $lnk -Force
    }
}

# 2) Point both doors at the real folders with junctions.
function Set-PluginJunction {
    param([string]$Link, [string]$Target)

    $item = Get-Item -LiteralPath $Link -Force -ErrorAction SilentlyContinue

    if ($item) {
        $isReparse = [bool]($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)

        if ($isReparse) {
            $cur = @($item.Target)[0]
            if ($item.LinkType -eq 'Junction' -and $cur -and ($cur.TrimEnd('\') -ieq $Target.TrimEnd('\'))) {
                Write-Host "[ok]    $Link  (junction -> $cur)"
                return
            }
            Write-Host "[fix]   $Link  (bad or stale link -> $cur)  removing the link only"
            try { [System.IO.Directory]::Delete($Link, $false) } catch { cmd /c rmdir "$Link" > $null 2>&1 }
        }
        elseif ($item.PSIsContainer) {
            Write-Host "[fix]   $Link  (plain folder)  removing it; a junction takes its place"
            Remove-Item -LiteralPath $Link -Recurse -Force
        }
        else {
            Write-Host "[fix]   $Link  (file, e.g. a .lnk shortcut)  removing it"
            Remove-Item -LiteralPath $Link -Force
        }
    }

    if (Test-Path -LiteralPath $Link) {
        Write-Host "[warn]  $Link still exists after removal - trying rmdir"
        cmd /c rmdir "$Link" > $null 2>&1
    }

    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Link) | Out-Null
    New-Item -ItemType Junction -Path $Link -Target $Target | Out-Null
    Write-Host "[done]  $Link -> $Target"
}

foreach ($id in $ids) {
    $pkg  = Join-Path $srcRoot $id
    $desk = Join-Path $pkg 'desktop'

    if (-not (Test-Path -LiteralPath (Join-Path $desk 'plugin.js'))) {
        Write-Host "[SKIP]  $id - no $desk\plugin.js"
        continue
    }

    # Door 1 - the one the app scans: desktop-plugins\<id> -> <pkg>\desktop
    Set-PluginJunction (Join-Path $appRoot "desktop-plugins\$id") $desk

    # Door 2 - unified-package door: plugins\<id> -> <pkg>
    Set-PluginJunction (Join-Path $appRoot "plugins\$id") $pkg
}

# 3) Verify - plugin.js must read True for all three.
Write-Host ''
Write-Host 'VERIFY (plugin.js must read True for all three):'
foreach ($id in $ids) {
    $link  = Join-Path $appRoot "desktop-plugins\$id"
    $item  = Get-Item -LiteralPath $link -Force -ErrorAction SilentlyContinue
    $check = Test-Path -LiteralPath (Join-Path $link 'plugin.js')
    $type  = if ($item) { $item.LinkType } else { 'MISSING' }
    Write-Host ("  {0,-16} {1,-10} plugin.js={2}" -f $id, $type, $check)
}

Write-Host ''
Write-Host 'Now in the Hermes desktop app:'
Write-Host '  Ctrl+K -> "Reload desktop plugins"   (or Settings -> Plugins -> Rescan)'
Write-Host 'If a plugin row still shows OFF, flip its toggle ON.'
