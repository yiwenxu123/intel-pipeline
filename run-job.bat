@echo off
REM Intel Pipeline - 统一任务执行器入口（Windows 计划任务调用）
REM 用法: run-job.bat <hourly|pipe|freshness|evolve|backup> [--domain elderly-care]
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

if not exist ".venv\Scripts\activate.bat" (
    echo First run: python -m venv .venv ^&^& .venv\Scripts\activate ^&^& pip install -e .
    exit /b 1
)

call .venv\Scripts\activate.bat >nul 2>&1
python -m engine.ops.job_runner %*
exit /b %ERRORLEVEL%
