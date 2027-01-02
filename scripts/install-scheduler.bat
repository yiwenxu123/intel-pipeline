@echo off
REM Intel Pipeline - Windows 计划任务重建脚本（需管理员权限运行）
REM 说明：生产机请先导出原任务 XML 备份；本脚本会重建任务动作并删除已废弃的旧任务。
REM 若任务使用 S4U / 指定运行账户，请在“任务计划程序”中核对登录方式后再启用。

setlocal
for %%I in ("%~dp0..") do set "PROJECT_DIR=%%~fI"
set "RUN=%PROJECT_DIR%\run.bat"
set "API_BAT=%PROJECT_DIR%\scripts\win-api.bat"
set "ALLOWED_REMOTES=LocalSubnet"

echo 项目目录: %PROJECT_DIR%
echo 运行入口: %RUN%（委托 engine.ops.job_runner；run-job.bat 为等价直接入口）
echo.

REM ── 删除已废弃的旧任务（若存在）──
for %%T in ("IntelPipeline-Fetch-00" "IntelPipeline-Filter" "IntelPipeline-NoonFetch" "IntelPipeline-NoonFilter") do (
    schtasks /delete /tn %%T /f >nul 2>&1
)

REM ── 采集 / 筛选 / 导出 ──
schtasks /create /tn "IntelPipeline-Hourly" /sc hourly /st 00:20 /tr "%RUN% hourly" /rl limited /f >nul && echo [OK] 每小时 :20 执行 hourly (fetch-filter-export)
schtasks /create /tn "IntelPipeline-Daily" /sc daily /st 01:00 /tr "%RUN% pipe" /rl limited /f >nul && echo [OK] 每天 01:00 执行 pipe (含日报与导出)

REM ── 健康检查 / 备份 / 进化 ──
schtasks /create /tn "IntelPipeline-Freshness" /sc daily /st 08:00 /tr "%RUN% freshness" /rl limited /f >nul && echo [OK] 每天 08:00 健康检查
schtasks /create /tn "IntelPipeline-Backup" /sc daily /st 02:30 /tr "%RUN% backup" /rl limited /f >nul && echo [OK] 每天 02:30 数据库备份
schtasks /create /tn "IntelPipeline-Evolve" /sc weekly /d MON /st 02:00 /tr "%RUN% evolve" /rl limited /f >nul && echo [OK] 每周一 02:00 进化分析

REM ── API 守护（开机自启 SYSTEM 免登录）──
schtasks /create /tn "IntelPipeline-API-Boot" /sc onstart /delay 0000:15 /ru SYSTEM /tr "%API_BAT%" /f >nul && echo [OK] 开机自启 API（SYSTEM，延迟 15s，日志 data\api.log） || echo [失败] 注册 API-Boot 需要管理员权限

REM ── 防火墙：仅允许约定网段访问 8900（默认 LocalSubnet；ZeroTier/其它网段请按实际调整）──
powershell -NoProfile -Command "if (Get-NetFirewallRule -DisplayName 'IntelPipeline-API-8900' -ErrorAction SilentlyContinue) { Set-NetFirewallRule -DisplayName 'IntelPipeline-API-8900' -RemoteAddress '%ALLOWED_REMOTES%' -Profile Domain,Private -Action Allow } else { New-NetFirewallRule -DisplayName 'IntelPipeline-API-8900' -Direction Inbound -Protocol TCP -LocalPort 8900 -RemoteAddress '%ALLOWED_REMOTES%' -Profile Domain,Private -Action Allow | Out-Null }" 2>nul && echo [OK] 防火墙规则已收紧到 %ALLOWED_REMOTES% (Domain,Private) || echo [跳过] 防火墙规则需要管理员权限

echo.
echo 当前 IntelPipeline 任务：
schtasks /query /fo table | findstr /i IntelPipeline
echo.
pause
