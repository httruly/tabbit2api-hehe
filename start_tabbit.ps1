<#
.SYNOPSIS
    Tabbit2API - Windows PowerShell 启动脚本
.DESCRIPTION
    启动 Tabbit 浏览器（带 CDP 远程调试端口），供 Tabbit2API 代理连接。
    自动检测 Tabbit 安装路径，等待 CDP 端口就绪后提示启动代理。
#>

$ErrorActionPreference = "Stop"
$Host.UI.RawUI.WindowTitle = "Tabbit2API - Windows Launcher"

Write-Host "=============================================" -ForegroundColor Cyan
Write-Host " Tabbit2API - Windows PowerShell 启动脚本" -ForegroundColor Cyan
Write-Host "=============================================" -ForegroundColor Cyan
Write-Host ""

# Tabbit 可能安装路径（按优先级）
$TabbitPaths = @(
    "$env:LOCALAPPDATA\Programs\tabbit\Tabbit.exe",
    "$env:LOCALAPPDATA\Tabbit\Tabbit.exe",
    "${env:ProgramFiles}\Tabbit\Tabbit.exe",
    "${env:ProgramFiles(x86)}\Tabbit\Tabbit.exe"
)

$TabbitExe = $null
foreach ($path in $TabbitPaths) {
    if (Test-Path $path) {
        $TabbitExe = $path
        break
    }
}

if (-not $TabbitExe) {
    Write-Host "[错误] 未找到 Tabbit 浏览器。" -ForegroundColor Red
    Write-Host "请确保 Tabbit 已安装，或手动编辑本脚本中的 `$TabbitPaths 数组。" -ForegroundColor Yellow
    Write-Host ""
    Write-Host "常见安装路径：" -ForegroundColor Yellow
    Write-Host "  %LOCALAPPDATA%\Programs\tabbit\Tabbit.exe" -ForegroundColor Gray
    Write-Host "  %LOCALAPPDATA%\Tabbit\Tabbit.exe" -ForegroundColor Gray
    Write-Host ""
    Read-Host "按 Enter 键退出"
    exit 1
}

Write-Host "[info] Tabbit 路径: $TabbitExe" -ForegroundColor Green

# 关闭已有 Tabbit 进程
Write-Host "[info] 关闭已有 Tabbit 进程..." -ForegroundColor Yellow
Get-Process -Name "Tabbit" -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2

# 启动 Tabbit（带 CDP 参数）
Write-Host "[info] 启动 Tabbit（远程调试端口 9222）..." -ForegroundColor Yellow
$args = @(
    "--remote-debugging-port=9222",
    "--remote-allow-origins=*",
    "--no-first-run",
    "--disable-gpu",
    "--disable-extensions"
)
Start-Process -FilePath $TabbitExe -ArgumentList $args

# 等待 CDP 就绪
Write-Host "[info] 等待 CDP 端口就绪..." -ForegroundColor Yellow
$ready = $false
for ($i = 1; $i -le 30; $i++) {
    Start-Sleep -Seconds 1
    try {
        $null = Invoke-WebRequest -Uri "http://127.0.0.1:9222/json/version" -UseBasicParsing -TimeoutSec 2
        Write-Host "[ok] CDP 就绪 (约 ${i} 秒)" -ForegroundColor Green
        $ready = $true
        break
    } catch {
        # 继续等待
    }
}

if (-not $ready) {
    Write-Host "[错误] CDP 端口 9222 30 秒后仍未就绪，请检查 Tabbit 是否正常启动。" -ForegroundColor Red
    Read-Host "按 Enter 键退出"
    exit 1
}

Write-Host ""
Write-Host "=============================================" -ForegroundColor Cyan
Write-Host " Tabbit 已就绪！现在启动代理：" -ForegroundColor Cyan
Write-Host "" -ForegroundColor Cyan
Write-Host "   python tabbit_proxy_v3.py" -ForegroundColor White
Write-Host "=============================================" -ForegroundColor Cyan
