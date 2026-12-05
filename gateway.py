#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ComfyUI -> OpenAI 兼容网关
把本地 ComfyUI 的 FLUX.1-dev(Q6_K GGUF) / Chroma1-HD(Q6_K GGUF) 出图能力
包装成 /v1/chat/completions，好让 DSH(DeepSeek Harness) 的本地模型开关直接拉起。

端点:
  GET  /health            -> {"status":"ok"}
  GET  /metrics           -> Prometheus 文本(请求计数)
  GET  /v1/models         -> 模型列表
  POST /v1/chat/completions  (支持 stream=true SSE)
  GET  /files/<name>      -> 出图文件
"""
import argparse
import base64
import io
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
import uuid
import urllib.parse
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CFG = {
    "comfy": "http://127.0.0.1:8188",
    "host": "127.0.0.1",
    "port": 18210,
    "api_key": "",
    "outdir": "",
    "comfy_python": "",
}
STATE = {"start": time.time(), "requests": 0, "images": 0, "errors": 0, "last": ""}
LOCK = threading.Lock()
OI_CACHE = {"data": None, "ts": 0}
CLIENT_ID = str(uuid.uuid4())

MODELS = {
    "flux-dev-q6k": {
        "label": "FLUX.1-dev Q6_K",
        "arch": "flux",
        "unet": "flux1-dev-Q6_K.gguf",
        "size": 1024,
        "steps": 20,
        "cfg": 1.0,
    },
    "chroma1-hd-q6k": {
        "label": "Chroma1-HD Q6_K",
        "arch": "chroma",
        "unet": "Chroma1-HD-Q6_K.gguf",
        "size": 1152,
        "steps": 26,
        "cfg": 3.8,
    },
}

# ---------------------------------------------------------------- 基础 HTTP

# Windows 注册表里若有 IE 代理，urllib 默认 opener 会把 127.0.0.1 也送去代理，
# 于是本机 ComfyUI 探测全部超时（实测默认 opener 2.1 s 报 10061，禁代理 17 ms 通）。
# 本服务只跟本机回环通信，一律绕开代理。
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def _req(url, payload=None, timeout=60, key=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    with _OPENER.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _bytes(url, timeout=180):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


_COMFY_PROBE = {"t": 0.0, "ok": False}


def comfy_alive():
    # 只读后台线程维护的状态。/health 必须毫秒级返回：插件的探活超时是
    # 700 ms（lib/index.js:251），而 ComfyUI 出图时 /system_stats 会挂住数秒，
    # 一旦在请求里同步探测，health 就超时，插件随即判 running=false。
    return _COMFY_PROBE["ok"]


def _comfy_probe_loop():
    while True:
        ok = False
        try:
            _req(CFG["comfy"] + "/system_stats", timeout=2)
            ok = True
        except Exception:
            ok = False
        _COMFY_PROBE["t"] = time.time()
        _COMFY_PROBE["ok"] = ok
        time.sleep(5)


_COMFY_LOCK = threading.Lock()


def spawn_comfy(wait=180):
    """ComfyUI 不在线时自己拉起来（另一个端口被关掉后仍能继续出图）。"""
    cdir = CFG.get("comfy_dir") or ""
    py = CFG.get("comfy_python") or sys.executable
    if not cdir or not os.path.isfile(os.path.join(cdir, "main.py")):
        return False
    with _COMFY_LOCK:
        if comfy_alive():
            return True
        try:
            cport = int(CFG["comfy"].rsplit(":", 1)[1].split("/")[0])
        except Exception:
            cport = 8188
        logf = os.path.join(cdir, "comfy.boot.log")
        args = [py, os.path.join(cdir, "main.py"), "--listen", "127.0.0.1",
                "--port", str(cport), "--reserve-vram", str(CFG.get("reserve_vram") or 0.6),
                "--disable-auto-launch"]
        flags = 0
        if os.name == "nt":
            flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        try:
            with open(logf, "ab") as lf:
                subprocess.Popen(args, cwd=cdir, stdout=lf, stderr=lf,
                                 creationflags=flags, close_fds=True)
        except Exception:
            return False
        t0 = time.time()
        while time.time() - t0 < wait:
            if comfy_alive():
                threading.Thread(target=_adopt_loop, args=(cport, 8, 2.0), daemon=True).start()
                return True
            time.sleep(3)
    return False


def ensure_comfy():
    return True if comfy_alive() else spawn_comfy()


def object_info(refresh=False):
    now = time.time()
    if not refresh and OI_CACHE["data"] and now - OI_CACHE["ts"] < 300:
        return OI_CACHE["data"]
    data = _req(CFG["comfy"] + "/object_info", timeout=60)
    OI_CACHE["data"] = data
    OI_CACHE["ts"] = now
    return data


def conform(graph, oi):
    """按 /object_info 剪掉不存在的输入字段、补必填默认值，避免版本差异报 node error。"""
    out = {}
    for nid, node in graph.items():
        ct = node["class_type"]
        spec = (oi.get(ct) or {}).get("input") or {}
        req = spec.get("required") or {}
        opt = spec.get("optional") or {}
        allowed = set(req) | set(opt)
        inputs = {k: v for k, v in node["inputs"].items() if k in allowed}
        for k, spec_v in req.items():
            if k in inputs:
                continue
            if isinstance(spec_v, list) and spec_v:
                first = spec_v[0]
                if isinstance(first, list) and first:
                    inputs[k] = first[0]
                elif isinstance(first, str) and len(spec_v) > 1 and isinstance(spec_v[1], dict):
                    d = spec_v[1]
                    if "default" in d:
                        inputs[k] = d["default"]
                    elif first == "INT":
                        inputs[k] = d.get("min", 0)
                    elif first == "FLOAT":
                        inputs[k] = d.get("min", 0.0)
                    elif first == "STRING":
                        inputs[k] = ""
        for k, spec_v in opt.items():
            if k in inputs:
                continue
            if isinstance(spec_v, list) and spec_v:
                first = spec_v[0]
                if isinstance(first, list) and first:
                    inputs[k] = first[0]
        out[nid] = {"class_type": ct, "inputs": inputs}
    return out


# ---------------------------------------------------------------- graph 构造

def build_flux(p, neg, w, h, steps, seed, cfg, sampler, scheduler, unet):
    return {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": unet}},
        "2": {"class_type": "DualCLIPLoader", "inputs": {
            "clip_name1": "t5xxl_fp8_e4m3fn.safetensors",
            "clip_name2": "clip_l.safetensors",
            "type": "flux",
            "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "ae.safetensors"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": p, "clip": ["2", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": neg, "clip": ["2", 0]}},
        "6": {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "7": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "positive": ["4", 0], "negative": ["5", 0],
            "latent_image": ["6", 0], "seed": seed, "steps": steps, "cfg": cfg,
            "sampler_name": sampler, "scheduler": scheduler, "denoise": 1.0}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "dsh_flux"}},
    }


def build_chroma(p, neg, w, h, steps, seed, cfg, sampler, scheduler, unet):
    return {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": unet}},
        "2": {"class_type": "CLIPLoader", "inputs": {
            "clip_name": "t5xxl_fp8_e4m3fn.safetensors",
            "type": "chroma",
            "device": "default"}},
        "3": {"class_type": "T5TokenizerOptions", "inputs": {
            "clip": ["2", 0], "min_padding": 0, "min_length": 0}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": p, "clip": ["3", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": neg, "clip": ["3", 0]}},
        "6": {"class_type": "VAELoader", "inputs": {"vae_name": "ae.safetensors"}},
        "7": {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "8": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 1.0}},
        "9": {"class_type": "CFGGuider", "inputs": {
            "model": ["8", 0], "positive": ["4", 0], "negative": ["5", 0], "cfg": cfg}},
        "10": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": sampler}},
        "11": {"class_type": "BetaSamplingScheduler", "inputs": {
            "model": ["8", 0], "steps": steps, "alpha": 0.45, "beta": 0.45}},
        "12": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "13": {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["12", 0], "guider": ["9", 0], "sampler": ["10", 0],
            "sigmas": ["11", 0], "latent_image": ["7", 0]}},
        "14": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["6", 0]}},
        "15": {"class_type": "SaveImage", "inputs": {"images": ["14", 0], "filename_prefix": "dsh_chroma"}},
    }


# ---------------------------------------------------------------- 参数解析

PARAM_RE = re.compile(
    r"""(?ix)
    --(?P<k>w|width|h|height|size|steps|seed|cfg|neg|negative|sampler|scheduler)
    [\s=:]+
    (?P<v>"[^"]*"|'[^']*'|[^\s]+)
    """)


def parse_request(text):
    """从聊天文本里抽出 prompt 与 --参数。"""
    params = {}
    for m in PARAM_RE.finditer(text or ""):
        k = m.group("k").lower()
        v = m.group("v").strip().strip('"').strip("'")
        params[k] = v
    prompt = PARAM_RE.sub(" ", text or "").strip()

    cmd = None
    m = re.match(r"(?i)^/(flux|chroma)\b\s*", prompt)
    if m:
        cmd = m.group(1).lower()
        prompt = prompt[m.end():].strip()

    w = h = None
    if "size" in params and re.match(r"^\d+x\d+$", params["size"]):
        w, h = [int(x) for x in params["size"].lower().split("x")]
    if params.get("w"): w = int(re.sub(r"\D", "", params["w"]) or 0) or None
    if params.get("width"): w = int(re.sub(r"\D", "", params["width"]) or 0) or None
    if params.get("h"): h = int(re.sub(r"\D", "", params["h"]) or 0) or None
    if params.get("height"): h = int(re.sub(r"\D", "", params["height"]) or 0) or None

    def num(key, cast, default):
        if key in params:
            try:
                return cast(params[key])
            except Exception:
                return default
        return default

    return {
        "prompt": prompt,
        "cmd": cmd,
        "w": w, "h": h,
        "steps": num("steps", int, None),
        "seed": num("seed", int, None),
        "cfg": num("cfg", float, None),
        "neg": params.get("neg") or params.get("negative") or "",
        "sampler": params.get("sampler"),
        "scheduler": params.get("scheduler"),
    }


AUX_TEXT = (
    "这是本地出图模型（FLUX.1-dev Q6_K / Chroma1-HD Q6_K），直接描述画面即可。\n\n"
    "示例：`一只橘猫坐在窗台上，午后阳光，浅景深`\n"
    "指定模型：`/chroma 赛博朋克城市夜景，霓虹灯，超广角`\n"
    "可选参数：`--w 1024 --h 1024 --steps 26 --seed 123 --neg \"糊, 低质量\"`"
)


def is_aux_request(body, text):
    """DSH 的标题/摘要/快捷动作请求：不触发 60 秒出图。"""
    sys_len = 0
    for m in body.get("messages") or []:
        if m.get("role") == "system":
            c = m.get("content")
            if isinstance(c, str):
                sys_len += len(c)
            elif isinstance(c, list):
                for p in c:
                    if isinstance(p, dict):
                        sys_len += len(p.get("text") or "")
    mt = body.get("max_tokens") or 0
    try:
        mt = int(mt)
    except Exception:
        mt = 0
    if sys_len < 600 and 0 < mt <= 512:
        return True
    if not text or len(text) < 2:
        return True
    return False


def last_user_text(messages):
    texts = []
    for m in messages or []:
        if m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, str):
            texts.append(c)
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and part.get("type") in ("text", "input_text"):
                    texts.append(part.get("text") or "")
    return texts[-1] if texts else ""


# ---------------------------------------------------------------- 出图

def run_prompt(model_id, req):
    ensure_comfy()
    spec = MODELS.get(model_id) or MODELS.get(CFG.get("default_model") or "") or MODELS["flux-dev-q6k"]
    arch = spec["arch"]
    if req.get("cmd"):
        arch = req["cmd"]
        if arch == "chroma":
            spec = MODELS["chroma1-hd-q6k"]
        else:
            spec = MODELS["flux-dev-q6k"]

    w = req["w"] or spec["size"]
    h = req["h"] or spec["size"]
    # 贴到 64 的倍数，限制范围
    w = max(256, min(2048, int(round(w / 64.0)) * 64))
    h = max(256, min(2048, int(round(h / 64.0)) * 64))
    steps = req["steps"] or spec["steps"]
    cfg = req["cfg"] if req["cfg"] is not None else spec["cfg"]
    seed = req["seed"] if req["seed"] is not None else random.randint(1, 2 ** 31 - 1)
    sampler = req["sampler"] or "euler"
    scheduler = req["scheduler"] or ("simple" if arch == "flux" else "beta")

    if arch == "chroma":
        graph = build_chroma(req["prompt"], req["neg"], w, h, steps, seed, cfg, sampler, scheduler, spec["unet"])
    else:
        graph = build_flux(req["prompt"], req["neg"], w, h, steps, seed, cfg, sampler, scheduler, spec["unet"])

    graph = conform(graph, object_info())
    t0 = time.time()
    pid = _req(CFG["comfy"] + "/prompt", {"prompt": graph, "client_id": CLIENT_ID}, timeout=120)["prompt_id"]

    deadline = t0 + 1800
    files = []
    while time.time() < deadline:
        time.sleep(0.4)
        try:
            hist = _req(CFG["comfy"] + "/history/" + pid, timeout=30)
        except Exception:
            continue
        if pid in hist:
            entry = hist[pid]
            status = (entry.get("status") or {})
            if status.get("status_str") == "error":
                msgs = json.dumps(status.get("messages") or [], ensure_ascii=False)[:800]
                raise RuntimeError("comfy error: " + msgs)
            for _, out in (entry.get("outputs") or {}).items():
                for img in (out.get("images") or []):
                    files.append(img)
            if files:
                break
    if not files:
        raise TimeoutError("no image before deadline")
    return {"files": files, "graph": graph, "seed": seed, "w": w, "h": h,
            "steps": steps, "cfg": cfg, "arch": arch, "seconds": round(time.time() - t0, 1)}


def save_local(img):
    q = urllib.parse.urlencode({
        "filename": img["filename"],
        "subfolder": img.get("subfolder", ""),
        "type": img.get("type", "output"),
    })
    blob = _bytes(CFG["comfy"] + "/view?" + q)
    name = img["filename"]
    dst = os.path.join(CFG["outdir"], name) if CFG["outdir"] else None
    if dst:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(blob)
    return blob, dst


def thumb_data_uri(blob, box=640, quality=88):
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(blob)).convert("RGB")
        im.thumbnail((box, box), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return "data:image/png;base64," + base64.b64encode(blob).decode()


def build_content(model_id, req, res, inline_mode):
    parts = []
    for img in res["files"]:
        blob, dst = save_local(img)
        url = "http://%s:%d/files/%s" % (CFG["host"], CFG["port"], urllib.parse.quote(img["filename"]))
        # 默认只给可点开的 http 链接：base64 内联会把聊天上下文撑爆（1152px 图 ≈ 7.5 万 token）
        if inline_mode == "full":
            parts.append("![%s](data:image/png;base64,%s)" % (img["filename"], base64.b64encode(blob).decode()))
        elif inline_mode == "thumb":
            parts.append("![%s](%s)" % (img["filename"], thumb_data_uri(blob)))
        elif inline_mode == "url":
            parts.append("![%s](%s)" % (img["filename"], url))
        else:
            parts.append("图片: %s" % url)
        if dst:
            parts.append("文件: `%s`" % dst)
    meta = ("%s | %dx%d | steps %d | cfg %g | seed %d | %ss"
            % (MODELS["chroma1-hd-q6k"]["label"] if res["arch"] == "chroma" else MODELS["flux-dev-q6k"]["label"],
               res["w"], res["h"], res["steps"], res["cfg"], res["seed"], res["seconds"]))
    return "\n\n".join(parts) + "\n\n" + meta


# ---------------------------------------------------------------- HTTP 服务

def sse(handler, obj):
    handler.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
    handler.wfile.flush()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ComfyOpenAI/1.0"

    def log_message(self, fmt, *args):
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "run", "gateway.log"), "a", encoding="utf-8") as f:
                f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), fmt % args))
        except Exception:
            pass

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _text(self, code, text, ctype="text/plain; charset=utf-8"):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _auth_ok(self):
        if not CFG["api_key"]:
            return True
        h = self.headers.get("Authorization") or ""
        if not h:
            return True
        return h.replace("Bearer", "").strip() == CFG["api_key"]

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path in ("/health", "/healthz"):
            ok = comfy_alive()
            # status 恒为 ok：这是「网关进程活着」的语义。comfy 单独给字段。
            # 插件按 status=="ok" 判 running（lib/index.js:283），若把 comfy 状态
            # 混进 status，ComfyUI 冷启动那 10-20 秒里插件会误判成没起来。
            return self._json(200, {"status": "ok", "comfy": ok,
                                    "uptime": round(time.time() - STATE["start"], 1)})
        if path == "/metrics":
            with LOCK:
                body = ("# HELP gateway_requests_total total chat requests\n"
                        "# TYPE gateway_requests_total counter\n"
                        "gateway_requests_total %d\n"
                        "gateway_images_total %d\n"
                        "gateway_errors_total %d\n"
                        "gateway_uptime_seconds %d\n"
                        % (STATE["requests"], STATE["images"], STATE["errors"], int(time.time() - STATE["start"])))
            return self._text(200, body)
        if path in ("/v1/models", "/models"):
            now = int(time.time())
            data = []
            for mid, spec in MODELS.items():
                data.append({"id": mid, "object": "model", "created": now,
                             "owned_by": "local-comfyui", "name": spec["label"]})
            return self._json(200, {"object": "list", "data": data})
        if path.startswith("/files/"):
            name = urllib.parse.unquote(path[len("/files/"):])
            dst = os.path.join(CFG["outdir"], name)
            if os.path.isfile(dst):
                with open(dst, "rb") as f:
                    blob = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(blob)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(blob)
                return
            return self._json(404, {"error": "not found"})
        if path == "/":
            return self._text(200, "ComfyUI OpenAI gateway. POST /v1/chat/completions\n")
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path not in ("/v1/chat/completions", "/chat/completions"):
            return self._json(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            body = json.loads(raw.decode("utf-8-sig") or "{}")
        except Exception as e:
            return self._json(400, {"error": {"message": "bad json: %s" % e}})
        if not self._auth_ok():
            return self._json(401, {"error": {"message": "invalid api key"}})

        model_id = body.get("model") or "flux-dev-q6k"
        stream = bool(body.get("stream"))
        text = last_user_text(body.get("messages"))
        req = parse_request(text)
        aux = is_aux_request(body, text)
        with LOCK:
            STATE["requests"] += 1
            STATE["last"] = text[:200]

        cid = "chatcmpl-" + uuid.uuid4().hex[:24]
        created = int(time.time())

        if stream:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            base = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model_id}
            first = dict(base)
            first["choices"] = [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]
            sse(self, first)

            done = {"ok": False, "content": "", "err": None}
            box = {}

            def work():
                try:
                    if aux:
                        done["content"] = AUX_TEXT
                        done["ok"] = True
                        return
                    res = run_prompt(model_id, req)
                    done["content"] = build_content(model_id, req, res, body.get("inline") or "url")
                    box.update(res)
                    with LOCK:
                        STATE["images"] += 1
                    done["ok"] = True
                except Exception as e:
                    done["err"] = "%s: %s" % (type(e).__name__, e)
                    with LOCK:
                        STATE["errors"] += 1

            th = threading.Thread(target=work, daemon=True)
            th.start()
            # 逐字推进 + 保活，避免长时间静默被客户端判超时
            last = time.time()
            while th.is_alive():
                th.join(1.0)
                if time.time() - last >= 3.0:
                    ping = dict(base)
                    ping["choices"] = [{"index": 0, "delta": {"content": ""}, "finish_reason": None}]
                    try:
                        sse(self, ping)
                    except Exception:
                        return
                    last = time.time()

            if done["err"]:
                content = "生成失败: `%s`\n\n检查 ComfyUI 是否在 %s 运行、模型文件是否就位。" % (done["err"], CFG["comfy"])
            else:
                content = done["content"]
            # 分块发送，兼容各种 SSE 解析节奏
            step = 480
            for i in range(0, len(content), step):
                ch = dict(base)
                ch["choices"] = [{"index": 0, "delta": {"content": content[i:i + step]}, "finish_reason": None}]
                try:
                    sse(self, ch)
                except Exception:
                    return
            fin = dict(base)
            fin["choices"] = [{"index": 0, "delta": {}, "finish_reason": "stop"}]
            try:
                sse(self, fin)
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except Exception:
                pass
            return

        try:
            if aux:
                content = AUX_TEXT
                return self._json(200, {
                    "id": cid, "object": "chat.completion", "created": created, "model": model_id,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                                 "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                })
            res = run_prompt(model_id, req)
            content = build_content(model_id, req, res, body.get("inline") or "url")
            with LOCK:
                STATE["images"] += 1
            return self._json(200, {
                "id": cid, "object": "chat.completion", "created": created, "model": model_id,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": max(1, len(text) // 3),
                          "completion_tokens": max(1, len(content) // 3),
                          "total_tokens": max(2, (len(text) + len(content)) // 3)},
            })
        except Exception as e:
            with LOCK:
                STATE["errors"] += 1
            msg = "生成失败: %s: %s" % (type(e).__name__, e)
            return self._json(200, {
                "id": cid, "object": "chat.completion", "created": created, "model": model_id,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": msg},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            })


def _port_pid(port):
    """用 netstat 找某端口的 LISTENING PID（不依赖 psutil）。"""
    try:
        out = subprocess.check_output(["netstat", "-ano", "-p", "TCP"], creationflags=0x08000000).decode("mbcs", "ignore")
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":
            if parts[1].rstrip().endswith(":%d" % port):
                try:
                    return int(parts[4])
                except ValueError:
                    pass
    return None


def adopt_comfy_into_job(port):
    """把 ComfyUI 进程塞进本进程的 Job Object，并设置 KILL_ON_JOB_CLOSE。

    插件停止模型时只 kill 网关端口上的 PID（lib/index.js stopModel），不会碰 8188。
    这样网关一死，Windows 就替我们把 ComfyUI 一起收掉，不会留下 9GB 显存残影。
    """
    if os.name != "nt":
        return False
    pid = _port_pid(port)
    if not pid:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                        ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IOC(ctypes.Structure):
            _fields_ = [("ReadOperationCount", ctypes.c_uint64),
                        ("WriteOperationCount", ctypes.c_uint64),
                        ("OtherOperationCount", ctypes.c_uint64),
                        ("ReadTransferCount", ctypes.c_uint64),
                        ("WriteTransferCount", ctypes.c_uint64),
                        ("OtherTransferCount", ctypes.c_uint64)]

        class EXT(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IOC),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return False
        info = EXT()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return False
        # PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_SET_INFORMATION
        h = k32.OpenProcess(0x0100 | 0x0001 | 0x0200, False, pid)
        if not h:
            return False
        ok = bool(k32.AssignProcessToJobObject(job, h))
        k32.CloseHandle(h)
        global _COMFY_JOB
        if ok:
            _COMFY_JOB = job  # 必须持住句柄，进程退出时 job 关闭 → ComfyUI 被终结
        return ok
    except Exception:
        return False


_COMFY_JOB = None


def _adopt_loop(port, tries=40, gap=3.0):
    for _ in range(tries):
        if adopt_comfy_into_job(port):
            print("[gateway] ComfyUI 已纳入 job object（网关退出即随之结束）", flush=True)
            return
        time.sleep(gap)


def _port_busy(port):
    # Windows 上 SO_REUSEADDR 允许两个进程绑同一端口（Python http.server 默认开），
    # 结果两个 gateway 同时监听 18210、请求随机落到其中一个，日志和状态全乱。
    # 启动前先探测：已有人在听就退出，让 serve.ps1 的幂等检查接住。
    import socket as _s
    try:
        c = _s.create_connection(("127.0.0.1", int(port)), timeout=0.6)
        c.close()
        return True
    except OSError:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18210)
    ap.add_argument("--comfy", default="http://127.0.0.1:8188")
    ap.add_argument("--api-key", default="")
    ap.add_argument("--outdir", default="")
    ap.add_argument("--default-model", default="")
    ap.add_argument("--comfy-dir", default="")
    ap.add_argument("--comfy-python", default="")
    ap.add_argument("--reserve-vram", type=float, default=0.6)
    a = ap.parse_args()
    CFG.update({"host": a.host, "port": a.port, "comfy": a.comfy.rstrip("/"),
                "api_key": a.api_key or "", "outdir": a.outdir or "",
                "default_model": a.default_model or "",
                "comfy_dir": a.comfy_dir or "", "comfy_python": a.comfy_python or "",
                "reserve_vram": a.reserve_vram})
    if CFG["outdir"]:
        os.makedirs(CFG["outdir"], exist_ok=True)
    try:
        cport = int(CFG["comfy"].rsplit(":", 1)[1].split("/")[0])
    except Exception:
        cport = 8188
    os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
    os.environ.setdefault("no_proxy", "127.0.0.1,localhost")
    if _port_busy(a.port):
        print("gateway already listening on %d, exit" % a.port, flush=True)
        sys.exit(3)
    threading.Thread(target=_comfy_probe_loop, daemon=True).start()
    threading.Thread(target=_adopt_loop, args=(cport,), daemon=True).start()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print("gateway listening on http://%s:%d/v1  (comfy=%s)" % (a.host, a.port, CFG["comfy"]), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
