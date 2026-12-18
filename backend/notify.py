from __future__ import annotations

import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import httpx

from .config import AppConfig

logger = logging.getLogger("colab_studio.notify")

_ERR_NUM_RE = re.compile(r"\b[0-9a-f]{8,}\b|\b\d+(?:\.\d+)?\b", re.IGNORECASE)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize_error_key(error: str) -> str:
    """将报错信息归一化为去重键（去掉具体 ID/数字，使同类错误在窗口期内合并）。"""
    clean = (error or "unknown").strip().splitlines()[0][:120]
    clean = _ERR_NUM_RE.sub("#", clean)
    clean = re.sub(r"\s+", " ", clean).strip().lower()
    return clean or "unknown"


def _format_duration_cn(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    if sec < 60:
        return f"{sec} 秒"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} 分 {s} 秒" if s else f"{m} 分钟"
    h, m = divmod(m, 60)
    return f"{h} 小时 {m} 分"


class Notifier:
    """统一通知模块：企微群机器人 Webhook + 前端浏览器通知共用同一套事件源。

    - 仅直连国内企微地址（`trust_env=False, proxy=None`，绝不走海外代理）；
    - 按 `event_key` 在去重窗口期内限流；
    - Webhook 异常或非 0 errcode 仅记日志，绝不影响主流程。
    """

    def __init__(
        self,
        cfg: AppConfig,
        post_fn: Optional[Callable[[str, dict[str, Any]], Any]] = None,
    ):
        self.cfg = cfg
        self._post_fn = post_fn
        self._on_event_cb: Optional[Callable[[], Any]] = None
        self._last_sent: dict[str, float] = {}
        self.latest_event: Optional[dict[str, Any]] = None

    def set_on_event(self, cb: Optional[Callable[[], Any]]) -> None:
        self._on_event_cb = cb

    def get_latest_event(self) -> Optional[dict[str, Any]]:
        return dict(self.latest_event) if self.latest_event else None

    async def emit(
        self,
        event_key: str,
        title: str,
        lines: list[str],
        *,
        level: str = "info",
        dedupe_window_s: float = 0.0,
    ) -> bool:
        now = time.monotonic()
        if dedupe_window_s > 0:
            prev = self._last_sent.get(event_key)
            if prev is not None and (now - prev) < dedupe_window_s:
                logger.debug("通知 %s 在去重窗口 (%ds) 内跳过", event_key, int(dedupe_window_s))
                return False
        self._last_sent[event_key] = now

        body_text = "；".join(line.strip() for line in lines if line and line.strip())
        self.latest_event = {
            "id": uuid.uuid4().hex[:12],
            "event_key": event_key,
            "level": level,
            "title": title,
            "body": body_text,
            "created_at": _utc_now_iso(),
        }
        if self._on_event_cb is not None:
            try:
                self._on_event_cb()
            except Exception:
                pass

        ncfg = self.cfg.notify
        if not ncfg.enabled or not (ncfg.wecom_webhook or "").strip():
            return False
        if event_key.split(":", 1)[0] not in ncfg.wecom_events:
            return False

        md_lines = [f"**{title}**"]
        for line in lines:
            if line and line.strip():
                md_lines.append(f"> {line.strip()}")
        pub_url = (ncfg.public_url or "").strip()
        if pub_url:
            md_lines.append(f"[打开 Colab Studio 工作台]({pub_url})")
        payload = {"msgtype": "markdown", "markdown": {"content": "\n".join(md_lines)}}

        try:
            if self._post_fn is not None:
                res = self._post_fn(ncfg.wecom_webhook.strip(), payload)
                if hasattr(res, "__await__"):
                    res = await res
                if isinstance(res, dict) and int(res.get("errcode", 0)) != 0:
                    logger.warning("企业微信推送返回错误: %s", res)
                    return False
                return True

            # qyapi.weixin.qq.com 为国内直连地址，显式禁用 proxy 与环境变量代理
            async with httpx.AsyncClient(proxy=None, trust_env=False, timeout=10.0) as client:
                resp = await client.post(ncfg.wecom_webhook.strip(), json=payload)
                resp.raise_for_status()
                data = resp.json()
                if int(data.get("errcode", -1)) != 0:
                    logger.warning("企业微信推送失败 (errcode=%s): %s", data.get("errcode"), data.get("errmsg"))
                    return False
                return True
        except Exception as exc:
            logger.warning("企业微信推送异常（已忽略，不影响主流程）: %s", exc)
            return False

    # ---- 7 类业务事件 ----

    async def notify_grabber_alert(
        self,
        request_id: str,
        state: str,
        account: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> bool:
        is_captcha = state == "captcha"
        title = "🚨 抢卡遇到验证码（最高优先级）" if is_captcha else "🚨 抢卡扩展受阻（最高优先级）"
        who = (account or "Colab").split("@")[0]
        lines = [
            f"请立即前往运行抢卡扩展的浏览器（账号 {who}）处理",
            f"状态：{state}" + (f"（{detail}）" if detail else ""),
        ]
        return await self.emit(
            f"grabber:{request_id}:{state}",
            title,
            lines,
            level="error",
            dedupe_window_s=600.0,
        )

    async def notify_auto_reconnect_alert(
        self,
        kind: str,
        detail: str,
        *,
        gpu: Optional[str] = None,
        before_endpoint: Optional[str] = None,
        after_endpoint: Optional[str] = None,
    ) -> bool:
        k = (kind or "failed").strip().lower()
        title = "⚠️ Colab 自动重连变成新 VM" if k == "new_vm" else "⚠️ Colab 无活动自动重连失败"
        lines = [
            f"GPU：{gpu or '-'}",
            f"原会话：{before_endpoint or '-'}",
        ]
        if after_endpoint:
            lines.append(f"新会话：{after_endpoint}")
        lines.append(f"说明：{detail or '请查看管理页会话时间线'}")
        return await self.emit(
            f"grabber:auto_reconnect:{k}:{before_endpoint or 'none'}",
            title,
            lines,
            level="error",
            dedupe_window_s=float(self.cfg.notify.error_dedupe_minutes * 60),
        )

    async def notify_big_gpu_acquired(self, gpu: str, source: str, elapsed_s: float) -> bool:
        lines = [
            f"卡型：{gpu}",
            f"来源：{source} · 耗时 {_format_duration_cn(elapsed_s)}",
        ]
        return await self.emit(
            f"big_gpu_acquired:{gpu}",
            "🎉 已接管大卡 GPU",
            lines,
            level="info",
            dedupe_window_s=30.0,
        )

    async def notify_big_gpu_lost(self, gpu: str, reason: str) -> bool:
        lines = [
            f"原卡型：{gpu}",
            f"原因：{reason}",
        ]
        return await self.emit(
            f"big_gpu_lost:{gpu}",
            "⚠️ 大卡会话意外丢失",
            lines,
            level="warning",
            dedupe_window_s=60.0,
        )

    async def notify_keepalive_error(self, gpu: str, streak: int, error: str) -> bool:
        lines = [
            f"卡型：{gpu} · 连续失败 {streak} 次",
            f"错误：{error[:140]}",
        ]
        return await self.emit(
            f"keepalive_error:{gpu}",
            "🔴 大卡保活连续失败",
            lines,
            level="error",
            dedupe_window_s=600.0,
        )

    async def notify_grabber_offline_waiting(self, offline_minutes: int, queued_jobs: int) -> bool:
        lines = [
            f"抢卡扩展已离线约 {offline_minutes} 分钟，当前有 {queued_jobs} 个任务正在等卡",
            "请检查运行抢卡扩展的浏览器与扩展连接状态",
        ]
        return await self.emit(
            "grabber_offline_waiting",
            "⚠️ 抢卡扩展离线超时",
            lines,
            level="warning",
            dedupe_window_s=600.0,
        )

    async def notify_job_failed(self, model_key: str, model_name: str, job_type: str, error: str) -> bool:
        norm = _normalize_error_key(error)
        win_s = max(60.0, float(self.cfg.notify.error_dedupe_minutes) * 60.0)
        lines = [
            f"模型：{model_name}（{'改图' if job_type == 'edit' else '文生图'}）",
            f"原因：{error[:160]}",
        ]
        return await self.emit(
            f"job_failed:{model_key}:{norm}",
            "❌ 出图任务失败",
            lines,
            level="error",
            dedupe_window_s=win_s,
        )

    async def notify_batch_completed(self, done_images: int, failed_jobs: int, total_s: float) -> bool:
        lines = [
            f"完成：{done_images} 张 · 失败：{failed_jobs} 个",
            f"总耗时：{_format_duration_cn(total_s)}",
        ]
        return await self.emit(
            f"batch_done:{int(time.time() // 5)}",
            "✅ 排队任务已全部完成",
            lines,
            level="info",
            dedupe_window_s=0.0,
        )
