#requires -Version 5.1
<#
    三重交叉验证包装器
      A 静态层：权重 size + SHA256 + GGUF/safetensors 容器头
      B 运行层：torch/CUDA/算力等级/ComfyUI 节点表/GGUF 兼容补丁
      C 端到端：固定 seed 出图，与 baseline 做 pHash + RMS 比对，并记录性能

    用法：
      .\verify.ps1                       # 三层全跑（默认）
      .\verify.ps1 -Layer static -Quick  # 只查文件，只比字节数（秒级）
      .\verify.ps1 -MakeBaseline         # 重建基准（换机器/换驱动后做一次）
      .\verify.ps1 -NoStart              # 不自动拉起 ComfyUI
#>
param(
    [ValidateSet('all', 'static', 'runtime', 'e2e')]
    [string]$Layer = 'all',
    [switch]$Quick,
    [switch]$MakeBaseline,
    [switch]$NoStart,
    [int]$Seed = 12345
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$Here = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }

$Manifest = Get-Content -Raw -Encoding UTF8 (Join-Path $Here 'config\manifest.json') | ConvertFrom-Json
$Pkg = $Manifest.package
$ComfyPort = [int]$Pkg.comfy_port

$StampPath = Join-Path $Here 'config\install.stamp.json'
$Stamp = $null
if (Test-Path $StampPath) { try { $Stamp = Get-Content -Raw -Encoding UTF8 $StampPath | ConvertFrom-Json } catch { } }
$InstallDir = if ($Stamp.install_dir) { $Stamp.install_dir } else { $Pkg.installed_hint }
$VenvDir = if ($Stamp.venv) { $Stamp.venv } else { Join-Path $InstallDir 'venv' }
$VenvPy = Join-Path $VenvDir 'Scripts\python.exe'
$ComfyDir = if ($Stamp.comfy_dir) { $Stamp.comfy_dir } else { Join-Path $InstallDir 'ComfyUI' }
$ModelsRoot = if ($Stamp.models_root) { $Stamp.models_root } else { Join-Path $ComfyDir 'models' }

function Note($m, $c = 'Gray') { Write-Host $m -ForegroundColor $c }

if (-not (Test-Path (Join-Path $Here 'tools\verify_impl.py'))) {
    Note "[x] 缺少 tools\verify_impl.py，包不完整" Red
    exit 1
}

# ---------------------------------------------------------------- 需要时先起引擎
if ($Layer -in @('all', 'runtime', 'e2e') -and -not $NoStart) {
    # 独占测量：先清掉本包端口上的残留实例。两个 ComfyUI 同时活着会互相抢显存，
    # 让 e2e 耗时在 60~220s 之间乱跳，性能复现这一项就失去意义了。
    foreach ($p in @($ComfyPort, [int]$Pkg.gateway_port)) {
        $pids = @(netstat -ano -p TCP | Select-String ":$p\s+0\.0\.0\.0:0\s+LISTENING" |
            ForEach-Object { ($_.Line -split '\s+')[-1] } | Sort-Object -Unique)
        foreach ($pp in $pids) {
            if ($pp -match '^\d+$') {
                Note "[*] 端口 $p 上是旧实例 PID $pp，先停掉（保证独占测量）" Yellow
                & taskkill /PID $pp /T /F 2>$null | Out-Null
            }
        }
    }
    Start-Sleep -Seconds 2
    $code = & curl.exe -s -o NUL -w '%{http_code}' --noproxy '*' -m 3 "http://127.0.0.1:$ComfyPort/system_stats"
    if ($code -ne '200') {
        Note "[*] ComfyUI ($ComfyPort) 未在线，用本包 serve.ps1 拉起 ..." Cyan
        $spa = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + (Join-Path $Here 'scripts\serve.ps1') + '"'), '-Background', '-NoBrowser', '-NoCache')
        $sp = Start-Process -FilePath 'powershell.exe' -ArgumentList $spa -WindowStyle Hidden -PassThru
        [void]$sp.WaitForExit(180000)
        $deadline = (Get-Date).AddSeconds(200)
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 3
            $code = & curl.exe -s -o NUL -w '%{http_code}' --noproxy '*' -m 3 "http://127.0.0.1:$ComfyPort/system_stats"
            if ($code -eq '200') { break }
        }
        if ($code -ne '200') { Note "[!] 引擎没起来，runtime/e2e 层会判 FAIL（看 run\*.log）" Yellow }
        else { Note "[+] 引擎就绪" Green }
    }
}

# ---------------------------------------------------------------- 调实现
$ImplArgs = @(
    (Join-Path $Here 'tools\verify_impl.py'),
    '--manifest', (Join-Path $Here 'config\manifest.json'),
    '--layer', $Layer,
    '--models-root', $ModelsRoot,
    '--venv-py', $VenvPy,
    '--comfy', "http://127.0.0.1:$ComfyPort",
    '--comfy-dir', $ComfyDir,
    '--seed', "$Seed",
    '--report', (Join-Path $Here 'run\verify-report.json')
)
if ($Quick) { $ImplArgs += '--quick' }
if ($MakeBaseline) { $ImplArgs += '--make-baseline' }

& $VenvPy @ImplArgs
$rc = $LASTEXITCODE

Write-Host ''
if ($rc -eq 0) {
    Note '  三重验证全部通过，本机行为与基准一致（可复现）' Green
} else {
    Note '  验证未通过，看上面的 FAIL 行；报告：run\verify-report.json' Red
}
exit $rc
