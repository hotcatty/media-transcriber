param([string]$Status, [int]$Owner)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()
$form = New-Object Windows.Forms.Form
$form.Text = "猫听转文字"
$form.Font = New-Object Drawing.Font("Microsoft YaHei UI", 10)
$form.ClientSize = New-Object Drawing.Size(548, 304)
$form.StartPosition = "CenterScreen"
$form.FormBorderStyle = "FixedSingle"
$form.BackColor = [Drawing.Color]::White
$form.MaximizeBox = $false
$form.ControlBox = $false
$form.AutoScaleMode = "Dpi"
$timer = New-Object Windows.Forms.Timer
$timer.Interval = 300
$clock = [Diagnostics.Stopwatch]::StartNew()
function Add-ItemControl($kind, $x, $y, $width, $height, $text) {
    $item = New-Object ("Windows.Forms." + $kind)
    $item.SetBounds($x, $y, $width, $height)
    $item.Text = $text
    $form.Controls.Add($item)
    return $item
}
$step = Add-ItemControl Label 26 22 490 25 ""
$step.ForeColor = [Drawing.Color]::DimGray
$title = Add-ItemControl Label 24 55 500 39 "正在准备运行环境"
$title.Font = New-Object Drawing.Font("Microsoft YaHei UI", 16, [Drawing.FontStyle]::Bold)
$bar = Add-ItemControl ProgressBar 28 104 492 9 ""
$message = Add-ItemControl Label 26 130 496 69 ""
$support = Add-ItemControl Label 26 205 498 25 "遇到问题？把诊断发到微信 edecev2009"
$support.ForeColor = [Drawing.Color]::DimGray
$copy = Add-ItemControl Button 26 245 104 35 "复制诊断"
$save = Add-ItemControl Button 140 245 104 35 "保存诊断"
$close = Add-ItemControl Button 310 245 96 35 "关闭"
$retry = Add-ItemControl Button 416 245 104 35 "重试"
$close.Visible = $retry.Visible = $false
$copy.Add_Click({
    try {
        [Windows.Forms.Clipboard]::SetText($script:report)
        $support.Text = "诊断已复制，可以粘贴到微信发给 edecev2009"
    } catch { $support.Text = "无法复制，请点「保存诊断」后发到微信 edecev2009" }
})
$save.Add_Click({
    $dialog = New-Object Windows.Forms.SaveFileDialog
    $dialog.FileName = "猫听转文字-安装诊断.txt"
    $dialog.Filter = "文本文件 (*.txt)|*.txt"
    if ($dialog.ShowDialog($form) -eq 'OK') {
        try {
            [IO.File]::WriteAllText($dialog.FileName, $script:report, [Text.Encoding]::UTF8)
            $support.Text = "诊断已保存，可以把文件发到微信 edecev2009"
        } catch { $support.Text = "保存失败，请换个位置或复制诊断" }
    }
    $dialog.Dispose()
})
$close.Add_Click({ $form.Close() })
$retry.Add_Click({
    try {
        Start-Process -FilePath (Join-Path $PSScriptRoot 'start.bat') -WorkingDirectory $PSScriptRoot
        $form.Close()
    } catch { $support.Text = "请重新打开解压后的 start.bat" }
})
function Refresh-Setup {
    try {
        $info = [IO.File]::ReadAllText($Status) | ConvertFrom-Json
        if ($info.title) { $script:state = $info }
    } catch {}
    $info = $script:state
    if (-not (Get-Process -Id $Owner -ErrorAction SilentlyContinue) -and -not $info.error) {
        $info = [pscustomobject]@{step=$info.step; title=$info.title; message=$info.message; error="启动程序意外退出，请重试。"; progress=-1}
    }
    $elapsed = [int]$clock.Elapsed.TotalSeconds
    $step.Text = "第 $($info.step) / 6 步     ·     已用 $elapsed 秒"
    $title.Text = $info.title
    $message.Text = $info.message -replace "`r?`n", "`r`n"
    if ($info.progress -ge 0) {
        $bar.Style = "Continuous"
        $bar.Value = [int]$info.progress
        $step.Text += "     ·     $($info.progress)%"
    } else {
        $bar.Style = "Marquee"
    }
    $script:report = @(
        "猫听转文字 · Windows 安装诊断 20261223c"
        (Get-Date -Format "yyyy-MM-dd HH:mm:ss")
        "$([Environment]::OSVersion.VersionString) $env:PROCESSOR_ARCHITECTURE"
        $step.Text
        $info.title
        $info.message
        $info.events
        $info.error
    ) -join "`r`n"
    if ($info.error) {
        $timer.Stop()
        $bar.Style = "Continuous"
        $title.Text = "安装未完成"
        $message.Text = $info.error
        $close.Visible = $retry.Visible = $true
        $form.AcceptButton = $retry
        $form.CancelButton = $close
        try {
            $diag = Join-Path (Split-Path $Status) 'logs\media-transcriber-diag.txt'
            [IO.File]::WriteAllText($diag, $script:report, [Text.Encoding]::UTF8)
        } catch {}
    }
}
$timer.Add_Tick({ Refresh-Setup })
$form.Add_Shown({ Refresh-Setup; $form.Activate(); if (-not $retry.Visible) { $timer.Start() } })
[void]$form.ShowDialog()
$timer.Dispose()
$form.Dispose()
