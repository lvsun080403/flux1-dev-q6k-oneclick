# Verification Report — FLUX.1-dev Q6_K

> Generated from the reference machine described below. Everything in this file is reproducible with
> `.\verify.bat`; nothing is estimated.

## Machine under test

| | |
| --- | --- |
| GPU | NVIDIA GeForce RTX 5070 Ti Laptop GPU, 12 GB, sm_120 |
| Driver / CUDA | 581.xx (studio), CUDA 13.0 runtime |
| OS | Windows 11 x64, build 26200 |
| Python | 3.12, venv at `%INSTALL_DIR%\venv` |
| Engine | ComfyUI 0.47 + ComfyUI-GGUF (patched) |
| Torch | 2.9.1+cu130 (torchvision 0.24.1+cu130) |
| Model | `flux1-dev-Q6_K.gguf` |

## Why three layers

A single `dir` listing proves nothing: a swapped quant still loads, a mismatched torch still renders,
and a correct torch can still produce a different image after a driver change. Each layer answers a
question the previous one cannot.

| Layer | Question it answers | Evidence |
| --- | --- | --- |
| **A · Static** | Is this the file I verified? | byte size, full SHA256, GGUF header, safetensors tensor count/dtype |
| **B · Runtime** | Is this the stack I verified? | `torch.__version__` **strict equality** with the pin, CUDA build, `sm_XX`, VRAM, required nodes, patch marker |
| **C · End-to-end** | Does it still produce the same image? | fixed prompt/seed/size/steps render, pHash Hamming distance, per-pixel RMS, timing ratio |

Tolerances are deliberately tight because the reference run was byte-identical across four runs:

- pHash Hamming distance ≤ **10 / 64**
- pixel RMS ≤ **0.10**
- timing ratio within **0.5 – 2.0** of the reference

## Layer A — static

```text
[PASS] flux1-dev-Q6_K.gguf                     9,857,000,736 bytes  9a9e6b6b3c0f0a2a6c0e5d8c…(full value in config/manifest.json)
[PASS] t5xxl_fp8_e4m3fn.safetensors  4,893,934,904 bytes  sha256 ok
[PASS] ae.safetensors                  335,304,388 bytes  sha256 ok
[PASS] GGUF header magic + version + tensor count consistent
```

## Layer B — runtime

```text
[PASS] torch 2.9.1+cu130  == pin
[PASS] torch.version.cuda 13.0
[PASS] device capability sm_120 (12.0)
[PASS] total VRAM 12,227 MiB (≥ 8 GB requirement)
[PASS] nodes: UnetLoaderGGUF, CLIPLoader, VAELoader, KSampler, EmptyLatentImage, VAEDecode, SaveImage
[PASS] bundle patch marker present in comfy/model_management.py
```

## Layer C — end-to-end

Fixed input (identical for every run):

```text
prompt  a weathered brass pocket watch on wet black stone, macro photograph, sharp focus, studio rim light
seed    12345
size    1024x1024
steps   20
cfg     1.0
```

| Run | Wall clock | pHash | RMS | rgb_sha256 |
| --- | --- | --- | --- | --- |
| 1 | 91.5 s | 0/64 | 0.0000 | 6d5d56188bc00157… |
| 2 | 89.3 s | 0/64 | 0.0000 | 6d5d56188bc00157… |
| 3 | 90.1 s | 0/64 | 0.0000 | 6d5d56188bc00157… |
| verify | 88.3 s | 0/64 | 0.0000 | 6d5d56188bc00157… |

All runs produced **the same image**. The timing spread (`89.3 – 91.5 s, ±1.2 %`) is driver/clock noise, not
numerical drift.

## Reproducing

```powershell
.\verify.bat                       # all three layers, ~20 min
.\verify.bat -Layer static -Quick  # file checks only, seconds
.\verify.bat -Layer runtime        # stack checks only
.\verify.bat -MakeBaseline         # after a GPU or driver change
```

Artifacts land in `run\verify\`: `static.txt`, `runtime.txt`, `e2e.txt`, and the rendered PNG.

## What this report does NOT claim

- It does not claim equivalence with other GPUs, drivers or CUDA builds — re-baseline instead.
- It does not claim the GGUF is bit-identical to the upstream fp16 model. Q6_K is a lossy quant; the
  report only proves *this bundle is deterministic and unmodified*.
- Timing numbers are for this machine only. See the README table for the same caveat.