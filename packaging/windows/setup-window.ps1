param([string]$Status, [int]$Owner)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()
$source = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'SetupView.cs'))
Add-Type -TypeDefinition $source -ReferencedAssemblies System.Drawing,System.Windows.Forms,System.Web.Extensions
$background = Join-Path $PSScriptRoot 'app\static\img\space-bg.jpg'
$curves = Join-Path $PSScriptRoot 'installer\cat.json'
$form = New-Object SetupView($background, $curves)
$form.Text = "猫听转文字"
$timer = New-Object Windows.Forms.Timer
$timer.Interval = 250
$clock = [Diagnostics.Stopwatch]::StartNew()
function Add-Action($text, $x, $y, $width, $height, $primary = $false) {
    $button = New-Object SetupButton
    $button.SetBounds($x, $y, $width, $height)
    $button.Text = $text
    $button.Primary = $primary
    $form.Controls.Add($button)
    return $button
}
$help = Add-Action "?" 466 22 36 36
$dismiss = Add-Action "×" 419 59 36 36
$copy = Add-Action "复制诊断" 266 230 182 44 $true
$save = Add-Action "保存诊断" 72 230 182 44
$close = Add-Action "关闭" 120 232 132 44
$retry = Add-Action "重试" 268 232 132 44 $true

function Set-HelpOpen([bool]$isOpen) {
    $form.HelpOpen = $isOpen
    $copy.Visible = $save.Visible = $dismiss.Visible = $isOpen
    $help.Visible = -not $isOpen
    $close.Visible = $retry.Visible = ($form.Failed -and -not $isOpen)
    if ($isOpen) {
        $form.Support = "把诊断发到微信 edecev2009，我来帮你看看。"
        $form.AcceptButton = $copy
        $form.CancelButton = $dismiss
        $dismiss.DialogResult = [Windows.Forms.DialogResult]::None
    } else {
        $form.AcceptButton = $null
        $form.CancelButton = $null
        if ($form.Failed) { $form.AcceptButton = $retry; $form.CancelButton = $close }
    }
    $form.Invalidate($true)
}
$help.Add_Click({ Set-HelpOpen $true })
$dismiss.Add_Click({ Set-HelpOpen $false })
Set-HelpOpen $false
$copy.Add_Click({
    try {
        [Windows.Forms.Clipboard]::SetText($script:report)
        $form.Support = "诊断已复制，可以粘贴到微信发给 edecev2009"
    } catch { $form.Support = "无法复制，请点「保存诊断」后发到微信 edecev2009" }
    $form.Invalidate($true)
})
$save.Add_Click({
    $dialog = New-Object Windows.Forms.SaveFileDialog
    $dialog.FileName = "猫听转文字-安装诊断.txt"
    $dialog.Filter = "文本文件 (*.txt)|*.txt"
    if ($dialog.ShowDialog($form) -eq 'OK') {
        try {
            [IO.File]::WriteAllText($dialog.FileName, $script:report, [Text.Encoding]::UTF8)
            $form.Support = "诊断已保存，可以把文件发到微信 edecev2009"
        } catch { $form.Support = "保存失败，请换个位置或复制诊断" }
    }
    $dialog.Dispose()
    $form.Invalidate($true)
})
$close.Add_Click({ $form.Close() })
$retry.Add_Click({
    try {
        Start-Process -FilePath (Join-Path $PSScriptRoot 'start.bat') -WorkingDirectory $PSScriptRoot
        $form.Close()
    } catch { $form.Support = "请重新打开解压后的 start.bat" }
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
    $form.Heading = if ($info.step -lt 5) { "稍等一下，猫听正在准备" } else { "马上就好，准备开工啦" }
    $form.Stage = "$($info.step)/6   $($info.title)"
    $form.Progress = [int]$info.progress
    $form.Percent = if ($info.progress -ge 0) { "$($info.progress)%" } else { "" }
    $form.Detail = ($info.message -split "`r?`n")[0]
    $subtext = if ($info.error) { $info.error } else { $info.message }
    $form.Context = "$($form.Stage)  $($form.Percent)   ·   已用 $elapsed 秒`n$subtext"
    $form.AccessibleDescription = $form.Context
    $script:report = @(
        "猫听转文字 · Windows 安装诊断 20261223c"
        (Get-Date -Format "yyyy-MM-dd HH:mm:ss")
        "$([Environment]::OSVersion.VersionString) $env:PROCESSOR_ARCHITECTURE"
        "$($form.Stage) $($form.Percent) 已用 $elapsed 秒"
        $info.message
        $info.events
        $info.error
    ) -join "`r`n"
    if ($info.error) {
        $timer.Stop()
        $form.Failed = $true
        $form.Heading = "没装好，再试一次吧"
        $form.Detail = if ($info.step -eq 3) { "下载中断了，重试会保留已经校验的组件。" } else { $info.error }
        Set-HelpOpen $form.HelpOpen
        try {
            $diag = Join-Path (Split-Path $Status) 'logs\media-transcriber-diag.txt'
            [IO.File]::WriteAllText($diag, $script:report, [Text.Encoding]::UTF8)
        } catch {}
    }
    $form.Invalidate($true)
}
$animation = New-Object Windows.Forms.Timer
$animation.Interval = 40
$animation.Add_Tick({
    if (-not $form.HelpOpen -and -not $form.Failed -and $form.Progress -lt 0) {
        $form.Invalidate((New-Object Drawing.Rectangle(50,224,420,12)))
    }
})
$animation.Start()
$timer.Add_Tick({ Refresh-Setup })
$form.Add_Shown({ Refresh-Setup; $form.Activate(); if (-not $form.Failed) { $timer.Start() } })
[void]$form.ShowDialog()
$animation.Dispose()
$timer.Dispose()
$form.Dispose()
