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

function Show-Alert([string]$Message) {
    Add-Type -AssemblyName System.Windows.Forms | Out-Null
    [System.Windows.Forms.MessageBox]::Show($Message, "猫听转文字") | Out-Null
}

function Copy-Diagnostics([string]$Message) {
    $lines = @(
        "猫听转文字 诊断",
        "time=$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')",
        "launcher=windows-20261202a",
        "os=$([Environment]::OSVersion.VersionString)",
        "root=$Root",
        "error=$Message",
        "---- log ----"
    )
    if (Test-Path $Log) {
        $lines += Get-Content $Log -Tail 160 -ErrorAction SilentlyContinue |
            Where-Object { $_ -notmatch '(?i)cookie|authorization|token=|password' }
    } else {
        $lines += "(no log)"
    }
    foreach ($name in @("server.err.log", "server.out.log", "window.err.log", "window.out.log")) {
        $path = Join-Path $LogDir $name
        if (Test-Path $path) {
            $lines += "---- $name ----"
            $lines += Get-Content $path -Tail 60 -ErrorAction SilentlyContinue |
                Where-Object { $_ -notmatch '(?i)cookie|authorization|token=|password' }
        }
    }
    $text = $lines -join "`r`n"
    $diag = Join-Path $LogDir "media-transcriber-diag.txt"
    Set-Content -Path $diag -Value $text -Encoding UTF8
    $downloads = Join-Path ([Environment]::GetFolderPath("UserProfile")) "Downloads"
    if (-not (Test-Path $downloads)) {
        New-Item -ItemType Directory -Force -Path $downloads | Out-Null
    }
    $dl = Join-Path $downloads "猫听转文字-说明.txt"
    Set-Content -Path $dl -Value $text -Encoding UTF8
    try {
        Set-Clipboard -Value $text
    } catch { }
}

function Show-DiagWindow([string]$Text) {
    Add-Type -AssemblyName System.Windows.Forms | Out-Null
    Add-Type -AssemblyName System.Drawing | Out-Null
    $form = New-Object System.Windows.Forms.Form
    $form.Text = "猫听转文字 · 说明"
    $form.Width = 720
    $form.Height = 560
    $form.StartPosition = "CenterScreen"
    $panel = New-Object System.Windows.Forms.Panel
    $panel.Dock = "Bottom"
    $panel.Height = 44
    $save = New-Object System.Windows.Forms.Button
    $save.Text = "下载说明.txt"
    $save.Width = 140
    $save.Height = 32
    $save.Left = 8
    $save.Top = 6
    $btn = New-Object System.Windows.Forms.Button
    $btn.Text = "复制说明"
    $btn.Width = 120
    $btn.Height = 32
    $btn.Left = 156
    $btn.Top = 6
    $box = New-Object System.Windows.Forms.TextBox
    $box.Multiline = $true
    $box.ScrollBars = "Both"
    $box.ReadOnly = $true
    $box.Dock = "Fill"
    $box.Font = New-Object System.Drawing.Font("Consolas", 10)
    $box.WordWrap = $false
    $box.Text = $Text
    $btn.Tag = $box
    $save.Tag = $box
    $btn.Add_Click({
        $src = $this.Tag
        Set-Clipboard -Value $src.Text
        $this.Text = "已复制"
    })
    $save.Add_Click({
        $src = $this.Tag
        $dlg = New-Object System.Windows.Forms.SaveFileDialog
        $dlg.Filter = "Text (*.txt)|*.txt"
        $dlg.FileName = "猫听转文字-说明.txt"
        $dlg.InitialDirectory = Join-Path ([Environment]::GetFolderPath("UserProfile")) "Downloads"
        if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
            [IO.File]::WriteAllText($dlg.FileName, $src.Text, [Text.UTF8Encoding]::new($false))
            $this.Text = "已保存"
        }
    })
    $panel.Controls.Add($save)
    $panel.Controls.Add($btn)
    $form.Controls.Add($box)
    $form.Controls.Add($panel)
    [void]$form.ShowDialog()
}

function Fail([string]$Message) {
    $script:DidFail = $true
    Write-Host ""
    Write-Host "启动失败：$Message"
    try { Write-Log "ERROR: $Message" } catch {}
    try { Stop-Splash } catch {}
    try { Copy-Diagnostics $Message } catch {}
    try {
        $diag = Join-Path $LogDir "media-transcriber-diag.txt"
        $text = if (Test-Path $diag) { Get-Content $diag -Raw -Encoding UTF8 } else { $Message }
        Show-DiagWindow $text
    } catch {
        Write-Host "没法弹出说明窗口。"
    }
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
    $code = @'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$form = New-Object System.Windows.Forms.Form
$form.Text = "猫听转文字"
$form.Size = New-Object System.Drawing.Size(640, 280)
$form.StartPosition = "CenterScreen"
$label = New-Object System.Windows.Forms.Label
$label.Dock = "Fill"
$label.TextAlign = "MiddleCenter"
$label.Font = New-Object System.Drawing.Font("Microsoft YaHei", 13)
$label.Text = "正在准备本机组件…`r`n第一次启动需要几分钟，准备好后会自动进入。"
$form.Controls.Add($label)
[void]$form.ShowDialog()
'@
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($code))
    try {
        $script:SplashProcess = Start-Process -FilePath (Join-Path $PSHOME "powershell.exe") -ArgumentList "-NoProfile -STA -EncodedCommand $encoded" -WindowStyle Hidden -PassThru
    } catch { Write-Log "preparation window: $($_.Exception.Message)" }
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
    & robocopy $From $To /MIR /XD temp .venv /XF cookies.txt /NFL /NDL /NJH /NJS /nc /ns /np | Out-Null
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

function Fetch-Url([string]$Dest, [string[]]$Urls) {
    $ProgressPreference = "SilentlyContinue"
    foreach ($url in $Urls) {
        if ([string]::IsNullOrWhiteSpace($url)) { continue }
        Write-Log "fetch $url"
        try {
            Invoke-WebRequest -Uri $url -OutFile $Dest -UseBasicParsing -TimeoutSec 180
            if (Test-Path $Dest) { return $true }
        } catch {
            if (Test-Path $Dest) { Remove-Item $Dest -Force }
        }
    }
    return $false
}

function GitHub-Fetch([string]$Dest, [string]$Url) {
    return Fetch-Url $Dest @(
        $Url,
        "https://ghfast.top/$Url",
        "https://ghproxy.net/$Url"
    )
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
    $zip = Join-Path $Data "uv.zip"
    $ok = GitHub-Fetch $zip "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
    if (-not $ok) { Fail "没法下载运行环境。请检查网络后再打开一次。" }
    Expand-Archive -Path $zip -DestinationPath (Join-Path $Data "bin") -Force
    Remove-Item $zip -Force -ErrorAction SilentlyContinue
    if (-not (Test-Path $dest)) {
        $found = Get-ChildItem (Join-Path $Data "bin") -Recurse -Filter uv.exe | Select-Object -First 1
        if ($found) { Copy-Item $found.FullName $dest -Force }
    }
    if (-not (Test-Path $dest)) { Fail "运行环境下载后无法使用。" }
}

function Get-CurlExe {
    $sys = Join-Path $env:SystemRoot "System32\curl.exe"
    if (Test-Path $sys) { return $sys }
    $cmd = Get-Command -Name "curl.exe" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    return $null
}

function Test-GzipFile([string]$Path) {
    if (-not (Test-Path $Path)) { return $false }
    $item = Get-Item $Path
    if ($item.Length -lt 10) { return $false }
    $fs = [System.IO.File]::OpenRead($Path)
    try {
        $b0 = $fs.ReadByte()
        $b1 = $fs.ReadByte()
        return ($b0 -eq 0x1f -and $b1 -eq 0x8b)
    } finally {
        $fs.Close()
    }
}

function Fetch-Curl([string]$Dest, [string]$GitHubUrl) {
    $ProgressPreference = "SilentlyContinue"
    $urls = @(
        "https://ghfast.top/$GitHubUrl",
        "https://ghproxy.net/$GitHubUrl",
        $GitHubUrl
    )
    $curl = Get-CurlExe
    if (-not $curl) { Write-Host "本机没有 curl.exe，改用系统下载。" }
    for ($i = 0; $i -lt $urls.Count; $i++) {
        $url = $urls[$i]
        Write-Host "正在下载 $url"
        Write-Log "fetch $url"
        if (Test-Path $Dest) { Remove-Item $Dest -Force -ErrorAction SilentlyContinue }
        $ok = $false
        if ($curl) {
            $code = Invoke-Logged $curl @(
                "--fail", "--location", "--silent", "--show-error",
                "--connect-timeout", "20", "--max-time", "180",
                "--retry", "1",
                "-o", $Dest, $url
            )
            if ($code -eq 0 -and (Test-GzipFile $Dest)) { $ok = $true }
        } else {
            try {
                Invoke-WebRequest -Uri $url -OutFile $Dest -UseBasicParsing -TimeoutSec 180
                if (Test-GzipFile $Dest) { $ok = $true }
            } catch {
                Write-Log "webrequest failed: $($_.Exception.Message)"
            }
        }
        if ($ok) { return $true }
        if (Test-Path $Dest) { Remove-Item $Dest -Force -ErrorAction SilentlyContinue }
        if ($i -lt ($urls.Count - 1)) { Write-Host "这个地址没下完，换下一个…" }
    }
    return $false
}

function Expand-Gzip([string]$Src, [string]$Dest) {
    Add-Type -AssemblyName System.IO.Compression | Out-Null
    $fs = [System.IO.File]::OpenRead($Src)
    try {
        $gz = New-Object System.IO.Compression.GzipStream($fs, [System.IO.Compression.CompressionMode]::Decompress)
        try {
            $out = [System.IO.File]::Create($Dest)
            try { $gz.CopyTo($out) } finally { $out.Close() }
        } finally { $gz.Close() }
    } finally { $fs.Close() }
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
    Write-Host ("安装包里缺少 " + ($missing -join "、"))
    Write-Log ("bundled ffmpeg missing: " + ($missing -join ","))
    $tag = "b6.1.1"
    foreach ($name in @("ffmpeg", "ffprobe")) {
        $dest = Join-Path $Data "bin\$name.exe"
        if (Test-Path $dest) { continue }
        $gz = Join-Path $Data "bin\$name.gz"
        $url = "https://github.com/eugeneware/ffmpeg-static/releases/download/$tag/$name-win32-x64.gz"
        if (-not (Fetch-Curl $gz $url)) {
            Fail "没法下载音频组件。请检查网络后再打开一次。"
        }
        Expand-Gzip $gz $dest
        Remove-Item $gz -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path $dest)) { Fail "音频组件下载后无法使用。" }
    }
    Write-Host "音频组件已下载完成。"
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
    & robocopy $tree $dest /MIR /XD temp .venv /XF cookies.txt /NFL /NDL /NJH /NJS /nc /ns /np | Out-Null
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
    $code = Invoke-Logged $py @("-c", "import fastapi, uvicorn, yt_dlp, webview")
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
    $root = Join-Path $Root "python"
    if (-not (Test-Path $root)) { return $null }
    $found = Get-ChildItem $root -Recurse -Filter python.exe -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -notmatch '\\Lib\\' -and $_.FullName -notmatch '\\Scripts\\' } |
        Select-Object -First 1
    if ($found) { return $found.FullName }
    return $null
}

function Test-PythonWorks([string]$Python) {
    if (-not (Test-Path -LiteralPath $Python)) { return $false }
    # The Windows venv redirector can exist while its base Python is gone.
    return (Invoke-Logged $Python @("-c", "import sys, encodings; print(sys.executable)")) -eq 0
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
        throw "安装包中的 Python 无法复制或运行，具体错误见下方说明。"
    }
    return $dest
}

function Ensure-Venv {
    $uv = Join-Path $Data "bin\uv.exe"
    $venv = Join-Path $Data "venv"
    $py = Join-Path $venv "Scripts\python.exe"
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $Data "python"
    if ((Test-Path -LiteralPath $venv) -and -not (Test-PythonWorks $py)) {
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
            if (-not (Test-PythonWorks $py)) { Fail "新建的运行环境无法启动，具体错误见下方说明。" }
        } else {
            Write-Log "no bundled python, try uv install in persistent directory"
            $ok = $false
            foreach ($ver in @("3.12", "3.11")) {
                $code = Invoke-Logged $uv @("python", "install", $ver)
                if ($code -ne 0) { continue }
                $code = Invoke-Logged $uv @("venv", $venv, "--python", $ver, "--managed-python")
                if ($code -eq 0 -and (Test-PythonWorks $py)) {
                    $ok = $true
                    break
                }
            }
            if (-not $ok) { Fail "没法创建可用的 Python 运行环境，具体错误见下方说明。" }
        }
    }
    $code = Invoke-Logged $py @("-c", "import fastapi, uvicorn, yt_dlp, webview")
    if ($code -eq 0) {
        Write-Log "venv ready; skip package install"
        return
    }
    Write-Log "install python packages"
    $req = Join-Path $Data "app\requirements.txt"
    $indexes = @(
        "https://mirrors.aliyun.com/pypi/simple/",
        "https://mirrors.cloud.tencent.com/pypi/simple",
        "https://pypi.mirrors.ustc.edu.cn/simple/",
        "https://pypi.tuna.tsinghua.edu.cn/simple",
        "https://pypi.org/simple"
    )
    $ok = $false
    foreach ($idx in $indexes) {
        $indexHost = ([Uri]$idx).Host
        Write-Log "try index $idx"
        if (Test-Path $uv) {
            $code = Invoke-Logged $uv @("pip", "install", "--python", $py, "-r", $req, "--index-url", $idx)
            if ($code -eq 0) { $ok = $true; break }
            Write-Log "uv pip failed on $idx"
        }
        $code = Invoke-Logged $py @("-m", "pip", "install", "-r", $req, "-i", $idx, "--trusted-host", $indexHost, "--timeout", "60", "--retries", "2")
        if ($code -eq 0) { $ok = $true; break }
        Write-Log "pip failed on $idx"
    }
    if (-not $ok) { Fail "依赖安装失败，具体错误见下方说明。" }
    $code = Invoke-Logged $py @("-c", "import fastapi, uvicorn, yt_dlp, webview")
    if ($code -ne 0) { Fail "依赖安装后仍无法加载，具体错误见下方说明。" }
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
    throw "本机服务在 90 秒内没有就绪。具体错误见下方说明；如果旧的启动窗口仍开着，请先关闭旧窗口再重试。"
}

try {
    Use-LocalApp
    Apply-StagedUpdate
    if (Test-DepsReady) {
        # FAST_PATH_START: installed copy, no GitHub, then the usable window.
        Write-Log "start from installed copy"
        Write-Host "正在打开窗口…"
        Start-Server
        Open-DesktopWindow
        # FAST_PATH_END
    } else {
        # SLOW_PATH_START: preparation UI does not occupy the application port.
        Write-Log "first-run setup"
        Open-PreparationWindow
        Write-Host "正在准备运行环境…"
        Ensure-Uv
        Write-Host "正在安装依赖…"
        Ensure-Venv
        Write-Host "正在准备音频组件…"
        Ensure-Ffmpeg
        # Close the preparation form before creating the main window; killing it
        # afterwards can reactivate the console and hide the new window behind it.
        Stop-Splash
        Write-Host "正在打开窗口…"
        Start-Server
        Open-DesktopWindow
        # SLOW_PATH_END
    }
    Wait-Ready
    Write-Log "server ready"
    Write-Host "本机服务已就绪。"
    Stop-Splash
    Wait-DesktopWindow
} catch {
    if ($script:DidFail) { exit 1 }
    $detail = $_ | Out-String
    try { Write-Log "catch $detail" } catch {}
    try { Stop-Splash; Stop-DesktopWindow } catch {}
    Fail $detail
}
exit 0
