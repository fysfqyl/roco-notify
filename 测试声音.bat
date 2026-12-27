@echo off
cd /d "%~dp0"

set "PY="
if exist "%~dp0runtime\python.exe" (
    set "PY=%~dp0runtime\python.exe"
) else if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY=%~dp0.venv\Scripts\python.exe"
) else (
    where python >nul 2>&1 && set "PY=python"
)

if not defined PY (
    echo 未找到可用的 Python 运行环境，请先安装 Python 3.10+ 并执行 pip install -r requirements.txt
    pause
    exit /b 1
)

title Roco Kingdom - Sound Check
"%PY%" "%~dp0roco_notify.py" --test
echo.
pause
