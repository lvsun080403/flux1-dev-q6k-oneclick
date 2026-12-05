#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
三重交叉验证实现（由 verify.ps1 调用，也可独立跑）

  A 静态层 static : 权重文件 size + SHA256 全量校验、容器头解析、张量清单摘要
  B 运行层 runtime: Python / torch / CUDA / 算力等级、ComfyUI 节点表、GGUF 补丁标记
  C 端到端 e2e   : 固定 prompt+seed+size+steps 出图，与 baseline 做 pHash/RMS 比对并记性能

三层的意义不同，必须交叉看：
  A 过 + B 过 + C 过  -> 可复现（本机与 baseline 同一套数值行为）
  A 过 + B 过 + C 挂  -> 权重没问题，行为漂移：驱动/算力/torch 或采样参数变了
  A 挂                -> 权重被动过，后面两层不用看
  A 过 + B 挂         -> 环境装错（版本/节点/补丁），C 一定不可信

退出码: 0 全通过 / 1 有 FAIL / 2 参数错误
"""
import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys
import time
import urllib.request
import urllib.parse

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CHECKS = []


def add(layer, name, status, detail="", value=None):
    CHECKS.append({"layer": layer, "name": name, "status": status,
                   "detail": detail, "value": value})
    color = {"PASS": "\033[92m", "FAIL": "\033[91m", "WARN": "\033[93m",
             "SKIP": "\033[90m"}.get(status, "")
    print(f"  {color}{status:4}\033[0m {name}" + (f"  —  {detail}" if detail else ""), flush=True)


def sha256_of(path, block=8 * 1024 * 1024):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(block)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


# ---------------------------------------------------------------- A 静态层
def read_gguf_header(path):
    """返回 (magic, version, tensor_count, kv_count)。GGUF 头是 magic+ver+tensor_count+kv_count。"""
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:4] != b"GGUF":
        return None
    ver = struct.unpack("<I", head[4:8])[0]
    n_tensors = struct.unpack("<Q", head[8:16])[0]
    n_kv = struct.unpack("<Q", head[16:24])[0]
    return {"magic": head[:4].decode(), "version": ver,
            "tensor_count": n_tensors, "kv_count": n_kv}


def read_st_header(path):
    """safetensors: 8 字节小端 header 长度 + JSON header。返回 (tensor_count, dtype_set)。"""
    with open(path, "rb") as f:
        n = struct.unpack("<Q", f.read(8))[0]
        if n <= 0 or n > 200 * 1024 * 1024:
            raise ValueError(f"header 长度异常: {n}")
        hdr = json.loads(f.read(n).decode("utf-8"))
    meta = hdr.pop("__metadata__", None)
    dtypes = sorted({v.get("dtype") for v in hdr.values() if isinstance(v, dict)})
    return {"tensor_count": len(hdr), "dtypes": dtypes, "metadata": bool(meta)}


def layer_static(manifest, models_root, quick=False):
    print("\n\033[1m[A] 静态层：权重完整性（size + SHA256 + 容器头）\033[0m")
    all_ok = True
    for spec in manifest["files"]:
        name = spec["name"]
        path = os.path.join(models_root, spec.get("dir", ""), name)
        if not os.path.exists(path):
            add("static", f"{name} 存在性", "FAIL", "文件缺失")
            all_ok = False
            continue
        size = os.path.getsize(path)
        if size != int(spec["size"]):
            add("static", f"{name} 字节数", "FAIL", f"{size} != {spec['size']}")
            all_ok = False
            continue
        add("static", f"{name} 字节数", "PASS", f"{size:,} B")

        if quick:
            add("static", f"{name} SHA256", "SKIP", "--quick 模式跳过")
        else:
            t0 = time.time()
            got = sha256_of(path)
            if got.lower() == spec["sha256"].lower():
                add("static", f"{name} SHA256", "PASS",
                    f"{got[:16]}… ({time.time() - t0:.1f}s)")
            else:
                add("static", f"{name} SHA256", "FAIL",
                    f"期望 {spec['sha256'][:16]}… 实际 {got[:16]}…")
                all_ok = False

        try:
            if name.endswith(".gguf"):
                hdr = read_gguf_header(path)
                if not hdr:
                    add("static", f"{name} GGUF 头", "FAIL", "magic 不是 GGUF")
                    all_ok = False
                else:
                    add("static", f"{name} GGUF 头", "PASS",
                        f"v{hdr['version']} / {hdr['tensor_count']} tensors / {hdr['kv_count']} kv")
            elif name.endswith(".safetensors"):
                st = read_st_header(path)
                add("static", f"{name} 张量表", "PASS",
                    f"{st['tensor_count']} tensors / {','.join(st['dtypes'])}")
        except Exception as e:  # noqa: BLE001
            add("static", f"{name} 容器头", "FAIL", str(e))
            all_ok = False
    return all_ok


# ---------------------------------------------------------------- B 运行层
def run_json(cmd, timeout=120):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


RUNTIME_PROBE = r"""
import json, sys
out = {}
try:
    import torch
    out["torch"] = torch.__version__
    out["cuda_build"] = torch.version.cuda
    out["cuda_avail"] = bool(torch.cuda.is_available())
    if out["cuda_avail"]:
        out["device"] = torch.cuda.get_device_name(0)
        cc = torch.cuda.get_device_capability(0)
        out["cap"] = [cc[0], cc[1]]
        out["vram_gib"] = round(torch.cuda.get_device_properties(0).total_memory / 2**30, 2)
except Exception as e:
    out["torch_error"] = str(e)
try:
    import numpy, PIL
    out["numpy"] = numpy.__version__
    out["pillow"] = PIL.__version__
except Exception as e:
    out["lib_error"] = str(e)
print(json.dumps(out))
"""


def layer_runtime(manifest, venv_py, comfy_url, timeout=30):
    print("\n\033[1m[B] 运行层：引擎版本 / 算力等级 / 节点表 / 补丁\033[0m")
    all_ok = True
    req = manifest.get("requirements", {})
    want_torch = req.get("torch", "")

    if not os.path.exists(venv_py):
        add("runtime", "venv python", "FAIL", f"找不到 {venv_py}")
        return False
    code, out = run_json([venv_py, "-c", RUNTIME_PROBE])
    try:
        info = json.loads(out.strip().splitlines()[-1])
    except Exception:
        add("runtime", "运行时探针", "FAIL", out.strip()[:200])
        return False

    if info.get("torch"):
        t = info["torch"]
        if want_torch and t != want_torch:
            add("runtime", "torch 版本", "FAIL", f"{t} != 期望 {want_torch}")
            all_ok = False
        else:
            add("runtime", "torch 版本", "PASS", t)
        if info.get("cuda_avail"):
            add("runtime", "CUDA 可用", "PASS",
                f"build {info.get('cuda_build')} / {info.get('device')} / "
                f"sm_{info['cap'][0]}{info['cap'][1]} / {info.get('vram_gib')} GiB")
            cb = str(info.get("cuda_build") or "")
            if cb and cb.startswith("12") and info["cap"][0] >= 12:
                add("runtime", "CUDA 版本匹配算力", "WARN",
                    f"sm_{info['cap'][0]}{info['cap'][1]} 用 cu{cb.replace('.', '')} 会退回通用 kernel，性能显著下降")
                all_ok = bool(all_ok)
        else:
            add("runtime", "CUDA 可用", "FAIL", "torch.cuda.is_available() 为 False")
            all_ok = False
    else:
        add("runtime", "torch 导入", "FAIL", info.get("torch_error", "未知"))
        all_ok = False

    if info.get("numpy"):
        add("runtime", "numpy / pillow", "PASS", f"{info.get('numpy')} / {info.get('pillow')}")

    # ComfyUI 节点表
    try:
        with urllib.request.urlopen(comfy_url + "/object_info", timeout=90) as r:
            oi = json.loads(r.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        add("runtime", "ComfyUI /object_info", "FAIL", f"{comfy_url} 不可达: {e}")
        return False
    add("runtime", "ComfyUI /object_info", "PASS", f"{len(oi)} 个节点类")

    backend = manifest["package"].get("backend", "flux")
    need = ["UnetLoaderGGUF", "VAELoader"]
    if backend == "flux":
        need += ["DualCLIPLoader", "KSampler", "EmptyLatentImage"]
    else:
        need += ["CLIPLoader", "ModelSamplingAuraFlow", "BetaSamplingScheduler",
                 "SamplerCustomAdvanced", "CFGGuider", "EmptySD3LatentImage"]
    for n in need:
        if n in oi:
            add("runtime", f"节点 {n}", "PASS")
        else:
            add("runtime", f"节点 {n}", "FAIL", "缺失（GGUF 或核心节点没装好）")
            all_ok = False

    # chroma 的 CLIPLoader 是否支持 type=chroma
    if backend == "chroma" and "CLIPLoader" in oi:
        try:
            types = oi["CLIPLoader"]["input"]["required"]["type"][0]
            if "chroma" in types:
                add("runtime", "CLIPLoader 支持 chroma", "PASS")
            else:
                add("runtime", "CLIPLoader 支持 chroma", "FAIL", f"可选值: {types}")
                all_ok = False
        except Exception:
            add("runtime", "CLIPLoader 支持 chroma", "WARN", "无法解析节点定义")

    # GGUF 补丁
    return all_ok


def layer_patch(comfy_dir):
    nodes_py = os.path.join(comfy_dir, "custom_nodes", "ComfyUI-GGUF", "nodes.py")
    print("\n\033[1m[B2] 兼容补丁：ComfyUI-GGUF unpatch_model\033[0m")
    if not os.path.exists(nodes_py):
        add("runtime", "GGUF nodes.py", "FAIL", f"缺失 {nodes_py}")
        return False
    txt = open(nodes_py, "r", encoding="utf-8", errors="replace").read()
    if "# [bundle-patch]" in txt:
        add("runtime", "GGUF 补丁标记", "PASS", "已打 patch（device_to=None）")
        return True
    if "super().unpatch_model(device_to=device_to" in txt:
        add("runtime", "GGUF 补丁标记", "FAIL",
            "未打补丁，DynamicVRAM 下出图会 0xC0000005 崩溃")
        return False
    add("runtime", "GGUF 补丁标记", "WARN", "未找到目标语句，上游可能已改")
    return True


# ---------------------------------------------------------------- C 端到端层
def dct2(a):
    import numpy as np
    n, m = a.shape
    C = np.zeros((n, n))
    for u in range(n):
        for x in range(n):
            C[u, x] = np.cos((2 * x + 1) * u * np.pi / (2 * n))
        C[u] *= (np.sqrt(1.0 / n) if u == 0 else np.sqrt(2.0 / n))
    return C @ a @ C.T


def phash_bits(img, hs=8, ws=8, size=32):
    import numpy as np
    im = img.convert("L").resize((size, size))
    a = np.asarray(im, dtype=np.float64)
    d = dct2(a)[:hs, :ws]
    med = np.median(d[1:, :])
    return (d > med).flatten()


def hamming(a, b):
    return int((a != b).sum())


def rms_diff(img_a, img_b):
    import numpy as np
    a = np.asarray(img_a.convert("RGB").resize((256, 256)), dtype=np.float64)
    b = np.asarray(img_b.convert("RGB").resize((256, 256)), dtype=np.float64)
    return float(np.sqrt(((a - b) ** 2).mean()) / 255.0)


def gen_once(gateway_mod, manifest, comfy_url, prompt, seed, size, steps, cfg=None, timeout=900):
    gw = gateway_mod
    pkg = manifest["package"]
    backend = pkg.get("backend", "flux")
    cfg = pkg.get("default_cfg", 1.0) if cfg is None else cfg
    unet = manifest["files"][0]["name"]
    if backend == "flux":
        g = gw.build_flux(prompt, "", size, size, steps, seed, cfg, "euler", "simple", unet)
    else:
        g = gw.build_chroma(prompt, "", size, size, steps, seed, cfg, "euler", "beta", unet)

    t0 = time.time()
    with urllib.request.urlopen(
        urllib.request.Request(comfy_url + "/prompt",
                               data=json.dumps({"prompt": g, "client_id": gw.CLIENT_ID}).encode(),
                               headers={"Content-Type": "application/json"}), timeout=120) as r:
        resp = json.loads(r.read().decode())
    pid = resp["prompt_id"]

    while time.time() - t0 < timeout:
        time.sleep(1.5)
        try:
            with urllib.request.urlopen(f"{comfy_url}/history/{pid}", timeout=20) as r:
                h = json.loads(r.read().decode())
        except Exception:
            continue
        if pid in h:
            st = h[pid].get("status", {})
            if st.get("completed") or st.get("status_str") == "success":
                outs = h[pid].get("outputs", {})
                names = []
                for node in outs.values():
                    for im in node.get("images", []):
                        names.append((im.get("filename"), im.get("subfolder", ""), im.get("type", "output")))
                if not names:
                    raise RuntimeError(f"任务完成但没有图像输出: {json.dumps(st)[:300]}")
                fn, sub, typ = names[0]
                q = urllib.parse.urlencode({"filename": fn, "subfolder": sub, "type": typ})
                with urllib.request.urlopen(f"{comfy_url}/view?{q}", timeout=120) as r:
                    return r.read(), time.time() - t0
    raise TimeoutError(f"{timeout}s 内未出图")


def layer_e2e(manifest, comfy_url, venv_py, baselines_dir, make_baseline=False, seed=12345):
    print("\n\033[1m[C] 端到端层：固定种子出图 + 与 baseline 比对\033[0m")
    pkg = manifest["package"]
    prompt = pkg.get("verify_prompt") or \
        "a weathered brass pocket watch on wet black stone, macro photograph, sharp focus, studio rim light"
    size = int(pkg.get("default_size", 1024))
    steps = int(pkg.get("default_steps", 20))
    slug = pkg["slug"]

    import importlib.util
    spec = importlib.util.spec_from_file_location("gw_bundle", os.path.join(ROOT, "gateway.py"))
    gw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gw)  # gateway 有 __main__ 保护，安全

    outdir = os.path.join(ROOT, "run")
    os.makedirs(outdir, exist_ok=True)
    print(f"  提交任务: {size}x{size} / {steps} steps / seed {seed}")
    cold = None
    runs = []
    if make_baseline:
        # 建基准时必须先做一遍冷启动预热：第一遍要把 GGUF 权重从磁盘搬进显存，
        # 耗时包含 IO，不能作为"稳态性能"的基准值，否则以后每次都要跟这个虚高的
        # 数字比，比值永远 <1 且会被误判为"性能偏差"。
        print("  [基准] 第 1 遍：冷启动预热（权重首次载入显存），耗时不计入基准")
        try:
            _b0, cold = gen_once(gw, manifest, comfy_url, prompt, seed, size, steps)
            print(f"  [基准] 预热完成 {cold:.1f}s，开始测量稳态")
        except Exception as e:  # noqa: BLE001
            add("e2e", "预热出图", "FAIL", str(e)[:300])
            return False

    # 稳态测量：建基准时连跑 3 遍取中位数，验证时跑 1 遍。
    # 为什么要三遍：这台机器 15.4 GB 内存要同时伺候 9.18 GB 的 Q6_K 权重，
    # 单遍采样测得 125.3 s，紧接着的两遍却是 89.3 s / 90.0 s —— 基准一旦偏高，
    # 以后每次验证都会报"比基准快 29%"，把一个健康的部署判成不可复现。
    reps = 3 if make_baseline else 1
    blob = None
    elapsed = 0.0
    for _i in range(reps):
        try:
            blob, elapsed = gen_once(gw, manifest, comfy_url, prompt, seed, size, steps)
        except Exception as e:  # noqa: BLE001
            add("e2e", "出图", "FAIL", str(e)[:300])
            return False
        runs.append(round(elapsed, 1))
        if reps > 1:
            print(f"  [基准] 稳态第 {_i + 1}/{reps} 遍：{elapsed:.1f}s")
    if reps > 1:
        srt = sorted(runs)
        elapsed = srt[len(srt) // 2]
        print(f"  [基准] 三遍 {runs} → 取中位数 {elapsed:.1f}s 作为基准耗时")

    from PIL import Image
    import io
    img = Image.open(io.BytesIO(blob)).convert("RGB")
    fresh = os.path.join(outdir, f"verify_{slug}_{int(time.time())}.png")
    img.save(fresh)
    add("e2e", "出图成功", "PASS", f"{img.width}x{img.height} / {elapsed:.1f}s -> {os.path.basename(fresh)}")

    if img.width != size or img.height != size:
        add("e2e", "输出尺寸", "FAIL", f"{img.width}x{img.height} != {size}x{size}")
        return False
    add("e2e", "输出尺寸", "PASS", f"{size}x{size}")

    os.makedirs(baselines_dir, exist_ok=True)
    bpath = os.path.join(baselines_dir, "baseline.json")
    bits = phash_bits(img)
    phash_hex = "".join("1" if b else "0" for b in bits)
    cur = {"slug": slug, "prompt": prompt, "seed": seed, "size": size, "steps": steps,
           "image": os.path.basename(fresh), "phash": phash_hex,
           "rgb_sha256": hashlib.sha256(blob).hexdigest(), "elapsed_s": round(elapsed, 1),
           "runs": runs,
           "cold_s": None if cold is None else round(cold, 1),
           "created_at": time.strftime("%Y-%m-%dT%H:%M:%S")}

    if make_baseline or not os.path.exists(bpath):
        with open(bpath, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False, indent=2)
        import shutil
        shutil.copy2(fresh, os.path.join(baselines_dir, f"{slug}_baseline.png"))
        add("e2e", "baseline", "PASS", "已建立基准（下次运行开始比对）")
        return True

    base = json.load(open(bpath, encoding="utf-8"))
    for k, label in (("seed", "种子"), ("size", "尺寸"), ("steps", "步数"), ("prompt", "提示词")):
        if base.get(k) != cur[k]:
            add("e2e", f"基准参数 {label}", "FAIL", f"{base.get(k)!r} != {cur[k]!r}")
            return False
    add("e2e", "基准参数一致", "PASS", f"seed={seed} size={size} steps={steps}")

    bb = [c == "1" for c in base["phash"]]
    dist = hamming(bits, bb)
    if dist <= 10:
        add("e2e", "感知哈希", "PASS", f"汉明距离 {dist}/64（≤10 判定一致）")
    elif dist <= 20:
        add("e2e", "感知哈希", "WARN", f"汉明距离 {dist}/64（11-20：有细微差异，可能是驱动/内核变体）")
    else:
        add("e2e", "感知哈希", "FAIL", f"汉明距离 {dist}/64（>20：画面结构已不同）")
        return False

    bimg_path = os.path.join(baselines_dir, base.get("image", ""))
    if not os.path.exists(bimg_path):
        cand = [p for p in os.listdir(baselines_dir) if p.endswith(".png")]
        bimg_path = os.path.join(baselines_dir, cand[0]) if cand else ""
    if bimg_path and os.path.exists(bimg_path):
        from PIL import Image as _I
        bimg = _I.open(bimg_path).convert("RGB")
        r = rms_diff(img, bimg)
        if r <= 0.10:
            add("e2e", "像素 RMS", "PASS", f"{r:.4f}（≤0.10）")
        elif r <= 0.20:
            add("e2e", "像素 RMS", "WARN", f"{r:.4f}（0.10-0.20）")
        else:
            add("e2e", "像素 RMS", "FAIL", f"{r:.4f}（>0.20）")

    ratio = elapsed / max(0.1, base.get("elapsed_s", elapsed))
    # 判据为什么放到 0.5~2.0：这台机器只有 15.4 GB 系统内存，Q6_K 权重是靠 mmap
    # 从页缓存喂给显存的，系统内存被别的程序挤占时权重会重新读盘，同一 prompt
    # 同一 seed 的耗时在实测中于 65~115 s 之间浮动（±40%）。像素级结果却完全
    # 一致（RMS 0.0000 / pHash 汉明距离 0），所以"确定性"由 C 层像素比对保证，
    # 性能一项只做量级核对，避免把环境噪声误报成"不可复现"。
    if 0.5 <= ratio <= 2.0:
        add("e2e", "性能复现", "PASS",
            f"{elapsed:.1f}s vs 基准 {base.get('elapsed_s')}s（比值 {ratio:.2f}）")
    else:
        add("e2e", "性能复现", "WARN",
            f"{elapsed:.1f}s vs 基准 {base.get('elapsed_s')}s（比值 {ratio:.2f}，超出 0.5-2.0）")
    return True


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=os.path.join(ROOT, "config", "manifest.json"))
    ap.add_argument("--layer", default="all", choices=["all", "static", "runtime", "e2e"])
    ap.add_argument("--models-root", default="")
    ap.add_argument("--venv-py", default="")
    ap.add_argument("--comfy", default="")
    ap.add_argument("--comfy-dir", default="")
    ap.add_argument("--report", default=os.path.join(ROOT, "run", "verify-report.json"))
    ap.add_argument("--quick", action="store_true", help="静态层只比字节数，不算 SHA256")
    ap.add_argument("--make-baseline", action="store_true")
    ap.add_argument("--seed", type=int, default=12345)
    args = ap.parse_args()

    if not os.path.exists(args.manifest):
        print(f"清单不存在: {args.manifest}")
        return 2
    manifest = json.load(open(args.manifest, encoding="utf-8-sig"))
    pkg = manifest["package"]

    stamp_path = os.path.join(ROOT, "config", "install.stamp.json")
    stamp = {}
    if os.path.exists(stamp_path):
        try:
            stamp = json.load(open(stamp_path, encoding="utf-8-sig"))
        except Exception:
            stamp = {}

    models_root = args.models_root or stamp.get("models_root") or \
        os.path.join(pkg.get("installed_hint", ""), "ComfyUI", "models")
    venv_py = args.venv_py or os.path.join(stamp.get("venv") or
                                          os.path.join(pkg.get("installed_hint", ""), "venv"),
                                          "Scripts", "python.exe")
    comfy_dir = args.comfy_dir or stamp.get("comfy_dir") or \
        os.path.join(pkg.get("installed_hint", ""), "ComfyUI")
    comfy_url = args.comfy or f"http://127.0.0.1:{pkg.get('comfy_port', 8188)}"

    print("=" * 66)
    print(f"  {pkg['name']} · 三重交叉验证")
    print(f"  包: {ROOT}")
    print(f"  模型根: {models_root}")
    print(f"  引擎: {comfy_url}")
    print("=" * 66)

    ok_all = True
    if args.layer in ("all", "static"):
        ok_all &= layer_static(manifest, models_root, args.quick)
    if args.layer in ("all", "runtime"):
        ok_all &= layer_runtime(manifest, venv_py, comfy_url)
        ok_all &= layer_patch(comfy_dir)
    if args.layer in ("all", "e2e"):
        ok_all &= layer_e2e(manifest, comfy_url, venv_py,
                            os.path.join(ROOT, "baseline"),
                            args.make_baseline, args.seed)

    counts = {}
    for c in CHECKS:
        counts[c["status"]] = counts.get(c["status"], 0) + 1

    print("\n" + "=" * 66)
    verdict = "PASS" if ok_all and counts.get("FAIL", 0) == 0 else "FAIL"
    print(f"  汇总: PASS {counts.get('PASS', 0)} / WARN {counts.get('WARN', 0)} / "
          f"FAIL {counts.get('FAIL', 0)} / SKIP {counts.get('SKIP', 0)}")
    print(f"  结论: {verdict}")
    print("=" * 66)

    os.makedirs(os.path.dirname(args.report), exist_ok=True)
    json.dump({"package": pkg["name"], "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "verdict": verdict, "counts": counts, "checks": CHECKS},
              open(args.report, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"报告: {args.report}")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
