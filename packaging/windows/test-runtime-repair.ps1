$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$evidence = Join-Path $repo 'ci-evidence'
$releaseDir = Join-Path $repo 'ci-release'
New-Item -ItemType Directory -Force $evidence, $releaseDir | Out-Null
Start-Transcript -Path (Join-Path $evidence 'runtime-repair.txt')
trap {
    if ($Log -and (Test-Path $Log)) { Copy-Item $Log (Join-Path $evidence 'runtime-fixture.log') -Force }
    throw
}
Add-Type -AssemblyName System.Net.Http
Add-Type -AssemblyName System.IO.Compression.FileSystem
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class RepairWindowProbe {
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr handle);
}
'@
$tokens = $null
$errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot 'launcher.ps1'), [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
foreach ($statement in $ast.EndBlock.Statements) {
    if ($statement -is [Management.Automation.Language.FunctionDefinitionAst]) {
        . ([scriptblock]::Create($statement.Extent.Text))
    }
}
function Assert($condition, $message) {
    if (-not $condition) { throw $message }
    Write-Host "PASS: $message"
}
function Stop-TestLauncher($process) {
    if ($process -and -not $process.HasExited) {
        [void](Invoke-Logged (Join-Path $env:WINDIR 'System32\taskkill.exe') @('/PID', [string]$process.Id, '/T', '/F'))
    }
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ((Test-HelperReady) -and $timer.Elapsed.TotalSeconds -lt 10) { Start-Sleep -Milliseconds 200 }
    Assert (-not (Test-HelperReady)) 'test launcher process tree stopped'
}
function Start-TestLauncher([string]$name) {
    Remove-Item (Join-Path $Data 'window-ready.txt') -Force -ErrorAction SilentlyContinue
    $bat = Join-Path $Root 'start.bat'
    return Start-Process $env:ComSpec -ArgumentList "/d /c `"`"$bat`"`"" -WindowStyle Hidden -RedirectStandardOutput (Join-Path $evidence "$name.out.log") -RedirectStandardError (Join-Path $evidence "$name.err.log") -PassThru
}
function Wait-TestWindow($process, [string]$name) {
    $marker = Join-Path $Data 'window-ready.txt'
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $ready = $false
    while ($timer.Elapsed.TotalSeconds -lt 300) {
        if ((Test-Path $marker) -and (Test-HelperReady)) { $ready = $true; break }
        if ($process.HasExited) {
            Get-Content (Join-Path $Data 'first-run.json') -Raw -Encoding UTF8
            break
        }
        Start-Sleep -Milliseconds 500
    }
    Assert $ready "$name starts backend and native window"
    Start-Sleep -Seconds 3
    $native = Get-Process -Id ([int](Get-Content $marker))
    Assert ($native.MainWindowHandle -ne [IntPtr]::Zero -and [RepairWindowProbe]::IsWindowVisible($native.MainWindowHandle)) "$name GUI is actually visible"
    $bounds = [Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bitmap = New-Object Drawing.Bitmap($bounds.Width, $bounds.Height)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    $graphics.CopyFromScreen($bounds.Location, [Drawing.Point]::Empty, $bounds.Size)
    $bitmap.Save((Join-Path $evidence "$name.png"))
    $graphics.Dispose()
    $bitmap.Dispose()
}

# Reuse the real standalone Python and packaged tree from the preceding cold-start test.
$previous = Join-Path $env:RUNNER_TEMP '猫听 startup space'
$runtime = Get-ChildItem (Join-Path $previous 'media-transcriber\python') -Directory |
    Where-Object { Test-Path (Join-Path $_.FullName 'python.exe') } | Select-Object -First 1
Assert ($null -ne $runtime) 'standalone Python available for relocation fixture'
$case = Join-Path $env:RUNNER_TEMP '旧环境 recovery case'
$bundleParent = Join-Path $case 'WeChat Files'
New-Item -ItemType Directory -Force $bundleParent | Out-Null
Copy-Item (Join-Path $previous 'download\media-transcriber') -Destination $bundleParent -Recurse
$Root = Join-Path $bundleParent 'media-transcriber'
$bundledPythonRoot = Join-Path $Root 'python'
New-Item -ItemType Directory -Force $bundledPythonRoot | Out-Null
if (-not (Find-BundledPython)) { Copy-Item $runtime.FullName -Destination $bundledPythonRoot -Recurse }

# This is the exact package under test and the deliverable, including base Python.
$archive = Join-Path $releaseDir 'MediaTranscriber-windows.zip'
[IO.Compression.ZipFile]::CreateFromDirectory($bundleParent, $archive, [IO.Compression.CompressionLevel]::Optimal, $false)
Write-Host ("Package SHA256: " + (Get-FileHash $archive).Hash)

$Data = Join-Path $case 'profile\media-transcriber'
$LogDir = Join-Path $Data 'logs'
$Log = Join-Path $LogDir 'media-transcriber.log'
$PidFile = Join-Path $Data 'server.pid'
$Port = '18767'
$Local = "http://127.0.0.1:$Port"
$env:MT_HOST = '127.0.0.1'
$env:MT_PORT = $Port
$env:PYTHONIOENCODING = 'utf-8'
New-Item -ItemType Directory -Force $LogDir, (Join-Path $Data 'temp'), (Join-Path $Data 'bin') | Out-Null
Set-Content (Join-Path $Data 'cookies.txt') 'test-only-cookie-sentinel'
Set-Content (Join-Path $Data 'temp\transcript-sentinel.txt') 'test-only-transcript-sentinel'
$cookieHash = (Get-FileHash (Join-Path $Data 'cookies.txt')).Hash
$transcriptHash = (Get-FileHash (Join-Path $Data 'temp\transcript-sentinel.txt')).Hash
Use-LocalApp
Ensure-Uv
$uv = Join-Path $Data 'bin\uv.exe'
$venv = Join-Path $Data 'venv'
$py = Join-Path $venv 'Scripts\python.exe'

# Reproduce the user's actual failure: a real installed venv whose base was moved.
$legacy = Join-Path $case 'Downloads\old package'
New-Item -ItemType Directory -Force $legacy | Out-Null
Copy-Item $runtime.FullName -Destination $legacy -Recurse
$legacyPy = Join-Path (Join-Path $legacy $runtime.Name) 'python.exe'
$code = Invoke-Logged $uv @('venv', $venv, '--python', $legacyPy)
Assert ($code -eq 0 -and (Test-PythonWorks $py)) 'legacy venv runs before moving its base Python'
$code = Invoke-Logged $uv @('pip', 'install', '--python', $py, '-r', (Join-Path $Data 'app\requirements.txt'), '--index-url', 'https://pypi.org/simple')
Assert ($code -eq 0) 'legacy environment has installed dependencies'
Move-Item -LiteralPath $legacy -Destination ($legacy + '-moved')
Assert (Test-Path $py) 'broken venv still contains python.exe, as in the user report'
Assert (-not (Test-PythonWorks $py)) 'moving base Python reproduces a non-runnable venv'
Assert ((Get-Content $Log -Raw) -match 'No Python at') 'reproduced the exact No Python at error'

$oldLocal = $env:LOCALAPPDATA
$env:LOCALAPPDATA = Split-Path $Data
# Recovery must work from the bundled runtime without a Python download.
$env:UV_PYTHON_INSTALL_MIRROR = 'http://127.0.0.1:1/unavailable'
$env:UV_PYTHON_DOWNLOADS = 'never'
$launcher = $null
try {
    $launcher = Start-TestLauncher 'recovered'
    Wait-TestWindow $launcher 'recovered'
    Assert ((Get-Content $Log -Raw) -match 'repair broken venv') 'launcher detects and repairs the broken environment'
    $backups = @(Get-ChildItem $Data -Directory -Filter 'venv-backup-*')
    Assert ($backups.Count -eq 1) 'old environment is preserved once'
    $prefix = (& $py -c 'import sys; print(sys.base_prefix)').Trim()
    Assert ($prefix.StartsWith((Join-Path $Data 'python'), [StringComparison]::OrdinalIgnoreCase)) 'recovered venv uses persistent Python'
    Assert ((Get-FileHash (Join-Path $Data 'cookies.txt')).Hash -eq $cookieHash) 'saved cookies preserved'
    Assert ((Get-FileHash (Join-Path $Data 'temp\transcript-sentinel.txt')).Hash -eq $transcriptHash) 'saved transcript preserved'
    Stop-TestLauncher $launcher
    $launcher = $null

    # Move the new download and remove its bundled Python too. The app must keep working.
    $desktop = Join-Path $case 'Desktop'
    New-Item -ItemType Directory -Force $desktop | Out-Null
    Move-Item -LiteralPath $Root -Destination $desktop
    $Root = Join-Path $desktop 'media-transcriber'
    Remove-Item (Join-Path $Root 'python') -Recurse -Force
    Assert (Test-PythonWorks $py) 'venv survives removal of the new bundle Python'
    $launcher = Start-TestLauncher 'moved-again'
    Wait-TestWindow $launcher 'moved-again'
    Assert (@(Get-ChildItem $Data -Directory -Filter 'venv-backup-*').Count -eq 1) 'second launch reuses the repaired environment'
    Assert ((Get-FileHash (Join-Path $Data 'cookies.txt')).Hash -eq $cookieHash) 'saved cookies preserved after restart'
    Assert ((Get-FileHash (Join-Path $Data 'temp\transcript-sentinel.txt')).Hash -eq $transcriptHash) 'saved transcript preserved after restart'
} finally {
    Stop-TestLauncher $launcher
    $env:LOCALAPPDATA = $oldLocal
    Copy-Item (Join-Path $LogDir '*') $evidence -Force
    Stop-Transcript
}
