param([switch]$Legacy, [switch]$NoShortcuts)
$ErrorActionPreference = 'Stop'
if ($Legacy -and $NoShortcuts) { throw 'Legacy install requires a clean Windows runner.' }
$repo = Split-Path -Parent $PSScriptRoot
$version = (Get-Content -LiteralPath (Join-Path $repo 'VERSION') -Raw).Trim()
$zip = Get-Item -LiteralPath (Join-Path $repo "dist\LINE-Access-Dock-v$version-windows-x64.zip")
if (!$zip) { throw 'Build the package first.' }
$expected = ((Get-Content (Join-Path $repo 'dist\SHA256SUMS.txt') -Raw).Trim() -split '\s+')[0]
if ((Get-FileHash $zip.FullName -Algorithm SHA256).Hash -ne $expected) { throw 'ZIP checksum mismatch.' }
$root = Join-Path ([IO.Path]::GetTempPath()) ('LINE Dock test ' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $root | Out-Null
$install = Join-Path $root 'Install.ps1'
$uninstall = Join-Path $root 'Uninstall.ps1'
$cfg = Join-Path $root 'readonly-config.json'
$python = Join-Path $root '.venv\Scripts\python.exe'
$links = @(
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'LINE Access Dock.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Startup')) 'LINE Access Dock Watcher.lnk')
)
function Assert-Links($present) {
    if ($NoShortcuts) { return }
    foreach ($link in $links) {
        if ((Test-Path -LiteralPath $link) -ne $present) { throw "Unexpected shortcut state: $link" }
        if ($present) {
            $target = (New-Object -ComObject WScript.Shell).CreateShortcut($link).TargetPath
            if (!$target.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Unexpected shortcut target.' }
        }
    }
}
function Invoke-Install {
    if ($NoShortcuts) { & $install -NoShortcuts }
    else { & $install -AutoStart }
}
function Invoke-Tests {
    Push-Location $root
    try { & $python -m unittest discover -s tests -v; if ($LASTEXITCODE) { throw 'Tests failed.' } }
    finally { Pop-Location }
}
try {
    if (!$NoShortcuts) { Assert-Links $false }
    if ($Legacy) {
        $oldZip = Join-Path $root 'legacy.zip'
        & git -C $repo archive --format=zip "--output=$oldZip" v0.1.0
        if ($LASTEXITCODE) { throw 'Cannot archive pre-release baseline.' }
        Expand-Archive -LiteralPath $oldZip -DestinationPath $root -Force
    } else {
        Expand-Archive -LiteralPath $zip.FullName -DestinationPath $root
    }
    Invoke-Install
    Assert-Links $true
    if (!(Test-Path (Join-Path $root 'LineDockWatcher.exe'))) { throw 'Watcher was not built.' }
    Push-Location $root
    try {
        & $python -c "from access_manager import PolicyStore; from access_dock import candidate; from pathlib import Path; s=PolicyStore(Path('readonly-config.json')); d,r=s.load(); assert d['chats']==[]; s.save(candidate(d,{'RELEASE_FIXTURE_ONLY':(True,False)}),r)"
        if ($LASTEXITCODE) { throw 'Fixture creation failed.' }
    } finally { Pop-Location }
    $hash = (Get-FileHash $cfg).Hash
    $backup = Get-ChildItem (Join-Path $root 'access-manager-backups') -Filter '*.json' | Select-Object -First 1
    $backupHash = (Get-FileHash $backup.FullName).Hash
    & $uninstall
    Assert-Links $false
    Expand-Archive -LiteralPath $zip.FullName -DestinationPath $root -Force
    Invoke-Install
    Assert-Links $true
    Invoke-Tests
    if ((Get-FileHash $cfg).Hash -ne $hash -or (Get-FileHash $backup.FullName).Hash -ne $backupHash) { throw 'Upgrade modified local data.' }
    & $uninstall
    Assert-Links $false
    if ((Get-FileHash $cfg).Hash -ne $hash -or (Get-FileHash $backup.FullName).Hash -ne $backupHash) { throw 'Uninstall modified local data.' }
    Write-Host 'PASS: package checksum, empty default, install, upgrade, policy and backup preservation, uninstall, MCP tests.'
} finally {
    if (Test-Path $uninstall) { & $uninstall }
    Remove-Item -LiteralPath $root -Recurse -Force
}