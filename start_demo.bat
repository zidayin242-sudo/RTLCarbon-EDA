@echo off
cd /d "%~dp0"
chcp 65001 >nul
title RTLCarbon - DeepSeek + LangGraph RTL Optimizer
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -X utf8 run_demo.py %*
) else (
    python -X utf8 run_demo.py %*
)
echo.
pause
