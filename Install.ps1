param(
    [string]$PythonExecutable = 'python',
    [switch]$AutoStart,
    [switch]$StartNow
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$script = Join-Path $root 'access_dock.py'
$watcher = Join-Path $root 'LineDockWatcher.exe'
$cfg = Join-Path $root 'readonly-config.json'
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (!(Test-Path $csc)) { throw '64-bit .NET Framework C# compiler is required.' }
$startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'LINE Access Dock.lnk'
$startup = Join-Path ([Environment]::GetFolderPath('Startup')) 'LINE Access Dock Watcher.lnk'
$ws = New-Object -ComObject WScript.Shell
function Check-Link($path,$target,$arguments) {
    if (Test-Path -LiteralPath $path) {
        $existing = $ws.CreateShortcut($path)
        if ($existing.TargetPath -ne $target -or $existing.Arguments -ne $arguments) {
            throw "Another installation owns $path. Uninstall or remove that shortcut first."
        }
    }
}
$arguments = '"' + $script + '"'
Check-Link $startMenu $pythonw $arguments
if ($AutoStart) { Check-Link $startup $watcher '' }
if (Get-Process -Name LineDockWatcher -ErrorAction SilentlyContinue) {
    throw 'Close the existing LINE Access Dock watcher before installing/updating.'
}
if (!(Test-Path $python)) {
    & $PythonExecutable -c "import sys; assert sys.version_info[:2] == (3, 12), 'Python 3.12 required'"
    if ($LASTEXITCODE) { throw 'Python 3.12 required.' }
    & $PythonExecutable -m venv (Join-Path $root '.venv')
    if ($LASTEXITCODE) { throw 'venv creation failed.' }
}
& $python -m pip install -c (Join-Path $root 'constraints.txt') -r (Join-Path $root 'requirements.txt')
if ($LASTEXITCODE) { throw 'Dependency installation failed.' }
if (!(Test-Path -LiteralPath $cfg)) {
    Copy-Item -LiteralPath (Join-Path $root 'readonly-config.example.json') -Destination $cfg
}
& $python -c "import sys; sys.path.insert(0,sys.argv[1]); from access_manager import PolicyStore; from pathlib import Path; PolicyStore(Path(sys.argv[1])/'readonly-config.json').load()" $root
if ($LASTEXITCODE) { throw 'Existing policy invalid; it was not overwritten.' }
& $csc /nologo /target:winexe /optimize+ /platform:x64 /reference:System.Windows.Forms.dll /reference:System.Drawing.dll "/out:$watcher" (Join-Path $root 'LineDockWatcher.cs')
if ($LASTEXITCODE) { throw 'Watcher compilation failed.' }
function Set-Link($path,$target,$argsText) {
    $s = $ws.CreateShortcut($path)
    $s.TargetPath = $target
    $s.Arguments = $argsText
    $s.WorkingDirectory = $root
    $s.Save()
}
Set-Link $startMenu $pythonw $arguments
if ($AutoStart) { Set-Link $startup $watcher '' }
if ($StartNow) {
    if ($AutoStart) { Start-Process -FilePath $watcher }
    else { Start-Process -FilePath $pythonw -ArgumentList $arguments }
}
Write-Host 'Installed. Existing permission data was preserved.'
