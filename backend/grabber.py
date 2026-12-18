from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import WebSocket, WebSocketDisconnect

from .colab import JobCancelledError
from .config import AppConfig
from .db import Database

logger = logging.getLogger("colab_studio.grabber")

SERVER_VERSION = "1.0.0"

TERMINAL_GRAB_STATES = frozenset({"blocked", "error", "failed", "timeout", "cancelled", "stopped"})

_STATE_LABELS: dict[str, str] = {
    "opening": "正在打开 Notebook",
    "selecting": "正在选择运行时",
    "connecting": "正在连接运行时",
    "downgraded": "分到非目标卡，正在释放重试",
    "waiting": "等待下一轮",
    "already_connected": "检测到标签页已连接 GPU，正在复用/接管",
    "captcha": "遇到验证码，已暂停（请到浏览器手动处理）",
    "blocked": "抢卡受阻（请检查浏览器登录状态）",
    "cancelled": "已取消",
    "acquired": "已抢到目标 GPU，正在接管",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def format_grabber_progress_detail(
    state: Optional[str],
    gpu: Optional[str] = None,
    attempt: Optional[int] = None,
    detail: Optional[str] = None,
) -> str:
    st = (state or "").strip().lower()
    base = _STATE_LABELS.get(st) or (st or "正在抢卡")
    parts: list[str] = []
    if st in ("captcha", "blocked"):
        parts.append(f"⚠️ 扩展抢卡{base}")
    else:
        parts.append(f"扩展抢卡：{base}")
    if gpu:
        parts.append(f"GPU={gpu}")
    if attempt is not None and attempt > 0:
        parts.append(f"第 {attempt} 轮")
    if detail and detail.strip():
        parts.append(detail.strip())
    return " · ".join(parts)


class GrabberHub:
    """管理浏览器抢卡扩展（grabber）的唯一 WebSocket 连接与抢卡请求生命周期。"""

    def __init__(
        self,
        cfg: AppConfig,
        notifier: Optional[Any] = None,
        db: Optional[Database] = None,
        screenshots_dir: Optional[Path] = None,
    ):
        self.cfg = cfg
        self.notifier = notifier
        self.db = db
        self.screenshots_dir = screenshots_dir or cfg.session_events_path
        self.server_version = SERVER_VERSION
        self._hello_timeout_s: float = 5.0
        self._ping_interval_s: float = 30.0
        self._adopt_retry_attempts: int = 3
        self._adopt_retry_delay_s: float = 2.0

        self._ws: Optional[WebSocket] = None
        self._conn_id: int = 0
        self._connected_at: Optional[str] = None
        self._offline_since: Optional[float] = time.monotonic()
        self._version: Optional[str] = None
        self._account: Optional[str] = None
        self._ext_notebook_url: Optional[str] = None
        self._last_pong_at: Optional[float] = None

        self._active_grab: Optional[dict[str, Any]] = None
        self._ws_lock = asyncio.Lock()
        self._on_change_cb: Optional[Callable[[], Any]] = None
        self._session_policy: dict[str, Any] = {
            "auto_reconnect_on_inactivity": bool(cfg.grabber.auto_reconnect_on_inactivity),
            "managed_active": False,
            "managed_endpoint": None,
            "managed_gpu": None,
            "accept": list(cfg.grabber.accept),
            "max_attempts_per_hour": 6,
        }

    def set_on_change(self, cb: Optional[Callable[[], Any]]) -> None:
        self._on_change_cb = cb

    def _emit_change(self) -> None:
        if self._on_change_cb is not None:
            try:
                self._on_change_cb()
            except Exception:
                pass

    def is_online(self) -> bool:
        return bool(self.cfg.grabber.enabled and self._ws is not None)

    def offline_seconds(self) -> Optional[float]:
        if self.is_online() or self._offline_since is None:
            return None
        return max(0.0, time.monotonic() - self._offline_since)

    def get_session_policy(self) -> dict[str, Any]:
        return {
            "type": "session_policy",
            "auto_reconnect_on_inactivity": bool(self.cfg.grabber.auto_reconnect_on_inactivity),
            "managed_active": bool(self._session_policy.get("managed_active", False)),
            "managed_endpoint": self._session_policy.get("managed_endpoint") or None,
            "managed_gpu": self._session_policy.get("managed_gpu") or None,
            "accept": list(self.cfg.grabber.accept),
            "max_attempts_per_hour": int(self._session_policy.get("max_attempts_per_hour") or 6),
        }

    def update_session_policy(
        self,
        *,
        managed_active: bool,
        managed_endpoint: Optional[str] = None,
        managed_gpu: Optional[str] = None,
    ) -> None:
        ep = (managed_endpoint or "").strip() or None
        gpu = (managed_gpu or "").strip() or None
        active = bool(managed_active and ep)
        prev = (
            self._session_policy.get("managed_active"),
            self._session_policy.get("managed_endpoint"),
            self._session_policy.get("managed_gpu"),
        )
        nxt = (active, ep if active else None, gpu if active else None)
        self._session_policy["managed_active"] = nxt[0]
        self._session_policy["managed_endpoint"] = nxt[1]
        self._session_policy["managed_gpu"] = nxt[2]
        if prev != nxt and self._ws is not None:
            payload = self.get_session_policy()
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._send_json(self._ws, payload))
            except RuntimeError:
                pass

    def get_status(self) -> dict[str, Any]:
        g = self._active_grab
        return {
            "enabled": bool(self.cfg.grabber.enabled),
            "online": self.is_online(),
            "account": self._account,
            "version": self._version,
            "connected_at": self._connected_at,
            "request_id": g["request_id"] if g else None,
            "state": g.get("state") if g else None,
            "gpu": g.get("gpu") if g else None,
            "attempt": g.get("attempt") if g else None,
            "detail": g.get("detail") if g else None,
        }

    async def _send_json(self, ws: Optional[WebSocket], payload: dict[str, Any]) -> bool:
        if ws is None:
            return False
        try:
            await ws.send_text(json.dumps(payload, ensure_ascii=False))
            return True
        except Exception as exc:
            logger.debug("发送 grabber 消息失败 (%s): %s", payload.get("type"), exc)
            return False

    async def handle_websocket(self, ws: WebSocket) -> None:
        await ws.accept()
        if not self.cfg.grabber.enabled or not self.cfg.grabber.token:
            await ws.close(code=4401, reason="grabber disabled")
            return

        # 1. 首条消息必须在 5 秒内收到合法 hello
        try:
            raw = await asyncio.wait_for(ws.receive_text(), timeout=self._hello_timeout_s)
        except asyncio.TimeoutError:
            logger.warning("grabber 连接鉴权超时（>%ss），关闭 4401", self._hello_timeout_s)
            await ws.close(code=4401, reason="hello timeout")
            return
        except (WebSocketDisconnect, Exception):
            return

        try:
            hello = json.loads(raw)
        except Exception:
            await ws.close(code=4401, reason="invalid json")
            return

        if not isinstance(hello, dict) or hello.get("type") != "hello":
            await ws.close(code=4401, reason="expected hello")
            return

        token = str(hello.get("token") or "")
        if not token or not hmac.compare_digest(token, self.cfg.grabber.token):
            logger.warning("grabber 鉴权失败：token 不匹配，关闭 4401")
            await ws.close(code=4401, reason="invalid token")
            return

        # 2. 单连接：新连接踢掉旧连接（4409）
        old_ws: Optional[WebSocket] = None
        async with self._ws_lock:
            old_ws = self._ws
            self._conn_id += 1
            my_conn_id = self._conn_id
            self._ws = ws
            self._connected_at = _utc_now_iso()
            self._offline_since = None
            self._version = str(hello.get("version") or "") or None
            self._account = str(hello.get("account") or "") or None
            self._ext_notebook_url = str(hello.get("notebook_url") or "") or None
            self._last_pong_at = time.time()

        if old_ws is not None:
            logger.info("新 grabber 连接接入，关闭旧连接 (4409)")
            try:
                await old_ws.close(code=4409, reason="replaced by new connection")
            except Exception:
                pass

        logger.info(
            "grabber 扩展已上线 (version=%s, account=%s)",
            self._version or "-",
            self._account or "-",
        )
        self._record_ext_lifecycle(
            "ext_connected",
            f"扩展已上线（版本 {self._version or '未知'}）",
            meta={"version": self._version, "account": self._account},
        )
        self._emit_change()
        await self._send_json(
            ws,
            {
                "type": "hello_ok",
                "server_version": self.server_version,
                "session_policy": self.get_session_policy(),
            },
        )

        # 若存在进行中的抢卡请求，断线重连后自动重发 grab（幂等）
        active = self._active_grab
        if active is not None:
            logger.info("grabber 重连，重新下发进行中的抢卡请求 %s", active["request_id"])
            await self._send_json(ws, active["payload"])

        async def _ping_loop() -> None:
            while True:
                await asyncio.sleep(self._ping_interval_s)
                if self._conn_id != my_conn_id or self._ws is not ws:
                    return
                ok = await self._send_json(ws, {"type": "ping", "ts": int(time.time())})
                if not ok:
                    return

        ping_task = asyncio.create_task(_ping_loop(), name=f"grabber-ping-{my_conn_id}")
        try:
            while True:
                raw_msg = await ws.receive_text()
                try:
                    msg = json.loads(raw_msg)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                await self._dispatch_message(msg)
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.debug("grabber 连接异常断开: %s", exc)
        finally:
            ping_task.cancel()
            try:
                await ping_task
            except asyncio.CancelledError:
                pass
            async with self._ws_lock:
                if self._conn_id == my_conn_id:
                    self._ws = None
                    self._connected_at = None
                    self._offline_since = time.monotonic()
                    logger.info("grabber 扩展已离线")
                    self._record_ext_lifecycle(
                        "ext_disconnected",
                        "扩展 WebSocket 连接已断开",
                        severity="warning",
                        meta={"version": self._version, "account": self._account},
                    )
                    self._emit_change()

    async def _maybe_notify_page_event(self, ev: dict[str, Any]) -> None:
        if self.notifier is None or not isinstance(ev, dict):
            return
        etype = str(ev.get("event_type") or "").strip().lower()
        if etype != "auto_reconnect_result":
            return
        meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
        sev = str(ev.get("severity") or "info").strip().lower()
        same_vm = meta.get("same_vm")
        before_ep = str(meta.get("before_endpoint") or "").strip() or None
        after_ep = str(meta.get("after_endpoint") or "").strip() or None
        gpu = str(ev.get("gpu") or "").strip() or None
        detail = str(ev.get("summary") or ev.get("detail_text") or "").strip()

        if same_vm is False and after_ep:
            await self.notifier.notify_auto_reconnect_alert(
                "new_vm", detail, gpu=gpu, before_endpoint=before_ep, after_endpoint=after_ep
            )
        elif sev == "error":
            await self.notifier.notify_auto_reconnect_alert(
                "failed", detail, gpu=gpu, before_endpoint=before_ep, after_endpoint=after_ep
            )

    def _record_ext_lifecycle(
        self,
        event_type: str,
        summary: str,
        *,
        severity: str = "info",
        meta: Optional[dict[str, Any]] = None,
    ) -> None:
        if self.db is None:
            return
        try:
            self.db.record_session_event(
                source="extension",
                event_type=event_type,
                severity=severity,
                summary=summary,
                screenshots_dir=self.screenshots_dir,
                meta=meta or {},
            )
        except Exception as exc:
            logger.debug("记录扩展生命周期事件失败 (%s): %s", event_type, exc)

    def _ingest_page_event(self, ev: dict[str, Any]) -> Optional[str]:
        if self.db is None or not isinstance(ev, dict):
            return None
        etype = str(ev.get("event_type") or "").strip().lower()
        if not etype:
            return None
        eid = str(ev.get("event_id") or "").strip() or uuid.uuid4().hex
        severity = str(ev.get("severity") or "info").strip().lower()
        if severity not in ("info", "warning", "error"):
            severity = "warning" if etype in ("inactivity_prompt", "captcha_prompt", "dialog_shown") else "info"
        meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
        if self._version and "version" not in meta:
            meta = {**meta, "version": self._version}
        if self._account and "account" not in meta:
            meta = {**meta, "account": self._account}
        tab_vis = ev.get("tab_visible")
        tab_act = ev.get("tab_active")
        rec = self.db.record_session_event(
            event_id=eid,
            source="extension",
            event_type=etype,
            severity=severity,
            occurred_at=str(ev.get("occurred_at") or "").strip() or None,
            gpu=str(ev.get("gpu") or "").strip() or None,
            endpoint=str(ev.get("endpoint") or "").strip() or None,
            conn_state=str(ev.get("conn_state") or "").strip() or None,
            tab_visible=bool(tab_vis) if isinstance(tab_vis, bool) else None,
            tab_active=bool(tab_act) if isinstance(tab_act, bool) else None,
            summary=str(ev.get("summary") or etype).strip(),
            detail_text=str(ev.get("detail_text") or "").strip(),
            screenshot_b64=ev.get("screenshot_b64") if isinstance(ev.get("screenshot_b64"), str) else None,
            screenshot_note=str(ev.get("screenshot_note") or "").strip() or None,
            screenshots_dir=self.screenshots_dir,
            meta=meta,
        )
        return str(rec["id"])

    async def _dispatch_message(self, msg: dict[str, Any]) -> None:
        mtype = str(msg.get("type") or "").strip().lower()
        if mtype == "pong":
            self._last_pong_at = time.time()
            return

        if mtype == "page_event":
            try:
                ack_id = self._ingest_page_event(msg)
                if ack_id:
                    await self._send_json(self._ws, {"type": "event_ack", "event_ids": [ack_id]})
                await self._maybe_notify_page_event(msg)
            except Exception as exc:
                logger.warning("处理扩展 page_event 失败: %s", exc)
            return

        if mtype == "page_events_batch":
            events = msg.get("events")
            if isinstance(events, list):
                acked: list[str] = []
                for item in events[:50]:
                    try:
                        aid = self._ingest_page_event(item)
                        if aid:
                            acked.append(aid)
                    except Exception as exc:
                        logger.warning("处理批量扩展事件项失败: %s", exc)
                if acked:
                    await self._send_json(self._ws, {"type": "event_ack", "event_ids": acked})
            return

        active = self._active_grab
        req_id = msg.get("request_id")

        if mtype == "status":
            if not active or (req_id and req_id != active["request_id"]):
                return
            state = str(msg.get("state") or "").strip().lower() or None
            gpu = str(msg.get("gpu") or "").strip() or None
            attempt_raw = msg.get("attempt")
            attempt = int(attempt_raw) if isinstance(attempt_raw, (int, float)) else None
            detail = str(msg.get("detail") or "").strip() or None
            active["state"] = state
            active["gpu"] = gpu
            active["attempt"] = attempt
            active["detail"] = detail
            active["updated_at"] = _utc_now_iso()
            if state in ("captcha", "blocked"):
                logger.warning(
                    "grabber 请求 %s 状态=%s (attempt=%s): %s",
                    active["request_id"],
                    state,
                    attempt,
                    detail or "",
                )
                if self.notifier is not None:
                    await self.notifier.notify_grabber_alert(
                        active["request_id"], state, self._account, detail
                    )
            self._notify_progress(active)
            self._emit_change()
            if state == "already_connected":
                logger.info(
                    "grabber 请求 %s 上报 already_connected (gpu=%s): %s，尝试复用/接管",
                    active["request_id"],
                    gpu or "-",
                    detail or "",
                )
                await active["acquired_queue"].put({"kind": "already_connected", "gpu": gpu})
            elif state in TERMINAL_GRAB_STATES:
                logger.warning(
                    "grabber 请求 %s 收到终止状态 %s，立即结束本次等待以便重试: %s",
                    active["request_id"],
                    state,
                    detail or "",
                )
                await active["acquired_queue"].put({"kind": "terminated", "state": state, "detail": detail})
            return

        if mtype == "already_connected":
            if not active or (req_id and req_id != active["request_id"]):
                return
            gpu = str(msg.get("gpu") or "").strip() or None
            detail = str(msg.get("detail") or f"标签页已连接 {gpu or 'GPU'}，直接复用/接管").strip()
            active["state"] = "already_connected"
            active["gpu"] = gpu
            active["detail"] = detail
            active["updated_at"] = _utc_now_iso()
            self._notify_progress(active)
            self._emit_change()
            await active["acquired_queue"].put({"kind": "already_connected", "gpu": gpu})
            return

        if mtype == "acquired":
            if not active or (req_id and req_id != active["request_id"]):
                return
            gpu = str(msg.get("gpu") or "").strip() or None
            active["state"] = "acquired"
            active["gpu"] = gpu
            active["detail"] = f"已抢到 {gpu or 'GPU'}，等待服务端接管"
            active["updated_at"] = _utc_now_iso()
            self._notify_progress(active)
            await active["acquired_queue"].put({"kind": "acquired", "gpu": gpu})
            return

        if mtype == "error":
            detail = str(msg.get("detail") or "扩展内部错误").strip()
            logger.warning("grabber 扩展报错 (request_id=%s): %s", req_id or "-", detail)
            if active and (not req_id or req_id == active["request_id"]):
                active["state"] = "error"
                active["detail"] = detail
                active["updated_at"] = _utc_now_iso()
                self._notify_progress(active)
                self._emit_change()
                await active["acquired_queue"].put({"kind": "terminated", "state": "error", "detail": detail})

    def _notify_progress(self, active: dict[str, Any]) -> None:
        cb = active.get("on_progress")
        if not cb:
            return
        try:
            cb(
                {
                    "stage": "gpu",
                    "detail": format_grabber_progress_detail(
                        active.get("state"),
                        active.get("gpu"),
                        active.get("attempt"),
                        active.get("detail"),
                    ),
                    "attempt_gpu": active.get("gpu") or "扩展抢卡",
                    "attempt_round": active.get("attempt") or 1,
                    "cli_gpu_unavailable": False,
                }
            )
        except Exception:
            pass

    async def cancel_active_grab(self) -> None:
        active = self._active_grab
        if not active:
            return
        req_id = active["request_id"]
        self._active_grab = None
        await self._send_json(self._ws, {"type": "cancel", "request_id": req_id})
        logger.info("已向 grabber 扩展撤销抢卡请求 %s", req_id)

    async def grab_and_adopt(
        self,
        colab: Any,
        on_progress: Optional[Callable[[dict[str, Any]], None]] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> Optional[str]:
        """向在线扩展下发 grab，等待 acquired 后调用 adopt_best_web_gpu_session 接管。"""
        if not self.is_online():
            return None

        req_id = uuid.uuid4().hex[:12]
        gcfg = self.cfg.grabber
        payload = {
            "type": "grab",
            "request_id": req_id,
            "targets": list(gcfg.targets),
            "accept": list(gcfg.accept),
            "select_order": list(gcfg.select_order),
            "interval_s": int(gcfg.interval_s),
            "max_minutes": int(gcfg.max_minutes),
            "notebook_url": gcfg.notebook_url or (self._ext_notebook_url or ""),
        }
        acquired_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        active: dict[str, Any] = {
            "request_id": req_id,
            "payload": payload,
            "state": "opening",
            "gpu": None,
            "attempt": 0,
            "detail": "已向扩展下发抢卡指令",
            "updated_at": _utc_now_iso(),
            "on_progress": on_progress,
            "acquired_queue": acquired_queue,
        }
        self._active_grab = active
        self._notify_progress(active)

        sent = await self._send_json(self._ws, payload)
        if not sent:
            self._active_grab = None
            return None

        logger.info(
            "已下发 grab 请求 %s (targets=%s, accept=%s, select_order=%s)",
            req_id,
            gcfg.targets,
            gcfg.accept,
            gcfg.select_order,
        )

        deadline = time.monotonic() + float(gcfg.max_minutes) * 60.0
        try:
            while True:
                if cancel_event and cancel_event.is_set():
                    await self._send_json(self._ws, {"type": "cancel", "request_id": req_id})
                    raise JobCancelledError("用户已取消")

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning("grabber 抢卡请求 %s 超过 %d 分钟上限，取消请求", req_id, gcfg.max_minutes)
                    await self._send_json(self._ws, {"type": "cancel", "request_id": req_id})
                    return None

                get_task = asyncio.create_task(acquired_queue.get())
                wait_set: set[asyncio.Task[Any]] = {get_task}
                cancel_task: Optional[asyncio.Task[Any]] = None
                if cancel_event is not None:
                    cancel_task = asyncio.create_task(cancel_event.wait())
                    wait_set.add(cancel_task)
                try:
                    done, pending = await asyncio.wait(
                        wait_set,
                        timeout=min(remaining, 5.0),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for p in pending:
                        p.cancel()
                    if cancel_task is not None and cancel_task in done and cancel_event and cancel_event.is_set():
                        await self._send_json(self._ws, {"type": "cancel", "request_id": req_id})
                        raise JobCancelledError("用户已取消")
                    if get_task not in done:
                        continue
                    acq = get_task.result()
                finally:
                    for t in wait_set:
                        if not t.done():
                            t.cancel()

                ev_kind = acq.get("kind") or "acquired"
                if ev_kind == "terminated":
                    logger.warning(
                        "grabber 请求 %s 因扩展终止状态 (%s: %s) 立即结束等待",
                        req_id,
                        acq.get("state") or "-",
                        acq.get("detail") or "",
                    )
                    return None

                acq_gpu = acq.get("gpu")
                logger.info(
                    "grabber 请求 %s 上报 %s (gpu=%s)，尝试复用/接管会话",
                    req_id,
                    ev_kind,
                    acq_gpu or "-",
                )
                adopted_label: Optional[str] = None
                for attempt_idx in range(max(1, self._adopt_retry_attempts)):
                    # 先检查是否已是本项目同名在线会话（[imgen]），再尝试接管未绑定的 [?] 网页会话
                    if hasattr(colab, "check_session_state"):
                        st_reuse = await colab.check_session_state()
                        if st_reuse == "alive" and getattr(colab, "active_gpu", None):
                            adopted_label = colab.active_gpu
                            break
                    adopted_label = await colab.adopt_best_web_gpu_session(on_progress=on_progress)
                    if adopted_label:
                        break
                    if attempt_idx + 1 < self._adopt_retry_attempts:
                        await asyncio.sleep(self._adopt_retry_delay_s)

                if adopted_label:
                    endpoint = ""
                    if hasattr(colab, "_read_session_endpoint"):
                        endpoint = colab._read_session_endpoint(self.cfg.colab.session_name) or ""
                    await self._send_json(
                        self._ws,
                        {
                            "type": "adopted",
                            "request_id": req_id,
                            "gpu": adopted_label,
                            "endpoint": endpoint,
                        },
                    )
                    logger.info(
                        "grabber 请求 %s 接管成功 (gpu=%s, endpoint=%s)",
                        req_id,
                        adopted_label,
                        endpoint or "-",
                    )
                    return adopted_label

                fail_detail = "未在 Colab 服务端发现可接管 GPU 会话"
                logger.warning("grabber 请求 %s 接管失败，通知扩展继续抢卡: %s", req_id, fail_detail)
                active["state"] = "waiting"
                active["detail"] = f"接管失败（{fail_detail}），继续抢卡"
                self._notify_progress(active)
                await self._send_json(
                    self._ws,
                    {
                        "type": "adopt_failed",
                        "request_id": req_id,
                        "detail": fail_detail,
                    },
                )
        finally:
            if self._active_grab is active:
                self._active_grab = None
