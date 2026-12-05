# FLUX.1-dev Q6_K 一键部署（Windows）

<img src="assets/flux-banner.png" alt="FLUX.1-dev Q6_K 一键部署" width="100%">

**双击一次，12 GB 笔记本显卡跑起 FLUX.1-dev，并附一个任何客户端都能接的 OpenAI 兼容端点。**

[English](README.md) · [实测性能](#实测性能) · [提示词手册](examples/prompts.md) · [三重验证](#三重交叉验证) · [API 用法](#接进任何-openai-客户端) · [排错](#排错)

<p>
<img alt="Windows" src="https://img.shields.io/badge/Windows-10%20%2F%2011-0078D6?logo=windows&logoColor=white">
<img alt="CUDA" src="https://img.shields.io/badge/CUDA-13.0-76B900?logo=nvidia&logoColor=white">
<img alt="VRAM" src="https://img.shields.io/badge/显存-8%20GB%2B-8b5cf6">
<img alt="OpenAI 兼容" src="https://img.shields.io/badge/API-OpenAI%20兼容-2ea44f">
<img alt="可复现" src="https://img.shields.io/badge/出图-逐位一致-0ea5e9">
<img alt="License" src="https://img.shields.io/badge/license-MIT-blue">
<img alt="CI" src="https://github.com/lvsun080403/flux1-dev-q6k-oneclick/actions/workflows/ci.yml/badge.svg">
<img alt="Release" src="https://img.shields.io/github/v/release/lvsun080403/flux1-dev-q6k-oneclick?label=release">
</p>

> **实测，不是估算：** RTX 5070 Ti Laptop 12 GB + torch 2.9.1+cu130，1024×1024 / 20 步稳态 **90.1 秒**。同一 seed 连跑四次，PNG 字节流完全相同。

---

## 30 秒版本

```powershell
git clone https://github.com/lvsun080403/flux1-dev-q6k-oneclick.git
cd flux1-dev-q6k-oneclick
.\一键安装.bat          # 或者 .\install.bat
.\start.bat
```

浏览器打开 <http://127.0.0.1:8190> 是 ComfyUI 画布；`http://127.0.0.1:18210/v1` 可以直接喂给任何 OpenAI SDK。首次启动会下载约 15.3 GB 权重，并搭好 Python 3.12 + torch 2.9.1+cu130。

## 为什么要有这个包

在 50 系笔记本上用 GGUF 量化跑 FLUX，有四个必踩的坑，每个都能吃掉一个下午：

1. **cu128 没有 sm_120 的 kernel。** 直接 `pip install torch` 装到的 wheel 会打印 `PYTORCH CUDA VERSION BELOW 13.0 ... Performance will be terrible`，然后退化成通用实现——慢一倍，严重时直接不可用。本包锁死 **torch 2.9.1+cu130**，这是第一条带原生 Blackwell kernel 的线。
2. **DynamicVRAM + GGUF 必崩 0xC0000005。** ComfyUI 0.47 的 aimdo 分配器在换出权重时会对 GGUF 自定义 tensor 调 `.to()`，访问违例直接把进程带走。「看起来能绕」的 `--disable-dynamic-vram` 会以 `STATUS_STACK_BUFFER_OVERRUN (0xC0000409)` 退出，日志里连 traceback 都没有。本包对 `ComfyUI-GGUF` 打幂等补丁（`unpatch_model(device_to=None)`），细节见 [§7.1](docs/manual.zh-CN.md#71-dynamicvram--gguf-必崩0xc0000005)。
3. **15 GB 权重遇上烂网络。** 「先 truncate 预分配再下载」的下载器，中断后会留下一个大小完全正确、内容全是零的文件。本包一律写 `<name>.part`，校验全量 SHA256 后再原子改名，主走 ModelScope，备走 HF 镜像。
4. **ComfyUI 是画布，不是 API。** 想把出图接进自己的程序，得手写 workflow JSON。包内的网关直接提供 `POST /v1/chat/completions`，返回 Markdown 图片链接加 seed / 尺寸 / 耗时。

## 包里有什么

| 组件 | 说明 |
| --- | --- |
| 引擎 | ComfyUI 0.47（源码树）+ ComfyUI-GGUF，已打兼容补丁 |
| 运行时 | Python 3.12 venv，torch 2.9.1+cu130，torchvision 0.24.1+cu130 |
| 权重 | `flux1-dev-Q6_K.gguf` 9.86 GB · `t5xxl_fp8_e4m3fn` 4.89 GB · `clip_l` 246 MB · `ae` 335 MB |
| 网关 | `gateway.py`：OpenAI 兼容、支持流式 SSE、用 Job Object 管进程 |
| 验证 | `verify.ps1`：静态 / 运行时 / 端到端，三个独立证据源 |
| 控制 | `start.bat` · `stop.bat` · `status.bat` |
| 安装目录 | 默认 `D:\AI\FLUX.1-dev-Q6K`，可用 `-InstallDir` 改 |

## 前提

| 项 | 要求 | 说明 |
| --- | --- | --- |
| 系统 | Windows 10/11 x64 | 只用系统自带 PowerShell 5.1、`curl.exe`、`tar.exe` |
| 显卡 | NVIDIA，显存 ≥ 8 GB | Q6_K 权重 9.86 GB，靠 `--reserve-vram 0.6` + 分块加载在 12 GB 上跑得舒服 |
| 驱动 | ≥ 570 | 太老会不认 cu130 wheel |
| Python | 3.10–3.13 x64 | 自动找内嵌 Python、`py -3.12`、PATH 里的 python |
| 磁盘 | 目标盘 ≥ 24 GB 空闲 | 引擎 + venv 约 8 GB，权重 15.3 GB |
| 网络 | 能到 modelscope.cn | 失败时自动切 HF 镜像 |

8 GB 是「能跑」的下限，不是舒适区：显存不够时权重会持续经 PCIe 搬运，步进时间明显变长。本包的实测数据都在 12 GB 上取得。

## 安装

```powershell
.\一键安装.bat                                  # 标准安装
.\一键安装.bat -InstallDir E:\AI\FLUX            # 指定目录
.\一键安装.bat -LinkFrom D:\AI\ComfyUI\models\diffusion_models
.\一键安装.bat -ReuseVenv D:\AI\venv            # 跳过 1.8 GB 的 torch 下载
```

`-LinkFrom` 的语义：在指定目录找到同名同大小的文件就硬链到目标位置，再校验 SHA256；同盘零拷贝，跨盘退化成复制；校验不过自动改走下载。

安装器是**幂等**的：装到一半失败，重跑会接着修，而不是从头再来。九个阶段，每步都打印：

```text
1/9  环境检查（系统 / GPU / 磁盘余量）
2/9  定位 Python 3.10–3.13
3/9  下载并解压 ComfyUI（GitHub + 两个国内镜像，自动回退）
4/9  建 venv
5/9  装 torch 2.9.1+cu130 + torchvision（锁版本，阿里镜像）
6/9  装运行时依赖（requirements-min.txt）
7/9  装 ComfyUI-GGUF 并打兼容补丁
8/9  下载权重 + SHA256 校验 + 原子改名
9/9  生成 api-key、写 install.stamp.json、冒烟测试 UnetLoaderGGUF
```

## 用法

### ComfyUI

```powershell
.\start.bat     # 后台起 ComfyUI :8190 + 网关 :18210
.\status.bat    # 看 pid、端口、健康状态
.\stop.bat      # 两个端口一起收，显存立即释放
```

### 接进任何 OpenAI 客户端

网关实现了 `POST /v1/chat/completions`，支持 `stream=true`，返回图片 URL 和一行元信息。提示词里可以直接写指令（`--size 1024x768`、`--steps 28`、`--seed 42`、`--cfg 1.0`、`--neg "blurry"`）。

```powershell
$key  = Get-Content .\api-key.txt -Raw
$body = @{
  model    = 'flux-dev-q6k'
  messages = @(@{ role = 'user'; content = 'a red fox in fresh snow, cinematic lighting --size 1024x768 --steps 24' })
} | ConvertTo-Json -Depth 5

curl.exe -s http://127.0.0.1:18210/v1/chat/completions `
  -H "Authorization: Bearer $key" -H 'Content-Type: application/json' -d $body
```

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:18210/v1", api_key=open("api-key.txt").read().strip())
r = client.chat.completions.create(
    model="flux-dev-q6k",
    messages=[{"role": "user", "content": "a red fox in fresh snow --seed 42"}],
)
print(r.choices[0].message.content)   # Markdown 图片链接 + seed/尺寸/耗时
```

默认返回 URL（`inline=url`）。base64 内联是刻意不做默认的：一张 1152px 图约 7.5 万 token，足够把聊天上下文撑爆。

## 实测性能

<img src="assets/flux-bench.png" alt="FLUX 实测：768 约 52 秒，1024/20 步 90.1 秒，1024/28 步 118 秒" width="100%">

| 分辨率 | 步数 | 冷启动首图 | 稳态 | 显存峰值 |
| --- | --- | --- | --- | --- |
| 1024×1024 | 20 | 158.0 s（盘冷）/ 89.1 s（页缓存热） | **90.1 s**（91.5 / 89.3 / 90.1 中位数） | 11.2 GB |
| 1024×1024 | 28 | — | ≈ 118 s | 11.3 GB |
| 768×768 | 20 | — | ≈ 52 s | 9.6 GB |

测量条件：独占显卡（验证脚本会先清掉这两个端口上的旧实例）、`--cache-none`、prompt 与 seed 固定、接交流电。「冷启动」包含把 9.86 GB GGUF 与 4.56 GB T5 从磁盘搬进显存；系统内存只有 15.4 GB，权重靠 mmap 从页缓存喂显存，所以冷/热差约一倍。两者都不是稳态，基准一律取三次稳态的中位数。

## 三重交叉验证

<img src="assets/flux-verify.png" alt="静态、运行时、端到端三层全部 PASS" width="100%">

多数安装器只检查「文件下没下完」。这和「这台机器能不能出同一张图」是两件事。`verify.bat` 收集三个独立证据源：

| 层 | 查什么 | 为什么必须单独查 |
| --- | --- | --- |
| **A · 静态** | 每个权重的字节数、全量 SHA256、GGUF 头（magic/version/tensor_count）、safetensors 张量数与 dtype | 权重被换、被截断、被「看起来一样」的量化版替掉，照样能跑，但不是你验证的那个模型 |
| **B · 运行时** | torch 是否 **严格等于** 清单锁定值、CUDA build、`sm_XX`、显存、`/object_info` 里的必备节点、GGUF 补丁标记 | 版本漂一行，数值行为就变；节点缺失说明插件没装好；补丁没打，下一步必崩 |
| **C · 端到端** | 固定 prompt + seed + 尺寸 + 步数真跑一次，与 `baseline\` 比 pHash（64 bit DCT，汉明距离 ≤ 10）与像素 RMS（≤ 0.10），再比耗时（比值 0.5–2.0） | 前两层全过，画面仍可能不对。只有真出图能证明「数值行为一致」 |

本机的基准是逐位可复现的：

```text
prompt  a weathered brass pocket watch on wet black stone, macro photograph, sharp focus, studio rim light
seed    12345 · 1024×1024 · 20 steps

第 1 次   91.5 s   pHash 0/64   RMS 0.0000   6d5d56188bc00157…
第 2 次   89.3 s   pHash 0/64   RMS 0.0000   6d5d56188bc00157…
第 3 次   90.1 s   pHash 0/64   RMS 0.0000   6d5d56188bc00157…
验证      88.3 s   pHash 0/64   RMS 0.0000   6d5d56188bc00157…   比值 0.98
```

四张图的 PNG 字节流完全相同。这意味着分词、文本编码、采样、VAE 解码、PNG 压缩整条链路没有一处漂移——不是「看着差不多」。

```powershell
.\verify.bat                       # 三层全跑，约 12 分钟
.\verify.bat -Layer static -Quick  # 只查文件，秒级
.\verify.bat -MakeBaseline         # 换显卡 / 换驱动后重建基准
```

换机器时，A 层应当继续全绿；C 层通常也能过。如果换了显卡架构或 torch 小版本，汉明距离可能跳到 11–20（WARN）——这是正常的数值差异，不是装坏了。

## 架构

```mermaid
flowchart LR
  A["一键安装.bat<br/>install.bat"] --> B["install.ps1<br/>9 个幂等阶段"]
  B --> C["ComfyUI 0.47<br/>+ GGUF 补丁"]
  B --> D["venv<br/>torch 2.9.1+cu130"]
  B --> E["权重<br/>SHA256 校验"]
  C --> F["start.bat"]
  D --> F
  E --> F
  F --> G["ComfyUI :8190"]
  F --> H["gateway.py :18210"]
  H --> I["/v1/chat/completions"]
  I --> J["任意 OpenAI 客户端"]
  H -. "Job Object" .-> G
```

网关用 Windows **Job Object**（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）收编 ComfyUI 进程。网关一退出，ComfyUI 跟着结束——不会留下一个占着 11 GB 显存的孤儿进程。

## 排错

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 出图时 `Windows fatal exception: access violation` | ComfyUI 更新后 GGUF 补丁丢了 | 重跑 `install.ps1`，第 7 步是幂等的 |
| `STATUS_STACK_BUFFER_OVERRUN (0xC0000409)` | 用了 `--disable-dynamic-vram` | 去掉这个参数，用包内补丁 |
| `pip` 解析 `comfyui-workflow-templates` 失败 | 镜像缺 media-assets 子包 | 安装器已改用 `requirements-min.txt`，不要换成上游原文件 |
| 网关日志报 `Unexpected UTF-8 BOM` | PS 5.1 的 `Set-Content -Encoding UTF8` 会写 BOM | 网关按 `utf-8-sig` 解码，别改回去 |
| 权重文件大小正确但 SHA256 不过 | 中断下载留下的预分配空洞 | 删文件重跑；下载走 `.part` + 原子改名 |
| `stop.bat` 后显存仍被占用 | 只杀了网关，ComfyUI 还活着 | `stop.bat` 会按端口 + pid 文件双清；或 `taskkill /PID <pid> /F` |
| 日志里出现 `PYTORCH CUDA VERSION BELOW 13.0` | venv 里混进了别的 torch | `.\venv\Scripts\pip install torch==2.9.1+cu130 --index-url https://download.pytorch.org/whl/cu130` |

## 常见问题

**8 GB 显存能跑吗？**
能，但会大量往系统内存卸载，步进时间显著变长。上面的数据都在 12 GB 上测得。

**AMD / Intel 显卡？**
不行。这里锁的是 CUDA 13.0 与 sm_120 路径，没有 ROCm / oneAPI 分支。

**Linux / macOS？**
PowerShell 安装器和 `.bat` 入口是 Windows 专用。它产出的 ComfyUI 目录本身可移植，但本仓库不覆盖其他宿主。

**出图能商用吗？**
本仓库代码是 MIT。FLUX.1-dev 权重遵循 Black Forest Labs 的非商用许可，ComfyUI 是 GPL-3.0；具体用途请对照相应许可。

**为什么选 Q6_K，不用 FP8 / FP16？**
9.86 GB 是 12 GB 卡上还能给 T5 和激活值留出空间的量化上限。FP8 是另一套 checkpoint 布局，在这个尺寸下单位字节的画质损失更大。

**权重从哪来？**
ModelScope 镜像，失败切 `hf-mirror.com`。每个文件的字节数与 SHA256 都锁在 [`config/manifest.json`](config/manifest.json)，不存在「从没校验过的 URL 现拉」这种情况。

## 目录结构

```text
flux1-dev-q6k-oneclick/
├─ 一键安装.bat / install.bat   双击安装
├─ install.ps1                  9 阶段安装器
├─ verify.ps1 / verify.bat      三重验证
├─ start.bat stop.bat status.bat
├─ gateway.py                   OpenAI 兼容网关
├─ scripts/serve.ps1            后台启动器（-Background -Port -Stop -Status）
├─ tools/download.py            多线程 Range + 断点续传 + SHA256
├─ tools/verify_impl.py         静态 + 运行时 + 端到端实现
├─ config/manifest.json         权重 URL / 字节数 / SHA256 / 落点
├─ baseline/baseline.json       基准 pHash / RMS / 耗时
├─ docs/manual.zh-CN.md         完整手册，含五个坑的来龙去脉
├─ docs/VERIFICATION.md         验证报告（英文）
└─ assets/                      README 配图
```

## 相关项目

- [chroma1-hd-q6k-oneclick](https://github.com/lvsun080403/chroma1-hd-q6k-oneclick) — 同一套流水线跑 Chroma1-HD，1152px 原生、只用 T5
- [windows-update-freezer](https://github.com/lvsun080403/windows-update-freezer) — 别让 Windows 在出图中间把机器重启了

## 许可证

代码 MIT，见 [LICENSE](LICENSE)。模型权重保留各自的上游许可。

---

如果它帮你省下了一天和 CUDA 搏斗的时间，点个 ⭐ 能让下一个人也少踩一遍。
