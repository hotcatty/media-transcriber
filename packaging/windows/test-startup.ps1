$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$evidence = Join-Path $repo 'ci-evidence'
New-Item -ItemType Directory -Force $evidence | Out-Null
Start-Transcript -Path (Join-Path $evidence 'tests.txt')
if ($PSVersionTable.PSVersion.Major -ne 5) { throw 'Must test Windows PowerShell 5.1' }
Add-Type -AssemblyName System.Net.Http
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class WindowProbe {
    [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr hwnd, uint message, IntPtr wParam, IntPtr lParam);
    [StructLayout(LayoutKind.Sequential)] public struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr handle);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr handle, out Rect rect);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr handle, out uint pid);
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

Assert (Test-VersionGt '1.10.0' '1.9.0') 'Windows numeric version ordering'
Assert (-not (Test-VersionGt '1.3.4' '1.3.4')) 'Windows equal version comparison'

$testRoot = Join-Path $env:RUNNER_TEMP '猫听 startup space'
$Data = Join-Path $testRoot 'media-transcriber'
$LogDir = Join-Path $Data 'logs'
$Log = Join-Path $LogDir 'media-transcriber.log'
$PidFile = Join-Path $Data 'server.pid'
New-Item -ItemType Directory -Force $LogDir | Out-Null
$Port = '18766'
$Local = "http://127.0.0.1:$Port"
$env:MT_PORT = $Port
$env:MT_HOST = '127.0.0.1'
$env:PYTHONIOENCODING = 'utf-8'
$fixture = Join-Path $testRoot 'probe.py'
@'
import socket, sys, time, threading
s = socket.socket()
s.bind(('127.0.0.1', 18766))
s.listen()
def reply(c):
    with c:
        c.recv(4096)
        kind = sys.argv[1]
        if kind == 'hang':
            time.sleep(10)
            return
        if kind == 'partial':
            c.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n{')
            time.sleep(10)
            return
        body = b'{"ok":true,"app":"media-transcriber"}'
        if kind == 'preparing':
            body = b'{"ok":true,"app":"media-transcriber","preparing":true}'
        c.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: '+str(len(body)).encode()+b'\r\n\r\n'+body)
while True:
    c, _ = s.accept()
    threading.Thread(target=reply,args=(c,),daemon=True).start()
'@ | Set-Content -Encoding UTF8 $fixture

$python = (Get-Command python).Source
foreach ($mode in @('ready', 'preparing', 'hang', 'partial')) {
    $proc = Start-Process $python -ArgumentList "`"$fixture`" $mode" -PassThru
    try {
        Start-Sleep -Seconds 1
        $timer = [Diagnostics.Stopwatch]::StartNew()
        $ready = Test-HelperReady
        Assert ($ready -eq ($mode -eq 'ready')) "probe $mode classification"
        Assert ($timer.Elapsed.TotalSeconds -lt 3) "probe $mode is bounded"
    } finally { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
}

# Use the full release layout, with the repaired files layered over the same package.
$unpack = Join-Path $testRoot 'download'
Expand-Archive (Join-Path $repo 'ci-package\MediaTranscriber-windows.zip') $unpack
$Root = Join-Path $unpack 'media-transcriber'
Copy-Item (Join-Path $PSScriptRoot 'launcher.ps1') $Root -Force
Copy-Item (Join-Path $PSScriptRoot 'SetupView.cs') $Root -Force
Copy-Item (Join-Path $PSScriptRoot 'setup-window.ps1') $Root -Force
$inst = Join-Path $Root 'installer'
New-Item -ItemType Directory -Force $inst | Out-Null
foreach ($file in @('windows.json', 'bootstrap.py', 'cat.json')) {
    Copy-Item (Join-Path $repo "packaging\installer\$file") $inst -Force
}
Copy-Item (Join-Path $repo 'README.md') (Join-Path $Root 'app') -Force
Copy-Item (Join-Path $repo 'desktop_window.py') (Join-Path $Root 'app') -Force
Copy-Item (Join-Path $repo 'static\img\space-bg.jpg') (Join-Path $Root 'app\static\img') -Force
$sample = @{step=3;title="正在下载转录组件";progress=42;message="41.4 / 98.6 MB    ·    已校验 12 / 54 个`nPyPI · numpy"} | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $Data 'first-run.json'), $sample)
Assert ((Invoke-PythonProbe $python 'import sys; assert sys.executable') -eq 0) 'a successful probe reports exit code zero'
Assert ((Invoke-PythonProbe $python 'import sys; sys.exit(7)') -eq 7) 'a failed probe retains its exit code'
Open-PreparationWindow
try {
    for ($i = 0; $i -lt 45; $i++) {
        Start-Sleep -Milliseconds 300
        $script:SplashProcess.Refresh()
        if ($script:SplashProcess.HasExited -or $script:SplashProcess.MainWindowHandle -ne [IntPtr]::Zero) { break }
    }
    Start-Sleep -Milliseconds 750
    $script:SplashProcess.Refresh()
    Assert (-not $script:SplashProcess.HasExited) 'native preparation window is alive'
    $hwnd = $script:SplashProcess.MainWindowHandle
    Assert ($hwnd -ne [IntPtr]::Zero -and [WindowProbe]::IsWindowVisible($hwnd)) 'setup window is visible'
    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes
    $ui = [Windows.Automation.AutomationElement]::FromHandle($hwnd)
    function Get-SetupControl($name) {
        $condition = New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::NameProperty, $name)
        return $ui.FindFirst([Windows.Automation.TreeScope]::Descendants, $condition)
    }
    function Save-SetupShot($name) {
        $rect = $ui.Current.BoundingRectangle
        $image = New-Object Drawing.Bitmap([int]$rect.Width,[int]$rect.Height)
        $graphics = [Drawing.Graphics]::FromImage($image)
        $graphics.CopyFromScreen([int]$rect.Left,[int]$rect.Top,0,0,$image.Size)
        $image.Save((Join-Path $evidence "$name.png"))
        $graphics.Dispose()
        $image.Dispose()
    }
    function Press-SetupButton($name) {
        $control = Get-SetupControl $name
        Assert ($null -ne $control) "$name is present"
        [void][WindowProbe]::SendMessage([IntPtr]$control.Current.NativeWindowHandle, 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero)
        Start-Sleep -Milliseconds 450
    }
    Save-SetupShot 'setup'
    Assert ($null -eq (Get-SetupControl "复制诊断")) 'feedback actions hidden on main window'
    Press-SetupButton "?"
    Assert ($null -ne (Get-SetupControl "保存诊断")) 'save action available during setup'
    Save-SetupShot 'setup-help'
    $copy = Get-SetupControl "复制诊断"
    # WinForms on .NET Framework does not always provide an InvokePattern.
    $button = [IntPtr]$copy.Current.NativeWindowHandle
    Assert ($button -ne [IntPtr]::Zero) 'live diagnostics button is visible'
    [void][WindowProbe]::SendMessage($button, 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero)
    Start-Sleep -Milliseconds 500
    $report = Get-Clipboard -Raw
    Assert ($report.Contains("12 / 54") -and -not $report.Contains($Data)) 'live diagnostics copied without paths'
    Press-SetupButton "×"
    Set-Setup 3 "正在下载转录组件" "已校验 12 / 54 个" "下载失败，请检查网络后重试。" "curl=28"
    Start-Sleep -Seconds 1
    Assert ($null -ne (Get-SetupControl "重试")) 'retry action available on failure'
    Assert ((Get-Content (Join-Path $LogDir "media-transcriber-diag.txt") -Raw -Encoding UTF8) -match "curl=28") 'failure code recorded'
    Save-SetupShot 'setup-error'
    $listener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, [int]$Port)
    $listener.Start()
    $listener.Stop()
    Write-Host 'PASS: preparation window does not reserve backend port'
} finally { Stop-Splash }

Use-LocalApp
Set-Content (Join-Path $Data 'app\desktop_window.py') 'raise RuntimeError("stale same-version file")'
Use-LocalApp
Assert ((Get-FileHash (Join-Path $Data 'app\desktop_window.py')).Hash -eq (Get-FileHash (Join-Path $repo 'desktop_window.py')).Hash) 'same-version repair replaces stale app'
& $python -m venv --system-site-packages (Join-Path $Data 'venv')
if ($LASTEXITCODE) { throw 'venv failed' }
New-Item -ItemType Directory -Force (Join-Path $Data 'bin') | Out-Null
Copy-Item (Join-Path $Root 'bin\ff*.exe') (Join-Path $Data 'bin')
$env:MT_FFMPEG = Join-Path $Data 'bin\ffmpeg.exe'
$env:MT_FFPROBE = Join-Path $Data 'bin\ffprobe.exe'
$env:MT_TEMP_DIR = Join-Path $Data 'temp'

# A real native window must be shown even with no backend listening.
Open-DesktopWindow
try {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while (-not (Test-Path $env:MT_WINDOW_READY_FILE) -and $timer.Elapsed.TotalSeconds -lt 30) {
        if ($script:WindowProcess.HasExited) { break }
        Start-Sleep -Milliseconds 200
    }
    Assert (Test-Path $env:MT_WINDOW_READY_FILE) 'native window shown before backend exists'
    Start-Server
    Wait-Ready
    Assert (Test-HelperReady) 'real packaged backend is ready'
    Start-Sleep -Seconds 5
    $bounds = [Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bitmap = New-Object Drawing.Bitmap($bounds.Width, $bounds.Height)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    $graphics.CopyFromScreen($bounds.Location, [Drawing.Point]::Empty, $bounds.Size)
    $bitmap.Save((Join-Path $evidence 'window.png'))
    $graphics.Dispose()
    $bitmap.Dispose()
} finally {
    Stop-DesktopWindow
    if ($script:ServerProcess -and -not $script:ServerProcess.HasExited) { $script:ServerProcess.Kill() }
    Copy-Item (Join-Path $LogDir '*') $evidence -Force
}

# Import failures must exit promptly and retain the actual exception.
$backend = Join-Path $Data 'app\backend'
Move-Item (Join-Path $backend 'main.py') (Join-Path $backend 'main.original.py')
Set-Content (Join-Path $backend 'main.py') 'raise RuntimeError("regression sentinel backend crash")'
Start-Server
$caught = ''
$timer = [Diagnostics.Stopwatch]::StartNew()
try { Wait-Ready } catch { $caught = $_ | Out-String }
Assert ($caught -match 'regression sentinel backend crash') 'server error is not hidden'
Assert ($timer.Elapsed.TotalSeconds -lt 10) 'server crash fails promptly'
# Exercise start.bat itself through the slow path, with ffmpeg not yet copied.
Move-Item (Join-Path $backend 'main.original.py') (Join-Path $backend 'main.py') -Force
Remove-Item (Join-Path $Data 'bin\ff*.exe') -Force
Remove-Item $env:MT_WINDOW_READY_FILE -Force -ErrorAction SilentlyContinue
# Remove the venv to exercise actual first-run Python and dependency setup.
# CI uses the upstream Python download host; user launchers retain their mirrors.
Remove-Item (Join-Path $Data 'venv') -Recurse -Force
$env:UV_PYTHON_INSTALL_MIRROR = 'https://github.com/astral-sh/python-build-standalone/releases/download'
$env:UV_HTTP_TIMEOUT = '20'
$env:UV_HTTP_RETRIES = '1'
Assert (-not (Test-DepsReady)) 'fixture requires setup before start.bat'
$oldLocalAppData = $env:LOCALAPPDATA
$env:LOCALAPPDATA = $testRoot
$bat = Join-Path $Root 'start.bat'
$launcher = Start-Process $env:ComSpec -ArgumentList "/d /c `"`"$bat`"`"" -WindowStyle Hidden -RedirectStandardOutput (Join-Path $evidence 'bat.out.log') -RedirectStandardError (Join-Path $evidence 'bat.err.log') -PassThru
try {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $ready = $false
    while ($timer.Elapsed.TotalSeconds -lt 300) {
        if ((Test-Path $env:MT_WINDOW_READY_FILE) -and (Test-HelperReady)) { $ready = $true; break }
        if ($launcher.HasExited) {
            Get-Content (Join-Path $Data "first-run.json") -Raw -Encoding UTF8
            Get-Content (Join-Path $LogDir "install.err.log") -Tail 12 -ErrorAction SilentlyContinue
            break
        }
        Start-Sleep -Seconds 1
    }
    Assert $ready 'complete start.bat slow path opens native window and backend'
    Assert ((Get-Content $Log -Raw) -match 'first-run setup') 'start.bat actually exercised setup path'
    Start-Sleep -Seconds 4
    $nativePid = [int](Get-Content $env:MT_WINDOW_READY_FILE)
    $native = Get-Process -Id $nativePid
    Assert (-not $native.HasExited) 'native GUI remains alive after preparation window closes'
    $handle = $native.MainWindowHandle
    Assert ($handle -ne [IntPtr]::Zero -and [WindowProbe]::IsWindowVisible($handle)) 'native GUI window is actually visible'
    $rect = New-Object WindowProbe+Rect
    [void][WindowProbe]::GetWindowRect($handle, [ref]$rect)
    $screen = [Windows.Forms.Screen]::PrimaryScreen.Bounds
    Assert ($rect.Right -gt $screen.Left -and $rect.Left -lt $screen.Right -and $rect.Bottom -gt $screen.Top -and $rect.Top -lt $screen.Bottom) 'native GUI is on screen'
    Write-Host ("Window bounds: " + ($rect | Out-String))
    $foregroundPid = [uint32]0
    [void][WindowProbe]::GetWindowThreadProcessId([WindowProbe]::GetForegroundWindow(), [ref]$foregroundPid)
    Assert ($foregroundPid -eq $nativePid) 'native GUI is in foreground after first-run setup'
    $bounds = [Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bitmap = New-Object Drawing.Bitmap($bounds.Width, $bounds.Height)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    $graphics.CopyFromScreen($bounds.Location, [Drawing.Point]::Empty, $bounds.Size)
    $bitmap.Save((Join-Path $evidence 'start-bat-window.png'))
    $graphics.Dispose()
    $bitmap.Dispose()
} finally {
    $env:LOCALAPPDATA = $oldLocalAppData
    foreach ($name in @('server.pid', 'window.pid')) {
        $file = Join-Path $Data $name
        if (Test-Path $file) { Stop-Process -Id ([int](Get-Content $file)) -Force -ErrorAction SilentlyContinue }
    }
    Stop-Process -Id $launcher.Id -Force -ErrorAction SilentlyContinue
    Copy-Item (Join-Path $LogDir '*') $evidence -Force
}
# A dead GUI process must open the usable browser UI without waiting indefinitely.
Set-Content (Join-Path $Data 'app\desktop_window.py') 'raise RuntimeError("regression sentinel GUI crash")'
Open-DesktopWindow
$script:BrowserOpened = ''
function Start-Process { param($FilePath) $script:BrowserOpened = $FilePath }
try {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    Wait-DesktopWindow
    Assert ($script:BrowserOpened -eq "$Local/?desktop=1") 'failed GUI opens browser fallback'
    Assert ($timer.Elapsed.TotalSeconds -lt 5) 'failed GUI fallback is prompt'
} finally { Remove-Item Function:Start-Process }
Stop-Transcript
