@echo off
rem ============================================================
rem  金科校园网工具 - 双击入口
rem
rem  双击（不带参数）：没填过账号会先弹设置窗口；保存后直接进入
rem  后台托盘保活（pythonw -m jitauth --watch --show），不弹黑框。
rem
rem  带参数时仍可做一次性操作，例如：
rem    --watch        常驻保活（显示控制台 + 托盘图标）
rem    --doctor       校园网医生：诊断我上不了网
rem    --setup        只打开账号设置
rem    --status       查看保活状态
rem    --diagnose     抓取门户页面结构
rem    --force        已联网也强制登录一次
rem    --skip-wifi    跳过 WiFi 检查
rem ============================================================
setlocal
set "APP_DIR=%~dp0"

rem 双击：必要时先弹设置窗口，保存后直接进托盘保活。
if "%~1"=="" goto :launch
goto :with_args

:launch
set "PYW=%APP_DIR%pythonw.exe"
if not exist "%PYW%" set "PYW=%APP_DIR%.venv\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw"
start "" /d "%APP_DIR%" "%PYW%" -m jitauth --watch --show
exit /b 0

:with_args
set "PY=%APP_DIR%python.exe"
if not exist "%PY%" set "PY=%APP_DIR%.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

pushd "%APP_DIR%"
"%PY%" -m jitauth %*
set "RC=%errorlevel%"
popd

echo.
echo 退出码: %RC%
pause
exit /b %RC%
