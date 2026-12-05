# FLUX.1-dev Q6_K / Chroma1-HD Q6_K · 本地图像模型服务管理脚本
# 由 DSH 本地模型开关(dsh-local-model-toggle)调用，也可直接运行：
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\serve.ps1 -Background -NoBrowser
#
# 本脚本从 config\manifest.json + config\install.stamp.json 读取全部路径与端口，
# 不写死任何绝对路径，换机器/换盘只要重跑 install.ps1 即可。
[CmdletBinding()]
param(
    [int]$Port = 0,
    [int]$Context = 32768,
    [int]$Reserve = 4096,
    [int]$HostMiB = 2048,
    [int]$Sessions = 2,
    [switch]$Background,
    [switch]$Foreground,
    [switch]$Status,
    [switch]$Stop,
    [switch]$NoBrowser,
    [switch]$NoCache
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }

$Here    = Split-Path -Parent $PSScriptRoot
$RunDir  = Join-Path $Here 'run'
$GwPid   = Join-Path $RunDir 'gateway.pid'
$CfyPid  = Join-Path $RunDir 'comfy.pid'
$LogOut  = Join-Path $RunDir 'gateway.out.log'
$LogErr  = Join-Path $RunDir 'gateway.err.log'
$CfyOut  = Join-Path $RunDir 'comfy.out.log'
$CfyErr  = Join-Path $RunDir 'comfy.err.log'
$KeyFile = Join-Path $Here 'api-key.txt'
$OutDir  = Join-Path $Here 'outputs'
$Gateway = Join-Path $Here 'gateway.py'

# ---------------------------------------------------------------- 读包配置
$ManifestPath = Join-Path $Here 'config\manifest.json'
$StampPath    = Join-Path $Here 'config\install.stamp.json'
if (-not (Test-Path $ManifestPath)) { Write-Host "[x] 缺少 config\manifest.json" -ForegroundColor Red; exit 1 }
$Manifest = Get-Content -Raw -Encoding UTF8 $ManifestPath | ConvertFrom-Json
$Pkg = $Manifest.package

$Stamp = $null
if (Test-Path $StampPath) { try { $Stamp = Get-Content -Raw -Encoding UTF8 $StampPath | ConvertFrom-Json } catch { $Stamp = $null } }

$InstallDir = if ($Stamp -and $Stamp.install_dir) { $Stamp.install_dir } else { $Pkg.installed_hint }
$ComfyDir   = if ($Stamp -and $Stamp.comfy_dir) { $Stamp.comfy_dir } else { Join-Path $InstallDir 'ComfyUI' }
$VenvDir    = if ($Stamp -and $Stamp.venv) { $Stamp.venv } else { Join-Path $InstallDir 'venv' }
$Python     = Join-Path $VenvDir 'Scripts\python.exe'
$ComfyPort  = [int]$Pkg.comfy_port
$ModelId    = $Pkg.model_id
$PkgName    = $Pkg.name

if ($Port -le 0) { $Port = [int]$Pkg.gateway_port }

if (-not (Test-Path $RunDir)) { New-Item -ItemType Directory -Force -Path $RunDir | Out-Null }
if (-not (Test-Path $OutDir)) { New-Item -ItemType Directory -Force -Path $OutDir | Out-Null }

$ApiKey = ''
if (Test-Path $KeyFile) {
    try { $ApiKey = ((Get-Content $KeyFile -Raw -Encoding UTF8) -replace "`r?`n", '').Trim() } catch { $ApiKey = '' }
}

function Info($m) { Write-Host "[*] $m" -ForegroundColor Cyan }
function Ok  ($m) { Write-Host "[+] $m" -ForegroundColor Green }
function Warn($m) { Write-Host "[!] $m" -ForegroundColor Yellow }
function Die ($m) { Write-Host "[x] $m" -ForegroundColor Red; exit 1 }

function Invoke-Native([string]$Exe, [string[]]$NativeArgs) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = (& $Exe @NativeArgs 2>&1 | Out-String)
        $code = $LASTEXITCODE
        if ($null -eq $code) { $code = 0 }
        [pscustomobject]@{ Code = $code; Out = "$out" }
    } finally { $ErrorActionPreference = $prev }
}

function Get-PortPid([int]$p) {
    $r = Invoke-Native 'netstat.exe' @('-ano', '-p', 'TCP')
    foreach ($line in ($r.Out -split "`r?`n")) {
        if ($line -match 'LISTENING' -and $line -match ":$p\s") {
            $cols = ($line -split '\s+') | Where-Object { $_ }
            return ($cols[-1]).Trim()
        }
    }
    return ''
}

function Get-Health([int]$p) {
    $r = Invoke-Native 'curl.exe' @('-s', '--noproxy', '*', '-o', 'NUL', '-w', '%{http_code}', '-m', '8', "http://127.0.0.1:$p/health")
    return ("$($r.Out)").Trim()
}

function Get-ComfyHealth {
    $r = Invoke-Native 'curl.exe' @('-s', '--noproxy', '*', '-o', 'NUL', '-w', '%{http_code}', '-m', '8', "http://127.0.0.1:$ComfyPort/system_stats")
    return ("$($r.Out)").Trim()
}

function Test-PortFree([int]$p) { return ((Get-PortPid $p) -eq '') }

function Kill-Pid([string]$Id) {
    if (-not ($Id -match '^\d+$')) { return $false }
    $r = Invoke-Native 'taskkill.exe' @('/PID', $Id, '/T', '/F')
    if ($r.Code -eq 0) { return $true }
    try { Stop-Process -Id ([int]$Id) -Force -ErrorAction Stop; return $true } catch { return $false }
}

function Show-Status {
    $h  = Get-Health $Port
    $ch = Get-ComfyHealth
    $gp = Get-PortPid $Port
    $cp = Get-PortPid $ComfyPort
    Write-Host ''
    Write-Host ("  {0} · 本地图像服务状态" -f $PkgName) -ForegroundColor White
    Write-Host '  --------------------------------------------'
    if ($h -eq '200') {
        Write-Host '  Gateway   : 运行中' -ForegroundColor Green
        Write-Host "  地址      : http://127.0.0.1:$Port/v1"
        Write-Host "  模型      : $ModelId"
        if ($ApiKey) { Write-Host ("  API Key   : " + $ApiKey.Substring(0, [Math]::Min(8, $ApiKey.Length)) + '...') }
        else { Write-Host '  API Key   : 未设置（仅回环访问）' }
        if ($gp) { Write-Host "  Gateway PID: $gp" }
    } else {
        Write-Host "  Gateway   : 未运行（/health 返回 $h）" -ForegroundColor DarkGray
    }
    if ($ch -eq '200') {
        Write-Host '  ComfyUI   : 运行中' -ForegroundColor Green
        Write-Host "  地址      : http://127.0.0.1:$ComfyPort"
        if ($cp) { Write-Host "  ComfyUI PID: $cp" }
    } else {
        Write-Host "  ComfyUI   : 未运行（/system_stats 返回 $ch）" -ForegroundColor DarkGray
    }
    if (Test-Path $LogErr) {
        $tail = @(Get-Content $LogErr -Tail 1 -Encoding UTF8 -ErrorAction SilentlyContinue)
        if ($tail.Count -gt 0 -and "$($tail[0])".Trim()) { Write-Host ("  日志末行  : " + "$($tail[0])".Trim()) -ForegroundColor DarkGray }
    }
    Write-Host ''
}

function Stop-All {
    $stopped = @()
    $gp = Get-PortPid $Port
    if ($gp) { if (Kill-Pid $gp) { $stopped += "gateway:$gp" } }
    if (Test-Path $GwPid) {
        $p = (Get-Content $GwPid -Raw).Trim()
        if ($p -match '^\d+$') { if (Kill-Pid $p) { $stopped += "gateway-pid:$p" } }
        Remove-Item $GwPid -Force -ErrorAction SilentlyContinue
    }
    $cp = Get-PortPid $ComfyPort
    if ($cp) { if (Kill-Pid $cp) { $stopped += "comfy:$cp" } }
    if (Test-Path $CfyPid) {
        $p = (Get-Content $CfyPid -Raw).Trim()
        if ($p -match '^\d+$') { if (Kill-Pid $p) { $stopped += "comfy-pid:$p" } }
        Remove-Item $CfyPid -Force -ErrorAction SilentlyContinue
    }
    if ($stopped.Count -gt 0) { Ok ("已停止: " + ($stopped -join ', ')) } else { Warn '没有发现运行中的进程' }
}

function Start-Comfy {
    if ((Get-ComfyHealth) -eq '200') { Ok "ComfyUI 已在 $ComfyPort 运行"; return $true }
    if (-not (Test-Path $Python)) { Die "找不到 Python: $Python（先跑 install.ps1）" }
    if (-not (Test-Path (Join-Path $ComfyDir 'main.py'))) { Die "找不到 ComfyUI: $ComfyDir\main.py（先跑 install.ps1）" }
    if (-not (Test-PortFree $ComfyPort)) { Die "端口 $ComfyPort 被别的程序占用，先 -Status 看看是谁" }

    Info "拉起 ComfyUI（$ComfyDir）"
    $env:HF_ENDPOINT = 'https://hf-mirror.com'
    $cargs = @(
        ('"' + (Join-Path $ComfyDir 'main.py') + '"'),
        '--listen', '127.0.0.1',
        '--port', "$ComfyPort",
        '--reserve-vram', '0.6',
        '--preview-method', 'auto',
        '--disable-auto-launch'
    )
    # 验证场景下禁用节点结果缓存，保证每次都真实采样（否则同 seed 直接命中缓存，耗时失真）
    if ($NoCache) { $cargs += @('--cache-none') }
    $p = Start-Process -FilePath $Python -ArgumentList $cargs -WorkingDirectory $ComfyDir `
        -RedirectStandardOutput $CfyOut -RedirectStandardError $CfyErr `
        -WindowStyle Hidden -PassThru
    Set-Content -Path $CfyPid -Value $p.Id -Encoding ASCII

    $deadline = (Get-Date).AddSeconds(180)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 800
        if ((Get-ComfyHealth) -eq '200') { Ok "ComfyUI 就绪 (PID $($p.Id))"; return $true }
        if ($p.HasExited) {
            $err = ''
            if (Test-Path $CfyErr) { $err = (Get-Content $CfyErr -Tail 20 -Encoding UTF8) -join "`n" }
            Die "ComfyUI 启动失败（exit $($p.ExitCode)）`n$err"
        }
    }
    Warn "ComfyUI 180 秒内未就绪，继续拉起 gateway（出图时会再等）"
    return $false
}

function Start-Gateway {
    if ((Get-Health $Port) -eq '200') { Ok "Gateway 已在 $Port 运行"; return $true }
    if (-not (Test-PortFree $Port)) { Die "端口 $Port 被占用但 /health 不通，先 stop 再启动" }

    Info "拉起 OpenAI 兼容网关（$Port -> ComfyUI $ComfyPort）"
    $gargs = @(
        ('"' + $Gateway + '"'),
        '--host', '127.0.0.1',
        '--port', "$Port",
        '--comfy', "http://127.0.0.1:$ComfyPort",
        '--outdir', $OutDir,
        '--comfy-dir', $ComfyDir,
        '--comfy-python', $Python,
        '--reserve-vram', '0.6',
        '--default-model', $ModelId
    )
    if ($ApiKey) { $gargs += @('--api-key', $ApiKey) }
    $p = Start-Process -FilePath $Python -ArgumentList $gargs -WorkingDirectory $Here `
        -RedirectStandardOutput $LogOut -RedirectStandardError $LogErr `
        -WindowStyle Hidden -PassThru
    Set-Content -Path $GwPid -Value $p.Id -Encoding ASCII

    $deadline = (Get-Date).AddSeconds(150)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        if ((Get-Health $Port) -eq '200') { Ok "Gateway 就绪 (PID $($p.Id))"; return $true }
        if ($p.HasExited) {
            $err = ''
            if (Test-Path $LogErr) { $err = (Get-Content $LogErr -Tail 20 -Encoding UTF8) -join "`n" }
            Die "Gateway 启动失败（exit $($p.ExitCode)）`n$err"
        }
    }
    Die "Gateway 150 秒内未就绪，看 $LogErr"
}

# ---------------------------------------------------------------- 主流程
if ($Stop)   { Stop-All; exit 0 }
if ($Status) { Show-Status; exit 0 }

Info "$PkgName"
Start-Comfy | Out-Null
Start-Gateway | Out-Null
Show-Status

if (-not $NoBrowser) {
    try { Start-Process "http://127.0.0.1:$ComfyPort" | Out-Null } catch { }
}
Write-Host "  ComfyUI 网页: http://127.0.0.1:$ComfyPort" -ForegroundColor DarkGray
Write-Host "  在 DSH 里选 $ModelId 直接说画什么即可。" -ForegroundColor DarkGray
Write-Host ''
