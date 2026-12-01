#Requires -Version 5.1
<#
.SYNOPSIS
    为 DamaiAndroid.exe 创建开始菜单与桌面快捷方式。

.DESCRIPTION
    在解压目录中右键“使用 PowerShell 运行”，或在资源管理器地址栏输入：
      powershell -ExecutionPolicy Bypass -File .\create_shortcut.ps1
#>
[CmdletBinding()]
param(
    [switch]$SkipDesktop
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Exe = Join-Path $Root "DamaiAndroid.exe"
if (-not (Test-Path -LiteralPath $Exe)) {
    throw "未找到 DamaiAndroid.exe：$Exe`n请把本脚本放在与 exe 同级的解压目录中再运行。"
}

$Wsh = New-Object -ComObject WScript.Shell
$Name = "大麦安卓抢票"
$Targets = @(
    (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\$Name.lnk")
)
if (-not $SkipDesktop) {
    $Targets += (Join-Path ([Environment]::GetFolderPath("Desktop")) "$Name.lnk")
}

foreach ($path in $Targets) {
    $dir = Split-Path -Parent $path
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    $shortcut = $Wsh.CreateShortcut($path)
    $shortcut.TargetPath = $Exe
    $shortcut.WorkingDirectory = $Root
    $shortcut.IconLocation = "$Exe,0"
    $shortcut.Description = "大麦安卓抢票控制台"
    $shortcut.Save()
    Write-Host "已创建：$path"
}

Write-Host ""
Write-Host "完成。可从开始菜单或桌面启动“$Name”。"
