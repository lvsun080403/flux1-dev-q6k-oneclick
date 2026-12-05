# FLUX.1-dev Q6_K · One-Click for Windows

<img src="assets/flux-banner.png" alt="FLUX.1-dev Q6_K one-click deployment" width="100%">

**Double-click once. End up with FLUX.1-dev running on a 12 GB laptop GPU, plus an OpenAI-compatible endpoint that any chat client or agent can use.**

[中文说明](README.zh-CN.md) · [Performance](#performance) · [Prompt cookbook](examples/prompts.md) · [Triple verification](#triple-verification) · [API](#use-it-from-any-openai-client) · [Troubleshooting](#troubleshooting)

<p>
<img alt="Windows" src="https://img.shields.io/badge/Windows-10%20%2F%2011-0078D6?logo=windows&logoColor=white">
<img alt="CUDA" src="https://img.shields.io/badge/CUDA-13.0-76B900?logo=nvidia&logoColor=white">
<img alt="VRAM" src="https://img.shields.io/badge/VRAM-8%20GB%2B-8b5cf6">
<img alt="OpenAI compatible" src="https://img.shields.io/badge/API-OpenAI%20compatible-2ea44f">
<img alt="Verified" src="https://img.shields.io/badge/output-bit--exact-0ea5e9">
<img alt="License" src="https://img.shields.io/badge/license-MIT-blue">
<img alt="CI" src="https://github.com/lvsun080403/flux1-dev-q6k-oneclick/actions/workflows/ci.yml/badge.svg">
<img alt="Release" src="https://img.shields.io/github/v/release/lvsun080403/flux1-dev-q6k-oneclick?label=release">
</p>

> **Measured, not estimated:** 1024×1024 / 20 steps in **90.1 s** steady state on an RTX 5070 Ti Laptop (12 GB), torch 2.9.1+cu130. Four independent runs produced **byte-identical PNGs**.

---

## The 30-second version

```powershell
git clone https://github.com/lvsun080403/flux1-dev-q6k-oneclick.git
cd flux1-dev-q6k-oneclick
.\一键安装.bat          # or .\install.bat
.\start.bat
```

Open <http://127.0.0.1:8190> for the ComfyUI canvas, or call `http://127.0.0.1:18210/v1` with any OpenAI SDK. First launch downloads ~15.3 GB of weights and builds a Python 3.12 + torch 2.9.1+cu130 environment.

## Why this exists

Installing FLUX with GGUF quantization on a 50-series laptop is a minefield. Four specific things go wrong, and each one costs an afternoon:

1. **cu128 has no sm_120 kernels.** `pip install torch` gives you a wheel that prints `PYTORCH CUDA VERSION BELOW 13.0 ... Performance will be terrible` and falls back to generic kernels — roughly 2× slower, sometimes unusable. This bundle pins **torch 2.9.1+cu130**, the first line with native Blackwell kernels.
2. **DynamicVRAM + GGUF crashes with 0xC0000005.** ComfyUI 0.47's aimdo allocator calls `.to()` on GGUF custom tensors during model swap; the access violation kills the process mid-generation. The "obvious" workaround, `--disable-dynamic-vram`, exits with `STATUS_STACK_BUFFER_OVERRUN (0xC0000409)` and no traceback. This bundle patches `ComfyUI-GGUF` idempotently (`unpatch_model(device_to=None)`), documented in [§7.1](docs/manual.zh-CN.md#71-dynamicvram--gguf-必崩0xc0000005).
3. **15 GB of weights over a flaky link.** Truncate-then-download downloaders leave a file whose *size* is correct but whose *content* is zeros. This uses `<name>.part` + full SHA256 + atomic rename, with ModelScope as primary and an HF mirror as fallback.
4. **ComfyUI is a graph editor, not an API.** Getting an image into your app means writing workflow JSON by hand. The bundled gateway exposes `POST /v1/chat/completions` and returns a Markdown image link plus seed/size/timing metadata.

## What you get

| Component | Detail |
| --- | --- |
| Engine | ComfyUI 0.47 (portable source tree) + ComfyUI-GGUF, patched |
| Runtime | Python 3.12 venv, torch 2.9.1+cu130, torchvision 0.24.1+cu130 |
| Weights | `flux1-dev-Q6_K.gguf` 9.86 GB · `t5xxl_fp8_e4m3fn` 4.89 GB · `clip_l` 246 MB · `ae` 335 MB |
| Gateway | `gateway.py` — OpenAI-compatible, streaming SSE, Job Object process control |
| Verification | `verify.ps1` — static / runtime / end-to-end, 3 independent evidence sources |
| Control | `start.bat` · `stop.bat` · `status.bat` |
| Install dir | `D:\AI\FLUX.1-dev-Q6K` by default (`-InstallDir` to change) |

## Requirements

| | Requirement | Notes |
| --- | --- | --- |
| OS | Windows 10/11 x64 | Uses only inbox PowerShell 5.1, `curl.exe`, `tar.exe` |
| GPU | NVIDIA, ≥ 8 GB VRAM | Q6_K is 9.86 GB; `--reserve-vram 0.6` + partial load makes 12 GB comfortable |
| Driver | ≥ 570 | Older drivers do not recognize cu130 wheels |
| Python | 3.10–3.13 x64 | Auto-detects embedded Python, `py -3.12`, or `python` on PATH |
| Disk | ≥ 24 GB free on target drive | ~8 GB engine + venv, 15.3 GB weights |
| Network | modelscope.cn reachable | HF mirror is used as a fallback |

8 GB is the floor, not the sweet spot. With 8 GB the model spends most of its time streaming weights over PCIe; 12 GB is where this bundle was measured.

## Install options

```powershell
.\一键安装.bat                                  # standard install
.\一键安装.bat -InstallDir E:\AI\FLUX            # custom target
.\一键安装.bat -LinkFrom D:\AI\ComfyUI\models\diffusion_models
.\一键安装.bat -ReuseVenv D:\AI\venv            # skip the 1.8 GB torch download
```

`-LinkFrom` hard-links same-name, same-size files from an existing model directory, then verifies SHA256. On the same volume this is zero-copy; across volumes it degrades to a copy. A failed hash automatically falls back to downloading.

The installer is **idempotent**: re-running it repairs a half-finished install instead of starting over. Nine stages, each printed:

```text
1/9  environment check (OS / GPU / free space)
2/9  locate Python 3.10–3.13
3/9  fetch + extract ComfyUI (GitHub, two CN mirrors, auto-fallback)
4/9  create venv
5/9  install torch 2.9.1+cu130 + torchvision (pinned, Aliyun mirror)
6/9  install runtime deps from requirements-min.txt
7/9  install ComfyUI-GGUF + apply compatibility patch
8/9  download weights, SHA256 verify, atomic rename
9/9  generate api-key, write install.stamp.json, smoke-test UnetLoaderGGUF
```

## Use it

### ComfyUI

```powershell
.\start.bat     # ComfyUI :8190 + gateway :18210, background
.\status.bat    # pid, ports, health
.\stop.bat      # both ports, VRAM released immediately
```

### Use it from any OpenAI client

The gateway speaks `POST /v1/chat/completions`, supports `stream=true`, and returns an image URL plus a metadata line. Prompts can carry inline directives (`--size 1024x768`, `--steps 28`, `--seed 42`, `--cfg 1.0`, `--neg "blurry"`).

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
print(r.choices[0].message.content)   # Markdown image link + seed/size/time
```

Responses default to a URL (`inline=url`). Base64 inlining is deliberately not the default: a 1152px image is roughly 75k tokens and will destroy a chat context.

## Performance

<img src="assets/flux-bench.png" alt="FLUX benchmark: 52 s at 768, 90.1 s at 1024/20, 118 s at 1024/28" width="100%">

| Resolution | Steps | Cold first image | Steady state | Peak VRAM |
| --- | --- | --- | --- | --- |
| 1024×1024 | 20 | 158.0 s (cold disk) / 89.1 s (warm page cache) | **90.1 s** (91.5 / 89.3 / 90.1 median) | 11.2 GB |
| 1024×1024 | 28 | — | ≈ 118 s | 11.3 GB |
| 768×768 | 20 | — | ≈ 52 s | 9.6 GB |

Measurement conditions: exclusive GPU (the verifier kills stale instances on these ports first), `--cache-none`, fixed prompt and seed, AC power. "Cold" means the 9.86 GB GGUF and 4.56 GB T5 are being paged in from disk; with 15.4 GB of system RAM the weights are mmap-fed from the page cache, so cold and warm differ by ~2×. Neither is steady state; the baseline uses the median of three steady runs.

## Triple verification

<img src="assets/flux-verify.png" alt="Static, runtime and end-to-end layers all pass" width="100%">

Most installers check "did the file download". That is not the same as "will this machine produce the same image". `verify.bat` collects three independent evidence sources:

| Layer | Checks | Why it must be separate |
| --- | --- | --- |
| **A · Static** | Byte size + full SHA256 of every weight, GGUF header (magic/version/tensor_count), safetensors tensor count and dtype | A swapped or truncated quant can still run; it just won't be the model you verified |
| **B · Runtime** | torch **==** pinned version, CUDA build, `sm_XX`, VRAM, required nodes in `/object_info`, GGUF patch marker | One version drift changes numerical behavior; a missing node means the extension is broken |
| **C · End-to-end** | Fixed prompt + seed + size + steps, compare pHash (64-bit DCT, Hamming ≤ 10) and pixel RMS (≤ 0.10) against `baseline\`, plus a timing ratio in 0.5–2.0 | A and B can pass while the picture is wrong. Only a real render proves numerical equivalence |

The reference run is bit-exact on this machine:

```text
prompt  a weathered brass pocket watch on wet black stone, macro photograph, sharp focus, studio rim light
seed    12345 · 1024×1024 · 20 steps

run 1   91.5 s   pHash 0/64   RMS 0.0000   6d5d56188bc00157…
run 2   89.3 s   pHash 0/64   RMS 0.0000   6d5d56188bc00157…
run 3   90.1 s   pHash 0/64   RMS 0.0000   6d5d56188bc00157…
verify  88.3 s   pHash 0/64   RMS 0.0000   6d5d56188bc00157…   ratio 0.98
```

Four PNG byte streams are identical. That means tokenizer, text encoder, sampler, VAE decode and PNG compression all landed in the same place — not "looks about right".

```powershell
.\verify.bat                       # all three layers, ~12 min
.\verify.bat -Layer static -Quick  # files only, seconds
.\verify.bat -MakeBaseline         # re-baseline after a driver or GPU change
```

On a different GPU the A layer should stay green and C usually still passes; a different architecture or torch minor version can push the Hamming distance to 11–20 (WARN). That is expected numerical drift, not a broken install.

## Architecture

```mermaid
flowchart LR
  A["一键安装.bat<br/>install.bat"] --> B["install.ps1<br/>9 idempotent stages"]
  B --> C["ComfyUI 0.47<br/>+ GGUF patch"]
  B --> D["venv<br/>torch 2.9.1+cu130"]
  B --> E["weights<br/>SHA256 verified"]
  C --> F["start.bat"]
  D --> F
  E --> F
  F --> G["ComfyUI :8190"]
  F --> H["gateway.py :18210"]
  H --> I["/v1/chat/completions"]
  I --> J["Any OpenAI client"]
  H -. "Job Object" .-> G
```

The gateway owns the ComfyUI process through a Windows **Job Object** (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`). If the gateway dies, ComfyUI dies with it — no orphan holding 11 GB of VRAM.

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `Windows fatal exception: access violation` at generation | GGUF patch missing after a ComfyUI update | re-run `install.ps1` (stage 7 is idempotent) |
| `STATUS_STACK_BUFFER_OVERRUN (0xC0000409)` | you used `--disable-dynamic-vram` | remove that flag; use the bundled patch |
| `pip` fails resolving `comfyui-workflow-templates` | media-assets sub-package missing on the mirror | installer already uses `requirements-min.txt`; don't replace it with the upstream file |
| `Unexpected UTF-8 BOM` in gateway logs | PS 5.1 `Set-Content -Encoding UTF8` writes a BOM | gateway decodes bodies as `utf-8-sig`; keep it |
| Weight file has the right size but fails SHA256 | truncated preallocation from an interrupted download | delete the file and re-run; downloads use `.part` + atomic rename |
| VRAM still occupied after `stop.bat` | only the gateway was killed | `stop.bat` sweeps both ports and the pid file; or `taskkill /PID <pid> /F` |
| `PYTORCH CUDA VERSION BELOW 13.0` in the log | a different torch got installed into the venv | `.\venv\Scripts\pip install torch==2.9.1+cu130 --index-url https://download.pytorch.org/whl/cu130` |

## FAQ

**Does this work on 8 GB?**
It runs, with heavy system-RAM offload and much longer steps. The measured configuration is 12 GB; see the table above before expecting those numbers.

**AMD / Intel GPUs?**
No. The pin is CUDA 13.0 and sm_120-aware; there is no ROCm or oneAPI path here.

**Linux / macOS?**
The PowerShell installer and `.bat` entries are Windows-only. The ComfyUI tree it produces is portable, but this repo does not support other hosts.

**Can I use the output commercially?**
The code in this repo is MIT. The FLUX.1-dev weights are governed by Black Forest Labs' non-commercial license; ComfyUI is GPL-3.0. Check those licenses for your use case.

**Why Q6_K and not FP8/FP16?**
At 9.86 GB, Q6_K is the largest quant that leaves room for T5 and activations on a 12 GB card. FP8 would need a different checkpoint layout and loses more quality per byte at this size.

**Where do the weights come from?**
ModelScope mirrors, with `hf-mirror.com` as fallback. Every file is pinned by byte size and SHA256 in [`config/manifest.json`](config/manifest.json); nothing is fetched from an unpinned URL.

## Repository layout

```text
flux1-dev-q6k-oneclick/
├─ 一键安装.bat / install.bat   double-click installer
├─ install.ps1                  the 9-stage installer
├─ verify.ps1 / verify.bat      triple verification
├─ start.bat stop.bat status.bat
├─ gateway.py                   OpenAI-compatible gateway
├─ scripts/serve.ps1            background launcher (-Background -Port -Stop -Status)
├─ tools/download.py            ranged, resumable, SHA256-checked downloader
├─ tools/verify_impl.py         static + runtime + end-to-end checks
├─ config/manifest.json         weight URLs, sizes, SHA256, destinations
├─ baseline/baseline.json       reference pHash / RMS / timing
├─ docs/manual.zh-CN.md         full manual, including all five landmines
├─ docs/VERIFICATION.md         verification report (English)
└─ assets/                      README artwork
```

## Related

- [chroma1-hd-q6k-oneclick](https://github.com/lvsun080403/chroma1-hd-q6k-oneclick) — same pipeline for Chroma1-HD, 1152px native, T5-only
- [windows-update-freezer](https://github.com/lvsun080403/windows-update-freezer) — keep Windows from rebooting your GPU box mid-render

## License

Code: MIT. See [LICENSE](LICENSE). Model weights retain their upstream licenses.

---

If this saved you a day of CUDA archaeology, a ⭐ helps the next person skip it too.
