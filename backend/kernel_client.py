from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlencode

import httpx
import websockets

from .config import AppConfig, PROJECT_ROOT

logger = logging.getLogger("colab_studio.kernel")

TOKEN_REFRESH_MARGIN = timedelta(minutes=5)
COMM_TARGET_NAME = "imgen_worker"
WS_MAX_MESSAGE_SIZE = 64 * 1024 * 1024  # 64 MB，足够承载多张高清 PNG base64


class KernelError(RuntimeError):
    """Colab 内核通信错误。"""


class KernelDisconnectedError(KernelError):
    """内核 WebSocket 长连中断。"""


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _make_jupyter_msg(
    msg_type: str,
    content: dict[str, Any],
    *,
    session_id: str,
    channel: str = "shell",
) -> tuple[str, dict[str, Any]]:
    msg_id = uuid.uuid4().hex
    msg = {
        "header": {
            "msg_id": msg_id,
            "msg_type": msg_type,
            "username": "colab-studio",
            "session": session_id,
            "date": _utc_iso(),
            "version": "5.3",
        },
        "parent_header": {},
        "metadata": {},
        "content": content,
        "buffers": [],
        "channel": channel,
    }
    return msg_id, msg


class ColabKernelClient:
    """进程内 Colab Jupyter 内核长连 WebSocket + Comm 双向客户端。

    - 从 `.colab/sessions.json` 读取当前会话的 runtime URL、proxy token 与 kernel_id；
    - 仅操作本项目自己的 kernel_id，严禁列举或清理 adopted 网页会话的其它内核；
    - 通过 Jupyter comm (`target_name="imgen_worker"`) 与内核常驻出图服务双向收发任务、进度、结果图与心跳。
    """

    def __init__(
        self,
        cfg: AppConfig,
        refresh_session_fn: Optional[Callable[[], Awaitable[bool]]] = None,
        daemon_script_path: Optional[Path] = None,
    ):
        self.cfg = cfg
        self._refresh_session_fn = refresh_session_fn
        self._daemon_script_path = daemon_script_path or (PROJECT_ROOT / "worker" / "gen.py")
        self._sessions_file = cfg.home_path / ".colab" / "sessions.json"

        self._ws: Optional[Any] = None
        self._reader_task: Optional[asyncio.Task[Any]] = None
        self._connect_lock = asyncio.Lock()
        self._send_lock = asyncio.Lock()

        self._session_id: str = uuid.uuid4().hex
        self._kernel_id: Optional[str] = None
        self._comm_id: Optional[str] = None
        self._connected: bool = False

        self._pending_exec: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._pending_ping: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._pending_query: dict[str, asyncio.Future[dict[str, Any]]] = {}

        self._on_event: Optional[Callable[[dict[str, Any]], Any]] = None
        self._on_disconnect: Optional[Callable[[], Any]] = None

        self.last_keepalive_error: Optional[str] = None

    def set_handlers(
        self,
        on_event: Optional[Callable[[dict[str, Any]], Any]] = None,
        on_disconnect: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._on_event = on_event
        self._on_disconnect = on_disconnect

    @property
    def is_connected(self) -> bool:
        return self._connected and self._ws is not None and self._comm_id is not None

    def _proxy_url(self) -> Optional[str]:
        return self.cfg.proxy.https or self.cfg.proxy.http or self.cfg.proxy.all or None

    def _read_session_state(self) -> Optional[dict[str, Any]]:
        if not self._sessions_file.exists():
            return None
        try:
            data = json.loads(self._sessions_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                entry = data.get(self.cfg.colab.session_name)
                if isinstance(entry, dict) and entry.get("url") and entry.get("token"):
                    return entry
        except Exception as exc:
            logger.debug("读取 .colab/sessions.json 失败: %s", exc)
        return None

    def _save_kernel_ids(self, kernel_id: str, session_id: str) -> None:
        if not self._sessions_file.exists():
            return
        try:
            data = json.loads(self._sessions_file.read_text(encoding="utf-8"))
            entry = data.get(self.cfg.colab.session_name)
            if isinstance(entry, dict):
                entry["kernel_id"] = kernel_id
                entry["session_id"] = session_id
                self._sessions_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.debug("写回 kernel_id 到 .colab/sessions.json 失败: %s", exc)

    async def _get_valid_runtime_info(self, force_refresh: bool = False) -> dict[str, Any]:
        info = None if force_refresh else self._read_session_state()
        need_refresh = force_refresh or info is None
        if info is not None and not need_refresh:
            exp = _parse_iso(info.get("token_expires_at"))
            if exp is None or (exp - datetime.now(timezone.utc)) <= TOKEN_REFRESH_MARGIN:
                need_refresh = True

        if need_refresh and self._refresh_session_fn is not None:
            alive = await self._refresh_session_fn()
            if not alive:
                raise KernelError("Colab 会话不存在或已失联")
            info = self._read_session_state()

        if not info:
            raise KernelError(f"未找到会话 {self.cfg.colab.session_name} 的运行时连接信息")
        return info

    async def _ensure_kernel_id(self, url: str, token: str, existing_kid: Optional[str]) -> str:
        base = url.rstrip("/")
        headers = {
            "X-Colab-Runtime-Proxy-Token": token,
            "X-Colab-Client-Agent": "colab-cli",
        }
        proxy = self._proxy_url()
        async with httpx.AsyncClient(headers=headers, proxy=proxy, timeout=30.0) as client:
            if existing_kid:
                r = await client.get(f"{base}/api/kernels/{existing_kid}")
                if r.status_code == 200:
                    return existing_kid
                if r.status_code in (401, 403):
                    raise PermissionError(f"proxy token 失效 (HTTP {r.status_code})")
                logger.info("已有 kernel_id=%s 不可用 (HTTP %s)，创建新内核", existing_kid, r.status_code)

            r = await client.post(f"{base}/api/kernels", json={})
            if r.status_code in (401, 403):
                raise PermissionError(f"proxy token 失效 (HTTP {r.status_code})")
            if r.status_code not in (200, 201):
                raise KernelError(f"创建 Colab 内核失败 (HTTP {r.status_code}): {r.text[:200]}")
            kid = str(r.json().get("id") or "")
            if not kid:
                raise KernelError("创建 Colab 内核未返回 kernel_id")
            return kid

    async def ensure_connected(self, force_refresh: bool = False) -> None:
        if self.is_connected and not force_refresh:
            return
        async with self._connect_lock:
            if self.is_connected and not force_refresh:
                return
            await self._close_ws_locked()

            last_err: Optional[Exception] = None
            for attempt in range(2):
                try:
                    info = await self._get_valid_runtime_info(force_refresh=(force_refresh or attempt > 0))
                    url = str(info["url"]).rstrip("/")
                    token = str(info["token"])
                    session_id = str(info.get("session_id") or self._session_id)
                    kid = await self._ensure_kernel_id(url, token, info.get("kernel_id"))
                    self._kernel_id = kid
                    self._session_id = session_id
                    self._save_kernel_ids(kid, session_id)

                    ws_base = url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
                    qs = urlencode(
                        {
                            "session_id": session_id,
                            "colab-runtime-proxy-token": token,
                        }
                    )
                    ws_uri = f"{ws_base}/api/kernels/{kid}/channels?{qs}"
                    headers = {
                        "X-Colab-Runtime-Proxy-Token": token,
                        "X-Colab-Client-Agent": "colab-cli",
                    }
                    proxy = self._proxy_url()
                    ws = await websockets.connect(
                        ws_uri,
                        additional_headers=headers,
                        proxy=proxy if proxy else None,
                        open_timeout=30,
                        ping_interval=20,
                        ping_timeout=20,
                        close_timeout=10,
                        max_size=WS_MAX_MESSAGE_SIZE,
                    )
                    self._ws = ws
                    self._connected = True
                    self._reader_task = asyncio.create_task(self._reader_loop(ws), name="imgen-kernel-ws")
                    await self._ensure_daemon_and_comm()
                    logger.info("Colab 内核长连已就绪 (kernel_id=%s, comm_id=%s)", kid, self._comm_id)
                    return
                except PermissionError as exc:
                    last_err = exc
                    logger.warning("Colab proxy token 失效，刷新后重试连接: %s", exc)
                    await self._close_ws_locked()
                    continue
                except Exception as exc:
                    last_err = exc
                    await self._close_ws_locked()
                    if attempt == 0 and ("401" in str(exc) or "403" in str(exc)):
                        logger.warning("内核 WS 返回鉴权错误，刷新 token 后重试: %s", exc)
                        continue
                    raise KernelError(f"连接 Colab 内核失败: {exc}") from exc
            raise KernelError(f"连接 Colab 内核失败: {last_err}")

    async def _ensure_daemon_and_comm(self) -> None:
        code = self._daemon_script_path.read_text(encoding="utf-8")
        expected_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()[:12]

        # 1. 先尝试直接 comm_open + ping（若常驻服务已运行且代码版本一致，直接热复用零重启）
        comm_id = uuid.uuid4().hex
        self._comm_id = comm_id
        await self._send_jupyter(
            "comm_open",
            {"comm_id": comm_id, "target_name": COMM_TARGET_NAME, "data": {}},
        )
        try:
            pong = await self._send_ping_raw(timeout=5.0)
            if pong.get("code_hash") == expected_hash:
                return
            logger.info(
                "检测到 worker 代码已更新 (%s -> %s)，热刷新内核函数定义（保留已加载模型）",
                pong.get("code_hash") or "legacy",
                expected_hash,
            )
        except asyncio.TimeoutError:
            logger.info("内核常驻出图服务尚未启动，开始引导加载 %s", self._daemon_script_path.name)

        # 2. 首次启动或代码更新：通过同一 WS 执行常驻服务代码并写入版本 hash
        bootstrap = f'_IMGEN_CODE_HASH = "{expected_hash}"\n{code}'
        await self.execute_code(bootstrap, timeout=120.0)

        # 3. 重新 comm_open 并 ping 确认就绪
        comm_id = uuid.uuid4().hex
        self._comm_id = comm_id
        await self._send_jupyter(
            "comm_open",
            {"comm_id": comm_id, "target_name": COMM_TARGET_NAME, "data": {}},
        )
        await self._send_ping_raw(timeout=15.0)

    async def _send_jupyter(self, msg_type: str, content: dict[str, Any], channel: str = "shell") -> str:
        ws = self._ws
        if ws is None or not self._connected:
            raise KernelDisconnectedError("内核长连未建立")
        msg_id, msg = _make_jupyter_msg(msg_type, content, session_id=self._session_id, channel=channel)
        raw = json.dumps(msg, ensure_ascii=False)
        async with self._send_lock:
            try:
                await ws.send(raw)
            except Exception as exc:
                raise KernelDisconnectedError(f"发送内核消息失败: {exc}") from exc
        return msg_id

    async def execute_code(self, code: str, timeout: float = 120.0) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        msg_id = await self._send_jupyter(
            "execute_request",
            {
                "code": code,
                "silent": False,
                "store_history": False,
                "user_expressions": {},
                "allow_stdin": False,
                "stop_on_error": True,
            },
        )
        self._pending_exec[msg_id] = fut
        try:
            reply = await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending_exec.pop(msg_id, None)
        if reply.get("status") == "error":
            ename = reply.get("ename") or "Error"
            evalue = reply.get("evalue") or ""
            raise KernelError(f"内核执行失败: {ename}: {evalue}")
        return reply

    async def _send_comm(self, data: dict[str, Any]) -> None:
        if not self._comm_id:
            raise KernelDisconnectedError("comm 通道未打开")
        await self._send_jupyter("comm_msg", {"comm_id": self._comm_id, "data": data})

    async def _send_ping_raw(self, timeout: float = 15.0) -> dict[str, Any]:
        ping_id = uuid.uuid4().hex[:8]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_ping[ping_id] = fut
        try:
            await self._send_comm({"op": "ping", "ping_id": ping_id, "ts": time.time()})
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending_ping.pop(ping_id, None)

    async def ping(self, timeout: float = 15.0) -> dict[str, Any]:
        await self.ensure_connected()
        return await self._send_ping_raw(timeout=timeout)

    async def keepalive(self) -> bool:
        """长连上的轻量 comm 心跳保活（替代旧 bin/colab exec 子进程）。"""
        try:
            await self.ping(timeout=15.0)
            self.last_keepalive_error = None
            return True
        except Exception as exc:
            self.last_keepalive_error = str(exc)
            logger.warning("Colab 内核长连保活失败: %s", exc)
            return False

    async def submit_job(self, job_payload: dict[str, Any], inputs: list[dict[str, str]]) -> None:
        await self.ensure_connected()
        await self._send_comm({"op": "submit", "job": job_payload, "inputs": inputs})

    async def query_job(self, job_id: str, timeout: float = 15.0) -> dict[str, Any]:
        await self.ensure_connected()
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_query[job_id] = fut
        try:
            await self._send_comm({"op": "query", "job_id": job_id})
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending_query.pop(job_id, None)

    async def ack_job(self, job_id: str) -> None:
        if not self.is_connected:
            return
        try:
            await self._send_comm({"op": "ack", "job_id": job_id})
        except Exception:
            pass

    async def cancel_job(self, job_id: str) -> None:
        if not self.is_connected:
            return
        try:
            await self._send_comm({"op": "cancel", "job_id": job_id})
        except Exception:
            pass

    async def _reader_loop(self, ws: Any) -> None:
        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", errors="replace")
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                self._handle_ws_message(msg)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Colab 内核 WS 连接中断: %s", exc)
        finally:
            if self._ws is ws:
                self._connected = False
                self._ws = None
                self._comm_id = None
                self._fail_pending(KernelDisconnectedError("内核 WebSocket 连接已断开"))
                if self._on_disconnect:
                    try:
                        res = self._on_disconnect()
                        if asyncio.iscoroutine(res):
                            asyncio.create_task(res)
                    except Exception:
                        pass

    def _handle_ws_message(self, msg: dict[str, Any]) -> None:
        mtype = msg.get("msg_type") or (msg.get("header") or {}).get("msg_type")
        parent_id = (msg.get("parent_header") or {}).get("msg_id")
        content = msg.get("content") or {}

        if mtype == "execute_reply" and parent_id in self._pending_exec:
            fut = self._pending_exec[parent_id]
            if not fut.done():
                fut.set_result(content)
            return

        if mtype == "stream":
            text = str(content.get("text") or "").strip()
            if text:
                logger.debug("[kernel:%s] %s", content.get("name") or "stdout", text[:300])
            return

        if mtype == "comm_msg" and content.get("comm_id") == self._comm_id:
            data = content.get("data")
            if not isinstance(data, dict):
                return
            op = data.get("op")
            if op == "pong":
                pid = str(data.get("ping_id") or "")
                fut = self._pending_ping.get(pid)
                if fut and not fut.done():
                    fut.set_result(data)
                return
            if op == "state":
                jid = str(data.get("job_id") or "")
                fut = self._pending_query.get(jid)
                if fut and not fut.done():
                    fut.set_result(data)
                return
            if self._on_event:
                try:
                    res = self._on_event(data)
                    if asyncio.iscoroutine(res):
                        asyncio.create_task(res)
                except Exception as exc:
                    logger.exception("处理内核 comm 事件异常: %s", exc)

    def _fail_pending(self, exc: Exception) -> None:
        for mapping in (self._pending_exec, self._pending_ping, self._pending_query):
            for fut in list(mapping.values()):
                if not fut.done():
                    fut.set_exception(exc)
            mapping.clear()

    async def _close_ws_locked(self) -> None:
        self._connected = False
        self._comm_id = None
        task = self._reader_task
        self._reader_task = None
        ws = self._ws
        self._ws = None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        self._fail_pending(KernelDisconnectedError("内核连接已关闭"))

    async def close(self) -> None:
        """关闭本地 WebSocket 连接（不销毁远端内核）。"""
        async with self._connect_lock:
            await self._close_ws_locked()
