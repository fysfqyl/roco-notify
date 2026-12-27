@echo off
cd /d "%~dp0"

set "PYW="
set "PY="
if exist "%~dp0runtime\pythonw.exe" (
    set "PYW=%~dp0runtime\pythonw.exe"
    set "PY=%~dp0runtime\python.exe"
) else if exist "%~dp0.venv\Scripts\pythonw.exe" (
    set "PYW=%~dp0.venv\Scripts\pythonw.exe"
    set "PY=%~dp0.venv\Scripts\python.exe"
) else (
    where pythonw >nul 2>&1 && set "PYW=pythonw"
    where python >nul 2>&1 && set "PY=python"
)

if "%~1"=="" (
    if defined PYW (
        start "" "%PYW%" "%~dp0roco_notify.py"
        exit /b 0
    )
    if defined PY (
        start "" "%PY%" "%~dp0roco_notify.py"
        exit /b 0
    )
    echo 未找到可用的 Python 运行环境，请先安装 Python 3.10+ 并执行 pip install -r requirements.txt
    pause
    exit /b 1
)

if not defined PY (
    echo 未找到可用的 Python 运行环境，请先安装 Python 3.10+ 并执行 pip install -r requirements.txt
    pause
    exit /b 1
)

title 洛克王国：世界 - 顶部通知提醒助手 (CLI)
"%PY%" "%~dp0roco_notify.py" %*
set "EXITCODE=%ERRORLEVEL%"
if not "%EXITCODE%"=="0" (
    echo.
    echo 程序未能正常启动，退出码: %EXITCODE%
    echo 请查看上方报错信息或检查 logs\roco_notify.log
    pause
)
exit /b %EXITCODE%
