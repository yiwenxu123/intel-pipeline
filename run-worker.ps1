# intel-pipeline 主动出站采集 Hub worker（Windows PowerShell 入口）
# 用法：
#   powershell -ExecutionPolicy Bypass -File .\run-worker.ps1 -Once
#   powershell -ExecutionPolicy Bypass -File .\run-worker.ps1            # 常驻循环拉取任务
# 可在项目根目录放 .env 配置 HUB_BASE_URL / HUB_TOKEN / HUB_WORKER_ID（不会覆盖系统已存在的同名环境变量）。
param(
    [switch]$Once,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ExtraArgs
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$EnvFile = Join-Path $Root ".env"
if (Test-Path $EnvFile) {
    Get-Content $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith("#")) { return }
        $idx = $line.IndexOf("=")
        if ($idx -lt 1) { return }
        $key = $line.Substring(0, $idx).Trim()
        $val = $line.Substring($idx + 1).Trim().Trim('"').Trim("'")
        if (-not [Environment]::GetEnvironmentVariable($key, "Process")) {
            [Environment]::SetEnvironmentVariable($key, $val, "Process")
        }
    }
}

$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = "python" }

$WorkerArgs = @("-m", "engine.hub_worker")
if ($Once) { $WorkerArgs += "--once" }
if ($ExtraArgs) { $WorkerArgs += $ExtraArgs }

& $Python @WorkerArgs
exit $LASTEXITCODE
