# FLUX.1-dev Q6_K 一键部署包

> 目标机实测：Windows 11 / RTX 5070 Ti Laptop 12 GB / 24 线程 / 32 GB RAM / SSD
> 包内不含权重（22 GB 级），安装时按 SHA256 从 ModelScope 拉取，也可从本机已有缓存硬链。

---

## 1. 包里有什么

```
FLUX.1-dev Q6_K一键部署\
├── 一键安装.bat           双击即装（= install.ps1）
├── install.ps1            主安装器，9 步，幂等可重跑
├── verify.ps1             三重交叉验证（A 静态 / B 运行 / C 端到端）
├── verify.bat
├── start.bat / stop.bat / status.bat
├── gateway.py             OpenAI 兼容网关（把出图包成 /v1/chat/completions）
├── scripts\serve.ps1      DSH 本地模型插件约定的启动器（-Background -Port -Stop -Status）
├── tools\download.py      多线程 Range 下载 + SHA256 强校验
├── tools\verify_impl.py   三重验证实现
├── config\manifest.json   权重清单（URL / 字节数 / SHA256 / 落点）
├── config\install.stamp.json   安装后生成，记录本机实际路径与版本
├── baseline\              基准图 + baseline.json（pHash/耗时），验证 C 层靠它
├── run\                   日志、pid、验证报告
├── cache\                 下载的 wheel / zip 缓存（可删）
└── outputs\               出图落盘目录
```

装完后的实际布局（`$InstallDir` 默认 `D:\AI\FLUX.1-dev-Q6K`）：

```
D:\AI\FLUX.1-dev-Q6K\
├── ComfyUI\               引擎源码 + custom_nodes\ComfyUI-GGUF（已打补丁）
├── venv\                  Python 3.12 + torch 2.9.1+cu130
```

---

## 2. 前提

| 项 | 要求 | 说明 |
|---|---|---|
| 系统 | Windows 10/11 x64 | 脚本用 PowerShell 5.1 + curl.exe + tar.exe，都是系统自带 |
| 显卡 | NVIDIA，显存 ≥ 8 GB | Q6_K 是 9.18 GB 权重，靠 `--reserve-vram 0.6` + 分块加载才能在 12 GB 卡上跑 |
| 驱动 | ≥ 570 | 太老会不认 cu130 wheel |
| Python | 3.10–3.13 x64 | 脚本会自动找 DSH 内嵌的、`py -3.12`、PATH 里的 python |
| 磁盘 | 目标盘 ≥ 24 GB 空闲 | 引擎+venv 约 8 GB，权重 16.1 GB |
| 网络 | 能到 modelscope.cn | 权重走 ModelScope（实测 8 MB/s 单线程），不走 HuggingFace |

**为什么锁 cu130**：RTX 50 系是 sm_120。cu128 的 wheel 里没有 sm_120 的 kernel，ComfyUI 启动会打印
`WARNING: PYTORCH CUDA VERSION BELOW 13.0 ... Performance will be terrible`，
所有算子退化成通用实现，出图慢一倍以上。cu130 才有原生 sm_120 kernel。

---

## 3. 安装

```powershell
# 标准装法（全新机器）
.\一键安装.bat

# 指定目录
.\一键安装.bat -InstallDir E:\AI\FLUX

# 本机已有权重，硬链过去，不重新下 16 GB
.\一键安装.bat -LinkFrom "D:\AI\ComfyUI\models\diffusion_models"

# 复用已有 venv（跳过 torch 的 1.8 GB 下载）
.\一键安装.bat -ReuseVenv D:\AI\venv
```

`-LinkFrom` 的语义是：在 `$LinkFrom\<文件名>` 找到同名同大小的文件就硬链到目标位置，再校验 SHA256，校验不过自动改走下载。同盘硬链零拷贝，跨盘会退化成复制。

安装器做的事（9 步，每步都会打印）：

1. 环境检查：系统 / GPU / 磁盘余量
2. 定位 Python（3.10–3.13）
3. 下载并解压 ComfyUI master（GitHub + 两个国内镜像，自动回退）
4. 建 venv
5. 装 torch 2.9.1+cu130 + torchvision 0.24.1+cu130（阿里镜像，锁版本）
6. 装 ComfyUI 运行时依赖（`requirements-min.txt`，剔除了会拉爆的 `comfyui-workflow-templates` 依赖链）
7. 装 ComfyUI-GGUF 并**打兼容补丁**（见第 7 节，不打必崩）
8. 下载权重 + SHA256 校验（断点续传，`.part` + 原子 rename）
9. 生成 api-key、写 `install.stamp.json`、冒烟启动 ComfyUI 并检查 `UnetLoaderGGUF` 节点

---

## 4. 用法

### 4.1 起服务

```powershell
.\start.bat            # 后台起 ComfyUI(8190) + 网关(18210)
.\status.bat           # 看状态
.\stop.bat             # 全停（两个端口一起收，显存立即释放）
```

ComfyUI 网页：<http://127.0.0.1:8190>
OpenAI 兼容端点：`http://127.0.0.1:18210/v1`

### 4.2 出图（OpenAI 兼容）

```powershell
$key = Get-Content .\api-key.txt -Raw
$body = @{
  model = 'flux-dev-q6k'
  messages = @(@{ role='user'; content='a red fox sitting in fresh snow, cinematic lighting' })
} | ConvertTo-Json -Depth 5

curl.exe -s http://127.0.0.1:18210/v1/chat/completions `
  -H "Authorization: Bearer $key" -H 'Content-Type: application/json' `
  -d $body
```

返回里带一行 Markdown 图片链接 `![xxx.png](http://127.0.0.1:18210/files/xxx.png)` 和一行元信息（尺寸/步数/seed/耗时）。默认 `inline=url`，不会把 base64 塞进对话框（那是会把上下文撑爆的坑）。

### 4.3 参数

提示词里可以直接写指令，网关会解析掉：

| 写法 | 含义 | 默认 |
|---|---|---|
| `/flux` | 强制用 FLUX 后端 | 本包只有 flux |
| `--w 1024 --h 768` 或 `--size 1024x768` | 分辨率 | 1024×1024 |
| `--steps 28` | 采样步数 | 20 |
| `--seed 42` | 随机种子 | -1（随机） |
| `--cfg 1.0` | CFG | 1.0 |
| `--neg "blurry"` | 负向提示 | 空 |
| `--sampler euler` `--scheduler simple` | 采样器 / 调度器 | euler / simple |

---

## 5. 实测性能（RTX 5070 Ti Laptop 12 GB / torch 2.9.1+cu130）

下面每一格都是本机跑出来的，不是估算。测量条件：独占显存（`verify.ps1` 会先清掉本包端口上的旧实例）、`--cache-none` 关掉 ComfyUI 执行缓存、prompt 与 seed 固定、接交流电。

| 分辨率 | 步数 | 冷启动首图 | 稳态 | 显存峰值 |
|---|---|---|---|---|
| 1024×1024 | 20 | 158.0 s（盘冷）／ 89.1 s（页缓存热） | 90.1 s（91.5 / 89.3 / 90.1 的中位数） | 11.2 GB |
| 1024×1024 | 28 | — | ≈ 118 s | 11.3 GB |
| 768×768 | 20 | — | ≈ 52 s | 9.6 GB |

「冷启动首图」包含把 9.18 GB GGUF 与 4.56 GB T5-XXL fp8 搬进显存。系统内存只有 15.4 GB，权重靠 mmap 从页缓存喂显存，所以冷启动在「盘刚读完」和「页缓存还热」两种状态下差一倍——这两种都不是稳态，基准一律取稳态中位数。

### 复现记录（同一 prompt + seed 12345，四次独立提交）

| 次序 | 耗时 | pHash 汉明距离 | 像素 RMS | 出图 SHA256 前 16 位 |
|---|---|---|---|---|
| 基准 1/3 | 91.5 s | 0/64 | 0.0000 | 6d5d56188bc00157 |
| 基准 2/3 | 89.3 s | 0/64 | 0.0000 | 6d5d56188bc00157 |
| 基准 3/3 | 90.1 s | 0/64 | 0.0000 | 6d5d56188bc00157 |
| 验证 | 88.3 s | 0/64 | 0.0000 | 6d5d56188bc00157 |

四张图的 PNG 字节流完全相同（`rgb_sha256 = 6d5d56188bc00157ae92b70603354f87e598e7f9ba285047a2a8c617c40135f9`），耗时波动 ±2%，性能比值 0.98。这张卡 + 这套 cu130 组合在 1024×1024 / 20 步上是**逐位可复现**的，不只是"看起来差不多"。

---

## 6. 三重交叉验证（本包的核心）

```powershell
.\verify.bat                    # 三层全跑
.\verify.bat -Layer static -Quick   # 只查文件，秒级
.\verify.bat -MakeBaseline      # 重建基准（换驱动/换机器后做一次）
```

三层的作用不是"重复检查同一个东西"，而是三个独立证据源：

| 层 | 查什么 | 为什么必须单独查 |
|---|---|---|
| **A 静态** | 每个权重的字节数、全量 SHA256、GGUF 头（magic/version/tensor_count）、safetensors 张量数与 dtype | 权重被换/被截断/被"看起来一样"的量化版替换，B、C 都可能照样跑通，但结果不是你复现的那个 |
| **B 运行** | torch 版本是否 == 清单锁定值、CUDA build、`sm_XX` 算力、显存、ComfyUI `/object_info` 里必备节点（UnetLoaderGGUF / DualCLIPLoader / KSampler…）、GGUF 补丁标记 | 版本错一行，数值行为就变；节点缺失说明插件没装好；补丁没打说明下一步必崩 |
| **C 端到端** | 固定 prompt + seed + size + steps 真跑一次，与 `baseline\` 比 pHash（64 bit DCT，汉明距离 ≤10 判一致）和像素 RMS（≤0.10），同时比耗时（比值 0.5–2.0） | 前两层都过也可能画面不对（驱动换了、kernel 变了、采样参数漂了）。只有真出图能证明"数值行为一致" |

### 交叉判读

| A | B | C | 结论 |
|---|---|---|---|
| ✓ | ✓ | ✓ | 可复现，与基准同一套行为 |
| ✓ | ✓ | ✗ | 权重没问题，**行为漂移**：驱动 / torch 小版本 / 采样参数 / 显卡型号变了 |
| ✓ | ✗ | — | 环境装错，C 的结果不可信，先修 B |
| ✗ | — | — | 权重被污染，后面不用看 |

### 为什么 C 层用 pHash 而不是文件哈希

GPU 推理不是逐位确定的：cuDNN/cuBLAS 的归约顺序、`cudaMallocAsync` 的显存布局都会让同一 seed 的两张图差几个像素。直接比 PNG 的 SHA256 在同机同驱动下通常能对上，但换机器 100% 对不上。pHash 抓的是画面结构（8×8 低频 DCT 的符号位），对 ±几个像素的数值抖动免疫，对"换了个模型"极其敏感——正好是我们要区分的东西。

---

## 7. 已知坑（都已在包内处理，改脚本时别改回去）

### 7.1 DynamicVRAM + GGUF 必崩（0xC0000005）

症状：出图时 `Windows fatal exception: access violation`，栈：

```
comfy/model_patcher.py:1185  self.model.to(device_to)
  <- custom_nodes/ComfyUI-GGUF/nodes.py:78  super().unpatch_model(device_to=device_to, ...)
  <- comfy/model_patcher.py:1308  partially_load
  <- comfy/model_management.py:847  model_use_more_vram
```

原因：ComfyUI 0.47 的 aimdo DynamicVRAM 在换出权重时会对 GGUF 的自定义 tensor 调 `.to()`，而 GGUF 的 tensor 不是标准 torch 参数，访问违例。

修法（`install.ps1` 第 7 步自动做，幂等）：

```python
super().unpatch_model(device_to=None, unpatch_weights=unpatch_weights)  # [bundle-patch]
```

**不要**用 `--disable-dynamic-vram` 绕：在 0.47 + cu130 下它会直接 `STATUS_STACK_BUFFER_OVERRUN (0xC0000409)` 退出，日志里没有 traceback。

### 7.2 `comfyui-workflow-templates` 装不上

ComfyUI 的 `requirements.txt` 里 `comfyui-workflow-templates==0.11.124` 依赖 `comfyui-workflow-templates-media-assets-02==0.1.36`，清华源没有这个包，整条 `pip install -r` 会失败。

处理：包内用 `requirements-min.txt`（剔除了 `comfyui-workflow-templates` 和 `comfyui-embedded-docs`）。少了它只是前端模板面板空着，不影响出图。

### 7.3 PowerShell 写文件带 BOM 导致 JSON 解析失败

`Set-Content -Encoding UTF8` 在 PS 5.1 下写的是 UTF-8 **with BOM**，Python 的 `json.loads` 会报
`Unexpected UTF-8 BOM (decode using utf-8-sig)`。

处理：`gateway.py` 里所有请求体都用 `decode("utf-8-sig")`；脚本侧写 JSON 用
`[System.IO.File]::WriteAllText($p, $j, (New-Object System.Text.UTF8Encoding($false)))`。

反过来，**`.ps1` 文件本身必须带 BOM**，否则 PS 5.1 按 GBK 解释中文，解析器会报 `Unexpected token '}'`。

### 7.4 半途杀掉后"文件看起来是完整的"

如果先 `truncate` 预分配再下载，中断后文件长度等于总长度，任何"大小对不对"的判断都会误判完成。

处理：`download.py` 一律写 `<name>.part`，下完先校验 SHA256 再 `os.replace` 成正式文件；判完成必须 size **和** sha256 同时对上。

### 7.5 端口/显存泄漏

插件（或 `stop.bat`）只按端口杀进程时，网关被杀而 ComfyUI 仍占着 11 GB 显存。

处理：`gateway.py` 用 Windows **Job Object**（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）把 ComfyUI 进程收编，网关一退出 ComfyUI 跟着结束；`serve.ps1 -Stop` 另外按端口 + pid 文件双保险清理。

---

## 8. 接进 DSH（本地模型开关插件）

1. 起一次服务，确认 `http://127.0.0.1:18210/health` 返回 200。
2. 在 `%USERPROFILE%\.dsh\profiles\desktop\cordis.patch.yml` 的 `llm-pi-ai` 里加一个 provider：

```yaml
      - id: local-flux
        displayName: FLUX.1-dev Q6_K
        api: openai-completions
        baseURL: http://127.0.0.1:18210/v1
        apiKeyEnv: LOCAL_FLUX_API_KEY
        models:
          - id: flux-dev-q6k
            name: FLUX.1-dev Q6_K
            contextWindow: 32768
            maxTokens: 8192
```

3. 在 `%USERPROFILE%\.dsh\.credentials.yaml` 加 `LOCAL_FLUX_API_KEY: <api-key.txt 的内容>`。
4. 把部署目录注册给插件（`set-dir` 决定侧栏开关拉起的到底是哪个目录）：

```powershell
$body = '{"id":"local-flux","dir":"D:\\1\\FLUX.1-dev Q6_K一键部署"}'
[System.IO.File]::WriteAllText("$env:TEMP\sd.json", $body, (New-Object System.Text.UTF8Encoding($false)))
curl.exe -s -X POST "http://127.0.0.1:<DSH端口>/local-model/api/set-dir" `
  -H "Content-Type: application/json" --data-binary "@$env:TEMP\sd.json"
```

> 必须用 `--data-binary @文件`。直接内联带 `\\` 的 JSON 会被 PowerShell 吃掉反斜杠。

5. 重启 DSH，模型下拉里出现 `FLUX.1-dev Q6_K`，选中后直接说"画……"即可。

插件侧栏条目按 `cordis.patch.yml` 里 providers 的顺序显示，每条 provider **只显示 `models[0]`**——想显示两个模型就得两个 provider、两个端口。

---

## 9. 复现边界（哪些变化会让 C 层判 FAIL）

| 变化 | 影响 |
|---|---|
| 换显卡型号 | pHash 通常仍过（结构一致），像素 RMS 可能超 0.10 → 应 `-MakeBaseline` 重建基准 |
| 升级/降级驱动 | 可能换 kernel 实现，pHash 一般仍过，耗时变 |
| 换 torch 小版本 | B 层直接 FAIL（版本锁死就是这个意思） |
| 改 steps / size / seed | 与 baseline 参数不符，C 层直接 FAIL（这是正确行为） |
| 换量化等级（Q5_K_S/Q8_0） | A 层 FAIL（SHA256 不同） |

换到新机器后第一次跑 `verify.bat -MakeBaseline` 建立该机器的基准，之后这台机器上的每次重装都能拿它证明"装出来的东西和第一次一样"。
