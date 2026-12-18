from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .config import AppConfig, PROJECT_ROOT

logger = logging.getLogger("colab_studio.colab")


class JobCancelledError(RuntimeError):
    """Raised when a job is cancelled by user while waiting for GPU."""


def is_big_gpu(gpu_label: Optional[str], vram_gb: Optional[float] = None) -> bool:
    """统一大卡判定（A100/H100/G4 等 >=40GB 级别卡型；A100-40GB torch 实报 39.49GB，故显存阈值 >=36GB）。"""
    if vram_gb is not None and vram_gb >= 36.0:
        return True
    hw = (gpu_label or "").upper()
    return any(tag in hw for tag in ("A100", "H100", "G4", "6000", "B200"))


@dataclass
class UsageInfo:
    balance: Optional[float] = None
    usage_rate: Optional[float] = None
    active_assignments: int = 0
    fetched_at: float = 0.0
    error: Optional[str] = None


class ColabError(RuntimeError):
    def __init__(self, message: str, output: str = ""):
        super().__init__(message)
        self.output = output


class SessionCheckError(ColabError):
    """查询 Colab 会话状态失败（网络抖动/凭证瞬断），不能等同于会话已消失。"""


class ColabClient:
    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        self.bin_colab = str(PROJECT_ROOT / "bin" / "colab")
        self.bin_adopt = str(PROJECT_ROOT / "bin" / "adopt")
        self.sessions_file = self.cfg.home_path / ".colab" / "sessions.json"
        self.active_gpu: Optional[str] = None
        self.attempting_gpu: Optional[str] = None
        self.session_adopted: bool = False
        self.last_alloc_source: str = ""
        self._usage_cache = UsageInfo()
        self._drive_token_cache: tuple[str, float] = ("", 0.0)

    def _load_endpoint_set(self, path: Path) -> set[str]:
        if not path.exists():
            return set()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return {str(x) for x in data if x}
        except Exception:
            pass
        return set()

    def _save_endpoint_set(self, path: Path, endpoints: set[str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sorted(endpoints), indent=2) + "\n", encoding="utf-8")

    def _load_owned_endpoints(self) -> set[str]:
        return self._load_endpoint_set(self.cfg.endpoints_path)

    def _save_owned_endpoints(self, endpoints: set[str]) -> None:
        self._save_endpoint_set(self.cfg.endpoints_path, endpoints)

    def record_endpoint(self, endpoint: str) -> None:
        if not endpoint:
            return
        eps = self._load_owned_endpoints()
        eps.add(endpoint)
        self._save_owned_endpoints(eps)

    def forget_endpoint(self, endpoint: str) -> None:
        if not endpoint:
            return
        eps = self._load_owned_endpoints()
        if endpoint in eps:
            eps.discard(endpoint)
            self._save_owned_endpoints(eps)

    def record_adopted_endpoint(self, endpoint: str) -> None:
        if not endpoint:
            return
        eps = self._load_endpoint_set(self.cfg.adopted_endpoints_path)
        eps.add(endpoint)
        self._save_endpoint_set(self.cfg.adopted_endpoints_path, eps)

    def forget_adopted_endpoint(self, endpoint: str) -> None:
        if not endpoint:
            return
        eps = self._load_endpoint_set(self.cfg.adopted_endpoints_path)
        if endpoint in eps:
            eps.discard(endpoint)
            self._save_endpoint_set(self.cfg.adopted_endpoints_path, eps)

    def is_current_session_adopted(self) -> bool:
        """判断当前会话是否接管自网页端（含人工 bin/adopt 后重启服务的场景）。"""
        if self.session_adopted:
            return True
        ep = self._read_session_endpoint()
        if ep and ep in self._load_endpoint_set(self.cfg.adopted_endpoints_path):
            return True
        return False

    def get_current_endpoint(self, session_name: Optional[str] = None) -> str:
        return self._read_session_endpoint(session_name)

    def cleanup_lost_session_records(self, endpoint: Optional[str] = None) -> None:
        """远端会话确认意外消失后，清理本地 endpoint 登记与内存态（不调 colab stop）。"""
        ep = endpoint or self._read_session_endpoint()
        if ep:
            self.forget_endpoint(ep)
            self.forget_adopted_endpoint(ep)
        self.active_gpu = None
        self.session_adopted = False

    def _read_session_endpoint(self, session_name: Optional[str] = None) -> str:
        name = session_name or self.cfg.colab.session_name
        if not self.sessions_file.exists():
            return ""
        try:
            data = json.loads(self.sessions_file.read_text(encoding="utf-8"))
            entry = data.get(name) if isinstance(data, dict) else None
            if isinstance(entry, dict):
                return str(entry.get("endpoint") or "")
        except Exception:
            pass
        return ""

    def _base_env(self) -> dict[str, str]:
        env = os.environ.copy()
        home = self.cfg.home_path
        gcloud_dir = str(home / ".gcloud")
        env["COLAB_STUDIO_HOME"] = str(home)
        env["CLOUDSDK_CONFIG"] = gcloud_dir
        env["GOOGLE_APPLICATION_CREDENTIALS"] = str(
            home / ".gcloud" / "application_default_credentials.json"
        )
        proxy = self.cfg.proxy
        if proxy.http:
            env["HTTP_PROXY"] = env["http_proxy"] = proxy.http
        if proxy.https:
            env["HTTPS_PROXY"] = env["https_proxy"] = proxy.https
        if proxy.all:
            env["ALL_PROXY"] = env["all_proxy"] = proxy.all
        if proxy.no_proxy:
            env["NO_PROXY"] = env["no_proxy"] = proxy.no_proxy
        return env

    async def _run(self, *args: str, timeout: Optional[float] = None) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            *args,
            cwd=str(PROJECT_ROOT),
            env=self._base_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            raise ColabError(f"命令超时: {' '.join(args[:3])}")
        output = (out_bytes or b"").decode("utf-8", errors="replace")
        return proc.returncode or 0, output

    async def check_session_state(self, session_name: Optional[str] = None) -> str:
        """三态检测远端会话状态：'alive' | 'missing' | 'unknown'。

        colab sessions 返回非零或超时均视为 'unknown'（网络/凭证抖动），绝不误判为 'missing'。
        """
        name = session_name or self.cfg.colab.session_name
        try:
            rc, out = await self._run(self.bin_colab, "sessions", timeout=60)
        except Exception as exc:
            logger.warning("colab sessions 执行异常，状态记为 unknown: %s", exc)
            return "unknown"
        if rc != 0:
            logger.warning("colab sessions 返回 %s（状态记为 unknown，不判丢失）: %s", rc, out.strip()[:200])
            return "unknown"
        if "No active sessions" in out:
            return "missing"
        for line in out.splitlines():
            m = re.match(rf"^\s*\[{re.escape(name)}\]\s+(\S+)\s+\|(.*)$", line)
            if m:
                meta = m.group(2)
                hw_m = re.search(r"Hardware:\s*([^|]+)", meta)
                sh_m = re.search(r"Shape:\s*([^|]+)", meta)
                if hw_m and name == self.cfg.colab.session_name:
                    hw = hw_m.group(1).strip()
                    sh = sh_m.group(1).strip() if sh_m else ""
                    if hw and hw.lower() != "none":
                        self.active_gpu = f"{hw}:highmem" if "HIGH" in sh.upper() else hw
                return "alive"
        if re.search(rf"\b{re.escape(name)}\b", out):
            return "alive"
        return "missing"

    async def session_exists(self, session_name: Optional[str] = None) -> bool:
        state = await self.check_session_state(session_name)
        if state == "unknown":
            raise SessionCheckError("无法确认 Colab 会话状态（colab sessions 查询失败）")
        return state == "alive"

    async def cleanup_orphan_gpu_sessions(self) -> list[str]:
        """仅清理本项目在 data/colab_endpoints.json 中记录过、且当前显示为 [?] 的孤儿 GPU 会话。

        不在本地记录中的 [?] 会话（如用户在 Colab 网页手动开启的会话）仅记 WARNING 日志，绝不误杀。
        大卡（A100/H100/G4）在开启 adopt_web_sessions 时优先保留供接管复用，不轻易销毁。
        """
        rc, out = await self._run(self.bin_colab, "sessions", timeout=60)
        if rc != 0 or "No active sessions" in out:
            return []
        owned = self._load_owned_endpoints()
        stopped: list[str] = []
        for line in out.splitlines():
            m = re.match(r"^\s*\[\?\]\s+(\S+)\s+\|(.*)$", line)
            if not m:
                continue
            endpoint, meta = m.group(1), m.group(2)
            if "Variant: GPU" not in meta and not endpoint.startswith("gpu-"):
                continue
            if endpoint not in owned:
                logger.warning("发现非本项目创建的远端 GPU 会话 %s，跳过清理", endpoint)
                continue
            hw_m = re.search(r"Hardware:\s*([^|]+)", meta)
            hw = hw_m.group(1).strip() if hw_m else endpoint
            if self.cfg.colab.adopt_web_sessions and is_big_gpu(hw):
                logger.warning("发现本项目大卡会话 %s (%s) 处于未绑定状态，保留供自动接管而非销毁", endpoint, hw)
                continue
            logger.warning("发现本项目遗留的服务端孤儿 GPU 会话 %s，正在停止释放配额", endpoint)
            rc_stop, out_stop = await self._run(self.bin_colab, "stop", "-s", endpoint, timeout=120)
            if rc_stop == 0:
                stopped.append(endpoint)
                self.forget_endpoint(endpoint)
            else:
                logger.warning("停止孤儿 GPU 会话 %s 返回 %s: %s", endpoint, rc_stop, out_stop.strip()[:200])
        if stopped:
            self._usage_cache.fetched_at = 0.0
        return stopped

    async def usage(self, force: bool = False) -> UsageInfo:
        now = time.time()
        if not force and self._usage_cache.fetched_at and (now - self._usage_cache.fetched_at) < 30:
            return self._usage_cache
        try:
            rc, out = await self._run(self.bin_colab, "usage", timeout=45)
            if rc != 0:
                self._usage_cache = UsageInfo(fetched_at=now, error=out.strip()[:200])
                return self._usage_cache
            bal_m = re.search(r"Current balance:\s*([0-9.]+)", out)
            rate_m = re.search(r"Usage rate:\s*([0-9.]+)", out)
            act_m = re.search(r"Active assignments:\s*(\d+)", out)
            self._usage_cache = UsageInfo(
                balance=float(bal_m.group(1)) if bal_m else None,
                usage_rate=float(rate_m.group(1)) if rate_m else None,
                active_assignments=int(act_m.group(1)) if act_m else 0,
                fetched_at=now,
                error=None,
            )
        except Exception as exc:
            self._usage_cache = UsageInfo(fetched_at=now, error=str(exc))
        return self._usage_cache

    async def get_drive_token(self) -> str:
        cached_tok, fetched_at = self._drive_token_cache
        if cached_tok and (time.time() - fetched_at) < 900:
            return cached_tok
        try:
            rc, out = await self._run(
                "gcloud", "auth", "application-default", "print-access-token", timeout=30
            )
            if rc == 0:
                tok = out.strip().splitlines()[-1].strip()
                if tok:
                    self._drive_token_cache = (tok, time.time())
                return tok
        except Exception as exc:
            logger.warning("获取 ADC token 失败: %s", exc)
        return ""

    def get_drive_quota_project(self) -> str:
        if self.cfg.colab.drive_quota_project:
            return self.cfg.colab.drive_quota_project
        adc_path = self.cfg.home_path / ".gcloud" / "application_default_credentials.json"
        if adc_path.exists():
            try:
                data = json.loads(adc_path.read_text(encoding="utf-8"))
                return str(data.get("quota_project_id") or "")
            except Exception:
                return ""
        return ""

    @staticmethod
    def _parse_gpu_spec(spec: str) -> tuple[str, bool]:
        raw = spec.strip()
        if ":" in raw:
            gpu, suffix = raw.split(":", 1)
            return gpu.strip(), suffix.strip().lower() in ("highmem", "high-mem", "high_mem")
        return raw, False

    @staticmethod
    def _gpu_rank(hardware: str, shape: str) -> int:
        hw = hardware.upper()
        high = "HIGH" in shape.upper()
        if "H100" in hw:
            return 100
        if "G4" in hw or "6000" in hw:
            return 90
        if "A100" in hw:
            return 85 if high else 80
        if "L4" in hw:
            return 50
        if "T4" in hw:
            return 20
        return 10

    async def adopt_best_web_gpu_session(
        self,
        on_progress: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> Optional[str]:
        """扫描服务端 [?] GPU 会话，按大卡优先接管最强的那台为当前项目会话。"""
        rc, out = await self._run(self.bin_colab, "sessions", timeout=60)
        if rc != 0 or "No active sessions" in out:
            return None
        candidates: list[tuple[int, str, str, str]] = []
        for line in out.splitlines():
            m = re.match(r"^\s*\[\?\]\s+(\S+)\s+\|(.*)$", line)
            if not m:
                continue
            endpoint, meta = m.group(1), m.group(2)
            if "Variant: GPU" not in meta and not endpoint.startswith("gpu-"):
                continue
            hw_m = re.search(r"Hardware:\s*([^|]+)", meta)
            sh_m = re.search(r"Shape:\s*([^|]+)", meta)
            hw = hw_m.group(1).strip() if hw_m else "GPU"
            sh = sh_m.group(1).strip() if sh_m else "Standard"
            candidates.append((self._gpu_rank(hw, sh), endpoint, hw, sh))
        if not candidates:
            return None
        candidates.sort(key=lambda x: x[0], reverse=True)
        _, endpoint, hw, sh = candidates[0]
        name = self.cfg.colab.session_name
        logger.info("检测到网页端 GPU 会话 %s (%s %s)，尝试接管为 %s", endpoint, hw, sh, name)
        if on_progress:
            on_progress(
                {
                    "stage": "gpu",
                    "detail": f"检测到网页 {hw}，正在接管",
                    "web_gpu_detected": hw,
                    "cli_gpu_unavailable": False,
                }
            )
        rc_a, out_a = await self._run(self.bin_adopt, endpoint, "-s", name, timeout=60)
        if rc_a != 0:
            logger.warning("接管会话 %s 失败 (rc=%s): %s", endpoint, rc_a, out_a.strip()[:200])
            return None
        self.record_endpoint(endpoint)
        self.record_adopted_endpoint(endpoint)
        label = f"{hw}:highmem" if "HIGH" in sh.upper() else hw
        self.active_gpu = label
        self.session_adopted = True
        logger.info("已接管网页端 GPU 会话 %s -> %s (%s)", endpoint, name, label)
        return label

    async def start_session(
        self,
        on_progress: Optional[Callable[[dict[str, Any]], None]] = None,
        cancel_event: Optional[asyncio.Event] = None,
        attempt_round: int = 1,
        max_rounds: int = 1,
        grabber: Optional[Any] = None,
    ) -> str:
        name = self.cfg.colab.session_name
        gpu_list = self.cfg.colab.effective_gpu_preference
        # 开机前先清理本项目遗留的服务端孤儿 GPU 会话
        await self.cleanup_orphan_gpu_sessions()

        allocated_gpu: Optional[str] = None
        adopted_flag = False
        last_rc, last_out = 1, ""

        try:
            if cancel_event and cancel_event.is_set():
                raise JobCancelledError("用户已取消")

            # 开机前优先检查本项目同名会话（[imgen]）是否仍在线且带 GPU，在线直接复用，绝不下发抢卡
            existing_state = await self.check_session_state(name)
            if existing_state == "alive" and self.active_gpu:
                allocated_gpu = self.active_gpu
                adopted_flag = self.is_current_session_adopted()
                self.session_adopted = adopted_flag
                self.last_alloc_source = "复用已有会话"
                last_rc, last_out = 0, f"reused {allocated_gpu}"
                logger.info(
                    "检测到本项目同名会话 %s (%s) 仍在线，直接复用（跳过网页接管与扩展抢卡）",
                    name,
                    allocated_gpu,
                )
                if on_progress:
                    on_progress(
                        {
                            "stage": "gpu",
                            "detail": f"检测到已有 {allocated_gpu} 会话仍在线，直接复用",
                            "attempt_gpu": allocated_gpu,
                            "attempt_round": attempt_round,
                            "max_rounds": max_rounds,
                        }
                    )

            if not allocated_gpu and self.cfg.colab.adopt_web_sessions:
                self.attempting_gpu = "检测 Colab 网页会话"
                if on_progress:
                    on_progress(
                        {
                            "stage": "gpu",
                            "detail": "正在检测 Colab 网页会话...",
                            "attempt_gpu": "检测网页会话",
                            "attempt_round": attempt_round,
                            "max_rounds": max_rounds,
                        }
                    )
                adopted = await self.adopt_best_web_gpu_session(on_progress=on_progress)
                if adopted:
                    allocated_gpu = adopted
                    adopted_flag = True
                    self.last_alloc_source = "网页接管"
                    last_rc, last_out = 0, f"adopted {adopted}"

            if not allocated_gpu and grabber is not None and grabber.is_online():
                self.attempting_gpu = "扩展抢卡"
                grabbed = await grabber.grab_and_adopt(
                    self,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                )
                if grabbed:
                    allocated_gpu = grabbed
                    adopted_flag = True
                    self.last_alloc_source = "扩展抢卡"
                    last_rc, last_out = 0, f"grabbed+adopted {grabbed}"

            if not allocated_gpu:
                for spec in gpu_list:
                    if cancel_event and cancel_event.is_set():
                        raise JobCancelledError("用户已取消")
                    self.attempting_gpu = spec
                    if on_progress:
                        on_progress(
                            {
                                "stage": "gpu",
                                "detail": f"尝试申请 {spec}（第 {attempt_round}/{max_rounds} 轮）",
                                "attempt_gpu": spec,
                                "attempt_round": attempt_round,
                                "max_rounds": max_rounds,
                            }
                        )
                    gpu, high_mem = self._parse_gpu_spec(spec)
                    new_cmd = [self.bin_colab, "new", "--gpu", gpu]
                    if high_mem:
                        new_cmd.append("--high-mem")
                    new_cmd.extend(["-s", name])
                    logger.info("尝试申请 Colab GPU=%s (会话 %s)", spec, name)
                    rc, out = await self._run(*new_cmd, timeout=300)
                    if rc != 0 and (
                        "precondition failed" in out.lower()
                        or "allocation refused" in out.lower()
                        or "too many active sessions" in out.lower()
                    ):
                        logger.warning("申请 GPU=%s 触发配额/会话数拒绝，清理本项目孤儿会话后重试一次", spec)
                        cleaned = await self.cleanup_orphan_gpu_sessions()
                        if cleaned:
                            rc, out = await self._run(*new_cmd, timeout=300)
                    if rc == 0:
                        allocated_gpu = spec
                        self.last_alloc_source = "CLI 申请"
                        last_rc, last_out = rc, out
                        break
                    last_rc, last_out = rc, out
                    logger.warning("申请 GPU=%s 失败 (rc=%s)，继续尝试下一候选卡型", spec, rc)
                    if on_progress:
                        on_progress(
                            {
                                "stage": "gpu",
                                "cli_gpu_unavailable": True,
                                "attempt_gpu": spec,
                                "attempt_round": attempt_round,
                                "max_rounds": max_rounds,
                                "detail": f"CLI 暂时申请不到 {spec}，可在 Colab 网页申请 H100，开好后自动接管",
                            }
                        )

            if not allocated_gpu:
                raise ColabError(
                    f"创建 Colab 会话失败（已轮换尝试 {'/'.join(gpu_list)}，rc={last_rc}）",
                    last_out,
                )

            self.active_gpu = allocated_gpu
            ep = self._read_session_endpoint(name)
            if ep:
                self.record_endpoint(ep)
                if not adopted_flag:
                    self.forget_adopted_endpoint(ep)
            self.session_adopted = adopted_flag
            logger.info("Colab 会话 %s 已就绪，实际分配 GPU=%s (endpoint=%s, adopted=%s)", name, allocated_gpu, ep or "-", adopted_flag)
            out = last_out

            pkgs = self.cfg.colab.pip_packages
            if pkgs:
                self.attempting_gpu = f"{allocated_gpu} (安装依赖)"
                if on_progress:
                    on_progress(
                        {
                            "stage": "env",
                            "detail": "正在安装 Colab 运行依赖...",
                            "cli_gpu_unavailable": False,
                        }
                    )
                # 用 colab exec 而非 colab install 安装依赖：
                # colab_cli 的 install (automation.py) 不传也不保存 kernel_id，每次都会泄漏一个孤儿内核；
                # 改用 colab exec 会初始化并持久化唯一 s.kernel_id，供后续 worker 复用。
                install_code = (
                    "import subprocess, sys\n"
                    "print('[imgen] installing deps...', flush=True)\n"
                    f"subprocess.check_call([sys.executable, '-m', 'pip', 'install', '-q', *{pkgs!r}])\n"
                    "print('[imgen] deps installed', flush=True)\n"
                )
                rc2, out2 = 1, ""
                with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
                    tf.write(install_code)
                    tmp_script = tf.name
                try:
                    for attempt in range(2):
                        rc2, out2 = await self._run(
                            self.bin_colab,
                            "exec",
                            "-s",
                            name,
                            "-f",
                            tmp_script,
                            "--timeout",
                            "300",
                            timeout=600,
                        )
                        if rc2 == 0:
                            break
                        if attempt == 0 and "Connection was lost" in out2:
                            logger.warning("安装 Colab 依赖遇连接中断，重试一次")
                            await asyncio.sleep(3)
                            continue
                        break
                finally:
                    Path(tmp_script).unlink(missing_ok=True)
                if rc2 != 0:
                    if is_big_gpu(allocated_gpu) or adopted_flag:
                        logger.warning(
                            "大卡/接管会话 %s (%s) 安装依赖失败 (rc=%s)，保留会话不自动停机以便重试复用",
                            name,
                            allocated_gpu,
                            rc2,
                        )
                    else:
                        await self.stop_session()
                    raise ColabError(f"安装 Colab 依赖失败 (rc={rc2})", out2)
                out = f"{out}\n{out2}"
            self._usage_cache.fetched_at = 0.0
            return out
        finally:
            self.attempting_gpu = None

    async def stop_session(self) -> str:
        name = self.cfg.colab.session_name
        ep = self._read_session_endpoint(name)
        rc, out = await self._run(self.bin_colab, "stop", "-s", name, timeout=120)
        self._usage_cache.fetched_at = 0.0
        self.active_gpu = None
        self.session_adopted = False
        if ep:
            self.forget_endpoint(ep)
            self.forget_adopted_endpoint(ep)
        if rc != 0 and "not found" not in out.lower() and "no active" not in out.lower():
            raise ColabError(f"停止 Colab 会话失败 (rc={rc})", out)
        return out
