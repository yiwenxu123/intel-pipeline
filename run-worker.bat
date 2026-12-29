@echo off
rem intel-pipeline 主动出站采集 Hub worker 启动入口（双击或 Windows 任务计划程序调用）
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run-worker.ps1" %*
exit /b %ERRORLEVEL%
