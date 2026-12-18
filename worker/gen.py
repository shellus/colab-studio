"""Colab GPU 内核常驻出图服务（Jupyter Comm 双向协议）：
统一支持 SDXL/Pony 与 Qwen-Image-2.1（文生图 + 单图/多图改图）。

- 通过 Jupyter comm (`target_name="imgen_worker"`) 双向收发任务、参考图、实时进度与结果图；
- 凭据（HF_TOKEN / Civitai Key / Drive token）与参考图仅在内存传递，不落盘、不打印；
- 内核内单队列串行执行，按 job_id 缓存状态与结果，断线重连后通过 query 续收，绝不重复出图。
"""
import base64
import gc
import inspect
import io
import json
import os
import queue
import random
import shutil
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# 禁止 huggingface_hub 隐式查询 Colab userdata vault（无 UI 时会卡死超时）
os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")

import requests
import torch
from PIL import Image

MODEL_DIR = Path("/content/models")
MIN_MODEL_BYTES = 100 * 1024 * 1024  # 100 MB，过滤损坏或错误页
QWEN_NO_OFFLOAD_MIN_VRAM_GB = 36.0  # FP8 全上卡峰值 ~32GB，>=36GB（含 A100-40GB 39.49GB）不 offload
QWEN_BF16_MIN_VRAM_GB = 42.0  # 官方 BF16 峰值 ~38.7GB，需 >=42GB 大卡
DUAL_RESIDENT_MIN_VRAM_GB = 60.0  # SDXL(~10GB) + Qwen FP8(~32GB)，>=60GB 才双常驻，否则按需切换
COMM_TARGET_NAME = "imgen_worker"
MAX_CACHED_RESULTS = 16


_CURRENT_JOB_ID: str = ""
_CURRENT_STAGE: str = "load"


def _emit_progress(stage: str, detail: str = "", **extra) -> None:
    """发送结构化进度给后端（优先走 Jupyter Comm，绝不携带 token/key 等敏感字段）。"""
    global _CURRENT_STAGE
    _CURRENT_STAGE = stage
    payload = {"op": "progress", "stage": stage, "detail": detail}
    if _CURRENT_JOB_ID:
        payload["job_id"] = _CURRENT_JOB_ID
    for k, v in extra.items():
        if v is not None:
            payload[k] = v
    daemon = globals().get("_IMGEN_DAEMON")
    if daemon is not None:
        daemon.send_comm(payload)
    else:
        print(f"[progress] {json.dumps(payload, ensure_ascii=False)}", flush=True)


def _download_stream(url: str, dst: Path, headers: dict | None = None, label: str = "model") -> Path:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".part")
    t0 = time.time()
    with requests.get(url, headers=headers or {}, stream=True, timeout=(30, 300), allow_redirects=True) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        done = 0
        last_log = t0
        last_prog = 0.0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=8 * 1024 * 1024):
                if not chunk:
                    continue
                f.write(chunk)
                done += len(chunk)
                now = time.time()
                if now - last_prog >= 3:
                    done_mb = done / 1024 / 1024
                    if total > 0:
                        total_mb = total / 1024 / 1024
                        pct = int(min(100, round(done * 100.0 / total)))
                        _emit_progress(
                            "load",
                            f"下载 {label} {pct}% ({done_mb:.0f}/{total_mb:.0f} MB)",
                            pct=pct,
                            load_mode="download",
                            cold_load=True,
                        )
                    else:
                        _emit_progress("load", f"下载 {label} {done_mb:.0f} MB", load_mode="download", cold_load=True)
                    last_prog = now
                if now - last_log >= 15:
                    pct_str = f"{done * 100 / total:.1f}%" if total else f"{done / 1024 / 1024:.0f}MB"
                    print(f"[worker] 下载 {label}: {pct_str} ({now - t0:.0f}s)", flush=True)
                    last_log = now
    if tmp.stat().st_size < MIN_MODEL_BYTES:
        size = tmp.stat().st_size
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"下载文件异常过小（{size} bytes），请检查授权或模型地址")
    tmp.replace(dst)
    print(f"[worker] {label} 就绪: {dst} ({dst.stat().st_size / 1024 / 1024:.0f} MB, {time.time() - t0:.1f}s)", flush=True)
    return dst


def _download_drive_parallel(
    url: str, dst: Path, total_size: int, headers: dict, label: str, workers: int = 4
) -> Path:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".part")
    t0 = time.time()
    part_size = (total_size + workers - 1) // workers
    ranges = [
        (i * part_size, min(total_size - 1, (i + 1) * part_size - 1))
        for i in range(workers)
        if i * part_size < total_size
    ]
    fd = os.open(str(tmp), os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o644)
    done_bytes = 0
    done_lock = threading.Lock()
    last_log = [t0]
    last_prog = [0.0]
    try:
        os.ftruncate(fd, total_size)

        def fetch_range(start: int, end: int) -> None:
            nonlocal done_bytes
            pos = start
            for attempt in range(1, 4):
                try:
                    h = {**headers, "Range": f"bytes={pos}-{end}"}
                    with requests.get(url, headers=h, stream=True, timeout=(30, 300)) as r:
                        if r.status_code not in (200, 206):
                            r.raise_for_status()
                        for chunk in r.iter_content(chunk_size=4 * 1024 * 1024):
                            if not chunk:
                                continue
                            os.pwrite(fd, chunk, pos)
                            pos += len(chunk)
                            with done_lock:
                                done_bytes += len(chunk)
                                now = time.time()
                                if now - last_prog[0] >= 3:
                                    pct_int = int(min(100, round(done_bytes * 100.0 / total_size)))
                                    done_mb = done_bytes / 1024 / 1024
                                    total_mb = total_size / 1024 / 1024
                                    _emit_progress(
                                        "load",
                                        f"下载 {label} {pct_int}% ({done_mb:.0f}/{total_mb:.0f} MB)",
                                        pct=pct_int,
                                        load_mode="download",
                                        cold_load=True,
                                    )
                                    last_prog[0] = now
                                if now - last_log[0] >= 15:
                                    pct = done_bytes * 100.0 / total_size
                                    print(f"[worker] 并行下载 {label}: {pct:.1f}% ({now - t0:.0f}s)", flush=True)
                                    last_log[0] = now
                    if pos > end:
                        return
                except Exception:
                    if attempt >= 3:
                        raise
                    time.sleep(attempt * 2)

        with ThreadPoolExecutor(max_workers=len(ranges)) as ex:
            futs = [ex.submit(fetch_range, s, e) for s, e in ranges]
            for fut in futs:
                fut.result()
    except Exception:
        os.close(fd)
        tmp.unlink(missing_ok=True)
        raise
    os.close(fd)
    if tmp.stat().st_size < MIN_MODEL_BYTES:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("并行下载文件异常过小")
    tmp.replace(dst)
    print(f"[worker] {label} 就绪: {dst} ({dst.stat().st_size / 1024 / 1024:.0f} MB, {time.time() - t0:.1f}s)", flush=True)
    return dst


def _try_download_from_hf(
    repo_id: str, hf_filename: str, dst: Path, hf_token: str = ""
) -> bool:
    if not repo_id or not hf_filename:
        return False
    stop_mon = threading.Event()
    mon_thread: threading.Thread | None = None
    try:
        os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
        os.environ["HF_XET_HIGH_PERFORMANCE"] = "1"
        from huggingface_hub import hf_hub_download

        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        tmp_dir = MODEL_DIR / "_hf_tmp"
        shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tok_arg = hf_token if hf_token else False
        total_bytes = _hf_repo_total_bytes(repo_id, tok_arg, filename=hf_filename)
        t0 = time.time()
        print(f"[worker] 从 Hugging Face 直连拉取 {repo_id}/{hf_filename}...", flush=True)
        _emit_progress("load", f"下载 {hf_filename} 0%", pct=0, load_mode="download", cold_load=True)
        mon_thread = _start_dir_progress_monitor(tmp_dir, total_bytes, hf_filename, stop_mon)
        downloaded = Path(
            hf_hub_download(
                repo_id=repo_id,
                filename=hf_filename,
                local_dir=str(tmp_dir),
                token=tok_arg,
            )
        )
        stop_mon.set()
        if mon_thread:
            mon_thread.join(timeout=2)
        if downloaded.stat().st_size < MIN_MODEL_BYTES:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise RuntimeError("HF 下载文件异常过小")
        downloaded.replace(dst)
        shutil.rmtree(tmp_dir, ignore_errors=True)
        _emit_progress("load", f"下载 {hf_filename} 100%", pct=100, load_mode="download", cold_load=True)
        print(
            f"[worker] HF:{hf_filename} 就绪: {dst} ({dst.stat().st_size / 1024 / 1024:.0f} MB, {time.time() - t0:.1f}s)",
            flush=True,
        )
        return True
    except Exception as exc:
        stop_mon.set()
        print(f"[worker] HF 直连拉取失败 ({exc})，将回退到 Google Drive", flush=True)
        return False


def _hf_repo_total_bytes(
    repo_id: str,
    tok_arg: str | bool,
    filename: str | None = None,
    prefix: str | None = None,
) -> int:
    """查询 HF 仓库目标文件总字节数用于下载百分比进度，失败返回 0。"""
    try:
        from huggingface_hub import HfApi

        info = HfApi(token=tok_arg).model_info(repo_id, files_metadata=True)
        total = 0
        for s in getattr(info, "siblings", None) or []:
            rfn = getattr(s, "rfilename", "") or ""
            sz = int(getattr(s, "size", 0) or 0)
            if filename and rfn != filename:
                continue
            if prefix and not rfn.startswith(prefix.rstrip("/") + "/"):
                continue
            total += sz
        return total
    except Exception:
        return 0


def _dir_total_bytes(root: Path) -> int:
    total = 0
    if not root.exists():
        return 0
    for p in root.rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def _start_dir_progress_monitor(
    watch_dir: Path, total_bytes: int, label: str, stop_ev: threading.Event
) -> threading.Thread:
    """后台每 2 秒统计目录已落盘字节数并输出结构化 [progress] 进度。"""
    def _loop() -> None:
        while not stop_ev.wait(2.0):
            done = _dir_total_bytes(watch_dir)
            done_gb = done / (1024**3)
            if total_bytes > 0:
                total_gb = total_bytes / (1024**3)
                pct = int(min(99, round(done * 100.0 / total_bytes)))
                _emit_progress(
                    "load",
                    f"下载 {label} {pct}% (已下 {done_gb:.1f}/{total_gb:.1f} GB)",
                    pct=pct,
                    load_mode="download",
                    cold_load=True,
                )
            elif done > 0:
                _emit_progress(
                    "load",
                    f"下载 {label} (已下 {done_gb:.1f} GB)",
                    load_mode="download",
                    cold_load=True,
                )

    t = threading.Thread(target=_loop, daemon=True)
    t.start()
    return t


def _download_hf_repo_with_progress(
    repo_id: str,
    tok_arg: str | bool,
    label: str,
    subfolder: str = "",
) -> tuple[str, float, bool]:
    """将 HF 仓库（或子目录）拉取到固定本地缓存目录并汇报字节级进度，返回 (local_dir, pull_s, did_download)。"""
    from huggingface_hub import snapshot_download

    slug = repo_id.replace("/", "__")
    if subfolder:
        slug = f"{slug}__{subfolder.replace('/', '__')}"
    target_dir = MODEL_DIR / "hf_repos" / slug
    ready_flag = target_dir / ".imgen_ready"
    if ready_flag.exists():
        return str(target_dir), 0.0, False

    target_dir.mkdir(parents=True, exist_ok=True)
    total_bytes = _hf_repo_total_bytes(repo_id, tok_arg, prefix=subfolder or None)
    allow_patterns = [f"{subfolder.rstrip('/')}/*"] if subfolder else None
    stop_mon = threading.Event()
    t0 = time.time()
    _emit_progress("load", f"下载 {label} 0%", pct=0, load_mode="download", cold_load=True)
    mon = _start_dir_progress_monitor(target_dir, total_bytes, label, stop_mon)
    try:
        snapshot_download(
            repo_id=repo_id,
            local_dir=str(target_dir),
            token=tok_arg,
            allow_patterns=allow_patterns,
        )
    finally:
        stop_mon.set()
        mon.join(timeout=2)
    ready_flag.write_text("ok", encoding="utf-8")
    pull_s = round(time.time() - t0, 2)
    _emit_progress("load", f"下载 {label} 100%", pct=100, load_mode="download", cold_load=True)
    return str(target_dir), pull_s, True


def _try_download_from_drive(
    token: str,
    folder_name: str,
    filename: str,
    dst: Path,
    quota_project: str = "",
    workers: int = 8,
) -> bool:
    if not token or not folder_name or not filename:
        return False
    headers = {"Authorization": f"Bearer {token}"}
    if quota_project:
        headers["X-Goog-User-Project"] = quota_project
    try:
        q_folder = f"mimeType='application/vnd.google-apps.folder' and name='{folder_name}' and trashed=false"
        r = requests.get(
            "https://www.googleapis.com/drive/v3/files",
            headers=headers,
            params={"q": q_folder, "fields": "files(id,name)", "pageSize": 5},
            timeout=30,
        )
        if r.status_code in (401, 403):
            print(f"[worker] Drive 授权不足 (HTTP {r.status_code})，将回退到直连下载", flush=True)
            return False
        r.raise_for_status()
        folders = r.json().get("files") or []
        if not folders:
            print(f"[worker] Drive 中未找到目录 {folder_name}，将回退到直连下载", flush=True)
            return False
        folder_id = folders[0]["id"]

        q_file = f"'{folder_id}' in parents and name='{filename}' and trashed=false"
        r2 = requests.get(
            "https://www.googleapis.com/drive/v3/files",
            headers=headers,
            params={"q": q_file, "fields": "files(id,name,size)", "pageSize": 5},
            timeout=30,
        )
        r2.raise_for_status()
        files = r2.json().get("files") or []
        if not files:
            print(f"[worker] Drive 中未找到模型 {filename}，将回退到直连下载", flush=True)
            return False
        file_id = files[0]["id"]
        file_size = int(files[0].get("size") or 0)
        media_url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
        print(f"[worker] 从 Google Drive 拉取 {filename}...", flush=True)
        if file_size >= MIN_MODEL_BYTES and workers > 1:
            try:
                _download_drive_parallel(
                    media_url, dst, file_size, headers=headers, label=f"Drive:{filename}", workers=workers
                )
                return True
            except Exception as exc:
                print(f"[worker] Drive 并行拉取失败 ({exc})，改用单流拉取", flush=True)
        _download_stream(
            media_url,
            dst,
            headers=headers,
            label=f"Drive:{filename}",
        )
        return True
    except Exception as exc:
        print(f"[worker] Drive 拉取失败 ({exc})，将回退到直连下载", flush=True)
        return False


def _configure_scheduler(pipe, sampler: str) -> None:
    from diffusers import (
        DPMSolverMultistepScheduler,
        DPMSolverSinglestepScheduler,
        EulerAncestralDiscreteScheduler,
    )

    cfg = pipe.scheduler.config
    if sampler == "dpmpp_2m_sde_karras":
        pipe.scheduler = DPMSolverMultistepScheduler.from_config(
            cfg, algorithm_type="sde-dpmsolver++", use_karras_sigmas=True
        )
    elif sampler == "dpmpp_2m_sde":
        pipe.scheduler = DPMSolverMultistepScheduler.from_config(
            cfg, algorithm_type="sde-dpmsolver++", use_karras_sigmas=False
        )
    elif sampler == "dpmpp_sde_karras":
        pipe.scheduler = DPMSolverSinglestepScheduler.from_config(cfg, use_karras_sigmas=True)
    elif sampler == "dpmpp_2m_karras":
        pipe.scheduler = DPMSolverMultistepScheduler.from_config(cfg, use_karras_sigmas=True)
    elif sampler == "euler_a":
        pipe.scheduler = EulerAncestralDiscreteScheduler.from_config(cfg)
    else:
        pipe.scheduler = DPMSolverMultistepScheduler.from_config(cfg, use_karras_sigmas=True)


def _gpu_total_vram_gb() -> float:
    if not torch.cuda.is_available():
        return 0.0
    return round(torch.cuda.get_device_properties(0).total_memory / (1024**3), 2)


def _peak_vram_gb() -> float:
    if not torch.cuda.is_available():
        return 0.0
    return round(torch.cuda.max_memory_allocated() / (1024**3), 2)


def _available_ram_gb() -> float:
    """读取主机当前可用 RAM（GB），优先 /proc/meminfo 避免强依赖 psutil。"""
    try:
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                if line.startswith("MemAvailable:"):
                    kb = int(line.split()[1])
                    return round(kb / (1024**2), 2)
    except Exception:
        pass
    try:
        import psutil

        return round(psutil.virtual_memory().available / (1024**3), 2)
    except Exception:
        return 0.0


def _release_slot(slot_pipe_key: str, slot_id_key: str, slot_dev_key: str = "") -> float:
    """卸载指定常驻槽位并释放显存，返回卸载耗时（秒）。"""
    pipe = globals().get(slot_pipe_key)
    if pipe is None:
        return 0.0
    t0 = time.time()
    del pipe
    globals()[slot_pipe_key] = None
    globals()[slot_id_key] = None
    if slot_dev_key:
        globals()[slot_dev_key] = None
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    return round(time.time() - t0, 2)


def _offload_slot_to_cpu(
    slot_pipe_key: str,
    slot_id_key: str,
    slot_dev_key: str,
    min_free_ram_gb: float,
    label: str,
) -> float:
    """尝试将非活动管线挪至主机 CPU 内存常驻以加速切换；内存不足或张量不支持时回退彻底释放。"""
    pipe = globals().get(slot_pipe_key)
    if pipe is None:
        return 0.0
    if globals().get(slot_dev_key) == "cpu":
        return 0.0

    avail_ram = _available_ram_gb()
    if avail_ram < min_free_ram_gb:
        print(
            f"[worker] 主机可用内存 {avail_ram:.1f}GB < {min_free_ram_gb:.0f}GB，释放 {label} 管线而非挪至 CPU",
            flush=True,
        )
        return _release_slot(slot_pipe_key, slot_id_key, slot_dev_key)

    t0 = time.time()
    try:
        pipe.to("cpu")
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        globals()[slot_dev_key] = "cpu"
        dt = round(time.time() - t0, 2)
        print(
            f"[worker] 已将 {label} 挪至 CPU 内存常驻 ({dt}s, 剩余可用内存 {_available_ram_gb():.1f}GB)",
            flush=True,
        )
        return dt
    except Exception as exc:
        print(f"[worker] {label} 挪至 CPU 失败 ({exc})，回退释放管线", flush=True)
        return _release_slot(slot_pipe_key, slot_id_key, slot_dev_key)


def _resident_summary() -> str:
    parts = []
    if globals().get("_sdxl_pipe") is not None:
        dev = globals().get("_sdxl_dev") or "cuda"
        parts.append(f"sdxl:{globals().get('_sdxl_model')}@{dev}")
    if globals().get("_qwen_pipe") is not None:
        dev = globals().get("_qwen_dev") or "cuda"
        parts.append(f"qwen:{globals().get('_qwen_key')}@{dev}")
    return ",".join(parts) or "none"


def _parse_version_tuple(ver: str) -> tuple[int, ...]:
    nums = []
    for part in ver.split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if digits:
            nums.append(int(digits))
        else:
            break
    return tuple(nums)


def _resolve_hf_token_arg(job: dict) -> str | bool:
    """显式返回 HF token 或 False，杜绝 huggingface_hub 隐式查 Colab vault 超时。"""
    tok = (job.get("hf_token") or "").strip()
    return tok if tok else False


def _load_sdxl_pipeline(job: dict):
    from diffusers import StableDiffusionXLPipeline

    model_key = job["model_key"]
    sampler = job.get("sampler", "dpmpp_2m_sde_karras")
    total_vram = _gpu_total_vram_gb()
    dual_min = float(job.get("dual_resident_min_vram_gb") or DUAL_RESIDENT_MIN_VRAM_GB)
    allow_dual = total_vram >= dual_min
    switched = False
    switch_s = 0.0

    print(
        f"[worker] 显存调度(SDXL): total_vram={total_vram}GB, dual_resident={allow_dual} (阈值 {dual_min}GB)",
        flush=True,
    )

    # 显存不足以双常驻时将 Qwen 挪至 CPU 内存（内存不足或不支持则自动释放）
    if not allow_dual and globals().get("_qwen_pipe") is not None and globals().get("_qwen_dev") != "cpu":
        print(f"[worker] 显存 {total_vram}GB < {dual_min}GB，切换 Qwen 管线到 CPU 内存以运行 SDXL...", flush=True)
        _emit_progress("load", "正在将 Qwen 移至 CPU 内存腾出显存...", load_mode="hot", cold_load=False)
        switch_s = _offload_slot_to_cpu("_qwen_pipe", "_qwen_key", "_qwen_dev", min_free_ram_gb=34.0, label="Qwen-2.1")
        switched = True

    pipe = globals().get("_sdxl_pipe")
    if pipe is not None and globals().get("_sdxl_model") == model_key:
        move_s = 0.0
        if globals().get("_sdxl_dev") == "cpu":
            t_mv = time.time()
            _emit_progress("load", f"从 CPU 内存恢复 {model_key} 到 GPU...", load_mode="hot", cold_load=False)
            pipe.to("cuda")
            globals()["_sdxl_dev"] = "cuda"
            move_s = round(time.time() - t_mv, 2)
            print(f"[worker] 从 CPU 内存快速恢复 SDXL {model_key} 到 GPU ({move_s}s)", flush=True)
            switched = True
        else:
            _emit_progress("load", f"复用常驻模型 {model_key}", pct=100, load_mode="hot", cold_load=False)
        _configure_scheduler(pipe, sampler)
        globals()["_pipe_meta"] = {
            "source": "cpu_cache" if move_s > 0 else "cached",
            "pull_s": 0.0,
            "load_s": move_s,
            "switch_s": round(switch_s + move_s, 2) if switched else 0.0,
            "switched": switched,
            "offload": False,
            "load_mode": "hot",
        }
        return pipe

    if pipe is not None:
        t_sw = time.time()
        _release_slot("_sdxl_pipe", "_sdxl_model", "_sdxl_dev")
        switch_s = round(switch_s + (time.time() - t_sw), 2)
        switched = True

    filename = job.get("filename") or f"{model_key}.safetensors"
    local_path = MODEL_DIR / filename
    have_local = local_path.exists() and local_path.stat().st_size >= MIN_MODEL_BYTES
    source = "local_cache" if have_local else "unknown"
    pull_s = 0.0
    did_download = False
    tok_arg = _resolve_hf_token_arg(job)

    if not have_local:
        if MODEL_DIR.exists():
            while shutil.disk_usage("/content").free < 15 * 1024**3:
                candidates = sorted(
                    (p for p in MODEL_DIR.glob("*.safetensors") if p != local_path),
                    key=lambda p: p.stat().st_mtime,
                )
                if not candidates:
                    break
                evict = candidates[0]
                print(f"[worker] 磁盘空间紧张，清理旧缓存模型: {evict.name}", flush=True)
                evict.unlink(missing_ok=True)

        drive_workers = max(1, int(job.get("drive_download_workers") or 8))
        hf_repo = job.get("hf_repo") or ""
        hf_filename = job.get("hf_filename") or ""
        hf_token = (job.get("hf_token") or "").strip()

        if hf_repo and hf_filename:
            t_pull = time.time()
            if _try_download_from_hf(hf_repo, hf_filename, local_path, hf_token=hf_token):
                have_local = True
                did_download = True
                source = "hf"
                pull_s = round(time.time() - t_pull, 2)

        if not have_local:
            t_pull = time.time()
            if _try_download_from_drive(
                job.get("drive_access_token") or "",
                job.get("drive_folder") or "imgen-models",
                filename,
                local_path,
                quota_project=job.get("drive_quota_project") or "",
                workers=drive_workers,
            ):
                have_local = True
                did_download = True
                source = "drive"
                pull_s = round(time.time() - t_pull, 2)

    kw = dict(torch_dtype=torch.float16, token=tok_arg)
    load_mode = "download" if did_download else "disk"
    t0 = time.time()
    _emit_progress(
        "load",
        f"正在从磁盘加载 {model_key} 到显存...",
        load_mode=load_mode,
        cold_load=True,
    )
    if have_local:
        print(f"[worker] 加载本地模型 {local_path}...", flush=True)
        pipe = StableDiffusionXLPipeline.from_single_file(str(local_path), **kw)
    elif job.get("hf_repo"):
        source = "hf_fallback"
        load_mode = "download"
        hf_repo = job["hf_repo"]
        print(f"[worker] 从 Hugging Face 加载 {hf_repo}...", flush=True)
        try:
            pipe = StableDiffusionXLPipeline.from_pretrained(hf_repo, variant="fp16", **kw)
        except (OSError, ValueError):
            pipe = StableDiffusionXLPipeline.from_pretrained(hf_repo, **kw)
    elif job.get("civitai_version_id"):
        source = "civitai_fallback"
        load_mode = "download"
        ver = job["civitai_version_id"]
        api_key = job.get("civitai_key") or ""
        url = f"https://civitai.com/api/download/models/{ver}"
        if api_key:
            url = f"{url}?token={api_key}"
        print(f"[worker] 从 Civitai 直连下载版本 {ver}...", flush=True)
        t_pull = time.time()
        _download_stream(url, local_path, label=f"Civitai:{ver}")
        pull_s = round(time.time() - t_pull, 2)
        pipe = StableDiffusionXLPipeline.from_single_file(str(local_path), **kw)
    else:
        raise RuntimeError(f"模型 {model_key} 无可用来源")

    _configure_scheduler(pipe, sampler)
    pipe.to("cuda")
    load_s = round(time.time() - t0, 2)
    globals()["_sdxl_pipe"] = pipe
    globals()["_sdxl_model"] = model_key
    globals()["_sdxl_dev"] = "cuda"
    globals()["_pipe_meta"] = {
        "source": source,
        "pull_s": pull_s,
        "load_s": load_s,
        "switch_s": round(switch_s + load_s, 2) if switched else 0.0,
        "switched": switched,
        "offload": False,
        "load_mode": load_mode,
    }
    print(f"[worker] SDXL 模型 {model_key} 加载完成 ({load_s:.1f}s, load_mode={load_mode})", flush=True)
    return pipe


def _load_qwen21_pipeline(job: dict):
    variant = (job.get("qwen_variant") or "chatrlabs_fp8").strip().lower()
    if "nf4" in variant:
        raise RuntimeError("禁止使用 bnb NF4 量化（会产生严重噪点），请配置 chatrlabs_fp8 或 official_bf16")
    if variant not in ("chatrlabs_fp8", "official_bf16"):
        raise RuntimeError(f"不支持的 Qwen 变体: {variant}")

    total_vram = _gpu_total_vram_gb()
    no_offload_min = float(job.get("qwen_no_offload_min_vram_gb") or QWEN_NO_OFFLOAD_MIN_VRAM_GB)
    dual_min = float(job.get("dual_resident_min_vram_gb") or DUAL_RESIDENT_MIN_VRAM_GB)
    allow_dual = total_vram >= dual_min
    use_offload = total_vram < no_offload_min

    if variant == "official_bf16" and total_vram < QWEN_BF16_MIN_VRAM_GB:
        raise RuntimeError(
            f"当前 GPU 显存 {total_vram}GB < {QWEN_BF16_MIN_VRAM_GB}GB，不支持 Qwen-Image-2.1 BF16；"
            "请切换 chatrlabs_fp8 或使用 A100-80GB/H100/G4 大卡"
        )

    print(
        f"[worker] 显存调度(Qwen): total_vram={total_vram}GB, dual_resident={allow_dual} (阈值 {dual_min}GB), "
        f"qwen_offload={use_offload} (免offload阈值 {no_offload_min}GB)",
        flush=True,
    )

    base_repo = (job.get("base_hf_repo") or "Qwen/Qwen-Image-2.1-Turbo").strip()
    tf_repo = (job.get("transformer_hf_repo") or "").strip()
    tf_sub = (job.get("transformer_subfolder") or "").strip()
    lora_repo = (job.get("lora_hf_repo") or "").strip()
    lora_name = (job.get("lora_weight_name") or "").strip()
    qwen_key = f"{job['model_key']}:{variant}:{base_repo}:{tf_repo}:{tf_sub}:{lora_name}:offload={use_offload}"

    switched = False
    switch_s = 0.0
    if not allow_dual and globals().get("_sdxl_pipe") is not None and globals().get("_sdxl_dev") != "cpu":
        print(f"[worker] 显存 {total_vram}GB < {dual_min}GB，切换 SDXL 管线到 CPU 内存以运行 Qwen-2.1...", flush=True)
        _emit_progress("load", "正在将 SDXL 移至 CPU 内存腾出显存...", load_mode="hot", cold_load=False)
        switch_s = _offload_slot_to_cpu("_sdxl_pipe", "_sdxl_model", "_sdxl_dev", min_free_ram_gb=14.0, label="SDXL")
        switched = True

    pipe = globals().get("_qwen_pipe")
    if pipe is not None and globals().get("_qwen_key") == qwen_key:
        move_s = 0.0
        if globals().get("_qwen_dev") == "cpu":
            t_mv = time.time()
            _emit_progress("load", f"从 CPU 内存恢复 {job['model_key']} 到 GPU...", load_mode="hot", cold_load=False)
            if not use_offload:
                pipe.to("cuda")
            else:
                pipe.enable_model_cpu_offload()
            globals()["_qwen_dev"] = "cuda"
            move_s = round(time.time() - t_mv, 2)
            print(f"[worker] 从 CPU 内存快速恢复 Qwen-2.1 到 GPU ({move_s}s)", flush=True)
            switched = True
        else:
            _emit_progress("load", f"复用常驻模型 {job['model_key']}", pct=100, load_mode="hot", cold_load=False)
        globals()["_pipe_meta"] = {
            "source": "cpu_cache" if move_s > 0 else "cached",
            "pull_s": 0.0,
            "load_s": move_s,
            "switch_s": round(switch_s + move_s, 2) if switched else 0.0,
            "switched": switched,
            "offload": use_offload,
            "load_mode": "hot",
        }
        return pipe

    if pipe is not None:
        t_sw = time.time()
        _release_slot("_qwen_pipe", "_qwen_key", "_qwen_dev")
        switch_s = round(switch_s + (time.time() - t_sw), 2)
        switched = True

    os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
    os.environ["HF_XET_HIGH_PERFORMANCE"] = "1"
    tok_arg = _resolve_hf_token_arg(job)

    from diffusers import QwenImage21Pipeline, QwenImage21Transformer2DModel

    if variant == "chatrlabs_fp8":
        import torchao

        ao_ver = getattr(torchao, "__version__", "0.0.0")
        if _parse_version_tuple(ao_ver) < (0, 16, 0):
            raise RuntimeError(f"torchao 版本过低（{ao_ver} < 0.16.0），无法加载 FP8 权重")

    print(f"[worker] 从 Hugging Face 准备基础模型 {base_repo}...", flush=True)
    base_dir, pull_base_s, dl_base = _download_hf_repo_with_progress(base_repo, tok_arg, label=base_repo)
    pull_s = pull_base_s
    did_download = dl_base

    tf_local_dir = ""
    if variant == "chatrlabs_fp8":
        if not tf_repo:
            raise RuntimeError("chatrlabs_fp8 模式缺少 transformer_hf_repo 配置")
        tf_local_dir, pull_tf_s, dl_tf = _download_hf_repo_with_progress(
            tf_repo, tok_arg, label=f"{tf_repo}/{tf_sub}" if tf_sub else tf_repo, subfolder=tf_sub
        )
        pull_s = round(pull_s + pull_tf_s, 2)
        did_download = did_download or dl_tf

    load_mode = "download" if did_download else "disk"
    t_load = time.time()
    _emit_progress(
        "load",
        f"正在从磁盘加载 Qwen-2.1 ({variant}) 到显存...",
        load_mode=load_mode,
        cold_load=True,
    )
    try:
        if variant == "chatrlabs_fp8":
            print(f"[worker] 加载 FP8 Transformer: {tf_repo}/{tf_sub}...", flush=True)
            tf_kw: dict = {"torch_dtype": torch.bfloat16, "token": tok_arg}
            if tf_sub:
                tf_kw["subfolder"] = tf_sub
            tf_fp8 = QwenImage21Transformer2DModel.from_pretrained(tf_local_dir or tf_repo, **tf_kw)
            pipe = QwenImage21Pipeline.from_pretrained(
                base_dir,
                transformer=tf_fp8,
                torch_dtype=torch.bfloat16,
                token=tok_arg,
            )
            if lora_repo and lora_name:
                print(f"[worker] 加载 Turbo LoRA: {lora_repo}/{lora_name}...", flush=True)
                pipe.load_lora_weights(
                    lora_repo,
                    weight_name=lora_name,
                    adapter_name="turbo8",
                    token=tok_arg,
                )
                pipe.set_adapters(["turbo8"], adapter_weights=[1.0])
        else:
            print(f"[worker] 加载官方 BF16 管线: {base_repo}...", flush=True)
            pipe = QwenImage21Pipeline.from_pretrained(
                base_dir, torch_dtype=torch.bfloat16, token=tok_arg
            )

        if not use_offload:
            print(f"[worker] 显存 {total_vram}GB >= {no_offload_min}GB，Qwen-2.1 全上卡常驻 (.to('cuda'))", flush=True)
            pipe.to("cuda")
        else:
            print(f"[worker] 显存 {total_vram}GB < {no_offload_min}GB，启用 enable_model_cpu_offload()", flush=True)
            pipe.enable_model_cpu_offload()
        pipe.set_progress_bar_config(disable=True)
    except torch.cuda.OutOfMemoryError as exc:
        gc.collect()
        torch.cuda.empty_cache()
        raise RuntimeError(f"当前 GPU 显存 ({total_vram}GB) 不足以加载 Qwen-Image-2.1 ({variant}): {exc}") from exc

    load_s = round(time.time() - t_load, 2)
    globals()["_qwen_pipe"] = pipe
    globals()["_qwen_key"] = qwen_key
    globals()["_qwen_dev"] = "cuda"
    globals()["_pipe_meta"] = {
        "source": "hf" if did_download else "local_cache",
        "pull_s": pull_s,
        "load_s": load_s,
        "switch_s": round(switch_s + load_s, 2) if switched else 0.0,
        "switched": switched,
        "offload": use_offload,
        "load_mode": load_mode,
    }
    print(f"[worker] Qwen-Image-2.1 ({variant}) 加载完成 ({load_s:.1f}s, offload={use_offload}, load_mode={load_mode})", flush=True)
    return pipe


def _load_pipeline(job: dict):
    family = (job.get("family") or "sdxl").strip().lower()
    if family == "qwen21" or job.get("job_type") == "edit":
        return _load_qwen21_pipeline(job)
    return _load_sdxl_pipeline(job)


def _reclaim_orphan_kernels() -> None:
    """清理同一 VM 内其他孤儿 colab_kernel_launcher 进程，避免旧内核残留占满显存。"""
    my_pid = os.getpid()
    killed: list[int] = []
    proc_root = Path("/proc")
    if not proc_root.exists():
        return
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == my_pid:
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().decode("utf-8", errors="ignore")
        except OSError:
            continue
        if "colab_kernel_launcher" in cmdline:
            try:
                os.kill(pid, signal.SIGTERM)
                killed.append(pid)
            except OSError:
                pass
    if killed:
        time.sleep(1)
        print(f"[worker] 已清理孤儿内核进程: {killed}", flush=True)


def _decode_input_images(inputs: list[dict]) -> list[Image.Image]:
    """将 comm 消息中传入的 base64 参考图直接解码到内存（不落盘）。"""
    imgs: list[Image.Image] = []
    for item in inputs:
        raw_b64 = item.get("b64") or ""
        if not raw_b64:
            continue
        raw = base64.b64decode(raw_b64)
        with Image.open(io.BytesIO(raw)) as im:
            imgs.append(im.convert("RGB").copy())
    return imgs


def _make_step_callback(img_idx: int, total_imgs: int, total_steps: int):
    def _cb(_pipe, step_idx, _timestep, cb_kwargs):
        cur_step = int(step_idx) + 1
        pct = int(min(100, round(((img_idx + cur_step / max(1, total_steps)) / max(1, total_imgs)) * 100)))
        _emit_progress(
            "generate",
            f"第 {img_idx + 1}/{total_imgs} 张 · 第 {cur_step}/{total_steps} 步",
            i=img_idx + 1,
            n=total_imgs,
            step=cur_step,
            steps=total_steps,
            pct=pct,
        )
        return cb_kwargs

    return _cb


def _run_qwen21_inference(
    pipe,
    prompt: str,
    input_imgs: list[Image.Image],
    steps: int,
    cfg: float,
    width: int,
    height: int,
    seed: int,
    step_callback=None,
) -> Image.Image:
    sig = inspect.signature(pipe.__call__).parameters
    call_kw: dict = {
        "prompt": prompt,
        "num_inference_steps": steps,
        "width": width,
        "height": height,
        "generator": torch.Generator("cuda").manual_seed(seed),
    }
    if "true_cfg_scale" in sig:
        call_kw["true_cfg_scale"] = cfg
    if input_imgs:
        call_kw["image"] = input_imgs
    if step_callback is not None and "callback_on_step_end" in sig:
        call_kw["callback_on_step_end"] = step_callback
    with torch.inference_mode():
        return pipe(**call_kw).images[0]


def _run_job_body(job: dict, input_imgs: list[Image.Image]) -> dict:
    job_type = (job.get("job_type") or "txt2img").strip().lower()
    family = (job.get("family") or "sdxl").strip().lower()
    is_qwen = family == "qwen21" or job_type == "edit"

    prompt = (job.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("prompt 不能为空")
    effective_prompt = (job.get("effective_prompt") or "").strip()
    if not effective_prompt:
        prefix = job.get("prompt_prefix") or ""
        if prefix and not prompt.lower().startswith(prefix.strip().lower()[:15]):
            effective_prompt = f"{prefix}{prompt}"
        else:
            effective_prompt = prompt

    negative_prompt = job.get("negative_prompt") or ""
    steps = int(job.get("steps", 8 if is_qwen else 30))
    cfg = float(job.get("cfg", 1.0 if is_qwen else 5.0))
    width = int(job.get("width", 832))
    height = int(job.get("height", 1216))
    count = max(1, min(16, int(job.get("count", 1))))
    seed_start = int(job["seed"]) if job.get("seed") is not None else random.randint(0, 2**31 - 1)
    clip_skip = int(job.get("clip_skip", 1))
    diffusers_clip_skip = None if clip_skip <= 2 else clip_skip - 1

    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()

    pipe = _load_pipeline(job)

    items = []
    for i in range(count):
        seed = seed_start + i
        t0 = time.time()
        pct_start = int(round((i / max(1, count)) * 100))
        _emit_progress(
            "generate",
            f"第 {i + 1}/{count} 张 · 第 0/{steps} 步",
            i=i + 1,
            n=count,
            step=0,
            steps=steps,
            pct=pct_start,
        )
        step_cb = _make_step_callback(i, count, steps)
        try:
            if is_qwen:
                img = _run_qwen21_inference(
                    pipe=pipe,
                    prompt=effective_prompt,
                    input_imgs=input_imgs,
                    steps=steps,
                    cfg=cfg,
                    width=width,
                    height=height,
                    seed=seed,
                    step_callback=step_cb,
                )
            else:
                call_kw = dict(
                    prompt=effective_prompt,
                    negative_prompt=negative_prompt,
                    num_inference_steps=steps,
                    guidance_scale=cfg,
                    width=width,
                    height=height,
                    generator=torch.Generator("cuda").manual_seed(seed),
                )
                if diffusers_clip_skip is not None:
                    call_kw["clip_skip"] = diffusers_clip_skip
                if "callback_on_step_end" in inspect.signature(pipe.__call__).parameters:
                    call_kw["callback_on_step_end"] = step_cb
                img = pipe(**call_kw).images[0]
        except torch.cuda.OutOfMemoryError as exc:
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            raise RuntimeError(f"GPU 显存不足，任务中断: {exc}") from exc

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        b64_png = base64.b64encode(buf.getvalue()).decode("ascii")
        fname = f"{i:02d}_{seed}.png"
        elapsed = round(time.time() - t0, 2)
        items.append(
            {
                "filename": fname,
                "seed": seed,
                "width": img.width,
                "height": img.height,
                "elapsed_sec": elapsed,
                "b64": b64_png,
            }
        )

    _emit_progress("transfer", "正在经长连回传结果图...", pct=50)
    meta = globals().get("_pipe_meta") or {}
    peak_vram = _peak_vram_gb()
    resident = _resident_summary()
    return {
        "job_id": job.get("job_id"),
        "job_type": job_type,
        "model_key": job["model_key"],
        "effective_prompt": effective_prompt,
        "source": meta.get("source", "cached"),
        "pull_s": meta.get("pull_s", 0.0),
        "load_s": meta.get("load_s", 0.0),
        "load_mode": meta.get("load_mode", "hot"),
        "peak_vram_gb": peak_vram,
        "switched": bool(meta.get("switched", False)),
        "switch_s": meta.get("switch_s", 0.0),
        "offload": bool(meta.get("offload", False)),
        "resident": resident,
        "images": items,
    }


class ImgenWorkerDaemon:
    """内核常驻出图服务：单队列串行消费，Comm 双向通信，按 job_id 缓存状态与结果。"""

    def __init__(self):
        self._lock = threading.RLock()
        self._comm = None
        self._queue: queue.Queue[tuple[dict, list[Image.Image]]] = queue.Queue()
        self._records: dict[str, dict] = {}
        self._done_order: list[str] = []
        self._cancelled: set[str] = set()
        self._reclaimed_once: bool = False
        self._thread = threading.Thread(target=self._worker_loop, name="imgen-gpu-worker", daemon=True)
        self._thread.start()

    def attach_comm(self, comm) -> None:
        with self._lock:
            self._comm = comm
        comm.on_msg(self._on_comm_msg)

    def send_comm(self, data: dict) -> bool:
        with self._lock:
            comm = self._comm
        if comm is None:
            return False
        try:
            comm.send(data)
            return True
        except Exception:
            return False

    def _prune_records_locked(self) -> None:
        while len(self._done_order) > MAX_CACHED_RESULTS:
            old_id = self._done_order.pop(0)
            self._records.pop(old_id, None)

    def _on_comm_msg(self, msg: dict) -> None:
        data = (msg.get("content") or {}).get("data")
        if not isinstance(data, dict):
            return
        op = str(data.get("op") or "").strip().lower()

        if op == "ping":
            self.send_comm(
                {
                    "op": "pong",
                    "ping_id": data.get("ping_id"),
                    "ts": data.get("ts"),
                    "queue_len": self._queue.qsize(),
                    "code_hash": globals().get("_IMGEN_CODE_HASH") or "",
                }
            )
            return

        if op == "submit":
            job = data.get("job")
            if not isinstance(job, dict) or not job.get("job_id"):
                return
            jid = str(job["job_id"])
            raw_inputs = list(data.get("inputs") or [])
            replay_msg = None
            with self._lock:
                existing = self._records.get(jid)
                if existing is not None:
                    # 幂等去重：绝不重复执行同一 job_id
                    if existing.get("status") == "done" and existing.get("result"):
                        replay_msg = {"op": "result", **existing["result"]}
                    elif existing.get("status") == "failed":
                        replay_msg = {
                            "op": "error",
                            "job_id": jid,
                            "error": existing.get("error") or "执行失败",
                            "stage": existing.get("stage") or "generate",
                        }
                    else:
                        return
                else:
                    self._records[jid] = {"status": "queued"}
            if replay_msg is not None:
                self.send_comm(replay_msg)
                return
            try:
                imgs = _decode_input_images(raw_inputs)
            except Exception as exc:
                err_msg = f"解码参考图失败: {exc}"
                with self._lock:
                    self._records[jid] = {"status": "failed", "error": err_msg, "stage": "env"}
                    self._done_order.append(jid)
                    self._prune_records_locked()
                self.send_comm({"op": "error", "job_id": jid, "error": err_msg, "stage": "env"})
                return
            self._queue.put((job, imgs))
            return

        if op == "query":
            jid = str(data.get("job_id") or "")
            with self._lock:
                rec = dict(self._records.get(jid) or {"status": "unknown"})
            reply = {"op": "state", "job_id": jid, "status": rec.get("status", "unknown")}
            if rec.get("status") == "done" and rec.get("result"):
                reply["result"] = rec["result"]
            elif rec.get("status") == "failed":
                reply["error"] = rec.get("error") or "执行失败"
                reply["stage"] = rec.get("stage") or "generate"
            self.send_comm(reply)
            return

        if op == "ack":
            jid = str(data.get("job_id") or "")
            with self._lock:
                self._records.pop(jid, None)
                self._cancelled.discard(jid)
                if jid in self._done_order:
                    self._done_order.remove(jid)
            return

        if op == "cancel":
            jid = str(data.get("job_id") or "")
            with self._lock:
                self._cancelled.add(jid)
                rec = self._records.get(jid)
                if rec and rec.get("status") == "queued":
                    self._records[jid] = {"status": "cancelled"}
            return

    def _worker_loop(self) -> None:
        global _CURRENT_JOB_ID, _CURRENT_STAGE
        while True:
            job, input_imgs = self._queue.get()
            jid = str(job.get("job_id") or "")
            with self._lock:
                if jid in self._cancelled:
                    self._records[jid] = {"status": "cancelled"}
                    self._done_order.append(jid)
                    self._prune_records_locked()
                    continue
                self._records[jid] = {"status": "running"}

            _CURRENT_JOB_ID = jid
            _CURRENT_STAGE = "load"
            try:
                # 孤儿内核清理仅在非 adopted 会话且首次运行时执行一次
                if job.get("reclaim_orphan_kernels", False) and not self._reclaimed_once:
                    self._reclaimed_once = True
                    _reclaim_orphan_kernels()
                res = _run_job_body(job, input_imgs)
                with self._lock:
                    self._records[jid] = {"status": "done", "result": res}
                    self._done_order.append(jid)
                    self._prune_records_locked()
                self.send_comm({"op": "result", **res})
            except Exception as exc:
                err_msg = str(exc)[:500]
                failed_stage = _CURRENT_STAGE or "generate"
                with self._lock:
                    self._records[jid] = {"status": "failed", "error": err_msg, "stage": failed_stage}
                    self._done_order.append(jid)
                    self._prune_records_locked()
                self.send_comm({"op": "error", "job_id": jid, "error": err_msg, "stage": failed_stage})
            finally:
                _CURRENT_JOB_ID = ""
                _CURRENT_STAGE = "load"


def start_daemon() -> ImgenWorkerDaemon:
    daemon = globals().get("_IMGEN_DAEMON")
    if daemon is None:
        daemon = ImgenWorkerDaemon()
        globals()["_IMGEN_DAEMON"] = daemon

    try:
        ip = get_ipython()  # type: ignore[name-defined]
    except NameError:
        ip = None
    if ip is not None and getattr(ip, "kernel", None) is not None:
        def _on_open(comm, _open_msg):
            daemon.attach_comm(comm)

        ip.kernel.comm_manager.register_target(COMM_TARGET_NAME, _on_open)
    return daemon


if __name__ == "__main__":
    start_daemon()
