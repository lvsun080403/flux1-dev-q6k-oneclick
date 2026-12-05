#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
多线程 Range 下载器 + 强校验，供《一键部署包》调用。

用法:
  python download.py --manifest config/manifest.json --root D:\\AI\\ComfyUI\\models
  python download.py --manifest config/manifest.json --root ... --check-only
  python download.py --manifest config/manifest.json --root ... --link-from D:\\现有\\平铺目录

规则（可复现性核心）:
  1. 目标文件已存在且 size + sha256 全对 -> SKIP，不做任何写操作
  2. 否则下到 <name>.part，下完先校验 sha256，通过才原子 os.replace 成正式文件
  3. 已存在 .part 则按长度续传（服务端支持 Range 206，实测 ModelScope 支持）
  4. 校验失败 -> 删除 .part 并返回非 0，绝不留下"看起来对、其实错"的文件

退出码: 0 全部就绪 / 2 有文件失败 / 3 清单或参数错误
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request

CHUNK = 16 * 1024 * 1024
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) flux-chroma-bundle/1.0"
RETRIES = 4


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def sha256_of(path, block=8 * 1024 * 1024):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(block)
            if not b:
                break
            h.update(b)
    return h.hexdigest().lower()


def probe(url, timeout=30):
    """跟随 302，返回 (final_url, total_size)。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        cr = r.headers.get("Content-Range") or ""
        total = None
        if "/" in cr:
            try:
                total = int(cr.rsplit("/", 1)[1])
            except ValueError:
                total = None
        if total is None:
            cl = r.headers.get("Content-Length")
            total = int(cl) if cl and r.status == 200 else None
        return r.geturl(), total


def fetch_range(url, start, end, path, lock, errors, timeout=90):
    if start > end:
        return
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Range": f"bytes={start}-{end}"}
    )
    for attempt in range(1, RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if r.status not in (200, 206):
                    raise IOError(f"HTTP {r.status}")
                with open(path, "r+b") as f:
                    f.seek(start)
                    f.write(r.read())
            return
        except Exception as e:  # noqa: BLE001
            if attempt == RETRIES:
                with lock:
                    errors.append(f"range {start}-{end}: {e}")
                return
            time.sleep(1.5 * attempt)


def download(url, dest, total, threads=12):
    part = dest + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if total and have > total:
        os.remove(part)
        have = 0
    if total and have == total:
        log(f"  已有完整 .part，直接进入校验: {os.path.basename(part)}")
        return part

    final_url, remote_total = probe(url)
    if total is None:
        total = remote_total
    if not total:
        raise IOError("无法确定远端文件大小")
    if remote_total and remote_total != total:
        raise IOError(f"远端大小 {remote_total} 与清单 {total} 不一致")

    mode = "ab" if have else "wb"
    with open(part, mode) as f:
        f.truncate(max(have, 0))
    if have:
        log(f"  续传 {have / 2**30:.2f} GiB / {total / 2**30:.2f} GiB")

    # 分块任务；续传时跳过已完成的整块
    starts = list(range(0, total, CHUNK))
    if have:
        starts = [s for s in starts if s + CHUNK > have]
    lock = threading.Lock()
    errors = []
    done_bytes = [have]
    t0 = time.time()

    def worker(chunk_starts):
        for s in chunk_starts:
            e = min(s + CHUNK, total) - 1
            # 首个未完成块从 have 开始补
            s2 = max(s, have)
            if s2 > e:
                continue
            fetch_range(final_url, s2, e, part, lock, errors)
            with lock:
                done_bytes[0] += (e - s2 + 1)
                got = done_bytes[0]
            if got % (512 * 1024 * 1024) < CHUNK:
                sp = got / max(0.001, time.time() - t0) / 2**20
                log(f"  {got / 2**30:.2f} GiB ({got * 100.0 / total:.1f}%) {sp:.1f} MB/s")

    lanes = max(1, min(threads, len(starts)))
    buckets = [starts[i::lanes] for i in range(lanes)]
    ths = [threading.Thread(target=worker, args=(b,), daemon=True) for b in buckets]
    for t in ths:
        t.start()
    for t in ths:
        t.join()

    if errors:
        raise IOError(f"{len(errors)} 个分块失败，首个: {errors[0]}")
    if os.path.getsize(part) != total:
        raise IOError(f"下载后大小 {os.path.getsize(part)} != {total}")
    return part


def do_link(src, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.exists(dest):
        os.remove(dest)
    try:
        os.link(src, dest)  # 同盘硬链，零拷贝
        return "hardlink"
    except OSError:
        shutil.copy2(src, dest)
        return "copy"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--root", required=True, help="ComfyUI\\models 目录")
    ap.add_argument("--threads", type=int, default=12)
    ap.add_argument("--check-only", action="store_true")
    ap.add_argument("--link-from", default="", help="本地平铺源目录，命中则硬链代替下载")
    ap.add_argument("--only", default="", help="只处理某个文件名（逗号分隔）")
    args = ap.parse_args()

    if not os.path.exists(args.manifest):
        log(f"清单不存在: {args.manifest}")
        return 3
    with open(args.manifest, "r", encoding="utf-8-sig") as f:
        manifest = json.load(f)
    files = manifest.get("files") or []
    if not files:
        log("清单里没有 files")
        return 3
    want = {s.strip().lower() for s in args.only.split(",") if s.strip()}

    ok, bad, skipped = [], [], []
    for spec in files:
        name = spec["name"]
        if want and name.lower() not in want:
            continue
        size = int(spec["size"])
        digest = spec["sha256"].lower()
        dest = os.path.join(args.root, spec.get("dir", ""), name)
        os.makedirs(os.path.dirname(dest), exist_ok=True)

        log(f"== {name}  {size / 2**30:.2f} GiB")

        if os.path.exists(dest) and os.path.getsize(dest) == size:
            got = sha256_of(dest)
            if got == digest:
                log(f"   SKIP 已存在且 SHA256 匹配")
                skipped.append(name)
                continue
            log(f"   现有文件 SHA256 不匹配 ({got[:16]}...)，将重新获取")
            os.remove(dest)

        if args.check_only:
            bad.append((name, "缺失"))
            continue

        if args.link_from:
            src = os.path.join(args.link_from, name)
            if os.path.exists(src) and os.path.getsize(src) == size:
                how = do_link(src, dest)
                got = sha256_of(dest)
                if got == digest:
                    log(f"   LINK ({how}) 校验通过")
                    skipped.append(name)
                    continue
                os.remove(dest)
                log(f"   源文件 SHA256 不符，改走下载")

        try:
            part = download(spec["url"], dest, size, args.threads)
        except Exception as e:  # noqa: BLE001
            log(f"   FAIL 下载: {e}")
            bad.append((name, str(e)))
            continue

        log("   校验 SHA256 ...")
        got = sha256_of(part)
        if got != digest:
            log(f"   FAIL 期望 {digest} / 实际 {got}")
            try:
                os.remove(part)
            except OSError:
                pass
            bad.append((name, f"sha256 mismatch {got}"))
            continue
        os.replace(part, dest)
        log(f"   OK -> {dest}")
        ok.append(name)

    print()
    log(f"汇总: 新下载 {len(ok)} / 已就绪 {len(skipped)} / 失败 {len(bad)}")
    for n, why in bad:
        log(f"  ✗ {n}: {why}")
    return 0 if not bad else 2


if __name__ == "__main__":
    sys.exit(main())
