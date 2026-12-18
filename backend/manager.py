from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import random
import re
import statistics
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageOps, UnidentifiedImageError

from .colab import (
    ColabClient,
    ColabError,
    JobCancelledError,
    SessionCheckError,
    is_big_gpu,
)
from .config import AppConfig, ModelPreset
from .db import Database, utc_now_iso
from .events import EventBroadcaster
from .kernel_client import ColabKernelClient, KernelDisconnectedError, KernelError
from .notify import Notifier
from .schemas import (
    ASPECT_DIMENSIONS,
    CreateJobRequest,
    GrabberStatusResponse,
    InstanceStatusResponse,
    NotificationEventResponse,
)

logger = logging.getLogger("colab_studio.manager")

THUMB_MAX_WIDTH = 480
ALLOWED_UPLOAD_FORMATS = {"JPEG", "PNG", "WEBP"}
STAGE_ORDER = ("queued", "gpu", "env", "load", "generate", "transfer")
_PROGRESS_VALID_STAGES = set(STAGE_ORDER) | {"job_done", "job_failed"}
_PROGRESS_ALLOWED_KEYS = {
    "stage",
    "detail",
    "pct",
    "i",
    "n",
    "step",
    "steps",
    "cold_load",
    "load_mode",
    "job_id",
    "out_zip",
}


def parse_progress_line(line: str) -> Optional[dict[str, Any]]:
    """解析 worker 输出的 [progress] {...} 结构化进度行，过滤非白名单字段避免泄露敏感信息。"""
    s = (line or "").lstrip()
    if not s.startswith("[progress] "):
        return None
    raw = s[len("[progress] "):].strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    stage = str(data.get("stage") or "").strip().lower()
    if stage not in _PROGRESS_VALID_STAGES:
        return None
    cleaned: dict[str, Any] = {"stage": stage}
    for k in _PROGRESS_ALLOWED_KEYS:
        if k in data and k != "stage" and data[k] is not None:
            cleaned[k] = data[k]
    return cleaned


def weighted_recent_median(values: list[float], decay: float = 0.85) -> float:
    """按新→旧顺序对样本做指数衰减加权中位数，兼顾抗毛刺与对近期速度变化的敏感度。"""
    if not values:
        return 0.0
    pairs = sorted((float(v), decay**idx) for idx, v in enumerate(values))
    total_w = sum(w for _, w in pairs)
    acc = 0.0
    for val, w in pairs:
        acc += w
        if acc >= total_w * 0.5:
            return val
    return pairs[-1][0]


def is_dual_resident_gpu(gpu_label: Optional[str]) -> bool:
    """判断是否为 >=60GB 双模型常驻大卡（H100 / G4 96GB / A100:highmem 80GB）。"""
    hw = (gpu_label or "").upper()
    if any(tag in hw for tag in ("H100", "G4", "6000", "B200")):
        return True
    if "A100" in hw and "HIGH" in hw:
        return True
    return False


def estimate_service_seconds(
    history: list[dict[str, Any]],
    count: int = 1,
    load_mode: str = "hot",
    include_transfer: bool = True,
) -> Optional[float]:
    """基于近期历史样本估算单个任务的净服务时长（不含 queued 与流水线排队等待时间）。

    流水线连续执行时，前一张回传（transfer）与下一张 GPU 推理（generate）并行重叠，
    因此首个任务 include_transfer=True，后续排队任务 include_transfer=False（按净推理吞吐累加）。
    """
    if not history:
        return None
    gen_per_img: list[float] = []
    transfers: list[float] = []
    loads: list[float] = []
    services: list[float] = []

    for row in history:
        t = row.get("stage_timings") or {}
        rc = max(1, int(row.get("count") or 1))
        g_per = t.get("generate_per_img_s")
        if isinstance(g_per, (int, float)) and g_per > 0:
            gen_per_img.append(float(g_per))
        elif isinstance(t.get("generate"), (int, float)) and float(t["generate"]) > 0:
            gen_per_img.append(float(t["generate"]) / rc)

        tr = t.get("transfer")
        if isinstance(tr, (int, float)) and tr >= 0:
            transfers.append(float(tr))

        if load_mode != "hot":
            nl = t.get("net_load_s")
            if isinstance(nl, (int, float)) and nl >= 0:
                loads.append(float(nl))
            elif isinstance(t.get("load"), (int, float)) and float(t["load"]) >= 0:
                loads.append(float(t["load"]))

        svc = t.get("service_s")
        if isinstance(svc, (int, float)) and svc > 0:
            services.append(float(svc) / rc)

    if gen_per_img:
        est = weighted_recent_median(gen_per_img) * max(1, count)
        if include_transfer and transfers:
            est += weighted_recent_median(transfers)
        if load_mode != "hot" and loads:
            est += weighted_recent_median(loads)
        return round(max(0.5, est), 1)
    if services:
        return round(max(0.5, weighted_recent_median(services) * max(1, count)), 1)
    return None


def estimate_remaining_seconds(
    history: list[dict[str, Any]],
    cur_stage: str,
    cur_stage_elapsed: float,
    count: int = 1,
    i: Optional[int] = None,
    n: Optional[int] = None,
    step: Optional[int] = None,
    steps: Optional[int] = None,
) -> Optional[float]:
    """根据最近已完成任务的结构化 stage_timings 加权中位数估算当前执行任务的剩余秒数；无历史返回 None。"""
    if not history or cur_stage not in STAGE_ORDER:
        return None
    cur_idx = STAGE_ORDER.index(cur_stage)
    per_stage: dict[str, list[float]] = {s: [] for s in STAGE_ORDER}
    for row in history:
        timings = row.get("stage_timings") or {}
        row_count = max(1, int(row.get("count") or 1))
        for s in STAGE_ORDER:
            # 排队等待时间不计入服务耗时估算；load 优先取净加载 net_load_s
            if s == "queued":
                continue
            if s == "load" and isinstance(timings.get("net_load_s"), (int, float)):
                per_stage[s].append(float(timings["net_load_s"]))
                continue
            val = timings.get(s)
            if isinstance(val, (int, float)) and val >= 0:
                if s == "generate":
                    per_stage[s].append(float(val) / row_count)
                else:
                    per_stage[s].append(float(val))

    medians: dict[str, float] = {}
    for s, vals in per_stage.items():
        if vals:
            med = weighted_recent_median(vals)
            medians[s] = med * max(1, count) if s == "generate" else med

    if not medians:
        return None

    rem = 0.0
    if cur_stage in medians:
        est_cur = medians[cur_stage]
        if cur_stage == "generate" and i and n and steps and steps > 0 and n > 0:
            cur_step = max(0, min(int(step or 0), int(steps)))
            frac = min(1.0, max(0.0, ((int(i) - 1) + cur_step / float(steps)) / float(n)))
            rem += max(0.0, est_cur * (1.0 - frac))
        else:
            rem += max(0.0, est_cur - max(0.0, cur_stage_elapsed))

    for s in STAGE_ORDER[cur_idx + 1 :]:
        if s in medians:
            rem += medians[s]
    return round(rem, 1)


def _dims_to_aspect(width: int, height: int) -> str:
    if width == height:
        return "square"
    return "landscape" if width > height else "portrait"


def _iso_to_ts(iso_str: Optional[str]) -> Optional[float]:
    if not iso_str:
        return None
    try:
        return datetime.fromisoformat(iso_str).timestamp()
    except Exception:
        return None

# 匹配中文多图指代（如 图1 / 图 2 / 图片1 / 参考图2 / 第1张图 / 第 2 张参考图），避免误伤“构图1”等词
_MULTIREF_CN_RE = re.compile(
    r"(?<![构拼截缩原主配动视地草蓝版])"
    r"(?:第\s*([1-9])\s*张(?:参考图|图片|照片|图)?|(?:参考图|图片|图)\s*([1-9])(?!\d))"
)


def normalize_multiref_prompt(prompt: str, ref_count: int) -> str:
    """多图编辑时将中文图编号（图1/图2/第1张图等）规范化为 Qwen-2.1 识别的 Picture 1/2/3。"""
    if ref_count < 2 or not prompt:
        return prompt

    def _repl(match: re.Match[str]) -> str:
        num_str = match.group(1) or match.group(2)
        if not num_str:
            return match.group(0)
        idx = int(num_str)
        if 1 <= idx <= ref_count:
            return f"Picture {idx}"
        return match.group(0)

    return _MULTIREF_CN_RE.sub(_repl, prompt)


class UploadTooLargeError(ValueError):
    """Raised when uploaded file exceeds configured server.upload_max_mb."""


class ResourceNotFoundError(ValueError):
    """资源不存在或无权访问（对外统一返回 404，避免暴露他人资源存在性）。"""


def _compute_scaled_dims(width: int, height: int, max_long_side: int) -> tuple[int, int]:
    """按长边上限等比缩放并对齐到 16 的倍数，保持长宽比不变。"""
    w, h = max(16, int(width)), max(16, int(height))
    long_side = max(w, h)
    if max_long_side > 0 and long_side > max_long_side:
        scale = max_long_side / float(long_side)
        w = max(16, int(round(w * scale)))
        h = max(16, int(round(h * scale)))
    w = max(16, (w // 16) * 16)
    h = max(16, (h // 16) * 16)
    return w, h


def _prepare_remote_image(src: Path, dst: Path, max_long_side: int) -> tuple[int, int]:
    """将源图转为 RGB PNG，若长边超过上限则等比缩放，写入 dst。"""
    with Image.open(src) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        target_w, target_h = _compute_scaled_dims(img.width, img.height, max_long_side)
        if max(img.width, img.height) > max_long_side > 0:
            img = img.resize((target_w, target_h), Image.Resampling.LANCZOS)
        img.save(dst, format="PNG")
        return target_w, target_h


def _make_thumbnail(src: Path, dst: Path) -> None:
    with Image.open(src) as img:
        img = img.convert("RGB")
        if img.width > THUMB_MAX_WIDTH:
            ratio = THUMB_MAX_WIDTH / float(img.width)
            new_h = max(1, int(img.height * ratio))
            img = img.resize((THUMB_MAX_WIDTH, new_h), Image.Resampling.LANCZOS)
        img.save(dst, format="WEBP", quality=82, method=4)


def _decode_and_strip_upload(raw_bytes: bytes, dst_png: Path, dst_thumb: Path) -> tuple[int, int]:
    """按内容校验 jpg/png/webp，按 EXIF 转正并剥离全部 EXIF（含 GPS），重编码为 PNG + WebP 缩略图。"""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            if fmt not in ALLOWED_UPLOAD_FORMATS:
                raise ValueError(f"不支持的图片格式（仅支持 JPG/PNG/WebP，实际为 {fmt or '未知'}）")
            img.load()
            img = ImageOps.exif_transpose(img)
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                clean = bg
            else:
                clean = img.convert("RGB")
            # 新建像素缓冲区再保存，确保彻底剥离 EXIF / GPS / XMP / ICC 等所有元数据
            stripped = Image.frombytes("RGB", clean.size, clean.tobytes())
            stripped.save(dst_png, format="PNG")
            w, h = stripped.size
    except UnidentifiedImageError as exc:
        raise ValueError("无法识别的图片文件，请上传有效的 JPG/PNG/WebP 图片") from exc
    except OSError as exc:
        raise ValueError(f"图片文件已损坏或无法解码: {exc}") from exc
    _make_thumbnail(dst_png, dst_thumb)
    return w, h


def _prepare_remote_image_b64(src_path: Path, max_long_side: int) -> tuple[str, tuple[int, int]]:
    """按长边上限等比缩放参考图并直接编码为内存 PNG base64，不写临时文件。"""
    with Image.open(src_path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        long_side = max(w, h)
        if max_long_side > 0 and long_side > max_long_side:
            scale = max_long_side / float(long_side)
            new_w = max(8, int(round(w * scale / 8.0)) * 8)
            new_h = max(8, int(round(h * scale / 8.0)) * 8)
            rgb = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii"), rgb.size


KEEPALIVE_ERROR_THRESHOLD = 3


class InstanceManager:
    def __init__(
        self,
        cfg: AppConfig,
        db: Database,
        colab: ColabClient,
        grabber: Optional[Any] = None,
        kernel: Optional[Any] = None,
        notifier: Optional[Notifier] = None,
    ):
        self.cfg = cfg
        self.db = db
        self.colab = colab
        self.grabber = grabber
        self.notifier = notifier or Notifier(cfg)
        self.kernel = kernel or ColabKernelClient(cfg, refresh_session_fn=colab.session_exists)
        self.kernel.set_handlers(
            on_event=self._on_kernel_event,
            on_disconnect=self._on_kernel_disconnect,
        )
        self.state: str = "stopped"
        self.current_job_id: Optional[str] = None
        self.last_error: Optional[str] = None
        self.last_activity_at: Optional[float] = None
        self._last_known_gpu: Optional[str] = None
        self._last_keepalive_at: float = 0.0
        self._last_keepalive_result_at: Optional[str] = None
        self._last_keepalive_ok_at: Optional[str] = None
        self._last_keepalive_ok: Optional[bool] = None
        self._last_keepalive_error: Optional[str] = None
        self._keepalive_fail_streak: int = 0
        self._idle_liveness_interval_seconds: float = 90.0
        self._watchdog_tick_seconds: float = 30.0
        self._session_check_retries: int = 3
        self._session_check_retry_delay_s: float = 5.0
        self._last_liveness_check_at: float = 0.0
        self._deps_installed: bool = False
        self._pipeline_depth: int = 3
        self._wave_started_mono: Optional[float] = None
        self._wave_done_images: int = 0
        self._wave_failed_jobs: int = 0
        self._wave_had_jobs: bool = False
        self._resident_families: set[str] = set()
        self._gpu_start_history: list[float] = []
        self.events = EventBroadcaster()
        self._sse_heartbeat_s: float = 15.0
        if hasattr(self.notifier, "set_on_event"):
            self.notifier.set_on_event(self._schedule_instance_broadcast)
        if self.grabber is not None and hasattr(self.grabber, "set_on_change"):
            self.grabber.set_on_change(self._schedule_instance_broadcast)

        self._lifecycle_lock = asyncio.Lock()
        self._wake_event = asyncio.Event()
        self._recover_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._shutting_down: bool = False
        self._worker_task: Optional[asyncio.Task[Any]] = None
        self._watchdog_task: Optional[asyncio.Task[Any]] = None
        self._manual_start_task: Optional[asyncio.Task[Any]] = None
        self._liveness_probe_task: Optional[asyncio.Task[Any]] = None
        self._job_progress: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._inflight: dict[str, dict[str, Any]] = {}
        self._last_dispatched_owner: Optional[str] = None

    async def start(self) -> None:
        self.db.fail_interrupted_jobs()
        self._worker_task = asyncio.create_task(self._worker_loop(), name="colab-studio-worker")
        self._watchdog_task = asyncio.create_task(self._idle_watchdog(), name="colab-studio-watchdog")
        asyncio.create_task(self._probe_existing_session(), name="colab-studio-startup-probe")
        if self.db.count_queued_jobs() > 0:
            self._wake_event.set()

    def _save_active_session_state(self, gpu: Optional[str] = None) -> None:
        ep = self.colab.get_current_endpoint() if hasattr(self.colab, "get_current_endpoint") else ""
        gpu_val = gpu or self._last_known_gpu or getattr(self.colab, "active_gpu", None) or ""
        adopted = (
            self.colab.is_current_session_adopted()
            if hasattr(self.colab, "is_current_session_adopted")
            else bool(getattr(self.colab, "session_adopted", False))
        )
        payload = {
            "session_name": self.cfg.colab.session_name,
            "gpu": gpu_val,
            "endpoint": ep,
            "adopted": adopted,
            "last_activity_at": self.last_activity_at,
            "last_keepalive_ok_at": self._last_keepalive_ok_at,
            "updated_at": utc_now_iso(),
        }
        try:
            p = self.cfg.active_session_path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception as exc:
            logger.debug("保存活跃会话状态文件失败: %s", exc)

    def _load_active_session_state(self) -> Optional[dict[str, Any]]:
        p = self.cfg.active_session_path
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and (data.get("gpu") or data.get("endpoint")):
                return data
        except Exception:
            pass
        return None

    def _clear_active_session_state(self) -> None:
        try:
            self.cfg.active_session_path.unlink(missing_ok=True)
        except Exception:
            pass

    async def _check_session_liveness(
        self,
        *,
        retries: Optional[int] = None,
        delay_s: Optional[float] = None,
    ) -> str:
        """统一三态会话存活判定：'alive' | 'missing' | 'unknown'。

        查询失败（rc!=0 / 网络或凭证瞬断 / SessionCheckError）返回 'unknown' 时短退避重试，
        绝不把查询失败当成 'missing' 误判丢失。
        """
        max_attempts = max(1, int(retries if retries is not None else self._session_check_retries))
        retry_delay = float(delay_s if delay_s is not None else self._session_check_retry_delay_s)
        for attempt in range(1, max_attempts + 1):
            try:
                if hasattr(self.colab, "check_session_state"):
                    state = await self.colab.check_session_state()
                else:
                    ok = await self.colab.session_exists()
                    state = "alive" if ok else "missing"
            except SessionCheckError as exc:
                logger.warning("Colab 会话状态查询失败（第 %d/%d 次）: %s", attempt, max_attempts, exc)
                state = "unknown"
            except Exception as exc:
                logger.warning("Colab 会话状态查询异常（第 %d/%d 次）: %s", attempt, max_attempts, exc)
                state = "unknown"
            if state in ("alive", "missing"):
                return state
            if attempt < max_attempts and not self._stop_event.is_set():
                await asyncio.sleep(retry_delay)
        return "unknown"

    async def _probe_existing_session(self) -> None:
        try:
            st = await self._check_session_liveness()
            if st == "alive":
                async with self._lifecycle_lock:
                    if self.state == "stopped":
                        self.state = "idle"
                        self._deps_installed = True
                        self.last_activity_at = time.time()
                        self._last_liveness_check_at = self.last_activity_at
                        self._last_known_gpu = getattr(self.colab, "active_gpu", None) or None
                        self._save_active_session_state(self._last_known_gpu)
                        logger.info(
                            "检测到已存在的 Colab 会话 %s (%s)，接管为空闲状态",
                            self.cfg.colab.session_name,
                            self._last_known_gpu or "-",
                        )
                        self._schedule_instance_broadcast()
            elif st == "missing":
                prev = self._load_active_session_state()
                if prev:
                    async with self._lifecycle_lock:
                        if self.state == "stopped":
                            prev_gpu = str(prev.get("gpu") or "")
                            prev_ep = str(prev.get("endpoint") or "")
                            prev_ka = prev.get("last_keepalive_ok_at")
                            prev_act = prev.get("last_activity_at")
                            await self._handle_unexpected_session_loss(
                                "服务启动探测：上次在用的会话已不存在",
                                override_gpu=prev_gpu,
                                override_endpoint=prev_ep,
                                override_last_keepalive_ok_at=prev_ka,
                                override_last_activity_at=prev_act,
                            )
            else:
                logger.warning("启动探测 Colab 会话状态返回 unknown（网络/凭证异常），暂不判丢失")
        except Exception as exc:
            logger.warning("启动探测 Colab 会话失败: %s", exc)

    async def shutdown(self) -> None:
        self._shutting_down = True
        self._stop_event.set()
        self._wake_event.set()
        self._recover_event.set()
        # 先立刻取消调度与监控任务，避免后续 await 期间事件循环继续从 queued 取新任务
        for t in (self._worker_task, self._watchdog_task, self._manual_start_task, self._liveness_probe_task):
            if t and not t.done():
                t.cancel()
        if self.grabber is not None:
            await self.grabber.cancel_active_grab()
        if hasattr(self.kernel, "close"):
            await self.kernel.close()
        for t in (self._worker_task, self._watchdog_task, self._manual_start_task, self._liveness_probe_task):
            if t and not t.done():
                try:
                    await t
                except asyncio.CancelledError:
                    pass

    def _resolve_edit_model(self, requested_key: Optional[str]) -> tuple[str, ModelPreset]:
        key = (requested_key or "").strip() or self.cfg.colab.edit_model_key
        preset = self.cfg.models.get(key)
        if not preset:
            for k, m in self.cfg.models.items():
                if m.supports_edit or m.family == "qwen21":
                    key, preset = k, m
                    break
        if not preset:
            raise ValueError(f"未配置可用的改图模型: {key}")
        if not (preset.supports_edit or preset.family == "qwen21"):
            raise ValueError(f"模型 {key} 不支持改图")
        return key, preset

    async def save_uploaded_image(self, raw_bytes: bytes, owner: str = "admin") -> dict[str, Any]:
        max_bytes = max(1, int(self.cfg.server.upload_max_mb)) * 1024 * 1024
        if not raw_bytes:
            raise ValueError("上传文件为空")
        if len(raw_bytes) > max_bytes:
            raise UploadTooLargeError(f"图片超过上限 {self.cfg.server.upload_max_mb} MB")

        img_id = uuid.uuid4().hex
        job_id = f"upload_{img_id}"
        rel_img = f"{img_id}.png"
        rel_thumb = f"{img_id}.webp"
        dst_img = self.cfg.images_path / rel_img
        dst_thumb = self.cfg.thumbs_path / rel_thumb

        try:
            w, h = await asyncio.to_thread(_decode_and_strip_upload, raw_bytes, dst_img, dst_thumb)
        except Exception:
            dst_img.unlink(missing_ok=True)
            dst_thumb.unlink(missing_ok=True)
            raise

        now = utc_now_iso()
        self.db.create_job(
            {
                "id": job_id,
                "owner": owner,
                "status": "done",
                "job_type": "upload",
                "model_key": "upload",
                "model_name": "本地上传",
                "prompt": "",
                "effective_prompt": "",
                "negative_prompt": "",
                "width": w,
                "height": h,
                "count": 1,
                "seed": 0,
                "steps": 0,
                "cfg": 0.0,
                "sampler": "upload",
                "clip_skip": 0,
                "source_image_id": None,
                "reference_image_ids": [],
                "error": None,
                "log": None,
                "created_at": now,
                "started_at": now,
                "finished_at": now,
            }
        )
        return self.db.create_image(
            {
                "id": img_id,
                "owner": owner,
                "job_id": job_id,
                "model_key": "upload",
                "model_name": "本地上传",
                "prompt": "",
                "effective_prompt": "",
                "negative_prompt": "",
                "width": w,
                "height": h,
                "seed": 0,
                "steps": 0,
                "cfg": 0.0,
                "sampler": "upload",
                "clip_skip": 0,
                "elapsed_sec": None,
                "source": "upload",
                "source_image_id": None,
                "reference_image_ids": [],
                "edit_instruction": None,
                "file_path": rel_img,
                "thumb_path": rel_thumb,
                "created_at": now,
            }
        )

    def enqueue_job(self, req: CreateJobRequest, owner: str = "admin") -> dict[str, Any]:
        prompt = req.prompt.strip()
        if not prompt:
            raise ValueError("提示词/指令不能为空")

        source_image_id: Optional[str] = None
        ref_ids: list[str] = []

        if req.job_type == "edit":
            model_key, preset = self._resolve_edit_model(req.model_key)
            primary_id = (req.source_image_id or "").strip()
            if not primary_id:
                raise ValueError("改图任务必须指定源图 source_image_id")

            # 主图固定为图1，其余参考图按传入顺序去重拼接
            ordered: list[str] = [primary_id]
            for rid in req.reference_image_ids:
                r = (rid or "").strip()
                if r and r not in ordered:
                    ordered.append(r)

            max_refs = max(1, int(self.cfg.colab.edit_max_reference_images))
            if len(ordered) > max_refs:
                raise ValueError(f"参考图数量超过上限（最多 {max_refs} 张，含主图）")

            primary_img: Optional[dict[str, Any]] = None
            for idx, rid in enumerate(ordered):
                rec = self.db.get_image(rid, owner=owner)
                if not rec:
                    raise ResourceNotFoundError(f"参考图不存在: {rid}")
                fpath = self.cfg.images_path / rec["file_path"]
                if not fpath.exists():
                    raise ResourceNotFoundError(f"参考图文件缺失: {rid}")
                if idx == 0:
                    primary_img = rec

            assert primary_img is not None
            max_long = int(preset.max_long_side or self.cfg.colab.edit_max_long_side)
            w, h = _compute_scaled_dims(primary_img["width"], primary_img["height"], max_long)
            source_image_id = primary_id
            ref_ids = ordered
        else:
            model_key = (req.model_key or "").strip()
            preset = self.cfg.models.get(model_key)
            if not preset:
                raise ValueError(f"未知模型: {req.model_key}")
            w, h = ASPECT_DIMENSIONS[req.aspect]

        prefix = preset.prompt_prefix or ""
        if req.job_type == "edit" and len(ref_ids) >= 2:
            effective_prompt = normalize_multiref_prompt(prompt, len(ref_ids))
        elif prefix and not prompt.lower().startswith(prefix.strip().lower()[:15]):
            effective_prompt = f"{prefix}{prompt}"
        else:
            effective_prompt = prompt

        seed = req.seed if req.seed is not None else random.randint(0, 2**31 - 1)
        job = {
            "id": uuid.uuid4().hex,
            "owner": owner,
            "status": "queued",
            "job_type": req.job_type,
            "model_key": model_key,
            "model_name": preset.name,
            "prompt": prompt,
            "effective_prompt": effective_prompt,
            "negative_prompt": preset.negative_prompt,
            "width": w,
            "height": h,
            "count": req.count,
            "seed": seed,
            "steps": preset.steps,
            "cfg": preset.cfg,
            "sampler": preset.sampler,
            "clip_skip": preset.clip_skip,
            "source_image_id": source_image_id,
            "reference_image_ids": ref_ids,
            "error": None,
            "log": None,
            "created_at": utc_now_iso(),
            "started_at": None,
            "finished_at": None,
        }
        created = self.db.create_job(job)
        self._wake_event.set()
        self._broadcast_job(created["id"])
        self._broadcast_queue_eta()
        self._schedule_instance_broadcast()
        return created

    def effective_idle_timeout_minutes(self) -> int:
        """按当前实际分配的 GPU 分级返回空闲停机分钟数：大卡用 idle_timeout_minutes_big，小卡用 idle_timeout_minutes。"""
        active_gpu = getattr(self.colab, "active_gpu", None)
        if is_big_gpu(active_gpu):
            return int(self.cfg.colab.idle_timeout_minutes_big)
        return int(self.cfg.colab.idle_timeout_minutes)

    def _init_job_progress(self, job: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        created_ts = _iso_to_ts(job.get("created_at")) or now
        queued_s = round(max(0.0, now - created_ts), 2)
        prog: dict[str, Any] = {
            "stage": "gpu",
            "detail": "正在准备 GPU 实例...",
            "pct": None,
            "i": None,
            "n": job.get("count") or 1,
            "step": None,
            "steps": job.get("steps"),
            "attempt_gpu": None,
            "attempt_round": None,
            "max_rounds": None,
            "web_gpu_detected": None,
            "cli_gpu_unavailable": False,
            "cold_load": False,
            "load_mode": None,
            "stage_timings": {"queued": queued_s},
            "stage_started_at": now,
            "started_ts": now,
        }
        self._job_progress[job["id"]] = prog
        return prog

    def _update_job_progress(self, job_id: str, stage: str, detail: str = "", **extra: Any) -> None:
        prog = self._job_progress.get(job_id)
        if not prog:
            return
        now = time.time()
        prev_stage = prog.get("stage")
        if prev_stage and prev_stage != stage:
            elapsed = round(max(0.0, now - float(prog.get("stage_started_at") or now)), 2)
            timings = prog["stage_timings"]
            timings[prev_stage] = round(float(timings.get(prev_stage, 0.0)) + elapsed, 2)
            prog["stage"] = stage
            prog["stage_started_at"] = now
            # 切段时重置上一段专属细节字段
            prog["pct"] = None
            if stage != "generate":
                prog["i"] = None
                prog["step"] = None
            if stage != "gpu":
                prog["cli_gpu_unavailable"] = False
                prog["web_gpu_detected"] = None
        if detail:
            prog["detail"] = detail
        for k, v in extra.items():
            if v is not None:
                prog[k] = v
        self._broadcast_job(job_id)

    def _record_server_event(
        self,
        event_type: str,
        summary: str,
        *,
        severity: str = "info",
        gpu: Optional[str] = None,
        endpoint: Optional[str] = None,
        conn_state: Optional[str] = None,
        detail_text: str = "",
        meta: Optional[dict[str, Any]] = None,
    ) -> None:
        try:
            ep = endpoint
            if ep is None and hasattr(self.colab, "get_current_endpoint"):
                ep = self.colab.get_current_endpoint() or None
            g = gpu if gpu is not None else (getattr(self.colab, "active_gpu", None) or self._last_known_gpu)
            self.db.record_session_event(
                source="server",
                event_type=event_type,
                severity=severity,
                gpu=g or None,
                endpoint=ep or None,
                conn_state=conn_state,
                summary=summary,
                detail_text=detail_text,
                screenshots_dir=self.cfg.session_events_path,
                meta=meta or {},
            )
        except Exception as exc:
            logger.debug("记录服务端会话事件失败 (%s): %s", event_type, exc)

    def _sync_grabber_policy(self) -> None:
        if self.grabber is None or not hasattr(self.grabber, "update_session_policy"):
            return
        ep = self.colab.get_current_endpoint() if hasattr(self.colab, "get_current_endpoint") else ""
        gpu = getattr(self.colab, "active_gpu", None) or self._last_known_gpu or ""
        managed_active = self.state in ("idle", "busy") and bool(ep)
        try:
            self.grabber.update_session_policy(
                managed_active=managed_active,
                managed_endpoint=ep or None,
                managed_gpu=gpu or None,
            )
        except Exception as exc:
            logger.debug("同步 grabber session_policy 失败: %s", exc)

    def _schedule_instance_broadcast(self) -> None:
        self._sync_grabber_policy()
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._broadcast_instance())
        except RuntimeError:
            pass

    async def _broadcast_instance(self) -> None:
        try:
            st = await self.get_status(refresh_usage=False)
            self.events.publish("instance", {"instance": st.model_dump(), "server_ts": round(time.time(), 2)})
        except Exception:
            pass

    def _broadcast_job(self, job_id: str) -> None:
        job = self.db.get_job(job_id)
        if not job:
            return
        self.events.publish(
            "job",
            {"job": self.decorate_job(job), "server_ts": round(time.time(), 2)},
            target_owner=job.get("owner"),
        )

    def _broadcast_queue_eta(self) -> None:
        now = time.time()
        owners = self.events.subscribed_owners()
        if not owners:
            return
        active_ids: list[str] = list(self._inflight.keys())
        for qj in self.db.list_queued_jobs(last_dispatched_owner=self._last_dispatched_owner):
            if qj["id"] not in active_ids:
                active_ids.append(qj["id"])
        decorated: list[dict[str, Any]] = []
        for jid in active_ids:
            j = self.db.get_job(jid)
            if j:
                decorated.append(self.decorate_job(j))
        for sub_owner in owners:
            if sub_owner is None:
                self.events.publish(
                    "queue_updated",
                    {"jobs": decorated, "server_ts": round(now, 2)},
                    admin_only=True,
                )
            else:
                mine = [x for x in decorated if x.get("owner") == sub_owner]
                self.events.publish(
                    "queue_updated",
                    {"jobs": mine, "server_ts": round(now, 2)},
                    target_owner=sub_owner,
                    include_admin_scope=False,
                )

    async def build_snapshot(self, job_limit: int = 30, owner: Optional[str] = None) -> dict[str, Any]:
        st = await self.get_status(refresh_usage=False)
        jobs = [self.decorate_job(j) for j in self.db.list_jobs(limit=job_limit, owner=owner)]
        return {
            "instance": st.model_dump(),
            "jobs": jobs,
            "server_ts": round(time.time(), 2),
        }

    def _finalize_stage_timings(self, job_id: str) -> dict[str, float]:
        prog = self._job_progress.get(job_id)
        if not prog:
            return {}
        now = time.time()
        cur_stage = prog.get("stage")
        timings = dict(prog.get("stage_timings") or {})
        if cur_stage:
            elapsed = round(max(0.0, now - float(prog.get("stage_started_at") or now)), 2)
            timings[cur_stage] = round(float(timings.get(cur_stage, 0.0)) + elapsed, 2)
        return timings

    def _model_family(self, model_key: str, job_type: Optional[str] = None) -> str:
        if job_type == "edit":
            return "qwen21"
        preset = self.cfg.models.get(model_key)
        fam = (preset.family if preset else "sdxl").strip().lower()
        return "qwen21" if fam == "qwen21" else "sdxl"

    def _query_history_for_estimate(
        self,
        model_key: str,
        job_type: str,
        gpu_name: Optional[str],
        load_mode: Optional[str],
    ) -> list[dict[str, Any]]:
        # 仅取新执行层（KERNEL_TIMING / exec_v2）样本，彻底排除旧子进程架构（~18s/张）污染
        if gpu_name and load_mode:
            rows = self.db.list_completed_timings(
                model_key, job_type, gpu_name=gpu_name, load_mode=load_mode, only_kernel_v2=True
            )
            if rows:
                return rows
        if load_mode:
            rows = self.db.list_completed_timings(
                model_key, job_type, load_mode=load_mode, only_kernel_v2=True
            )
            if rows:
                return rows
        if gpu_name:
            rows = self.db.list_completed_timings(
                model_key, job_type, gpu_name=gpu_name, only_kernel_v2=True
            )
            if rows:
                return rows
        return self.db.list_completed_timings(model_key, job_type, only_kernel_v2=True)

    def _estimate_gpu_startup_seconds(self) -> Optional[float]:
        samples = list(self._gpu_start_history) + self.db.list_recent_gpu_startup_seconds(limit=10)
        if not samples:
            return None
        return round(weighted_recent_median(samples[:10]), 1)

    def _estimate_switch_seconds(self, gpu_name: Optional[str], model_key: str, job_type: str) -> float:
        if is_dual_resident_gpu(gpu_name):
            return 0.0
        sw_samples = self.db.list_recent_switch_seconds(gpu_name=gpu_name, limit=10)
        if sw_samples:
            return round(weighted_recent_median(sw_samples), 1)
        # 无 switch_s 样本时回退同模型 disk 加载耗时
        disk_rows = self._query_history_for_estimate(model_key, job_type, gpu_name, "disk")
        loads = [
            float(r["stage_timings"].get("net_load_s", r["stage_timings"].get("load", 0.0)))
            for r in disk_rows
            if isinstance(r["stage_timings"].get("net_load_s", r["stage_timings"].get("load")), (int, float))
        ]
        loads = [x for x in loads if x > 0.5]
        return round(weighted_recent_median(loads), 1) if loads else 15.0

    def _compute_queue_eta_map(self, now: Optional[float] = None) -> dict[str, tuple[Optional[float], Optional[str]]]:
        """按当前队列与流水线实时状态动态计算每个活动任务（running + queued）的 (eta_sec, eta_note)。"""
        now_ts = now if now is not None else time.time()
        result: dict[str, tuple[Optional[float], Optional[str]]] = {}

        # 1. 断连重连中 -> 所有活动任务时间不确定
        if self._recover_event.is_set() and self._inflight:
            for jid in list(self._inflight.keys()):
                result[jid] = (None, "连接中断重连中，时间不确定")
            for qj in self.db.list_queued_jobs(last_dispatched_owner=self._last_dispatched_owner):
                result[qj["id"]] = (None, "连接中断重连中，时间不确定")
            return result

        gpu_name = getattr(self.colab, "active_gpu", None) or None
        gpu_online = self.state in ("idle", "busy") and bool(gpu_name)
        queued_list = self.db.list_queued_jobs(last_dispatched_owner=self._last_dispatched_owner)

        # 2. 无 GPU 在线（未开机 / 等卡 / 异常）
        if not gpu_online:
            grab_state = (self.grabber.get_status().get("state") if self.grabber is not None else None) or ""
            if grab_state in ("captcha", "blocked"):
                note = "等待人工处理验证码，时间不确定" if grab_state == "captcha" else "扩展抢卡受阻，时间不确定"
                for jid in list(self._inflight.keys()):
                    result[jid] = (None, note)
                for qj in queued_list:
                    result[qj["id"]] = (None, note)
                return result

            gpu_est = self._estimate_gpu_startup_seconds()
            if gpu_est is None:
                for jid in list(self._inflight.keys()):
                    result[jid] = (None, "等卡中，时间不确定")
                for qj in queued_list:
                    result[qj["id"]] = (None, "等卡中，时间不确定")
                return result

            # 有近期开卡历史：先算开卡剩余时长，再按队列依次累加冷加载 + 净服务时间
            gpu_elapsed = 0.0
            for jid, prog in self._job_progress.items():
                if prog.get("stage") == "gpu":
                    gpu_elapsed = max(gpu_elapsed, max(0.0, now_ts - float(prog.get("stage_started_at") or now_ts)))
            cursor = max(1.0, gpu_est - gpu_elapsed)
            sim_resident: set[str] = set()
            # 正在 starting 的任务（可能在 _job_progress 但尚未进入 _inflight）
            ordered_pending: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            for jid in list(self._inflight.keys()):
                ordered_pending.append(self._inflight[jid]["job"])
                seen_ids.add(jid)
            for jid in list(self._job_progress.keys()):
                if jid not in seen_ids:
                    jobj = self.db.get_job(jid)
                    if jobj and jobj.get("status") == "running":
                        ordered_pending.append(jobj)
                        seen_ids.add(jid)
            for qj in queued_list:
                if qj["id"] not in seen_ids:
                    ordered_pending.append(qj)
                    seen_ids.add(qj["id"])

            for job in ordered_pending:
                mkey = job["model_key"]
                jtype = job.get("job_type") or "txt2img"
                cnt = int(job.get("count") or 1)
                fam = self._model_family(mkey, jtype)
                mode = "hot" if fam in sim_resident else "disk"
                hist = self._query_history_for_estimate(mkey, jtype, gpu_name, mode)
                if not hist and mode != "hot":
                    hist = self._query_history_for_estimate(mkey, jtype, gpu_name, "download")
                svc = estimate_service_seconds(
                    hist, count=cnt, load_mode=mode, include_transfer=(job is ordered_pending[0])
                )
                if svc is None:
                    result[job["id"]] = (None, "等卡中，时间不确定")
                    continue
                cursor = round(cursor + svc, 1)
                result[job["id"]] = (cursor, None)
                sim_resident.add(fam)
            return result

        # 3. 有 GPU 在线：模拟流水线 + 排队队列逐个累加净服务时间
        cursor = 0.0
        dual_res = is_dual_resident_gpu(gpu_name)
        sim_resident = set(self._resident_families)
        seen_ids = set()

        # 先算当前 _inflight 任务（按提交顺序：第 1 个为正在 GPU 上执行的任务，其余为已预推在内核队列等待）
        inflight_items = list(self._inflight.items())
        for idx, (jid, entry) in enumerate(inflight_items):
            seen_ids.add(jid)
            job = entry["job"]
            mkey = job["model_key"]
            jtype = job.get("job_type") or "txt2img"
            cnt = int(job.get("count") or 1)
            fam = self._model_family(mkey, jtype)
            prog = self._job_progress.get(jid) or {}
            cur_stage = prog.get("stage") or "load"
            stage_elapsed = max(0.0, now_ts - float(prog.get("stage_started_at") or now_ts))

            if idx == 0:
                load_mode = prog.get("load_mode") or ("hot" if fam in sim_resident else "disk")
                hist = self._query_history_for_estimate(mkey, jtype, gpu_name, load_mode)
                rem = estimate_remaining_seconds(
                    hist,
                    cur_stage,
                    stage_elapsed,
                    count=cnt,
                    i=prog.get("i"),
                    n=prog.get("n"),
                    step=prog.get("step"),
                    steps=prog.get("steps"),
                )
                if rem is None:
                    result[jid] = (None, "时间不确定")
                else:
                    cursor = round(cursor + rem, 1)
                    result[jid] = (cursor, None)
            else:
                need_switch = (fam not in sim_resident) and bool(sim_resident) and not dual_res
                sw_s = self._estimate_switch_seconds(gpu_name, mkey, jtype) if need_switch else 0.0
                mode = "hot" if (fam in sim_resident or need_switch) else "disk"
                hist = self._query_history_for_estimate(mkey, jtype, gpu_name, mode)
                # 流水线中后续任务的 transfer 与前序推理并行重叠，按净推理吞吐累加
                svc = estimate_service_seconds(hist, count=cnt, load_mode=mode, include_transfer=False)
                if svc is None:
                    result[jid] = (None, "时间不确定")
                else:
                    cursor = round(cursor + sw_s + svc, 1)
                    result[jid] = (cursor, None)

            if dual_res:
                sim_resident.add(fam)
            else:
                sim_resident = {fam}

        # 再按实际队列顺序（priority DESC, created_at ASC）逐个累加每个排队任务的净服务时间
        blocked_unknown = False
        for qj in queued_list:
            jid = qj["id"]
            if jid in seen_ids:
                continue
            if blocked_unknown:
                result[jid] = (None, "时间不确定")
                continue
            mkey = qj["model_key"]
            jtype = qj.get("job_type") or "txt2img"
            cnt = int(qj.get("count") or 1)
            fam = self._model_family(mkey, jtype)

            need_switch = (fam not in sim_resident) and bool(sim_resident) and not dual_res
            sw_s = self._estimate_switch_seconds(gpu_name, mkey, jtype) if need_switch else 0.0
            if fam in sim_resident or need_switch:
                mode = "hot"
            else:
                mode = "disk"
            hist = self._query_history_for_estimate(mkey, jtype, gpu_name, mode)
            if not hist and mode != "hot":
                hist = self._query_history_for_estimate(mkey, jtype, gpu_name, "hot")
            # 若前面已有运行中或排队任务，回传与下一张推理并行重叠，不重复叠加 transfer
            is_first_in_wave = (not inflight_items) and (len(result) == 0)
            svc = estimate_service_seconds(hist, count=cnt, load_mode=mode, include_transfer=is_first_in_wave)
            if svc is None:
                result[jid] = (None, "时间不确定")
                blocked_unknown = True
                continue
            cursor = round(cursor + sw_s + svc, 1)
            result[jid] = (cursor, None)
            if dual_res:
                sim_resident.add(fam)
            else:
                sim_resident = {fam}

        return result

    def decorate_job(self, job: dict[str, Any]) -> dict[str, Any]:
        """为任务字典附加实时 progress 对象（供 /api/jobs 与 /api/jobs/{id} 返回）。"""
        out = dict(job)
        status = out.get("status")
        job_id = out["id"]
        now = time.time()

        if status == "queued":
            created_ts = _iso_to_ts(out.get("created_at")) or now
            elapsed_sec = round(max(0.0, now - created_ts), 1)
            eta_map = self._compute_queue_eta_map(now=now)
            est, eta_note = eta_map.get(job_id, (None, "时间不确定"))
            queued_list = self.db.list_queued_jobs(last_dispatched_owner=self._last_dispatched_owner)
            job_owner = out.get("owner") or "admin"
            q_pos: Optional[int] = None
            ahead_queued_other = 0
            for idx, qj in enumerate(queued_list):
                if qj["id"] == job_id:
                    q_pos = idx + 1
                    break
                if (qj.get("owner") or "admin") != job_owner:
                    ahead_queued_other += 1
            running_ahead = len(self._inflight)
            running_other = sum(
                1
                for entry in self._inflight.values()
                if ((entry.get("job") or {}).get("owner") or "admin") != job_owner
            )
            ahead_total = (q_pos - 1 + running_ahead) if q_pos is not None else running_ahead
            ahead_other_users = ahead_queued_other + running_other
            out["queue_position"] = q_pos
            out["ahead_total"] = ahead_total
            out["ahead_other_users"] = ahead_other_users
            if q_pos:
                if ahead_total > 0 and ahead_other_users > 0:
                    q_detail = f"排队第 {q_pos} 位 · 前面还有 {ahead_total} 个任务（其中 {ahead_other_users} 个来自其他用户）"
                elif ahead_total > 0:
                    q_detail = f"排队第 {q_pos} 位 · 前面还有 {ahead_total} 个任务"
                else:
                    q_detail = f"排队第 {q_pos} 位"
            else:
                q_detail = "等待队列调度"
            out["progress"] = {
                "stage": "queued",
                "detail": q_detail,
                "pct": None,
                "i": None,
                "n": out.get("count") or 1,
                "step": None,
                "steps": out.get("steps"),
                "attempt_gpu": None,
                "attempt_round": None,
                "max_rounds": None,
                "web_gpu_detected": None,
                "cli_gpu_unavailable": False,
                "failed_stage": None,
                "stage_timings": {},
                "elapsed_sec": elapsed_sec,
                "estimated_remaining_sec": est,
                "eta_note": eta_note,
                "eta_computed_at": round(now, 2),
                "can_cancel": True,
            }
            return out

        if status == "running":
            prog = self._job_progress.get(job_id)
            if prog:
                cur_stage = prog["stage"]
                created_ts = _iso_to_ts(out.get("created_at")) or float(prog.get("started_ts") or now)
                elapsed_sec = round(max(0.0, now - created_ts), 1)
                eta_map = self._compute_queue_eta_map(now=now)
                if job_id in eta_map:
                    est, eta_note = eta_map[job_id]
                else:
                    # 兼容单测直接手填 _job_progress 但未走 _inflight 的场景
                    stage_elapsed = max(0.0, now - float(prog.get("stage_started_at") or now))
                    gpu_name = getattr(self.colab, "active_gpu", None) or None
                    load_mode = prog.get("load_mode") if cur_stage in ("load", "generate", "transfer") else None
                    hist = self._query_history_for_estimate(
                        out["model_key"], out.get("job_type") or "txt2img", gpu_name, load_mode
                    )
                    est = estimate_remaining_seconds(
                        hist,
                        cur_stage,
                        stage_elapsed,
                        count=int(out.get("count") or 1),
                        i=prog.get("i"),
                        n=prog.get("n"),
                        step=prog.get("step"),
                        steps=prog.get("steps"),
                    )
                    eta_note = None if est is not None else "时间不确定"
                out["progress"] = {
                    "stage": cur_stage,
                    "detail": prog.get("detail") or "",
                    "pct": prog.get("pct"),
                    "i": prog.get("i"),
                    "n": prog.get("n"),
                    "step": prog.get("step"),
                    "steps": prog.get("steps"),
                    "attempt_gpu": prog.get("attempt_gpu"),
                    "attempt_round": prog.get("attempt_round"),
                    "max_rounds": prog.get("max_rounds"),
                    "web_gpu_detected": prog.get("web_gpu_detected"),
                    "cli_gpu_unavailable": bool(prog.get("cli_gpu_unavailable")),
                    "failed_stage": None,
                    "stage_timings": dict(prog.get("stage_timings") or {}),
                    "elapsed_sec": elapsed_sec,
                    "estimated_remaining_sec": est,
                    "eta_note": eta_note,
                    "eta_computed_at": round(now, 2),
                    "can_cancel": cur_stage in ("queued", "gpu"),
                }
                return out

        # done / failed / cancelled
        started_ts = _iso_to_ts(out.get("started_at")) or _iso_to_ts(out.get("created_at"))
        finished_ts = _iso_to_ts(out.get("finished_at"))
        elapsed_sec = (
            round(max(0.0, finished_ts - started_ts), 1)
            if (started_ts is not None and finished_ts is not None)
            else None
        )
        out["progress"] = {
            "stage": "transfer" if status == "done" else (out.get("failed_stage") or "queued"),
            "detail": "",
            "pct": 100 if status == "done" else None,
            "i": out.get("count") if status == "done" else None,
            "n": out.get("count") or 1,
            "step": out.get("steps") if status == "done" else None,
            "steps": out.get("steps"),
            "attempt_gpu": None,
            "attempt_round": None,
            "max_rounds": None,
            "web_gpu_detected": None,
            "cli_gpu_unavailable": False,
            "failed_stage": out.get("failed_stage") if status == "failed" else None,
            "stage_timings": dict(out.get("stage_timings") or {}),
            "elapsed_sec": elapsed_sec,
            "estimated_remaining_sec": 0.0 if status == "done" else None,
            "can_cancel": False,
        }
        return out

    def _audit_admin_action(
        self,
        operator: Optional[str],
        target_owner: str,
        action: str,
        object_type: str,
        object_id: str,
    ) -> None:
        if not operator:
            return
        logger.info(
            "管理员操作: operator=%s target_owner=%s action=%s object_type=%s object_id=%s",
            operator,
            target_owner,
            action,
            object_type,
            object_id,
        )

    def cancel_job(
        self,
        job_id: str,
        owner: Optional[str] = None,
        *,
        operator: Optional[str] = None,
    ) -> dict[str, Any]:
        job = self.db.get_job(job_id, owner=owner)
        if not job:
            raise ValueError("任务不存在")
        target_owner = job.get("owner") or "admin"
        status = job["status"]
        if status == "queued":
            upd: dict[str, Any] = {
                "status": "cancelled",
                "error": f"管理员 {operator} 已取消" if (operator and operator != target_owner) else "用户已取消",
                "failed_stage": "queued",
                "finished_at": utc_now_iso(),
            }
            if operator:
                upd["last_operator"] = operator
            self.db.update_job(job_id, **upd)
            self._audit_admin_action(operator, target_owner, "cancel", "job", job_id)
            self._broadcast_job(job_id)
            self._broadcast_queue_eta()
            self._schedule_instance_broadcast()
            return self.decorate_job(self.db.get_job(job_id))  # type: ignore[arg-type]
        if status == "running":
            prog = self._job_progress.get(job_id)
            cur_stage = prog.get("stage") if prog else None
            if cur_stage in ("queued", "gpu"):
                if operator:
                    self.db.update_job(job_id, last_operator=operator)
                    self._audit_admin_action(operator, target_owner, "cancel", "job", job_id)
                ev = self._cancel_events.get(job_id)
                if ev:
                    ev.set()
                self._update_job_progress(job_id, "gpu", detail="正在取消任务...")
                return self.decorate_job(self.db.get_job(job_id) or job)
            raise RuntimeError("任务已开始执行，无法安全取消；仅排队与等卡阶段支持取消")
        raise RuntimeError(f"当前状态 ({status}) 不支持取消")

    def retry_job(
        self,
        job_id: str,
        owner: Optional[str] = None,
        *,
        operator: Optional[str] = None,
    ) -> dict[str, Any]:
        job = self.db.get_job(job_id, owner=owner)
        if not job:
            raise ValueError("任务不存在")
        if job["status"] not in ("failed", "cancelled"):
            raise RuntimeError("仅失败或已取消的任务支持重试")
        target_owner = job.get("owner") or owner or "admin"
        req = CreateJobRequest(
            job_type=job.get("job_type") or "txt2img",
            model_key=job["model_key"],
            prompt=job["prompt"],
            count=int(job.get("count") or 1),
            aspect=_dims_to_aspect(int(job.get("width") or 832), int(job.get("height") or 1216)),  # type: ignore[arg-type]
            seed=None,
            source_image_id=job.get("source_image_id"),
            reference_image_ids=list(job.get("reference_image_ids") or []),
        )
        new_job = self.enqueue_job(req, owner=target_owner)
        if operator:
            self.db.update_job(job_id, last_operator=operator)
            self.db.update_job(new_job["id"], last_operator=operator)
            self._audit_admin_action(operator, target_owner, "retry", "job", f"{job_id}->{new_job['id']}")
            new_job = self.db.get_job(new_job["id"]) or new_job
            self._broadcast_job(new_job["id"])
        return self.decorate_job(new_job)

    def move_job_to_top(
        self,
        job_id: str,
        owner: Optional[str] = None,
        *,
        global_pin: bool = False,
        operator: Optional[str] = None,
    ) -> dict[str, Any]:
        job = self.db.get_job(job_id, owner=owner)
        if not job:
            raise ValueError("任务不存在")
        if job["status"] != "queued":
            raise RuntimeError("仅排队中的任务支持置顶")
        target_owner = job.get("owner") or "admin"
        updated = self.db.move_job_to_top(job_id, owner=owner, global_pin=global_pin, operator=operator)
        if not updated:
            raise RuntimeError("置顶失败，任务已开始执行")
        if operator:
            self._audit_admin_action(
                operator,
                target_owner,
                "global_move_top" if global_pin else "move_top",
                "job",
                job_id,
            )
        self._broadcast_queue_eta()
        return self.decorate_job(updated)

    def delete_job(self, job_id: str, *, operator: str) -> dict[str, Any]:
        job = self.db.get_job(job_id)
        if not job:
            raise ValueError("任务不存在")
        if job["status"] == "running":
            raise RuntimeError("运行中的任务不可删除，请先取消或等待结束")
        target_owner = job.get("owner") or "admin"
        imgs = self.db.list_images_by_job(job_id)
        deleted = self.db.delete_job(job_id)
        if not deleted:
            raise ValueError("任务不存在")
        for img in imgs:
            (self.cfg.images_path / img["file_path"]).unlink(missing_ok=True)
            (self.cfg.thumbs_path / img["thumb_path"]).unlink(missing_ok=True)
        self._job_progress.pop(job_id, None)
        self._cancel_events.pop(job_id, None)
        self._audit_admin_action(operator, target_owner, "delete", "job", job_id)
        self._broadcast_queue_eta()
        self._schedule_instance_broadcast()
        return {"ok": True, "id": job_id}

    def discard_job(self, job_id: str, owner: Optional[str] = None) -> dict[str, Any]:
        job = self.db.get_job(job_id, owner=owner)
        if not job:
            raise ValueError("任务不存在")
        status = job["status"]
        if status == "queued":
            return self.cancel_job(job_id, owner=owner)
        if status == "running":
            self.db.update_job(job_id, discarded=True)
            prog = self._job_progress.get(job_id)
            if prog:
                prog["detail"] = "已标记不要了，生成完成后将自动丢弃结果"
            if hasattr(self.kernel, "cancel_job"):
                try:
                    asyncio.get_running_loop().create_task(self.kernel.cancel_job(job_id))
                except RuntimeError:
                    pass
            updated = self.db.get_job(job_id)
            self._broadcast_job(job_id)
            return self.decorate_job(updated)  # type: ignore[arg-type]
        raise RuntimeError(f"当前状态 ({status}) 不支持丢弃")

    def dismiss_job(self, job_id: str, owner: Optional[str] = None) -> dict[str, Any]:
        job = self.db.get_job(job_id, owner=owner)
        if not job:
            raise ValueError("任务不存在")
        if job["status"] != "failed":
            raise RuntimeError("仅失败的任务支持从画廊移除")
        self.db.update_job(job_id, dismissed=True)
        updated = self.db.get_job(job_id)
        self._broadcast_job(job_id)
        return self.decorate_job(updated)  # type: ignore[arg-type]

    def clear_queued_jobs(self, owner: Optional[str] = None) -> dict[str, Any]:
        cancelled = self.db.clear_queued_jobs(owner=owner)
        self._broadcast_queue_eta()
        self._schedule_instance_broadcast()
        return {"ok": True, "cancelled": cancelled}

    async def get_status(self, refresh_usage: bool = False) -> InstanceStatusResponse:
        usage = await self.colab.usage(force=refresh_usage)
        idle_minutes = self.effective_idle_timeout_minutes()
        idle_remaining: Optional[int] = None
        if self.state == "idle" and self.last_activity_at is not None:
            timeout_sec = idle_minutes * 60
            idle_remaining = max(0, int(timeout_sec - (time.time() - self.last_activity_at)))
        attempting_gpu = getattr(self.colab, "attempting_gpu", None)
        waiting_gpu = self.state == "starting"
        active_gpu = getattr(self.colab, "active_gpu", None) or ""
        if self.state in ("stopped", "error"):
            active_gpu = ""
        return InstanceStatusResponse(
            state=self.state,  # type: ignore[arg-type]
            gpu=active_gpu,
            session_name=self.cfg.colab.session_name,
            idle_timeout_minutes=idle_minutes,
            idle_remaining_seconds=idle_remaining,
            balance=usage.balance,
            usage_rate=usage.usage_rate,
            active_assignments=usage.active_assignments,
            queued_jobs=self.db.count_queued_jobs(),
            current_job_id=self.current_job_id,
            last_error=self.last_error,
            attempting_gpu=attempting_gpu,
            waiting_gpu=waiting_gpu,
            adopt_web_sessions=self.cfg.colab.adopt_web_sessions,
            upload_max_mb=self.cfg.server.upload_max_mb,
            edit_max_reference_images=self.cfg.colab.edit_max_reference_images,
            edit_model_key=self.cfg.colab.edit_model_key,
            last_keepalive_at=self._last_keepalive_result_at,
            last_keepalive_ok=self._last_keepalive_ok,
            last_keepalive_error=self._last_keepalive_error,
            keepalive_fail_streak=self._keepalive_fail_streak,
            grabber=GrabberStatusResponse(**self.grabber.get_status())
            if self.grabber is not None
            else GrabberStatusResponse(enabled=bool(self.cfg.grabber.enabled)),
            latest_notification=NotificationEventResponse(**self.notifier.get_latest_event())
            if self.notifier.get_latest_event()
            else None,
        )

    async def ensure_running(
        self,
        job_id: Optional[str] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> None:
        async with self._lifecycle_lock:
            if cancel_event and cancel_event.is_set():
                raise JobCancelledError("用户已取消")
            if self.state in ("idle", "busy") and self._deps_installed:
                # 60 秒内刚活跃过的会话跳过额外的 bin/colab sessions 探活，减少每任务固定开销
                if self.last_activity_at is not None and (time.time() - self.last_activity_at) < 60.0:
                    return
                st_live = await self._check_session_liveness()
                if st_live == "alive":
                    return
                if st_live == "unknown":
                    logger.warning("开机探活网络/凭证异常（unknown），暂不判丢失，继续复用当前会话尝试连接")
                    return
                logger.warning("Colab 会话已消失，重新创建")
                await self._handle_unexpected_session_loss("开机探活发现远端会话已消失")
                self._deps_installed = False

            self.state = "starting"
            self.last_error = None
            max_retries = max(0, int(self.cfg.colab.start_max_retries))
            max_rounds = max_retries + 1
            max_seconds = max(0.0, float(self.cfg.colab.start_retry_max_seconds))
            base_delay = max(0.0, float(self.cfg.colab.start_retry_base_delay_seconds))
            t0 = time.monotonic()
            retries_done = 0

            def _on_start_progress(ev: dict[str, Any]) -> None:
                if not job_id:
                    return
                st = str(ev.get("stage") or "gpu")
                dt = str(ev.get("detail") or "")
                extra = {k: v for k, v in ev.items() if k not in ("stage", "detail")}
                self._update_job_progress(job_id, st, detail=dt, **extra)

            while True:
                if cancel_event and cancel_event.is_set():
                    self.state = "stopped"
                    raise JobCancelledError("用户已取消")
                try:
                    if await self._check_session_liveness(retries=1) == "alive" and self._deps_installed:
                        self.state = "idle"
                        self.last_activity_at = time.time()
                        return
                    # 兼容自定义 mock/FakeColabClient（可能不接收额外关键字参数）
                    try:
                        await self.colab.start_session(
                            on_progress=_on_start_progress,
                            cancel_event=cancel_event,
                            attempt_round=retries_done + 1,
                            max_rounds=max_rounds,
                            grabber=self.grabber,
                        )
                    except TypeError:
                        try:
                            await self.colab.start_session(
                                on_progress=_on_start_progress,
                                cancel_event=cancel_event,
                                attempt_round=retries_done + 1,
                                max_rounds=max_rounds,
                            )
                        except TypeError:
                            await self.colab.start_session()
                    self._deps_installed = True
                    self.state = "idle"
                    self.last_activity_at = time.time()
                    self._last_liveness_check_at = self.last_activity_at
                    got_gpu = getattr(self.colab, "active_gpu", None) or ""
                    self._last_known_gpu = got_gpu or None
                    self._save_active_session_state(self._last_known_gpu)
                    start_dur = round(max(0.1, time.monotonic() - t0), 2)
                    if start_dur >= 2.0:
                        self._gpu_start_history.insert(0, start_dur)
                        del self._gpu_start_history[10:]
                    src = getattr(self.colab, "last_alloc_source", "") or (
                        "网页接管" if self.colab.is_current_session_adopted() else "CLI 申请"
                    )
                    self._record_server_event(
                        "session_adopted" if self.colab.is_current_session_adopted() else "session_started",
                        f"已就绪 {got_gpu or 'GPU'}（{src}，耗时 {start_dur:.1f}s）",
                        severity="info",
                        gpu=got_gpu or None,
                        conn_state="connected",
                        meta={"alloc_source": src, "duration_s": start_dur, "adopted": bool(self.colab.is_current_session_adopted())},
                    )
                    if is_big_gpu(got_gpu):
                        await self.notifier.notify_big_gpu_acquired(got_gpu, src, start_dur)
                    self._schedule_instance_broadcast()
                    self._broadcast_queue_eta()
                    return
                except JobCancelledError:
                    self.state = "stopped"
                    raise
                except Exception as exc:
                    elapsed = time.monotonic() - t0
                    remaining = max_seconds - elapsed
                    if retries_done < max_retries and remaining > 0 and not self._stop_event.is_set():
                        delay = min(base_delay * (2**retries_done), remaining)
                        retries_done += 1
                        if job_id:
                            self._update_job_progress(
                                job_id,
                                "gpu",
                                detail=f"CLI 暂时申请不到大卡，{int(delay)}s 后第 {retries_done + 1}/{max_rounds} 轮重试；可在 Colab 网页申请 H100，开好后自动接管",
                                cli_gpu_unavailable=True,
                                attempt_round=retries_done + 1,
                                max_rounds=max_rounds,
                            )
                        logger.warning(
                            "Colab 开机阶段失败（第 %d/%d 次重试，%.1fs 后重试）: %s",
                            retries_done,
                            max_retries,
                            delay,
                            exc,
                        )
                        if cancel_event:
                            wait_stop = asyncio.create_task(self._stop_event.wait())
                            wait_cancel = asyncio.create_task(cancel_event.wait())
                            try:
                                done, pending = await asyncio.wait(
                                    {wait_stop, wait_cancel},
                                    timeout=delay,
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                                for p in pending:
                                    p.cancel()
                                if cancel_event.is_set():
                                    self.state = "stopped"
                                    raise JobCancelledError("用户已取消")
                                if self._stop_event.is_set():
                                    break
                                continue
                            finally:
                                for t in (wait_stop, wait_cancel):
                                    if not t.done():
                                        t.cancel()
                        else:
                            try:
                                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                                break
                            except asyncio.TimeoutError:
                                continue

                    self.state = "error"
                    self._deps_installed = False
                    detail = f"开机阶段失败（已重试 {retries_done} 次，耗时 {int(elapsed)}s）: {exc}"
                    self.last_error = detail
                    if isinstance(exc, ColabError):
                        raise ColabError(detail, exc.output) from exc
                    raise ColabError(detail) from exc

    async def request_start(self) -> None:
        if self.state in ("starting", "idle", "busy"):
            return
        if self._manual_start_task and not self._manual_start_task.done():
            return

        async def _do_start() -> None:
            try:
                await self.ensure_running()
            except Exception as exc:
                logger.error("手动启动 Colab 实例失败: %s", exc)

        self._manual_start_task = asyncio.create_task(_do_start(), name="colab-studio-manual-start")

    async def stop_instance(self, reason: str = "手动停止", operator: Optional[str] = None) -> None:
        if self.state == "busy":
            raise RuntimeError("当前有任务正在执行，请等待完成后再停止实例")
        async with self._lifecycle_lock:
            if self.state == "stopped":
                self._clear_active_session_state()
                return
            gpu_label = self._last_known_gpu or getattr(self.colab, "active_gpu", None) or "-"
            ep_label = self.colab.get_current_endpoint() if hasattr(self.colab, "get_current_endpoint") else ""
            logger.info(
                "正在停止 Colab 实例 %s (gpu=%s, endpoint=%s, reason=%s, operator=%s)",
                self.cfg.colab.session_name,
                gpu_label,
                ep_label or "-",
                reason,
                operator or "-",
            )
            self._record_server_event(
                "session_stopped",
                f"停止 Colab 实例（{gpu_label}）：{reason}",
                severity="info",
                gpu=gpu_label if gpu_label != "-" else None,
                endpoint=ep_label or None,
                conn_state="disconnected",
                meta={"reason": reason, "operator": operator or "system"},
            )
            self.state = "stopping"
            self._sync_grabber_policy()
            try:
                if hasattr(self.kernel, "close"):
                    await self.kernel.close()
                await self.colab.stop_session()
            finally:
                self._deps_installed = False
                self.last_activity_at = None
                self._last_known_gpu = None
                self._resident_families.clear()
                self.state = "stopped"
                self.last_error = None
                self._keepalive_fail_streak = 0
                self._clear_active_session_state()
                self._schedule_instance_broadcast()

    async def _handle_unexpected_session_loss(
        self,
        reason: str,
        *,
        override_gpu: Optional[str] = None,
        override_endpoint: Optional[str] = None,
        override_last_keepalive_ok_at: Optional[str] = None,
        override_last_activity_at: Optional[float] = None,
    ) -> None:
        gpu = override_gpu or self._last_known_gpu or getattr(self.colab, "active_gpu", None) or ""
        ep = override_endpoint or (
            self.colab.get_current_endpoint() if hasattr(self.colab, "get_current_endpoint") else ""
        )
        last_ka = override_last_keepalive_ok_at or self._last_keepalive_ok_at or "-"
        act_ts = override_last_activity_at if override_last_activity_at is not None else self.last_activity_at
        last_act = (
            datetime.fromtimestamp(float(act_ts), tz=timezone.utc).isoformat()
            if act_ts is not None
            else "-"
        )
        logger.warning(
            "Colab 会话 %s 意外丢失 (gpu=%s, endpoint=%s, reason=%s, last_keepalive_ok_at=%s, last_activity_at=%s)",
            self.cfg.colab.session_name,
            gpu or "-",
            ep or "-",
            reason,
            last_ka,
            last_act,
        )
        self._record_server_event(
            "session_lost",
            f"远端会话意外丢失（{gpu or 'GPU'}）：{reason}",
            severity="error",
            gpu=gpu or None,
            endpoint=ep or None,
            conn_state="disconnected",
            detail_text=f"reason={reason}; last_keepalive_ok_at={last_ka}; last_activity_at={last_act}",
            meta={"reason": reason, "last_keepalive_ok_at": last_ka, "last_activity_at": last_act},
        )
        if hasattr(self.kernel, "close"):
            try:
                await self.kernel.close()
            except Exception:
                pass
        if hasattr(self.colab, "cleanup_lost_session_records"):
            self.colab.cleanup_lost_session_records(ep or None)
        else:
            if hasattr(self.colab, "active_gpu"):
                self.colab.active_gpu = None
        self._clear_active_session_state()
        self._deps_installed = False
        self.last_activity_at = None
        self._last_known_gpu = None
        self._resident_families.clear()
        self.state = "stopped"
        self._keepalive_fail_streak = 0
        if is_big_gpu(gpu):
            await self.notifier.notify_big_gpu_lost(gpu, reason)
        self._schedule_instance_broadcast()
        self._broadcast_queue_eta()

    def _schedule_liveness_probe(self, reason: str) -> None:
        if self._stop_event.is_set():
            return
        if self._liveness_probe_task and not self._liveness_probe_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._liveness_probe_task = loop.create_task(
            self._probe_liveness_and_recover(reason),
            name="colab-studio-liveness-probe",
        )

    async def _probe_liveness_and_recover(self, reason: str) -> bool:
        """空闲态探测会话存活：确认消失立即报丢失并清理；会话仍在则尝试自动重连，绝不误报。"""
        async with self._lifecycle_lock:
            if self.state != "idle" or self._inflight:
                return True
            self._last_liveness_check_at = time.time()
            st_live = await self._check_session_liveness()
            if st_live == "missing":
                await self._handle_unexpected_session_loss(f"{reason}，探测远端会话已消失")
                return False
            if st_live == "unknown":
                logger.warning("空闲存活探测返回 unknown（%s），疑为网络/凭证抖动，暂不判丢失", reason)
                return False

            # 会话仍在：若长连已断（且内核已初始化），尝试静默重连，不误报丢失
            if hasattr(self.kernel, "ensure_connected") and not getattr(self.kernel, "is_connected", False):
                try:
                    await self.kernel.ensure_connected(force_refresh=True)
                    self._last_keepalive_ok_at = utc_now_iso()
                    self._keepalive_fail_streak = 0
                    self._last_keepalive_error = None
                    logger.info("Colab 会话仍在线（%s），已自动重连内核长连", reason)
                    self._save_active_session_state()
                    self._schedule_instance_broadcast()
                    return True
                except Exception as exc:
                    logger.warning("Colab 会话仍在线，但重连内核长连失败（%s）: %s", reason, exc)
                    if await self._check_session_liveness() == "missing":
                        await self._handle_unexpected_session_loss(f"{reason}且重连失败，复查远端会话已消失")
                        return False
                    return False
            return True

    async def _check_wave_completed(self) -> None:
        if not self._wave_had_jobs:
            return
        if self._inflight or self.db.count_queued_jobs() > 0:
            return
        done_imgs = self._wave_done_images
        failed_cnt = self._wave_failed_jobs
        total_s = time.monotonic() - (self._wave_started_mono or time.monotonic())
        self._wave_started_mono = None
        self._wave_done_images = 0
        self._wave_failed_jobs = 0
        self._wave_had_jobs = False
        if done_imgs > 0 or failed_cnt > 0:
            await self.notifier.notify_batch_completed(done_imgs, failed_cnt, total_s)

    def _resolve_load_mode(self, job_id: str, manifest: dict[str, Any]) -> str:
        pull_s = float(manifest.get("pull_s") or 0.0)
        load_s = float(manifest.get("load_s") or 0.0)
        load_mode = str(manifest.get("load_mode") or "").strip().lower()
        if load_mode in ("hot", "disk", "download"):
            return load_mode
        prog_mode = str((self._job_progress.get(job_id) or {}).get("load_mode") or "").strip().lower()
        if prog_mode in ("hot", "disk", "download"):
            return prog_mode
        if pull_s > 1.0:
            return "download"
        if load_s > 1.0 or bool((self._job_progress.get(job_id) or {}).get("cold_load")):
            return "disk"
        return "hot"

    def _on_kernel_disconnect(self) -> None:
        self._record_server_event(
            "kernel_disconnected",
            f"内核 WebSocket 长连断开（state={self.state}，进行中任务 {len(self._inflight)} 个）",
            severity="warning",
            conn_state="disconnected",
            meta={"state": self.state, "inflight_count": len(self._inflight)},
        )
        if self._inflight:
            logger.warning("Colab 内核长连断开，仍有 %d 个进行中任务，将自动重连并 query 续收", len(self._inflight))
            for jid in list(self._inflight.keys()):
                self._update_job_progress(jid, "generate", detail="长连中断，正在重连并续收结果...")
            self._recover_event.set()
            self._broadcast_queue_eta()
            self._wake_event.set()
        elif self.state == "idle":
            logger.warning("空闲期间 Colab 内核长连断开，立即探测远端会话存活状态")
            self._schedule_liveness_probe("内核长连断开")

    async def _on_kernel_event(self, data: dict[str, Any]) -> None:
        op = str(data.get("op") or "").strip().lower()
        jid = str(data.get("job_id") or "")
        if not jid or jid not in self._inflight:
            return

        if op == "progress":
            stage = str(data.get("stage") or "generate")
            detail = str(data.get("detail") or "")
            extra = {k: v for k, v in data.items() if k not in ("op", "job_id", "stage", "detail")}
            self.current_job_id = jid
            self._update_job_progress(jid, stage, detail=detail, **extra)
            return

        if op == "result":
            await self._finalize_job_result(jid, data)
            return

        if op == "error":
            err = str(data.get("error") or "worker 执行失败")
            stage = str(data.get("stage") or "generate")
            await self._finalize_job_error(jid, err, failed_stage=stage)
            return

    async def _finalize_job_result(self, job_id: str, result: dict[str, Any]) -> None:
        entry = self._inflight.get(job_id)
        if entry is None or entry.get("finalizing"):
            return
        entry["finalizing"] = True
        job = entry["job"]
        job_type = job.get("job_type") or "txt2img"
        self._update_job_progress(job_id, "transfer", detail="正在保存结果图与缩略图...")
        t_ing = time.monotonic()
        try:
            latest = self.db.get_job(job_id)
            if latest and latest.get("discarded"):
                stage_timings = self._finalize_stage_timings(job_id)
                self.db.update_job(
                    job_id,
                    status="cancelled",
                    error="用户已丢弃",
                    stage_timings=stage_timings,
                    finished_at=utc_now_iso(),
                )
                logger.info("任务 %s 已按软取消丢弃结果", job_id)
            else:
                items = list(result.get("images") or [])
                for item in items:
                    b64 = item.get("b64") or ""
                    if not b64:
                        continue
                    raw_png = base64.b64decode(b64)
                    img_id = uuid.uuid4().hex
                    rel_img = f"{img_id}.png"
                    rel_thumb = f"{img_id}.webp"
                    dst_img = self.cfg.images_path / rel_img
                    dst_thumb = self.cfg.thumbs_path / rel_thumb
                    await asyncio.to_thread(dst_img.write_bytes, raw_png)
                    await asyncio.to_thread(_make_thumbnail, dst_img, dst_thumb)

                    out_w = int(item.get("width") or job["width"])
                    out_h = int(item.get("height") or job["height"])
                    self.db.create_image(
                        {
                            "id": img_id,
                            "owner": job.get("owner") or "admin",
                            "job_id": job_id,
                            "model_key": job["model_key"],
                            "model_name": job["model_name"],
                            "prompt": job["prompt"],
                            "effective_prompt": result.get("effective_prompt") or job["effective_prompt"],
                            "negative_prompt": job["negative_prompt"],
                            "width": out_w,
                            "height": out_h,
                            "seed": int(item.get("seed", job["seed"])),
                            "steps": job["steps"],
                            "cfg": job["cfg"],
                            "sampler": job["sampler"],
                            "clip_skip": job["clip_skip"],
                            "elapsed_sec": item.get("elapsed_sec"),
                            "source": "edit" if job_type == "edit" else "txt2img",
                            "source_image_id": job.get("source_image_id"),
                            "reference_image_ids": job.get("reference_image_ids") or [],
                            "edit_instruction": job["prompt"] if job_type == "edit" else None,
                            "file_path": rel_img,
                            "thumb_path": rel_thumb,
                            "created_at": utc_now_iso(),
                        }
                    )

                ingest_s = round(time.monotonic() - t_ing, 2)
                total_s = round(time.monotonic() - float(entry.get("started_mono") or time.monotonic()), 2)
                stage_timings = self._finalize_stage_timings(job_id)
                load_mode = self._resolve_load_mode(job_id, result)
                gpu_name = getattr(self.colab, "active_gpu", None) or None

                # 记录净服务时长（不含流水线预推等待），供队列感知动态 ETA 精准估算
                pull_s = float(result.get("pull_s") or 0.0)
                load_s = float(result.get("load_s") or 0.0)
                switch_s = float(result.get("switch_s") or 0.0)
                net_load_s = round(pull_s + load_s, 2)
                img_elapsed = [
                    float(it["elapsed_sec"])
                    for it in items
                    if isinstance(it.get("elapsed_sec"), (int, float)) and float(it["elapsed_sec"]) > 0
                ]
                net_gen_s = round(sum(img_elapsed), 2) if img_elapsed else float(stage_timings.get("generate") or 0.0)
                net_transfer_s = round(float(stage_timings.get("transfer") or ingest_s), 2)
                cnt = max(1, len(items), int(job.get("count") or 1))
                stage_timings["exec_v2"] = 1
                stage_timings["net_load_s"] = net_load_s
                if result.get("switched") and switch_s > 0:
                    stage_timings["switch_s"] = round(switch_s, 2)
                if net_gen_s > 0:
                    stage_timings["generate_per_img_s"] = round(net_gen_s / cnt, 2)
                stage_timings["service_s"] = round(net_load_s + switch_s + net_gen_s + net_transfer_s, 2)

                # 更新已知常驻模型家族
                fam = self._model_family(job["model_key"], job_type)
                res_str = str(result.get("resident") or "").lower()
                if res_str:
                    fams: set[str] = set()
                    if "qwen" in res_str:
                        fams.add("qwen21")
                    if "sdxl" in res_str or "pony" in res_str:
                        fams.add("sdxl")
                    if fams:
                        self._resident_families = fams
                    else:
                        self._resident_families.add(fam)
                elif is_dual_resident_gpu(gpu_name):
                    self._resident_families.add(fam)
                else:
                    self._resident_families = {fam}

                timing_line = (
                    f"[manager] KERNEL_TIMING total_s={total_s} pull_s={result.get('pull_s', 0)} "
                    f"load_s={result.get('load_s', 0)} switch_s={result.get('switch_s', 0)} "
                    f"ingest_s={ingest_s} load_mode={load_mode} source={result.get('source', 'cached')}"
                )
                self.db.update_job(
                    job_id,
                    status="done",
                    stage_timings=stage_timings,
                    gpu_name=gpu_name,
                    cold_load=(load_mode != "hot"),
                    load_mode=load_mode,
                    log=timing_line,
                    finished_at=utc_now_iso(),
                )
                self._wave_done_images += len(items)
                logger.info("任务 %s 完成 (%s)", job_id, timing_line)
        except Exception as exc:
            logger.exception("任务 %s 保存结果图失败", job_id)
            self._wave_failed_jobs += 1
            self.db.update_job(
                job_id,
                status="failed",
                error=f"保存结果图失败: {exc}",
                stage_timings=self._finalize_stage_timings(job_id),
                failed_stage="transfer",
                finished_at=utc_now_iso(),
            )
            await self.notifier.notify_job_failed(
                job["model_key"], job["model_name"], job_type, f"保存结果图失败: {exc}"
            )
        finally:
            self._inflight.pop(job_id, None)
            self._job_progress.pop(job_id, None)
            self._cancel_events.pop(job_id, None)
            await self.kernel.ack_job(job_id)
            self.last_activity_at = time.time()
            self._last_keepalive_at = self.last_activity_at
            if not self._inflight:
                self.current_job_id = None
                self.state = "idle"
            self._broadcast_job(job_id)
            self._broadcast_queue_eta()
            self._schedule_instance_broadcast()
            await self._check_wave_completed()
            self._wake_event.set()

    async def _finalize_job_error(self, job_id: str, error: str, failed_stage: str = "generate") -> None:
        entry = self._inflight.pop(job_id, None)
        if entry is None:
            return
        job = entry["job"]
        stage = failed_stage or (self._job_progress.get(job_id) or {}).get("stage") or "generate"
        logger.error("任务 %s 执行失败 (stage=%s): %s", job_id, stage, error)
        self.last_error = error
        self._wave_failed_jobs += 1
        self.db.update_job(
            job_id,
            status="failed",
            error=error,
            stage_timings=self._finalize_stage_timings(job_id),
            failed_stage=stage,
            finished_at=utc_now_iso(),
        )
        await self.notifier.notify_job_failed(
            job["model_key"], job["model_name"], job.get("job_type") or "txt2img", error
        )
        self._job_progress.pop(job_id, None)
        self._cancel_events.pop(job_id, None)
        await self.kernel.ack_job(job_id)
        self.last_activity_at = time.time()
        self._last_keepalive_at = self.last_activity_at
        if not self._inflight:
            self.current_job_id = None
            st_live = await self._check_session_liveness()
            if st_live == "missing":
                await self._handle_unexpected_session_loss("任务失败后探测远端会话已消失")
            else:
                if st_live == "unknown":
                    logger.warning("任务失败后探测会话返回 unknown，保留当前会话状态不判丢失")
                self.state = "idle"
        self._broadcast_job(job_id)
        self._broadcast_queue_eta()
        self._schedule_instance_broadcast()
        await self._check_wave_completed()
        self._wake_event.set()

    async def _recover_inflight_after_disconnect(self) -> None:
        """长连中断后自动重连并逐一 query_job 续收状态/结果，绝不重复出图。"""
        if not self._inflight:
            self._recover_event.clear()
            return
        self._recover_event.clear()
        try:
            st_live = await self._check_session_liveness()
            if st_live == "missing":
                await self._handle_unexpected_session_loss("长连中断后探测远端会话已消失")
                raise KernelError("Colab 会话已失联")
            if st_live == "unknown":
                logger.warning("长连中断后会话状态查询返回 unknown（网络/凭证抖动），不判丢失，直接尝试重连内核")
            await self.kernel.ensure_connected(force_refresh=True)
        except Exception as exc:
            logger.error("断线重连 Colab 内核失败: %s", exc)
            if self.state != "stopped":
                if await self._check_session_liveness() == "missing":
                    await self._handle_unexpected_session_loss(f"断线重连失败({exc})，复查远端会话已消失")
            for jid in list(self._inflight.keys()):
                await self._finalize_job_error(jid, f"内核长连断开且重连失败: {exc}", failed_stage="generate")
            return

        for jid in list(self._inflight.keys()):
            entry = self._inflight.get(jid)
            if not entry:
                continue
            try:
                st = await self.kernel.query_job(jid)
            except Exception as exc:
                logger.warning("重连后查询任务 %s 状态失败: %s", jid, exc)
                self._recover_event.set()
                return

            status = str(st.get("status") or "unknown").lower()
            if status == "done" and st.get("result"):
                logger.info("任务 %s 断线重连后直接续收已完成结果", jid)
                await self._finalize_job_result(jid, st["result"])
            elif status == "failed":
                await self._finalize_job_error(jid, str(st.get("error") or "执行失败"), str(st.get("stage") or "generate"))
            elif status == "cancelled":
                self._inflight.pop(jid, None)
                self.db.update_job(
                    jid,
                    status="cancelled",
                    error="用户已丢弃",
                    stage_timings=self._finalize_stage_timings(jid),
                    finished_at=utc_now_iso(),
                )
                self._job_progress.pop(jid, None)
                self._cancel_events.pop(jid, None)
                await self.kernel.ack_job(jid)
            elif status in ("queued", "running"):
                logger.info("任务 %s 断线重连后仍在内核 %s，继续等待事件", jid, status)
                self._update_job_progress(jid, "generate", detail="已重连，继续等待内核出图完成...")
            else:
                if not entry.get("resubmitted"):
                    logger.warning("任务 %s 重连后内核状态为 unknown，重新推送一次", jid)
                    entry["resubmitted"] = True
                    await self.kernel.submit_job(entry["payload"], entry["inputs"])
                else:
                    await self._finalize_job_error(jid, "内核重启导致任务丢失", failed_stage="generate")

        if not self._inflight and self.state == "busy":
            self.current_job_id = None
            self.state = "idle"
            self.last_activity_at = time.time()
            self._last_keepalive_at = self.last_activity_at

    async def _worker_loop(self) -> None:
        while not self._shutting_down and not self._stop_event.is_set():
            if self._recover_event.is_set() and self._inflight:
                await self._recover_inflight_after_disconnect()
                continue

            if self._shutting_down or self._stop_event.is_set():
                break

            dispatched = False
            if len(self._inflight) < self._pipeline_depth:
                job = self.db.next_queued_job(last_dispatched_owner=self._last_dispatched_owner)
                if job is not None:
                    if self._shutting_down or self._stop_event.is_set():
                        break
                    self._last_dispatched_owner = job.get("owner") or "admin"
                    dispatched = await self._dispatch_job(job)
                    if dispatched and len(self._inflight) < self._pipeline_depth:
                        continue

            if not dispatched:
                if not self._inflight and self.state == "busy":
                    self.current_job_id = None
                    self.state = "idle"
                    self.last_activity_at = time.time()
                    self._last_keepalive_at = self.last_activity_at
                self._wake_event.clear()
                if self._shutting_down or self._stop_event.is_set():
                    break
                if self._recover_event.is_set() and self._inflight:
                    continue
                if len(self._inflight) < self._pipeline_depth and self.db.count_queued_jobs() > 0:
                    continue
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass

    async def _dispatch_job(self, job: dict[str, Any]) -> bool:
        """统一单条执行路径：开机/长连内核并通过 Comm 推送任务到内核常驻出图队列。"""
        if self._shutting_down or self._stop_event.is_set():
            return False
        job_id = job["id"]
        job_type = job.get("job_type") or "txt2img"
        preset = self.cfg.models.get(job["model_key"])
        if not preset:
            self.db.update_job(
                job_id,
                status="failed",
                error=f"模型配置已不存在: {job['model_key']}",
                finished_at=utc_now_iso(),
            )
            return False

        t_job_start = time.monotonic()
        if self._wave_started_mono is None:
            self._wave_started_mono = t_job_start
            self._wave_done_images = 0
            self._wave_failed_jobs = 0
        self._wave_had_jobs = True
        self.db.update_job(
            job_id,
            status="running",
            started_at=utc_now_iso(),
            error=None,
            failed_stage=None,
        )
        self._init_job_progress(job)
        cancel_ev = asyncio.Event()
        self._cancel_events[job_id] = cancel_ev
        logger.info("开始调度任务 %s (type=%s, model=%s, n=%d)", job_id, job_type, job["model_key"], job["count"])

        try:
            await self.ensure_running(job_id=job_id, cancel_event=cancel_ev)
            self.state = "busy"
            self.last_error = None
            if not self._inflight:
                self.current_job_id = job_id

            self._update_job_progress(job_id, "env", detail="正在连接 Colab 内核长连...")
            await self.kernel.ensure_connected()

            inputs: list[dict[str, str]] = []
            if job_type == "edit":
                ref_ids = list(job.get("reference_image_ids") or [])
                if not ref_ids and job.get("source_image_id"):
                    ref_ids = [job["source_image_id"]]
                if not ref_ids:
                    raise ValueError("改图任务缺少源图 ID")
                max_long = int(preset.max_long_side or self.cfg.colab.edit_max_long_side)
                for idx, rid in enumerate(ref_ids):
                    rec = self.db.get_image(rid)
                    if not rec:
                        raise ValueError(f"参考图不存在或已被删除: {rid}")
                    src_path = self.cfg.images_path / rec["file_path"]
                    if not src_path.exists():
                        raise ValueError(f"参考图文件缺失: {rid}")
                    b64_png, _ = await asyncio.to_thread(_prepare_remote_image_b64, src_path, max_long)
                    inputs.append({"name": f"input_{idx}.png", "b64": b64_png})

            need_drive = preset.family != "qwen21"
            drive_token = await self.colab.get_drive_token() if need_drive else ""
            drive_quota_project = self.colab.get_drive_quota_project() if need_drive else ""

            payload = {
                "job_id": job_id,
                "job_type": job_type,
                "model_key": job["model_key"],
                "family": preset.family,
                "filename": preset.filename,
                "civitai_version_id": preset.civitai_version_id,
                "hf_repo": preset.hf_repo,
                "hf_filename": preset.hf_filename,
                "qwen_variant": preset.qwen_variant,
                "base_hf_repo": preset.base_hf_repo,
                "transformer_hf_repo": preset.transformer_hf_repo,
                "transformer_subfolder": preset.transformer_subfolder,
                "lora_hf_repo": preset.lora_hf_repo,
                "lora_weight_name": preset.lora_weight_name,
                "qwen_no_offload_min_vram_gb": self.cfg.colab.qwen_no_offload_min_vram_gb,
                "dual_resident_min_vram_gb": self.cfg.colab.dual_resident_min_vram_gb,
                "hf_token": self.cfg.resolved_hf_token,
                "civitai_key": self.cfg.civitai.api_key,
                "drive_access_token": drive_token,
                "drive_quota_project": drive_quota_project,
                "drive_folder": self.cfg.colab.drive_folder,
                "drive_download_workers": self.cfg.colab.drive_download_workers,
                "reclaim_orphan_kernels": not self.colab.is_current_session_adopted(),
                "prompt": job["prompt"],
                "effective_prompt": job["effective_prompt"],
                "prompt_prefix": preset.prompt_prefix,
                "negative_prompt": job["negative_prompt"],
                "sampler": job["sampler"],
                "steps": job["steps"],
                "cfg": job["cfg"],
                "clip_skip": job["clip_skip"],
                "width": job["width"],
                "height": job["height"],
                "count": job["count"],
                "seed": job["seed"],
            }

            self._inflight[job_id] = {
                "job": job,
                "payload": payload,
                "inputs": inputs,
                "started_mono": t_job_start,
                "resubmitted": False,
            }
            self._update_job_progress(
                job_id,
                "load",
                detail="已推送至内核队列，等待出图..." if len(self._inflight) > 1 else "正在加载模型并出图...",
            )
            try:
                await self.kernel.submit_job(payload, inputs)
            except KernelDisconnectedError:
                self._recover_event.set()
            return True

        except JobCancelledError:
            stage_timings = self._finalize_stage_timings(job_id)
            failed_stage = (self._job_progress.get(job_id) or {}).get("stage") or "gpu"
            logger.info("任务 %s 已被用户取消 (stage=%s)", job_id, failed_stage)
            self.db.update_job(
                job_id,
                status="cancelled",
                error="用户已取消",
                stage_timings=stage_timings,
                failed_stage=failed_stage,
                finished_at=utc_now_iso(),
            )
            self._job_progress.pop(job_id, None)
            self._cancel_events.pop(job_id, None)
            if not self._inflight:
                st_live = await self._check_session_liveness(retries=1)
                if st_live == "alive":
                    self.state = "idle"
                    self.last_activity_at = time.time()
                elif st_live == "missing":
                    self.state = "stopped"
                    self._deps_installed = False
                    self.last_activity_at = None
                else:
                    logger.warning("取消任务后探测会话返回 unknown，保留现有状态")
                    if self.state == "busy":
                        self.state = "idle"
            return False
        except Exception as exc:
            stage_timings = self._finalize_stage_timings(job_id)
            failed_stage = (self._job_progress.get(job_id) or {}).get("stage") or "env"
            logger.error("任务 %s 调度失败 (stage=%s): %s", job_id, failed_stage, exc)
            self.last_error = str(exc)
            self._wave_failed_jobs += 1
            self.db.update_job(
                job_id,
                status="failed",
                error=str(exc),
                stage_timings=stage_timings,
                failed_stage=failed_stage,
                finished_at=utc_now_iso(),
            )
            await self.notifier.notify_job_failed(
                job["model_key"], job["model_name"], job_type, str(exc)
            )
            self._inflight.pop(job_id, None)
            self._job_progress.pop(job_id, None)
            self._cancel_events.pop(job_id, None)
            if not self._inflight:
                st_live = await self._check_session_liveness()
                if st_live == "missing":
                    await self._handle_unexpected_session_loss("任务调度失败后探测远端会话已消失")
                elif st_live == "alive":
                    self.state = "idle"
                    self.last_activity_at = time.time()
                    self._last_keepalive_at = self.last_activity_at
                else:
                    logger.warning("任务调度失败后探测会话返回 unknown，不判丢失")
                    if self.state == "busy":
                        self.state = "idle"
            await self._check_wave_completed()
            return False

    async def _check_grabber_offline_alert(self) -> None:
        if not self.cfg.grabber.enabled or self.grabber is None:
            return
        if self.grabber.is_online():
            return
        waiting_jobs = self.db.count_queued_jobs() + (1 if self.state == "starting" else 0)
        if waiting_jobs <= 0:
            return
        off_s = self.grabber.offline_seconds() if hasattr(self.grabber, "offline_seconds") else None
        threshold_s = float(self.cfg.notify.grabber_offline_alert_minutes) * 60.0
        if off_s is not None and off_s >= threshold_s:
            await self.notifier.notify_grabber_offline_waiting(int(off_s // 60), waiting_jobs)

    async def _idle_watchdog(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._watchdog_tick_seconds)
                break
            except asyncio.TimeoutError:
                pass
            await self._check_grabber_offline_alert()
            if self.state != "idle" or self.last_activity_at is None:
                continue
            if self.db.count_queued_jobs() > 0:
                continue
            if self.grabber is not None:
                await self.grabber.cancel_active_grab()
            idle_minutes = self.effective_idle_timeout_minutes()
            timeout_sec = idle_minutes * 60
            now = time.time()
            if (now - self.last_activity_at) >= timeout_sec:
                logger.info(
                    "Colab 实例 (%s) 空闲超过 %d 分钟，自动停止",
                    getattr(self.colab, "active_gpu", None) or "-",
                    idle_minutes,
                )
                try:
                    await self.stop_instance(reason=f"空闲超过 {idle_minutes} 分钟自动停止")
                except Exception as exc:
                    logger.error("空闲自动停止失败: %s", exc)
                continue

            # 空闲期间 1-2 分钟级轻量存活探测（默认 90s，避免等到 8 分钟保活周期或下个任务才发现丢卡）
            liveness_interval = float(self._idle_liveness_interval_seconds)
            if liveness_interval > 0 and (now - max(self.last_activity_at, self._last_liveness_check_at)) >= liveness_interval:
                self._last_liveness_check_at = now
                if getattr(self.kernel, "is_connected", False):
                    await self._run_keepalive_once()
                    if self.state != "idle":
                        continue
                else:
                    await self._probe_liveness_and_recover("空闲定时存活探测")
                    if self.state != "idle":
                        continue

            # 空闲期间低频保活（不重置 last_activity_at，防止 Colab 服务端提前回收空闲内核）
            ka_interval = int(self.cfg.colab.idle_keepalive_interval_seconds)
            if ka_interval > 0 and (now - max(self.last_activity_at, self._last_keepalive_at)) >= ka_interval:
                self._last_keepalive_at = now
                await self._run_keepalive_once()

    async def _run_keepalive_once(self) -> bool:
        """长连上的轻量 comm 心跳保活（优先走 kernel.keepalive，兼容未注入 kernel 时回退 colab.keepalive）。"""
        ka_target = self.kernel if hasattr(self.kernel, "keepalive") else self.colab
        if not hasattr(ka_target, "keepalive"):
            return True
        async with self._lifecycle_lock:
            if self.state != "idle" or self.db.count_queued_jobs() > 0:
                return True
            ok = await ka_target.keepalive()
            now_iso = utc_now_iso()
            self._last_keepalive_result_at = now_iso
            self._last_keepalive_ok = bool(ok)
            self._last_liveness_check_at = time.time()
            if ok:
                self._last_keepalive_ok_at = now_iso
                self._keepalive_fail_streak = 0
                self._last_keepalive_error = None
                self._save_active_session_state()
                self._schedule_instance_broadcast()
                return True

            self._keepalive_fail_streak += 1
            err_msg = getattr(ka_target, "last_keepalive_error", None) or "保活执行失败"
            self._last_keepalive_error = err_msg
            gpu_label = getattr(self.colab, "active_gpu", None) or "-"
            self._record_server_event(
                "keepalive_failed",
                f"空闲保活失败（第 {self._keepalive_fail_streak} 次，{gpu_label}）",
                severity="error" if self._keepalive_fail_streak >= KEEPALIVE_ERROR_THRESHOLD else "warning",
                gpu=gpu_label if gpu_label != "-" else None,
                detail_text=err_msg,
                meta={"streak": self._keepalive_fail_streak},
            )
            if self._keepalive_fail_streak >= KEEPALIVE_ERROR_THRESHOLD:
                logger.error(
                    "Colab 会话 %s (%s) 连续 %d 次保活失败: %s",
                    self.cfg.colab.session_name,
                    gpu_label,
                    self._keepalive_fail_streak,
                    err_msg,
                )
                await self.notifier.notify_keepalive_error(gpu_label, self._keepalive_fail_streak, err_msg)
            else:
                logger.warning(
                    "Colab 会话 %s (%s) 保活失败（第 %d/%d 次）: %s",
                    self.cfg.colab.session_name,
                    gpu_label,
                    self._keepalive_fail_streak,
                    KEEPALIVE_ERROR_THRESHOLD,
                    err_msg,
                )
            st_live = await self._check_session_liveness()
            if st_live == "missing":
                await self._handle_unexpected_session_loss("空闲保活探测远端会话已消失")
            elif st_live == "unknown":
                logger.warning("空闲保活失败且会话状态查询返回 unknown（网络/凭证抖动），暂不判丢失")
            elif hasattr(self.kernel, "ensure_connected") and not getattr(self.kernel, "is_connected", True):
                try:
                    await self.kernel.ensure_connected(force_refresh=True)
                    logger.info("保活失败但远端会话 (%s) 仍在线，已自动重连内核长连", gpu_label)
                except Exception as exc:
                    logger.warning("保活失败后自动重连内核失败: %s", exc)
                    if await self._check_session_liveness() == "missing":
                        await self._handle_unexpected_session_loss("保活失败且重连失败，复查远端会话已消失")
            return False
