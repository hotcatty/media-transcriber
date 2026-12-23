# 猫听转文字 · Windows 本机应用
# 准备环境并打开桌面窗口。
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
Add-Type -AssemblyName System.Net.Http
Write-Host "正在启动猫听转文字…"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Data = Join-Path $env:LOCALAPPDATA "media-transcriber"
$LogDir = Join-Path $Data "logs"
$Log = Join-Path $LogDir "media-transcriber.log"
$PidFile = Join-Path $Data "server.pid"
$Port = if ($env:MT_PORT) { $env:MT_PORT } else { "8766" }
$Local = "http://127.0.0.1:$Port"

New-Item -ItemType Directory -Force -Path (Join-Path $Data "bin"), (Join-Path $Data "app"), $LogDir | Out-Null

function Write-Log([string]$Message) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Add-Content -Path $Log -Value $line -Encoding UTF8
}

# A PS 5.1 Start-Process object can return a null ExitCode even after it
# finished. Own the process handle and drain both pipes before reading the code.
function Invoke-BoundedPython([string]$Python, [string]$Arguments, [int]$Timeout, [string]$Kind) {
    $proc = New-Object Diagnostics.Process
    $proc.StartInfo.FileName = $Python
    $proc.StartInfo.Arguments = "-X utf8 -I $Arguments"
    $proc.StartInfo.CreateNoWindow = $true
    $proc.StartInfo.UseShellExecute = $false
    $proc.StartInfo.RedirectStandardError = $true
    $proc.StartInfo.RedirectStandardOutput = $true
    $proc.StartInfo.StandardOutputEncoding = [Text.Encoding]::UTF8
    $proc.StartInfo.StandardErrorEncoding = [Text.Encoding]::UTF8
    try {
        [void]$proc.Start()
        $stderr = $proc.StandardError.ReadToEndAsync()
        $stdout = $proc.StandardOutput.ReadToEndAsync()
        if (-not $proc.WaitForExit($Timeout)) {
            [void](Invoke-Logged "taskkill.exe" @("/PID", [string]$proc.Id, "/T", "/F"))
            Write-Log "$Kind timed out"
            return 124
        }
        $exit = $proc.ExitCode
        if ($Kind -eq 'install') {
            [IO.File]::WriteAllText((Join-Path $LogDir "install.err.log"), $stderr.Result)
            [IO.File]::WriteAllText((Join-Path $LogDir "install.out.log"), $stdout.Result)
        }
        if ($exit -ne 0) { Write-Log "$Kind code=$exit $($stderr.Result)" }
        return $exit
    } finally { $proc.Dispose() }
}

function Invoke-PythonProbe([string]$Python, [string]$Probe) {
    return Invoke-BoundedPython $Python "-c `"$Probe`"" 40000 "probe"
}

# Continue must be set before any stderr redirect. PS 5.1 + Stop turns the
# first stderr line into a terminating error, even with 2> or *>.
function Invoke-Logged([string]$File, [string[]]$ArgumentList) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $output = & $File @ArgumentList 2>&1
    $code = $LASTEXITCODE
    if ($null -ne $output) {
        try {
            $lines = New-Object System.Collections.Generic.List[string]
            foreach ($line in @($output)) {
                if ($line -is [System.Management.Automation.ErrorRecord]) {
                    [void]$lines.Add($line.ToString())
                } else {
                    [void]$lines.Add([string]$line)
                }
            }
            $text = $lines -join "`r`n"
            if ($text) { Add-Content -Path $Log -Value $text -Encoding UTF8 }
        } catch { }
    }
    $ErrorActionPreference = $prev
    if ($null -eq $code) { return 1 }
    return [int]$code
}

function Set-Setup([int]$Step, [string]$Title, [string]$Message, [string]$Problem = "", [string]$Events = "") {
    $script:CurrentStep = $Step
    $script:CurrentTitle = $Title
    $script:CurrentMessage = $Message
    $file = Join-Path $Data "first-run.json"
    $json = @{ step=$Step; title=$Title; message=$Message; progress=-1; error=$Problem; events=$Events } | ConvertTo-Json -Compress
    $tmp = "$file.$PID.tmp"
    [IO.File]::WriteAllText($tmp, $json)
    for ($i = 0; $i -lt 10; $i++) {
        try {
            if ([IO.File]::Exists($file)) { [IO.File]::Replace($tmp, $file, "$tmp.bak", $true) }
            else { [IO.File]::Move($tmp, $file) }
            Remove-Item -LiteralPath "$tmp.bak" -Force -ErrorAction SilentlyContinue
            return
        } catch { if ($i -eq 9) { throw }; Start-Sleep -Milliseconds 50 }
    }
}

function Fail([string]$Message, [string]$Events = "") {
    $script:DidFail = $true
    Write-Host "启动失败：$Message"
    try { Write-Log "ERROR: $Message $Events" } catch {}
    try {
        $file = Join-Path $Data "first-run.json"
        $state = [IO.File]::ReadAllText($file) | ConvertFrom-Json
        if (-not $state.error) { Set-Setup $state.step $state.title $state.message $Message "$($state.events) $Events" }
        if (-not $script:SplashProcess -or $script:SplashProcess.HasExited) { Open-PreparationWindow }
        Start-Sleep -Milliseconds 400
        if ($script:SplashProcess -and -not $script:SplashProcess.HasExited) { exit 0 }
    } catch {}
    Write-Host "请将以上提示发到微信 edecev2009。"
    exit 1
}

# Do not use the system proxy or Invoke-WebRequest for a loopback probe.
# Wait() bounds the whole response, including a peer that never finishes its body.
function Test-HelperReady {
    $handler = New-Object System.Net.Http.HttpClientHandler
    $handler.UseProxy = $false
    $client = New-Object System.Net.Http.HttpClient($handler)
    $client.Timeout = [TimeSpan]::FromSeconds(1)
    $client.MaxResponseContentBufferSize = 16384
    $response = $null
    try {
        $task = $client.GetAsync("$Local/api/ping")
        if (-not $task.Wait(1500)) { return $false }
        $response = $task.Result
        if (-not $response.IsSuccessStatusCode) { return $false }
        $body = $response.Content.ReadAsStringAsync().Result | ConvertFrom-Json
        return ($body.ok -eq $true -and $body.app -eq "media-transcriber" -and $body.preparing -ne $true)
    } catch {
        return $false
    } finally {
        if ($response) { $response.Dispose() }
        $client.Dispose()
        $handler.Dispose()
    }
}

function Test-ServerPidAlive {
    if (-not $script:ServerProcess) { return $false }
    $script:ServerProcess.Refresh()
    return -not $script:ServerProcess.HasExited
}

# A separate native preparation window needs neither Python nor a listening port.
# In particular, there is no HttpListener/runspace to stop before starting uvicorn.
function Open-PreparationWindow {
    $window = Join-Path $Root "setup-window.ps1"
    $status = Join-Path $Data "first-run.json"
    if ($script:SplashProcess -and -not $script:SplashProcess.HasExited) { return }
    if (-not (Test-Path -LiteralPath $window)) { throw "setup-window.ps1 missing" }
    $argsText = "-NoProfile -STA -ExecutionPolicy Bypass -File `"$window`" -Status `"$status`" -Owner $PID"
    $script:SplashProcess = Start-Process -FilePath (Join-Path $PSHOME "powershell.exe") -ArgumentList $argsText -NoNewWindow -PassThru
}

function Stop-Splash {
    if ($script:SplashProcess -and -not $script:SplashProcess.HasExited) {
        $script:SplashProcess.Kill()
    }
    $script:SplashProcess = $null
}

function Stop-DesktopWindow {
    if ($script:WindowProcess -and -not $script:WindowProcess.HasExited) {
        $script:WindowProcess.Kill()
    }
    $script:WindowProcess = $null
}

function Open-DesktopWindow {
    if ($script:WindowProcess -and -not $script:WindowProcess.HasExited) { return }
    # Use pythonw to avoid an extra console, without hiding the native GUI.
    # SW_HIDE can also hide the first WinForms window with managed Python builds.
    $py = Join-Path $Data "venv\Scripts\pythonw.exe"
    if (-not (Test-Path $py)) { $py = Join-Path $Data "venv\Scripts\python.exe" }
    $entry = Join-Path $Data "app\desktop_window.py"
    $env:MT_WINDOW_READY_FILE = Join-Path $Data "window-ready.txt"
    Remove-Item $env:MT_WINDOW_READY_FILE -Force -ErrorAction SilentlyContinue
    Write-Log "open desktop window"
    # Start-Process joins its argument array without quoting it. Quote paths explicitly.
    $script:WindowProcess = Start-Process -FilePath $py -ArgumentList "-u `"$entry`"" -WorkingDirectory (Split-Path $entry) -RedirectStandardOutput (Join-Path $LogDir "window.out.log") -RedirectStandardError (Join-Path $LogDir "window.err.log") -PassThru
    Set-Content -Path (Join-Path $Data "window.pid") -Value $script:WindowProcess.Id
}

function Wait-DesktopWindow {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($timer.Elapsed.TotalSeconds -lt 30) {
        $script:WindowProcess.Refresh()
        if (Test-Path $env:MT_WINDOW_READY_FILE) {
            Write-Host "窗口已打开，可以开始使用。"
            Stop-Splash
            $script:WindowProcess.WaitForExit()
            return
        }
        if ($script:WindowProcess.HasExited) { break }
        Start-Sleep -Milliseconds 200
    }
    $detail = Get-Content (Join-Path $LogDir "window.err.log") -Tail 20 -ErrorAction SilentlyContinue
    Write-Log ("desktop window unavailable: " + ($detail -join " "))
    Stop-DesktopWindow
    Stop-Splash
    Write-Host "桌面窗口未能打开，正在用浏览器打开转录工具。"
    Start-Process "$Local/?desktop=1"
}

function Sync-AppDir([string]$From, [string]$To) {
    New-Item -ItemType Directory -Force -Path $To | Out-Null
    $code = 0
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & robocopy $From $To /MIR /R:1 /W:1 /XD temp .venv /XF cookies.txt /NFL /NDL /NJH /NJS /nc /ns /np | Out-Null
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prevEap
    if ($code -ge 8) { Fail "没法复制程序文件。" }
}

function Register-Protocol {
    $reg = "HKCU:\Software\Classes\media-transcriber"
    New-Item -Path $reg -Force | Out-Null
    Set-ItemProperty -Path $reg -Name "(default)" -Value "URL:media-transcriber"
    New-ItemProperty -Path $reg -Name "URL Protocol" -Value "" -PropertyType String -Force | Out-Null
    $cmdKey = Join-Path $reg "shell\open\command"
    New-Item -Path $cmdKey -Force | Out-Null
    $ps = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
    $script = Join-Path $Root "launcher.ps1"
    $command = "`"$ps`" -NoProfile -ExecutionPolicy Bypass -File `"$script`" `"%1`""
    Set-ItemProperty -Path $cmdKey -Name "(default)" -Value $command
}

$env:MT_HOST = "127.0.0.1"
$env:MT_PORT = "$Port"
$env:MT_TEMP_DIR = Join-Path $Data "temp"
# 打开后自动同步到最新 Release。
Remove-Item Env:MT_UPDATE_PROMPT -ErrorAction SilentlyContinue
$env:MT_AUTO_UPDATE = "1"
$env:MT_COOKIE_FILE = Join-Path $Data "cookies.txt"
$env:MT_FFMPEG = Join-Path $Data "bin\ffmpeg.exe"
$env:MT_FFPROBE = Join-Path $Data "bin\ffprobe.exe"
if (-not $env:HF_ENDPOINT) { $env:HF_ENDPOINT = "https://hf-mirror.com" }
Remove-Item Env:UV_INDEX_URL -ErrorAction SilentlyContinue
Remove-Item Env:PIP_INDEX_URL -ErrorAction SilentlyContinue
if (-not $env:UV_PYTHON_INSTALL_MIRROR) {
    $env:UV_PYTHON_INSTALL_MIRROR = "https://cdn.npmmirror.com/binaries/python-build-standalone"
}
# A venv records an absolute path to its base Python. Never keep that base
# inside the downloaded zip directory, which users routinely move or delete.
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Data "python"
$env:Path = "$(Join-Path $Data 'bin');$(Join-Path $Root 'bin');$env:Path"

Write-Log "launch begin"
try {
    Register-Protocol
} catch {
    Write-Log "protocol skipped: $($_.Exception.Message)"
}

function Ensure-Uv {
    $dest = Join-Path $Data "bin\uv.exe"
    $bundled = Join-Path $Root "bin\uv.exe"
    if (Test-Path $bundled) {
        Copy-Item $bundled $dest -Force
        Unblock-File -Path $dest -ErrorAction SilentlyContinue
        return
    }
    if (Test-Path $dest) { return }
    Fail "缺少运行组件，请完整解压最新 Windows 安装包。"
}

function Ensure-Ffmpeg {
    $ff = Join-Path $Data "bin\ffmpeg.exe"
    $fp = Join-Path $Data "bin\ffprobe.exe"
    if ((Test-Path $ff) -and (Test-Path $fp)) {
        Write-Host "音频组件已就绪。"
        return
    }
    $bff = Join-Path $Root "bin\ffmpeg.exe"
    $bfp = Join-Path $Root "bin\ffprobe.exe"
    if (Test-Path $bff) { Copy-Item $bff $ff -Force }
    if (Test-Path $bfp) { Copy-Item $bfp $fp -Force }
    $missing = @()
    if (-not (Test-Path $ff)) { $missing += "ffmpeg.exe" }
    if (-not (Test-Path $fp)) { $missing += "ffprobe.exe" }
    if ($missing.Count -eq 0) {
        Write-Log "copied bundled ffmpeg"
        Write-Host "音频组件已复制完成。"
        return
    }
    Fail "缺少音频工具，请完整解压最新 Windows 安装包。"
}

function Copy-BundledApp {
    $src = Join-Path $Root "app"
    if (Test-Path (Join-Path $src "backend")) {
        Sync-AppDir $src (Join-Path $Data "app")
        return $true
    }
    return $false
}

function Get-AppVersion([string]$ConfigPath) {
    if (-not (Test-Path $ConfigPath)) { return "" }
    foreach ($line in (Get-Content $ConfigPath -ErrorAction SilentlyContinue)) {
        if ($line -match 'APP_VERSION = "([^"]+)"') { return $Matches[1] }
    }
    return ""
}

function Test-VersionGt([string]$Left, [string]$Right) {
    if ([string]::IsNullOrWhiteSpace($Left) -or [string]::IsNullOrWhiteSpace($Right)) { return $false }
    $a = $Left.Split(".")
    $b = $Right.Split(".")
    $n = [Math]::Max($a.Count, $b.Count)
    for ($i = 0; $i -lt $n; $i++) {
        $x = 0
        $y = 0
        if ($i -lt $a.Count) { [void][int]::TryParse(($a[$i] -replace '\D', ''), [ref]$x) }
        if ($i -lt $b.Count) { [void][int]::TryParse(($b[$i] -replace '\D', ''), [ref]$y) }
        if ($x -gt $y) { return $true }
        if ($x -lt $y) { return $false }
    }
    return $false
}

function Use-LocalApp {
    $installed = Join-Path $Data "app\backend"
    $bundledCfg = Join-Path $Root "app\backend\config.py"
    $installedCfg = Join-Path $Data "app\backend\config.py"
    if (Test-Path $installed) {
        $bv = Get-AppVersion $bundledCfg
        $iv = Get-AppVersion $installedCfg
        if ($bv -and ((Test-VersionGt $bv $iv) -or $bv -eq $iv)) {
            Write-Log "sync bundled app $bv over $iv (including same-version repairs)"
            [void](Copy-BundledApp)
        } else {
            Write-Log "using installed app $iv"
        }
        return
    }
    if (Test-Path (Join-Path $Data "pending-update\tree\backend")) {
        Write-Log "no installed app yet; staged update will supply it"
        New-Item -ItemType Directory -Force -Path (Join-Path $Data "app") | Out-Null
        return
    }
    if (Copy-BundledApp) {
        Write-Log "using bundled app"
        return
    }
    Fail "找不到已经装好的程序。请重新安装。"
}

function Apply-StagedUpdate {
    $pending = Join-Path $Data "pending-update"
    $ready = Join-Path $pending "READY"
    $tree = Join-Path $pending "tree"
    if (-not (Test-Path $ready) -or -not (Test-Path (Join-Path $tree "backend"))) { return }
    $sv = ""
    try { $sv = (Get-Content $ready -Raw).Trim().TrimStart("v") } catch { $sv = "" }
    $iv = Get-AppVersion (Join-Path $Data "app\backend\config.py")
    if ($iv -and -not (Test-VersionGt $sv $iv)) {
        Write-Log "staged update $sv is not newer than $iv"
        Remove-Item $pending -Recurse -Force -ErrorAction SilentlyContinue
        return
    }
    Write-Log "apply staged update from local disk"
    $dest = Join-Path $Data "app"
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & robocopy $tree $dest /MIR /R:1 /W:1 /XD temp .venv /XF cookies.txt /NFL /NDL /NJH /NJS /nc /ns /np | Out-Null
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    if ($code -ge 8) {
        Write-Log "staged update skipped code=$code"
        return
    }
    Remove-Item $pending -Recurse -Force -ErrorAction SilentlyContinue
    Write-Log "staged update applied"
}

function Test-DepsReady {
    $py = Join-Path $Data "venv\Scripts\python.exe"
    if (-not (Test-Path $py)) { return $false }
    if (Test-Path (Join-Path $Data "install-pending")) { return $false }
    $code = Invoke-PythonProbe $py "import fastapi, uvicorn, yt_dlp, webview, requests, bs4, numpy, multipart, aiofiles"
    if ($code -ne 0) { return $false }
    $ff = Join-Path $Data "bin\ffmpeg.exe"
    $fp = Join-Path $Data "bin\ffprobe.exe"
    if ((Test-Path $ff) -and (Test-Path $fp)) { return $true }
    $haveFf = Get-Command ffmpeg -ErrorAction SilentlyContinue
    $haveFp = Get-Command ffprobe -ErrorAction SilentlyContinue
    if ($haveFf -and $haveFp) { return $true }
    return $false
}

function Find-BundledPython {
    $pythonRoot = Join-Path $Root "python"
    if (-not (Test-Path $pythonRoot)) { return $null }
    $found = Get-ChildItem $pythonRoot -Recurse -Filter python.exe -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -notmatch '\\Lib\\' -and $_.FullName -notmatch '\\Scripts\\' } |
        Select-Object -First 1
    if ($found) { return $found.FullName }
    return $null
}

function Test-PythonWorks([string]$Python) {
    if (-not (Test-Path -LiteralPath $Python)) { return $false }
    # The Windows venv redirector can exist while its base Python is gone.
    return (Invoke-PythonProbe $Python "import sys, encodings; assert sys.executable") -eq 0
}

function Install-BundledPython {
    $source = Find-BundledPython
    if (-not $source) { return $null }
    $sourceDir = Split-Path -Parent $source
    $name = Split-Path -Leaf $sourceDir
    $destDir = Join-Path (Join-Path $Data "python") $name
    $dest = Join-Path $destDir "python.exe"
    if (Test-PythonWorks $dest) { return $dest }
    Write-Host "正在保存本机运行组件…"
    Write-Log "copy bundled Python to persistent directory $destDir"
    New-Item -ItemType Directory -Force -Path $destDir | Out-Null
    $code = Invoke-Logged "robocopy.exe" @($sourceDir, $destDir, "/E", "/R:1", "/W:1", "/NFL", "/NDL", "/NJH", "/NJS", "/nc", "/ns", "/np")
    if ($code -ge 8 -or -not (Test-PythonWorks $dest)) {
        throw "安装包中的 Python 无法复制或运行，请重试或发送诊断。"
    }
    return $dest
}

function Ensure-Venv {
    $uv = Join-Path $Data "bin\uv.exe"
    $venv = Join-Path $Data "venv"
    $py = Join-Path $venv "Scripts\python.exe"
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $Data "python"
    if ((Test-Path -LiteralPath $venv) -and ((-not (Test-PythonWorks $py)) -or
        (Invoke-PythonProbe $py "import sys; assert sys.version_info[:2] == (3,12)") -ne 0)) {
        Write-Host "检测到旧运行环境已失效，正在自动修复…"
        # Keep the old environment for diagnosis. User data is outside this folder.
        $backup = Join-Path $Data ("venv-backup-" + (Get-Date -Format "yyyyMMddHHmmss") + "-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
        Write-Log "repair broken venv; preserve previous environment at $backup"
        Move-Item -LiteralPath $venv -Destination $backup -ErrorAction Stop
    }
    if (-not (Test-Path -LiteralPath $py)) {
        Write-Log "create venv"
        $bundledPy = Install-BundledPython
        if ($bundledPy) {
            Write-Log "using persistent bundled python $bundledPy"
            Unblock-File -Path $bundledPy -ErrorAction SilentlyContinue
            $code = Invoke-Logged $uv @("venv", $venv, "--python", $bundledPy)
            if ($code -ne 0 -or -not (Test-PythonWorks $py)) {
                $code = Invoke-Logged $bundledPy @("-m", "venv", $venv)
            }
            if (-not (Test-PythonWorks $py)) { Fail "新建的运行环境无法启动，请重试或发送诊断。" }
        } else {
            Fail "缺少 Python 运行环境，请完整解压最新 Windows 安装包。"
        }
    }
    if (-not (Test-Path (Join-Path $Data "install-pending")) -and (Invoke-PythonProbe $py "import fastapi, uvicorn, yt_dlp, webview, requests, bs4, numpy, multipart, aiofiles") -eq 0) {
        Write-Log "venv ready; skip package install"
        return
    }
    Set-Content (Join-Path $Data "install-pending") "3.12"
    $installer = Join-Path $Root "installer\bootstrap.py"
    $manifest = Join-Path $Root "installer\windows.json"
    $status = Join-Path $Data "first-run.json"
    Set-Setup 3 "正在下载转录组件" "正在检查已下载的文件"
    Write-Log "install pinned Windows packages"
    $argsText = "`"$installer`" `"$manifest`" `"$status`""
    $code = Invoke-BoundedPython $py $argsText 1560000 "install"
    if ($code -eq 124) { Fail "安装超时，请检查网络和磁盘空间后重试。" }
    if ($code -ne 0) { Fail "转录组件安装失败，请在安装窗口查看详情。" "installer=$code" }
    Set-Setup 4 "正在检查转录组件" "正在验证运行环境"
    $code = Invoke-PythonProbe $py "import fastapi, uvicorn, yt_dlp, webview, requests, bs4, numpy, multipart, aiofiles"
    if ($code -ne 0) { Fail "无法加载已安装的转录组件，请重试或发送诊断。" "import=$code" }
    Remove-Item (Join-Path $Data "install-pending") -Force
}

function Start-Server {
    if (Test-HelperReady) { return }
    $py = Join-Path $Data "venv\Scripts\python.exe"
    $backend = Join-Path $Data "app\backend"
    Write-Log "start server"
    # Track uvicorn itself, not a parent Python process with an untracked child.
    $script:ServerProcess = Start-Process -FilePath $py -ArgumentList "-u -m uvicorn main:app --host 127.0.0.1 --port $Port --workers 1" -WorkingDirectory $backend -WindowStyle Hidden -RedirectStandardOutput (Join-Path $LogDir "server.out.log") -RedirectStandardError (Join-Path $LogDir "server.err.log") -PassThru
    Set-Content -Path $PidFile -Value $script:ServerProcess.Id
}

function Wait-Ready {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $nextProgress = 10
    while ($timer.Elapsed.TotalSeconds -lt 90) {
        if (Test-HelperReady) { return }
        if (-not (Test-ServerPidAlive)) {
            $detail = Get-Content (Join-Path $LogDir "server.err.log") -Tail 30 -ErrorAction SilentlyContinue
            throw ("本机服务已退出。`r`n" + ($detail -join "`r`n"))
        }
        if ($timer.Elapsed.TotalSeconds -ge $nextProgress) {
            Write-Host "正在等待本机服务启动（已等待 $nextProgress 秒）…"
            $nextProgress += 10
        }
        Start-Sleep -Milliseconds 500
    }
    throw "本机服务在 90 秒内没有就绪。如果旧的启动窗口仍开着，请先关闭旧窗口再重试。"
}

try {
    $guard = New-Object Threading.Mutex($false, "Local\MaoTingSetup")
    try { $acquired = $guard.WaitOne(0) } catch [Threading.AbandonedMutexException] { $acquired = $true }
    if (-not $acquired) { Write-Host "猫听正在启动，请查看已打开的安装窗口。"; exit 0 }
    Set-Setup 1 "正在检查本机环境" "正在检查程序文件和已安装的组件"
    Open-PreparationWindow
    Use-LocalApp
    Apply-StagedUpdate
    if (Test-DepsReady) {
        # FAST_PATH_START: installed copy, no GitHub, then the usable window.
        Write-Log "start from installed copy"
        Set-Setup 5 "正在启动本机服务" "正在连接本机转录服务"
        Start-Server
        Wait-Ready
        Set-Setup 6 "正在打开转录界面" "本机服务已就绪"
        Stop-Splash
        Open-DesktopWindow
        # FAST_PATH_END
    } else {
        # SLOW_PATH_START: preparation UI does not occupy the application port.
        Write-Log "first-run setup"
        Open-PreparationWindow
        Set-Setup 2 "正在准备运行环境" "正在安装 Python 和音频工具"
        Ensure-Uv
        Ensure-Ffmpeg
        Ensure-Venv
        Set-Setup 5 "正在启动本机服务" "正在连接本机转录服务"
        Start-Server
        Wait-Ready
        Set-Setup 6 "正在打开转录界面" "本机服务已就绪"
        Stop-Splash
        Open-DesktopWindow
        # SLOW_PATH_END
    }
    Write-Log "server ready"
    Write-Host "本机服务已就绪。"
    $guard.ReleaseMutex()
    Wait-DesktopWindow
} catch {
    if ($script:DidFail) { exit 1 }
    $detail = $_ | Out-String
    try { Write-Log "catch $detail" } catch {}
    $kind = $_.Exception.GetType().Name
    $line = $_.InvocationInfo.ScriptLineNumber
    try { Stop-DesktopWindow } catch {}
    $reason = if ($detail -match '本机服务已退出') { "本机服务在启动时退出，请重试或发送诊断。" }
              elseif ($detail -match '90 秒内') { "本机服务启动超时，请重试或发送诊断。" }
              else { "启动失败，请检查安装包和磁盘空间，或发送诊断。" }
    Fail $reason "$kind line=$line"
}
exit 0
