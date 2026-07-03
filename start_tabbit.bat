@echo off
chcp 65001 >nul
title Tabbit2API - Windows Launcher

echo =============================================
echo  Tabbit2API - Windows 启动脚本
echo =============================================
echo.

:: ===== 检测 Tabbit 安装路径 =====
set TABBIT_PATH=
if exist "%LOCALAPPDATA%\Programs\tabbit\Tabbit.exe" set TABBIT_PATH=%LOCALAPPDATA%\Programs\tabbit\Tabbit.exe
if exist "%LOCALAPPDATA%\Tabbit\Tabbit.exe" set TABBIT_PATH=%LOCALAPPDATA%\Tabbit\Tabbit.exe
if exist "%LOCALAPPDATA%\Tabbit Browser\Application\Tabbit Browser.exe" set TABBIT_PATH=%LOCALAPPDATA%\Tabbit Browser\Application\Tabbit Browser.exe

if "%TABBIT_PATH%"=="" (
    echo [错误] 未找到 Tabbit 浏览器。
    echo 常见安装路径：
    echo   %%LOCALAPPDATA%%\Programs\tabbit\Tabbit.exe
    echo   %%LOCALAPPDATA%%\Tabbit\Tabbit.exe
    echo   %%LOCALAPPDATA%%\Tabbit Browser\Application\Tabbit Browser.exe
    echo.
    pause
    exit /b 1
)

echo [info] Tabbit 路径: %TABBIT_PATH%

:: ===== 关闭已有进程 =====
echo [info] 关闭已有 Tabbit 进程...
taskkill /f /im Tabbit.exe 2>nul
taskkill /f /im "Tabbit Browser.exe" 2>nul
timeout /t 2 /nobreak >nul

:: ===== 启动 Tabbit（带 CDP）=====
echo [info] 启动 Tabbit（远程调试端口 9222）...
start "" "%TABBIT_PATH%" --remote-debugging-port=9222 --remote-allow-origins=* --no-first-run --disable-gpu --disable-extensions

:: ===== 等待 CDP 就绪 =====
echo [info] 等待 CDP 端口就绪...
setlocal enabledelayedexpansion
for /l %%i in (1,1,30) do (
    timeout /t 1 /nobreak >nul
    curl -s http://127.0.0.1:9222/json/version >nul 2>&1
    if !errorlevel! equ 0 (
        echo [ok] CDP 就绪 (约 %%i 秒)
        endlocal
        goto :ready
    )
)
endlocal
echo [错误] CDP 端口 9222 30 秒后仍未就绪
pause
exit /b 1

:ready
:: ===== 打开 tabbit.cn 聊天页面 =====
echo [info] 打开 Tabbit 聊天页面...
curl -s "http://127.0.0.1:9222/json/new?https://tabbit.cn" >nul 2>&1
echo [ok] 聊天页面已打开
echo.
echo =============================================
echo  Tabbit 已就绪！
echo  代理将自动启动...
echo =============================================
echo.

:: ===== 启动代理 =====
start "Tabbit2API Proxy" cmd /c "python tabbit_proxy_v3.py & pause"
