# Removes only this checkout's shortcuts and running UI processes. Retains all settings/backups.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$watcher = Join-Path $root 'LineDockWatcher.exe'
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$script = Join-Path $root 'access_dock.py'
$ws = New-Object -ComObject WScript.Shell
foreach ($item in @(
    @{ Path=(Join-Path ([Environment]::GetFolderPath('Programs')) 'LINE Access Dock.lnk'); Target=$pythonw; Arguments=('"'+$script+'"') },
    @{ Path=(Join-Path ([Environment]::GetFolderPath('Startup')) 'LINE Access Dock Watcher.lnk'); Target=$watcher; Arguments='' }
)) {
    if (Test-Path -LiteralPath $item.Path) {
        $link = $ws.CreateShortcut($item.Path)
        if ($link.TargetPath -eq $item.Target -and $link.Arguments -eq $item.Arguments) {
            Remove-Item -LiteralPath $item.Path
        }
    }
}
Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -eq 'LineDockWatcher.exe' -and $_.ExecutablePath -eq $watcher) -or
    ($_.Name -eq 'pythonw.exe' -and $_.CommandLine -like ('*"'+$script+'"*'))
} | ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }
Write-Host 'Shortcuts removed and matching UI processes stopped. Local data remains intact.'
