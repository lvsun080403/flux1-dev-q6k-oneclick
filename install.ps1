#requires -Version 5.1
<#
    一键部署包 · 主安装器
    目标：在一台干净的 Windows 机器上，从零复现出与本包 baseline 完全一致的推理环境。

    幂等：任何一步都可以重复执行，已完成的步骤会 SKIP。
    可复现：所有权重都按 manifest.json 里的 size + sha256 强校验；torch 版本锁定；GGUF 补丁幂等。

    用法：
      .\install.ps1                                  # 默认路径
      .\install.ps1 -InstallDir D:\AI\X -LinkFrom D:\现有模型目录   # 复用本机已有权重（硬链，零拷贝）
      .\install.ps1 -ReuseVenv D:\AI\venv            # 复用已有 venv（跳过 torch 安装）
      .\install.ps1 -SkipModels                      # 只装引擎
#>
param(
    [string]$InstallDir = '',
    [string]$PythonExe = '',
    [string]$ReuseVenv = '',
    [string]$LinkFrom = '',
    [string]$TorchMirror = 'https://mirrors.aliyun.com/pytorch-wheels/cu130',
    [string]$PipIndex = 'https://pypi.tuna.tsinghua.edu.cn/simple',
    [int]$Jobs = 12,
    [switch]$SkipModels,
    [switch]$SkipComfy,
    [switch]$NoSmoke
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { chcp 65001 | Out-Null } catch { }
try { $OutputEncoding = [Text.Encoding]::UTF8 } catch { }
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$Here = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
$LogFile = Join-Path $Here 'run\install.log'
New-Item -ItemType Directory -Force -Path (Join-Path $Here 'run') | Out-Null

function Log([string]$msg, [string]$level = 'INFO') {
    $line = "[{0}] [{1}] {2}" -f (Get-Date -Format 'HH:mm:ss'), $level, $msg
    switch ($level) {
        'OK'   { Write-Host $line -ForegroundColor Green }
        'WARN' { Write-Host $line -ForegroundColor Yellow }
        'ERR'  { Write-Host $line -ForegroundColor Red }
        default { Write-Host $line }
    }
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
}
function Step([int]$n, [int]$total, [string]$title) {
    Log ('-' * 62)
    Log ("[{0}/{1}] {2}" -f $n, $total, $title) 
}
function Fail([string]$msg, [string]$fix = '') {
    Log $msg 'ERR'
    if ($fix) { Log "修复建议: $fix" 'WARN' }
    Log '安装中止。日志：' + $LogFile 'ERR'
    exit 1
}
function Have([string]$cmd) { return [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }

function Fetch([string]$url, [string]$out, [string]$label = '') {
    if (Test-Path $out) {
        $sz = (Get-Item $out).Length
        if ($sz -gt 0) { Log ("   已存在，跳过下载: {0} ({1:N1} MB)" -f (Split-Path -Leaf $out), ($sz / 1MB)); return }
    }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $out) | Out-Null
    $tmp = "$out.tmp"
    if (Test-Path $tmp) { Remove-Item $tmp -Force }
    if ($label) { Log "   下载 $label" }
    Log "   $url"
    $curlArgs = @('-s', '-S', '-L', '--fail', '--retry', '3', '--retry-delay', '2', '-m', '3600', '-o', $tmp, $url)
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $null = & curl.exe @curlArgs 2>&1 } finally { $ErrorActionPreference = $prevEap }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $tmp)) {
        # 尝试 + 号转义（部分镜像需要 %2B）
        $u2 = $url -replace '\+', '%2B'
        if ($u2 -ne $url) {
            Log "   重试（+ 转义）" 'WARN'
            $prevEap2 = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            try { $null = & curl.exe -s -S -L --fail --retry 2 -m 3600 -o $tmp $u2 2>&1 } finally { $ErrorActionPreference = $prevEap2 }
        }
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $tmp)) { Remove-Item $tmp -Force -ErrorAction SilentlyContinue; throw "下载失败: $url" }
    Move-Item -Force $tmp $out
}

# ---------------------------------------------------------------- 0. 清单
$ManifestPath = Join-Path $Here 'config\manifest.json'
if (-not (Test-Path $ManifestPath)) { Fail "缺少 config\manifest.json，包不完整" }
$Manifest = Get-Content -Raw -Encoding UTF8 $ManifestPath | ConvertFrom-Json
$Pkg = $Manifest.package
$Req = $Manifest.requirements

Log '=============================================================='
Log ("  一键部署包：{0}" -f $Pkg.name)
Log ("  包目录：{0}" -f $Here)
Log '=============================================================='

foreach ($f in @('gateway.py', 'scripts\serve.ps1', 'tools\download.py')) {
    if (-not (Test-Path (Join-Path $Here $f))) { Fail "包不完整，缺少 $f（请重新解压整个文件夹）" }
}
if (-not $InstallDir) { $InstallDir = $Pkg.installed_hint }
$ComfyDir = Join-Path $InstallDir 'ComfyUI'
$ModelsRoot = Join-Path $ComfyDir 'models'
$CacheDir = Join-Path $env:LOCALAPPDATA ('DshBundles\' + $Pkg.slug)
if (-not (Test-Path $CacheDir)) { New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null }
Log ("   缓存目录: " + $CacheDir)

# ---------------------------------------------------------------- 1. 环境
Step 1 9 '环境检查'
if (-not ($env:OS -eq 'Windows_NT')) { Fail '本包只支持 Windows' }
Log ("   OS: {0} ({1})" -f (Get-CimInstance Win32_OperatingSystem).Caption, $env:PROCESSOR_ARCHITECTURE)

$gpu = $null
if (Have 'nvidia-smi') {
    $q = & nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>$null
    if ($q) { $gpu = ($q | Select-Object -First 1).Trim(); Log "   GPU: $gpu" }
}
if (-not $gpu) { Fail '未检测到 NVIDIA GPU（nvidia-smi 不可用）' '装好显卡驱动后重试；本包依赖 CUDA' }

$needBytes = 12GB
if (-not $SkipModels) { $needBytes = ($Manifest.files | Measure-Object -Property size -Sum).Sum + 12GB }
$drive = (Get-Item $InstallDir -ErrorAction SilentlyContinue)
$root = if ($drive) { $drive.PSDrive.Name + ':' } else { (Split-Path -Qualifier $InstallDir) }
if (-not $root) { $root = 'D:' }
$free = (Get-PSDrive ($root.TrimEnd(':')) -ErrorAction SilentlyContinue).Free
if ($free) {
    Log ("   目标盘 {0} 可用 {1:N1} GB，预计需要 {2:N1} GB" -f $root, ($free / 1GB), ($needBytes / 1GB))
    if ($free -lt $needBytes) { Fail '磁盘空间不足' '换一个盘：-InstallDir E:\AI\...' }
}
Log ("   PyTorch 目标: {0} / CUDA {1}" -f $Req.torch, $Req.cuda_build)

# ---------------------------------------------------------------- 2. Python
Step 2 9 '定位 Python'
function Test-Py([string]$exe) {
    if (-not $exe) { return $null }
    if (-not (Test-Path $exe)) {
        $c = Get-Command $exe -ErrorAction SilentlyContinue
        if (-not $c) { return $null }
        $exe = $c.Source
    }
    if ($exe -notmatch '\.(exe|bat|cmd)$') { return $null }
    try {
        $v = & $exe -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $v) { return [pscustomobject]@{ Path = $exe; Version = $v.Trim() } }
    } catch { }
    return $null
}
$py = $null
$dshPy  = Join-Path $env:USERPROFILE '.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'
$dshPy2 = Join-Path $env:LOCALAPPDATA 'Programs\DeepSeek Harness\resources\runtime\primary-runtime\dependencies\python\python.exe'
$sysPys = @(Get-ChildItem (Join-Path $env:LOCALAPPDATA 'Programs\Python') -Filter 'python.exe' -Recurse -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -match '\\Python3\d\\python\.exe$' } | ForEach-Object { $_.FullName })
$cands = @($PythonExe, $env:COMFY_PYTHON, $dshPy, $dshPy2) + $sysPys + @('py -3.12')
foreach ($cand in $cands) {
    if (-not $cand) { continue }
    if ($cand -like 'py *') {
        $parts = $cand.Split(' ')
        if (Have 'py') {
            try {
                $real = & py @($parts[1..($parts.Length - 1)]) -c "import sys;print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $real) { $py = Test-Py $real.Trim() }
            } catch { }
        }
        continue
    }
    $py = Test-Py $cand
    if ($py) { break }
}
if (-not $py) {
    foreach ($w in @('python', 'python3')) {
        $py = Test-Py $w
        if ($py) { break }
    }
}
if (-not $py) { Fail '找不到 Python 3.10-3.13' '安装 Python 3.12 x64（勾选 Add to PATH），或用 -PythonExe 指定' }
if ($py.Version -notmatch '^3\.(1[0-3])$') { Fail ("Python 版本 {0} 不受支持（需要 3.10-3.13，推荐 3.12）" -f $py.Version) }
Log ("   使用 Python {0}: {1}" -f $py.Version, $py.Path)

# ---------------------------------------------------------------- 3. ComfyUI
Step 3 9 '获取 ComfyUI 源码'
if (-not $SkipComfy) {
    if (Test-Path (Join-Path $ComfyDir 'main.py')) {
        Log "   ComfyUI 已存在，跳过"
    } else {
        $zip = Join-Path $CacheDir 'ComfyUI-master.zip'
        $cands = @(
            'https://github.com/comfyanonymous/ComfyUI/archive/refs/heads/master.zip',
            'https://codeload.github.com/comfyanonymous/ComfyUI/zip/refs/heads/master',
            'https://gitee.com/mirrors/ComfyUI/repository/archive/master.zip',
            'https://ghproxy.net/https://github.com/comfyanonymous/ComfyUI/archive/refs/heads/master.zip',
            'https://ghfast.top/https://github.com/comfyanonymous/ComfyUI/archive/refs/heads/master.zip'
        )
        $got = $false
        foreach ($u in $cands) {
            try { Fetch $u $zip 'ComfyUI master.zip'; $got = $true; break } catch { Log "   镜像失败，换下一个" 'WARN'; Remove-Item $zip -Force -ErrorAction SilentlyContinue }
        }
        if (-not $got) { Fail 'ComfyUI 源码下载失败' '手动下载 https://github.com/comfyanonymous/ComfyUI 解压到 ' + $ComfyDir }
        New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
        $tmpEx = Join-Path $CacheDir 'ex'
        Remove-Item $tmpEx -Recurse -Force -ErrorAction SilentlyContinue
        Log '   解压 ...'
        & tar.exe -xf $zip -C $CacheDir
        if ($LASTEXITCODE -ne 0) { Expand-Archive -Path $zip -DestinationPath $CacheDir -Force }
        $src = Get-ChildItem $CacheDir -Directory | Where-Object { $_.Name -like 'ComfyUI-*' } | Select-Object -First 1
        if (-not $src) { Fail '解压后找不到 ComfyUI-* 目录' }
        if (Test-Path $ComfyDir) { Remove-Item $ComfyDir -Recurse -Force }
        Move-Item $src.FullName $ComfyDir
    }
} else {
    Log '   -SkipComfy，跳过'
}
$ComfyVer = 'unknown'
if (Test-Path (Join-Path $ComfyDir 'comfyui_version.py')) {
    $m = Select-String -Path (Join-Path $ComfyDir 'comfyui_version.py') -Pattern '__version__\s*=\s*"([^"]+)"'
    if ($m) { $ComfyVer = $m.Matches[0].Groups[1].Value }
}
Log "   ComfyUI 版本: $ComfyVer"

# ---------------------------------------------------------------- 4. venv
Step 4 9 '准备虚拟环境'
$VenvDir = if ($ReuseVenv) { $ReuseVenv } else { Join-Path $InstallDir 'venv' }
$VenvPy = Join-Path $VenvDir 'Scripts\python.exe'
if ($ReuseVenv) {
    if (-not (Test-Path $VenvPy)) { Fail "指定的 venv 无效: $ReuseVenv" }
    Log "   复用 venv: $VenvDir"
} elseif (Test-Path $VenvPy) {
    Log "   venv 已存在: $VenvDir"
} else {
    Log "   创建 venv: $VenvDir"
    & $py.Path -m venv $VenvDir
    if (-not (Test-Path $VenvPy)) { Fail 'venv 创建失败' }
}
& $VenvPy -m pip install --upgrade pip -i $PipIndex -q 2>&1 | Out-Null
Log ('   pip ' + (& $VenvPy -m pip --version))

# ---------------------------------------------------------------- 5. torch
Step 5 9 '安装 PyTorch (cu130)'
$TorchOk = $false
$verNow = & $VenvPy -c "import torch;print(torch.__version__)" 2>$null
if ($LASTEXITCODE -eq 0 -and $verNow -and $verNow.Trim() -eq $Req.torch) {
    $TorchOk = $true
    Log "   已安装 $($verNow.Trim())，跳过"
} else {
    if ($verNow) { Log "   现有 torch $($verNow.Trim()) 与目标 $($Req.torch) 不符，重装" 'WARN' }
    $cp = 'cp' + ($py.Version -replace '\.', '')
    $tw = "torch-$($Req.torch)-$cp-$cp-win_amd64.whl"
    $vw = "torchvision-$($Req.torchvision)-$cp-$cp-win_amd64.whl"
    $twPath = Join-Path $CacheDir $tw
    $vwPath = Join-Path $CacheDir $vw
    try { Fetch "$TorchMirror/$tw" $twPath 'torch wheel (~1.8 GB)' }
    catch { Fail "torch wheel 下载失败（$TorchMirror）" '换镜像：-TorchMirror https://mirrors.aliyun.com/pytorch-wheels/cu130；或手动下 wheel 放进 cache 目录' }
    try { Fetch "$TorchMirror/$vw" $vwPath 'torchvision wheel' }
    catch { Fail "torchvision wheel 下载失败（$TorchMirror）" '同上' }
    Log '   pip install ...（无依赖解析，依赖随后统一装）'
    & $VenvPy -m pip install --force-reinstall --no-deps $twPath $vwPath -i $PipIndex
    if ($LASTEXITCODE -ne 0) { Fail 'torch 安装失败' }
    $verNow = & $VenvPy -c "import torch;print(torch.__version__, torch.version.cuda, torch.cuda.is_available())"
    Log "   $verNow"
    if ($verNow -notmatch [regex]::Escape($Req.torch)) { Fail 'torch 安装后版本不符' }
    $TorchOk = $true
}
# 清理 pip 残留（--force-reinstall 会留下 ~orch 之类的备份目录，占空间且干扰 import）
Get-ChildItem (Join-Path $VenvDir 'Lib\site-packages') -Filter '~*' -Directory -ErrorAction SilentlyContinue |
    ForEach-Object { Remove-Item $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }

# ---------------------------------------------------------------- 6. 依赖
Step 6 9 '安装 ComfyUI 运行时依赖'
$reqMin = Join-Path $CacheDir 'requirements-min.txt'
@'
torchsde==0.2.6
numpy>=1.25.0
einops
transformers>=4.50.3
tokenizers>=0.13.3
sentencepiece
safetensors>=0.4.2
aiohttp>=3.11.8
yarl>=1.18.0
pyyaml
Pillow>=10.1.0
scipy
tqdm
psutil
alembic
SQLAlchemy>=2.0.0
filelock
av>=17.1.0
requests
simpleeval>=1.0.0
blake3
kornia>=0.7.1
spandrel
pydantic~=2.0
pydantic-settings~=2.0
PyOpenGL>=3.1.8
comfy-aimdo==0.6.0
comfy-kitchen==0.2.42
gguf>=0.13.0
protobuf
'@ | Set-Content -Path $reqMin -Encoding ASCII
Log '   pip install -r requirements-min.txt'
& $VenvPy -m pip install -r $reqMin -i $PipIndex -q
if ($LASTEXITCODE -ne 0) {
    Log '   批量安装失败，逐个重试以定位问题包' 'WARN'
    & $VenvPy -m pip install -r $reqMin -i $PipIndex --no-cache-dir
    if ($LASTEXITCODE -ne 0) { Fail 'ComfyUI 依赖安装失败' '把 run\install.log 里的 ERROR 行发出来' }
}
Log '   依赖就绪'

# ---------------------------------------------------------------- 7. ComfyUI-GGUF
Step 7 9 '安装 ComfyUI-GGUF 并打兼容补丁'
$GgufDir = Join-Path $ComfyDir 'custom_nodes\ComfyUI-GGUF'
if (-not (Test-Path (Join-Path $GgufDir 'nodes.py'))) {
    $zip = Join-Path $CacheDir 'ComfyUI-GGUF-main.zip'
    $cands = @(
        'https://github.com/city96/ComfyUI-GGUF/archive/refs/heads/main.zip',
        'https://codeload.github.com/city96/ComfyUI-GGUF/zip/refs/heads/main',
        'https://ghproxy.net/https://github.com/city96/ComfyUI-GGUF/archive/refs/heads/main.zip',
        'https://ghfast.top/https://github.com/city96/ComfyUI-GGUF/archive/refs/heads/main.zip'
    )
    $got = $false
    foreach ($u in $cands) {
        try { Fetch $u $zip 'ComfyUI-GGUF main.zip'; $got = $true; break } catch { Log '   镜像失败，换下一个' 'WARN'; Remove-Item $zip -Force -ErrorAction SilentlyContinue }
    }
    if (-not $got) { Fail 'ComfyUI-GGUF 下载失败' }
    $ex = Join-Path $CacheDir 'ggufex'
    Remove-Item $ex -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $ex | Out-Null
    & tar.exe -xf $zip -C $ex
    $src = Get-ChildItem $ex -Directory | Select-Object -First 1
    if (Test-Path $GgufDir) { Remove-Item $GgufDir -Recurse -Force }
    Move-Item $src.FullName $GgufDir
}
$nodesPy = Join-Path $GgufDir 'nodes.py'
$src7 = [System.IO.File]::ReadAllText($nodesPy, [System.Text.Encoding]::UTF8)
if ($src7 -match '# \[bundle-patch\]') {
    Log '   补丁已存在，跳过'
} else {
    $old = 'super().unpatch_model(device_to=device_to, unpatch_weights=unpatch_weights)'
    $new = "super().unpatch_model(device_to=None, unpatch_weights=unpatch_weights)  # [bundle-patch] aimdo DynamicVRAM 下对 GGUF 自定义 tensor 调 .to() 会 0xC0000005"
    if ($src7.Contains($old)) {
        $src7 = $src7.Replace($old, $new)
        [System.IO.File]::WriteAllText($nodesPy, $src7, (New-Object System.Text.UTF8Encoding($false)))
        Log '   已打补丁：unpatch_model(device_to=None)'
    } else {
        Log '   未找到目标语句（上游已改？）—— 继续，若出图崩溃再回看本条' 'WARN'
    }
}

# ---------------------------------------------------------------- 8. 权重
Step 8 9 '下载并校验模型权重'
if ($SkipModels) {
    Log '   -SkipModels，跳过'
} else {
    $dlArgs = @((Join-Path $Here 'tools\download.py'), '--manifest', $ManifestPath, '--root', $ModelsRoot, '--threads', $Jobs)
    if ($LinkFrom) { $dlArgs += @('--link-from', $LinkFrom) }
    & $VenvPy @dlArgs
    if ($LASTEXITCODE -ne 0) { Fail '权重下载/校验失败' '重跑本脚本可续传；或用 -LinkFrom 指向已有缓存目录' }
}

# ---------------------------------------------------------------- 9. 收尾
Step 9 9 '生成本机配置'
$KeyFile = Join-Path $Here 'api-key.txt'
if (-not (Test-Path $KeyFile)) {
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $hex = ($bytes | ForEach-Object { $_.ToString('x2') }) -join ''
    Set-Content -Path $KeyFile -Value ("sk-" + $Pkg.slug + "-" + $hex) -Encoding ASCII -NoNewline
    Log '   已生成 api-key.txt'
} else {
    Log '   api-key.txt 已存在，保留'
}

$stamp = [ordered]@{
    package      = $Pkg.name
    slug         = $Pkg.slug
    installed_at = (Get-Date).ToString('o')
    install_dir  = $InstallDir
    comfy_dir    = $ComfyDir
    models_root  = $ModelsRoot
    venv         = $VenvDir
    python       = $py.Version
    torch        = $Req.torch
    comfyui      = $ComfyVer
    gguf_patch   = (Select-String -Path $nodesPy -Pattern '# \[bundle-patch\]' -Quiet)
    host         = $env:COMPUTERNAME
    gpu          = $gpu
    models       = @()
}
if (-not $SkipModels) {
    foreach ($spec in $Manifest.files) {
        $p = Join-Path $ModelsRoot (Join-Path $spec.dir $spec.name)
        $okFile = (Test-Path $p) -and ((Get-Item $p).Length -eq [int64]$spec.size)
        $stamp.models += [ordered]@{ name = $spec.name; size = [int64]$spec.size; sha256 = $spec.sha256; present = $okFile }
    }
}
$stamp | ConvertTo-Json -Depth 5 | Set-Content -Path (Join-Path $Here 'config\install.stamp.json') -Encoding UTF8

Log ('   安装目录: ' + $InstallDir)
Log ('   venv: ' + $VenvDir)
Log ('   模型目录: ' + $ModelsRoot)

if (-not $NoSmoke) {
    Log '   冒烟测试：启动 ComfyUI 并检查节点 ...'
    $cp = if ($Pkg.comfy_port) { [int]$Pkg.comfy_port } else { 8188 }
    $smokeLog = Join-Path $Here 'run\smoke.log'
    $env:HF_ENDPOINT = 'https://hf-mirror.com'
    $proc = Start-Process -FilePath $VenvPy -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $smokeLog -RedirectStandardError (Join-Path $Here 'run\smoke.err.log') `
        -ArgumentList @('"' + (Join-Path $ComfyDir 'main.py') + '"', '--listen', '127.0.0.1', '--port', "$cp", '--reserve-vram', '0.6', '--disable-auto-launch') `
        -WorkingDirectory $ComfyDir
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 3
        if ($proc.HasExited) { break }
        $code = & curl.exe -s -o NUL -w '%{http_code}' --noproxy '*' -m 3 "http://127.0.0.1:$cp/system_stats"
        if ($code -eq '200') { $ready = $true; break }
    }
    if ($ready) {
        $oi = & curl.exe -s --noproxy '*' -m 30 "http://127.0.0.1:$cp/object_info"
        $hasGguf = $oi -match '"UnetLoaderGGUF"'
        $cnt = ([regex]::Matches($oi, '"class_type"|"input"')).Count
        Log ("   ComfyUI 就绪 @{0}；UnetLoaderGGUF={1}" -f $cp, $hasGguf)
        if (-not $hasGguf) { Log '   GGUF 节点缺失，检查 custom_nodes\ComfyUI-GGUF' 'WARN' }
        $stamp.gguf_node = [bool]$hasGguf
        $stamp | ConvertTo-Json -Depth 5 | Set-Content -Path (Join-Path $Here 'config\install.stamp.json') -Encoding UTF8
    } else {
        Log '   ComfyUI 未能就绪，看 run\smoke.log' 'WARN'
    }
    if (-not $proc.HasExited) { & taskkill.exe /PID $proc.Id /T /F 2>&1 | Out-Null }
}

Log '=============================================================='
Log '  安装完成' 'OK'
Log '=============================================================='
Log ''
Log '下一步：'
Log ('  1) 启动服务:   ' + $Here + '\start.bat')
Log ('  2) 三重验证:   powershell -ExecutionPolicy Bypass -File "' + $Here + '\verify.ps1"')
Log ('  3) 接进 DSH:   见 docs\说明.md 第 4 节')
Log ''
Log ('日志: ' + $LogFile)
exit 0
