from __future__ import annotations

import asyncio
import base64
import io
import json
import time
import zipfile
from pathlib import Path

import bcrypt
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.colab import (
    ColabClient,
    ColabError,
    UsageInfo,
)
from backend.config import (
    AppConfig,
    AuthConfig,
    ColabConfig,
    ModelPreset,
    ServerConfig,
    UserConfig,
)
from backend.main import create_app as _raw_create_app


class FakeKernelClient:
    """模拟进程内 Colab Jupyter 内核长连 + Comm 双向通信。"""

    def __init__(self, colab_mirror: "FakeColabClient | None" = None):
        self._colab_mirror = colab_mirror
        self._on_event = None
        self._on_disconnect = None
        self.connected = False
        self.connect_calls = 0
        self.submitted_jobs: list[dict] = []
        self.submitted_inputs: list[list[dict]] = []
        self.acked_jobs: list[str] = []
        self.cancelled_jobs: list[str] = []
        self.last_job_payload: dict | None = None
        self.last_keepalive_error: str | None = None
        self.keepalive_results: list[bool] = []

        # 可编排测试钩子
        self.fail_job_ids: dict[str, str] = {}
        self.hold_release_flag: dict[str, bool] | None = None
        self.hold_job_ids: set[str] = set()
        self.query_states: dict[str, dict] = {}
        self.auto_complete: bool = True

    @property
    def is_connected(self) -> bool:
        return self.connected

    def set_handlers(self, on_event=None, on_disconnect=None) -> None:
        self._on_event = on_event
        self._on_disconnect = on_disconnect

    async def ensure_connected(self, force_refresh: bool = False) -> None:
        self.connect_calls += 1
        self.connected = True

    async def close(self) -> None:
        self.connected = False

    async def keepalive(self) -> bool:
        if self.keepalive_results:
            ok = self.keepalive_results.pop(0)
            self.last_keepalive_error = None if ok else "colab exec 连接中断"
            return ok
        self.last_keepalive_error = None
        return True

    def _build_result(self, payload: dict) -> dict:
        count = int(payload.get("count") or 1)
        seed = int(payload.get("seed") or 0)
        items = []
        for i in range(count):
            buf = io.BytesIO()
            Image.new("RGB", (64, 96), color=(120 + i * 20, 80, 160)).save(buf, format="PNG")
            items.append(
                {
                    "filename": f"{i:02d}_{seed + i}.png",
                    "seed": seed + i,
                    "width": int(payload.get("width") or 64),
                    "height": int(payload.get("height") or 96),
                    "elapsed_sec": 1.23,
                    "b64": base64.b64encode(buf.getvalue()).decode("ascii"),
                }
            )
        return {
            "op": "result",
            "job_id": payload["job_id"],
            "effective_prompt": f"{payload.get('prompt_prefix', '')}{payload['prompt']}",
            "load_mode": "hot",
            "pull_s": 0.0,
            "load_s": 0.0,
            "switch_s": 0.0,
            "source": "cached",
            "images": items,
        }

    async def submit_job(self, job_payload: dict, inputs: list[dict]) -> None:
        self.last_job_payload = job_payload
        self.submitted_jobs.append(job_payload)
        self.submitted_inputs.append(inputs)
        if self._colab_mirror is not None:
            self._colab_mirror.last_job_payload = job_payload
            for item in inputs:
                raw = base64.b64decode(item["b64"])
                with Image.open(io.BytesIO(raw)) as im:
                    self._colab_mirror.uploaded_files.append((f"/content/{item['name']}", im.size))

        if not self.auto_complete:
            return

        jid = job_payload["job_id"]

        async def _simulate() -> None:
            if self._on_event:
                await self._on_event(
                    {
                        "op": "progress",
                        "job_id": jid,
                        "stage": "generate",
                        "detail": "第 1/1 张 · 第 1/8 步",
                        "i": 1,
                        "n": int(job_payload.get("count") or 1),
                        "step": 1,
                        "steps": int(job_payload.get("steps") or 8),
                        "pct": 12,
                    }
                )
            if jid in self.hold_job_ids and self.hold_release_flag is not None:
                while not self.hold_release_flag.get("go"):
                    await asyncio.sleep(0.02)
            if jid in self.fail_job_ids:
                if self._on_event:
                    await self._on_event(
                        {
                            "op": "error",
                            "job_id": jid,
                            "stage": "generate",
                            "error": self.fail_job_ids[jid],
                        }
                    )
                return
            if self._on_event:
                await self._on_event(self._build_result(job_payload))

        asyncio.create_task(_simulate())

    async def query_job(self, job_id: str, timeout: float = 15.0) -> dict:
        return dict(self.query_states.get(job_id) or {"status": "unknown"})

    async def ack_job(self, job_id: str) -> None:
        self.acked_jobs.append(job_id)

    async def cancel_job(self, job_id: str) -> None:
        self.cancelled_jobs.append(job_id)

    def trigger_disconnect(self) -> None:
        self.connected = False
        if self._on_disconnect:
            self._on_disconnect()


def create_app(cfg=None, colab_client=None, kernel_client=None):
    if kernel_client is None and isinstance(colab_client, FakeColabClient):
        kernel_client = FakeKernelClient(colab_mirror=colab_client)
    return _raw_create_app(cfg=cfg, colab_client=colab_client, kernel_client=kernel_client)


class FakeColabClient:
    def __init__(self):
        self.running = False
        self.active_gpu: str | None = None
        self.start_calls = 0
        self.stop_calls = 0
        self.adopted = False
        self.attempting_gpu: str | None = None
        self.uploaded_files: list[tuple[str, tuple[int, int] | None]] = []
        self.start_side_effects: list[Exception | str] = []
        self.last_job_payload: dict | None = None

    def is_current_session_adopted(self) -> bool:
        return self.adopted

    async def session_exists(self, session_name=None) -> bool:
        return self.running

    async def usage(self, force: bool = False) -> UsageInfo:
        return UsageInfo(
            balance=1234.5,
            usage_rate=2.0 if self.running else 0.0,
            active_assignments=1 if self.running else 0,
            fetched_at=time.time(),
        )

    async def get_drive_token(self) -> str:
        return ""

    def get_drive_quota_project(self) -> str:
        return ""

    async def start_session(self, on_progress=None, cancel_event=None, attempt_round=1, max_rounds=1) -> str:
        self.start_calls += 1
        if self.start_side_effects:
            eff = self.start_side_effects.pop(0)
            if isinstance(eff, Exception):
                raise eff
        self.running = True
        self.active_gpu = "A100"
        return "started"

    async def stop_session(self) -> str:
        self.stop_calls += 1
        self.running = False
        self.active_gpu = None
        return "stopped"


def _make_config(tmp_path: Path, password: str = "test-secret-pw") -> AppConfig:
    pw_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    cfg = AppConfig(
        server=ServerConfig(
            host="127.0.0.1",
            port=3018,
            data_dir=str(tmp_path / "data"),
            session_secret="unit-test-secret-key",
        ),
        auth=AuthConfig(
            users=[UserConfig(username="admin", password=pw_hash, role="admin")],
            cookie_max_age_days=7,
        ),
        colab=ColabConfig(session_name="imgen-test", gpu="L4", idle_timeout_minutes=30),
        models={
            "realvis": ModelPreset(
                name="RealVisXL V5.0 fp16",
                family="sdxl",
                hf_repo="SG161222/RealVisXL_V5.0",
                filename="realvisxl_v5_fp16.safetensors",
                sampler="dpmpp_sde_karras",
                steps=30,
                cfg=5.0,
                clip_skip=1,
                prompt_prefix="",
                negative_prompt="low quality, child, teen",
            ),
            "ponyrealism": ModelPreset(
                name="Pony Realism v2.2",
                family="pony",
                civitai_version_id=914390,
                filename="pony_realism_v22.safetensors",
                sampler="dpmpp_2m_sde_karras",
                steps=30,
                cfg=6.5,
                clip_skip=2,
                prompt_prefix="score_9, score_8_up, score_7_up, ",
                negative_prompt="score_4, score_5, score_6, child, teen",
            ),
            "qwen21": ModelPreset(
                name="Qwen-Image-2.1 Uncensored (FP8)",
                family="qwen21",
                qwen_variant="chatrlabs_fp8",
                base_hf_repo="Qwen/Qwen-Image-2.1-Turbo",
                transformer_hf_repo="chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized",
                transformer_subfolder="qwen-image-2.1-step90000-FP8-torchao",
                lora_hf_repo="chatrlabs/Qwen-Image-2.1-Uncensored-Omni-LoRA-v0.1",
                lora_weight_name="chatrlabs-omni-turbo-8step-fp32.safetensors",
                supports_edit=True,
                sampler="flowmatch_turbo",
                steps=8,
                cfg=1.0,
                clip_skip=1,
                prompt_prefix="",
                negative_prompt="",
            ),
        },
    )
    cfg.data_path.mkdir(parents=True, exist_ok=True)
    cfg.images_path.mkdir(parents=True, exist_ok=True)
    cfg.thumbs_path.mkdir(parents=True, exist_ok=True)
    return cfg


def test_full_api_lifecycle(tmp_path: Path):
    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        # 1. Health & auth guard
        assert client.get("/health").json() == {"ok": True}
        assert client.get("/api/auth/me").json() == {"authenticated": False, "username": None, "role": None}
        assert client.get("/api/models").status_code == 401

        # 2. Login fail & success
        assert client.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code == 401
        r = client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"})
        assert r.status_code == 200
        assert client.get("/api/auth/me").json() == {"authenticated": True, "username": "admin", "role": "admin"}

        # 3. Models list
        models = client.get("/api/models").json()
        assert len(models) == 3
        assert {m["key"] for m in models} == {"realvis", "ponyrealism", "qwen21"}

        # 4. Submit Pony job -> auto-starts Colab -> generates 2 images -> pulls back -> thumbnails
        job_resp = client.post(
            "/api/jobs",
            json={
                "model_key": "ponyrealism",
                "prompt": "photo of a 30 year old female in studio light",
                "count": 2,
                "aspect": "portrait",
                "seed": 42,
            },
        )
        assert job_resp.status_code == 200
        job_id = job_resp.json()["id"]
        assert job_resp.json()["effective_prompt"].startswith("score_9, score_8_up, score_7_up, ")

        # Wait for worker to finish
        deadline = time.time() + 5
        status = "queued"
        while time.time() < deadline:
            j = client.get(f"/api/jobs/{job_id}").json()
            status = j["status"]
            if status in ("done", "failed"):
                break
            time.sleep(0.05)
        assert status == "done"
        assert fake_colab.start_calls == 1
        assert len(app.state.manager.kernel.submitted_jobs) == 1

        # 5. Gallery & image files
        gallery = client.get("/api/images").json()
        assert gallery["total"] == 2
        img0 = gallery["items"][0]
        assert img0["width"] == 832 and img0["height"] == 1216
        assert client.get(f"/api/images/{img0['id']}/file").status_code == 200
        thumb_resp = client.get(f"/api/images/{img0['id']}/thumb")
        assert thumb_resp.status_code == 200
        assert thumb_resp.headers["content-type"] == "image/webp"

        # 6. Delete image removes DB row and files
        assert client.delete(f"/api/images/{img0['id']}").status_code == 200
        assert client.get("/api/images").json()["total"] == 1
        assert not (cfg.images_path / img0["file_path"]).exists()
        assert not (cfg.thumbs_path / img0["thumb_path"]).exists()

        # 7. Instance status & manual stop
        inst = client.get("/api/instance").json()
        assert inst["state"] == "idle"
        assert inst["balance"] == 1234.5
        stopped = client.post("/api/instance/stop").json()
        assert stopped["state"] == "stopped"
        assert fake_colab.stop_calls == 1

        # 8. Logout
        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/auth/me").json() == {"authenticated": False, "username": None, "role": None}


def test_pony_prefix_dedup_and_idle_autostop(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.colab.idle_timeout_minutes = 0
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        r = client.post(
            "/api/jobs",
            json={
                "model_key": "ponyrealism",
                "prompt": "score_9, score_8_up, score_7_up, portrait of a woman",
                "count": 1,
                "aspect": "square",
            },
        )
        assert r.status_code == 200
        # 不重复叠加 score_9
        assert r.json()["effective_prompt"].count("score_9") == 1
        job_id = r.json()["id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            if client.get(f"/api/jobs/{job_id}").json()["status"] == "done":
                break
            time.sleep(0.05)

        # 手动触发空闲超时检查（模拟已超时）
        mgr = app.state.manager
        mgr.last_activity_at = time.time() - 3600
        asyncio.run(mgr.stop_instance())
        assert mgr.state == "stopped"
        assert fake_colab.stop_calls == 1


def test_kernel_comm_pipeline_and_single_failure_isolation(tmp_path: Path):
    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        mgr = app.state.manager
        for idx, jid in enumerate(("p1", "p2", "p3")):
            mgr.db.create_job(
                {
                    "id": jid,
                    "status": "queued",
                    "job_type": "txt2img",
                    "model_key": "qwen21",
                    "model_name": "Qwen-Image-2.1 Uncensored (FP8)",
                    "prompt": f"pipeline prompt {idx}",
                    "effective_prompt": f"pipeline prompt {idx}",
                    "negative_prompt": "",
                    "width": 1024,
                    "height": 1024,
                    "count": 1,
                    "seed": 100 + idx,
                    "steps": 8,
                    "cfg": 1.0,
                    "sampler": "flowmatch_turbo",
                    "clip_skip": 1,
                    "created_at": f"2026-12-16T11:00:0{idx}Z",
                }
            )
        fake_kernel.fail_job_ids["p2"] = "OOM on p2"
        mgr._wake_event.set()

        r1 = _wait_job(client, "p1")
        r2 = _wait_job(client, "p2")
        r3 = _wait_job(client, "p3")

        assert r1["status"] == "done"
        assert r2["status"] == "failed" and "OOM on p2" in (r2["error"] or "")
        assert r3["status"] == "done"
        # 单任务失败隔离：其余两个任务入库、全部 ack、不停止大卡会话
        assert set(fake_kernel.acked_jobs) == {"p1", "p2", "p3"}
        assert fake_colab.stop_calls == 0
        assert client.get("/api/images").json()["total"] == 2


def test_kernel_comm_disconnect_reconnect_and_query_resume(tmp_path: Path):
    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    fake_kernel.auto_complete = False  # 手动控制事件与断线
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        j1 = client.post(
            "/api/jobs",
            json={"model_key": "qwen21", "prompt": "disconnect resume 1", "count": 1, "aspect": "square", "seed": 1},
        ).json()
        j2 = client.post(
            "/api/jobs",
            json={"model_key": "qwen21", "prompt": "disconnect resume 2", "count": 1, "aspect": "square", "seed": 2},
        ).json()

        # 等待两个任务都经 comm 推送进内核
        dl = time.time() + 5.0
        while time.time() < dl and len(fake_kernel.submitted_jobs) < 2:
            time.sleep(0.02)
        assert len(fake_kernel.submitted_jobs) == 2

        # 构造内核缓存态：j1 在断线期间已完成并缓存结果；j2 仍在 running
        fake_kernel.query_states[j1["id"]] = {
            "status": "done",
            "result": fake_kernel._build_result(fake_kernel.submitted_jobs[0]),
        }
        fake_kernel.query_states[j2["id"]] = {"status": "running"}

        # 触发断线 -> 服务端自动重连并 query 续收 j1，j2 继续等事件
        client.portal.call(fake_kernel.trigger_disconnect)
        r1 = _wait_job(client, j1["id"])
        assert r1["status"] == "done"

        # 随后 j2 完成推送 result
        res2 = fake_kernel._build_result(fake_kernel.submitted_jobs[1])
        client.portal.call(fake_kernel._on_event, res2)
        r2 = _wait_job(client, j2["id"])
        assert r2["status"] == "done"

        # 绝不重复 submit_job
        assert len(fake_kernel.submitted_jobs) == 2
        assert client.get("/api/images").json()["total"] == 2


def test_colab_client_start_session_uses_exec_not_install(tmp_path: Path):
    cfg = _make_config(tmp_path)
    client = ColabClient(cfg)
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args, timeout=None):
        calls.append(args)
        if args[1] == "sessions":
            return 0, "[colab] No active sessions found on server.\n"
        return 0, "ok"

    client._run = fake_run  # type: ignore[method-assign]
    asyncio.run(client.start_session())
    assert [c[1] for c in calls] == ["sessions", "sessions", "sessions", "new", "exec"]
    assert all(c[1] != "install" for c in calls)


def test_colab_client_cleanup_orphan_gpu_sessions(tmp_path: Path):
    cfg = _make_config(tmp_path)
    client = ColabClient(cfg)
    # 仅登记本项目开过的 endpoint；未登记的 [?] 会话（用户网页手动开的）绝不能误杀
    client.record_endpoint("gpu-l4-s-ut-orphan-owned")
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args, timeout=None):
        calls.append(args)
        if args[1] == "sessions":
            return (
                0,
                "[imgen] gpu-l4-s-ut-keep | Hardware: L4 | Shape: Standard | Variant: GPU\n"
                "[?] gpu-l4-s-ut-orphan-owned | Hardware: L4 | Shape: Standard | Variant: GPU\n"
                "[?] gpu-l4-s-ut-user-manual | Hardware: H100 | Shape: Standard | Variant: GPU\n"
                "[?] m-s-cpu-orphan2 | Hardware: None | Shape: Standard | Variant: CPU\n",
            )
        return 0, "[colab] Session terminated.\n"

    client._run = fake_run  # type: ignore[method-assign]
    stopped = asyncio.run(client.cleanup_orphan_gpu_sessions())
    assert stopped == ["gpu-l4-s-ut-orphan-owned"]
    assert any(c[1] == "stop" and c[2] == "-s" and c[3] == "gpu-l4-s-ut-orphan-owned" for c in calls)
    assert not any("gpu-l4-s-ut-user-manual" in c for c in calls)
    assert not any("m-s-cpu-orphan2" in c for c in calls)
    assert "gpu-l4-s-ut-orphan-owned" not in client._load_owned_endpoints()


def test_start_session_cleans_orphan_on_precondition_failed(tmp_path: Path):
    cfg = _make_config(tmp_path)
    client = ColabClient(cfg)
    client.record_endpoint("gpu-l4-s-ut-stale99")
    calls: list[tuple[str, ...]] = []
    new_attempt = 0

    async def fake_run(*args, timeout=None):
        nonlocal new_attempt
        calls.append(args)
        cmd = args[1]
        if cmd == "sessions":
            if new_attempt == 0:
                return 0, "[colab] No active sessions found on server.\n"
            return 0, "[?] gpu-l4-s-ut-stale99 | Hardware: L4 | Shape: Standard | Variant: GPU\n"
        if cmd == "new":
            new_attempt += 1
            if new_attempt == 1:
                return 1, "[colab] Allocation refused (precondition failed). too many active sessions"
            return 0, "[colab] Session READY.\n"
        return 0, "ok"

    client._run = fake_run  # type: ignore[method-assign]
    asyncio.run(client.start_session())
    assert new_attempt == 2
    assert any(c[1] == "stop" and c[3] == "gpu-l4-s-ut-stale99" for c in calls)


def test_start_session_rotates_gpu_preference_and_tracks_endpoint(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.colab.gpu_preference = ["H100", "A100", "G4", "L4"]
    client = ColabClient(cfg)
    client.sessions_file = tmp_path / "sessions.json"
    tried_gpus: list[str] = []

    async def fake_run(*args, timeout=None):
        cmd = args[1]
        if cmd == "sessions":
            return 0, "[colab] No active sessions found on server.\n"
        if cmd == "new":
            gpu = args[args.index("--gpu") + 1]
            tried_gpus.append(gpu)
            if gpu == "H100":
                return 1, "[colab] Backend returned HTTP 503 while allocating H100."
            # 模拟 colab new 写入 sessions.json
            client.sessions_file.write_text(
                json.dumps({cfg.colab.session_name: {"endpoint": "gpu-a100-s-test123"}}),
                encoding="utf-8",
            )
            return 0, "[colab] Session READY.\n"
        return 0, "ok"

    client._run = fake_run  # type: ignore[method-assign]
    asyncio.run(client.start_session())
    assert tried_gpus == ["H100", "A100"]
    assert client.active_gpu == "A100"
    assert "gpu-a100-s-test123" in client._load_owned_endpoints()

    asyncio.run(client.stop_session())
    assert client.active_gpu is None
    assert "gpu-a100-s-test123" not in client._load_owned_endpoints()


def test_job_payload_passes_hf_token_explicitly(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.huggingface.token = "hf_test_explicit_token"
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        r = client.post(
            "/api/jobs",
            json={"model_key": "realvis", "prompt": "check hf token", "count": 1, "aspect": "portrait"},
        )
        job_id = r.json()["id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            if client.get(f"/api/jobs/{job_id}").json()["status"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert fake_colab.last_job_payload is not None
        assert fake_colab.last_job_payload["hf_token"] == "hf_test_explicit_token"


def test_start_session_supports_highmem_gpu_preference(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.colab.gpu_preference = ["A100:highmem", "L4"]
    client = ColabClient(cfg)
    client.sessions_file = tmp_path / "sessions.json"
    new_calls: list[tuple[str, ...]] = []

    async def fake_run(*args, timeout=None):
        if args[1] == "sessions":
            return 0, "[colab] No active sessions found on server.\n"
        if args[1] == "new":
            new_calls.append(args)
            return 0, "[colab] Session READY.\n"
        return 0, "ok"

    client._run = fake_run  # type: ignore[method-assign]
    asyncio.run(client.start_session())
    assert len(new_calls) == 1
    assert "--gpu" in new_calls[0] and "A100" in new_calls[0]
    assert "--high-mem" in new_calls[0]
    assert client.active_gpu == "A100:highmem"


def test_start_session_adopts_web_gpu_session_big_card_first(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.colab.adopt_web_sessions = True
    cfg.colab.gpu_preference = ["H100", "A100:highmem", "L4"]
    client = ColabClient(cfg)
    client.sessions_file = tmp_path / "sessions.json"
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args, timeout=None):
        calls.append(args)
        if args[0] == client.bin_colab and args[1] == "sessions":
            return (
                0,
                "[?] gpu-l4-s-web1 | Hardware: L4 | Shape: Standard | Variant: GPU\n"
                "[?] gpu-a100-hm-web2 | Hardware: A100 | Shape: High-RAM | Variant: GPU\n",
            )
        if args[0] == client.bin_adopt:
            return 0, "adopted gpu-a100-hm-web2 as imgen-test: A100 HIGH_MEM\n"
        return 0, "ok"

    client._run = fake_run  # type: ignore[method-assign]
    asyncio.run(client.start_session())
    adopt_calls = [c for c in calls if c[0] == client.bin_adopt]
    assert len(adopt_calls) == 1
    assert adopt_calls[0][1] == "gpu-a100-hm-web2"
    assert not any(c[0] == client.bin_colab and c[1] == "new" for c in calls)
    assert client.active_gpu == "A100:highmem"
    assert "gpu-a100-hm-web2" in client._load_owned_endpoints()
    assert client.is_current_session_adopted() is True

    # 模拟服务重启后的新 ColabClient 实例，仅凭 sessions.json + adopted_endpoints.json 仍识别为接管会话
    client.sessions_file.write_text(
        json.dumps({cfg.colab.session_name: {"endpoint": "gpu-a100-hm-web2"}}),
        encoding="utf-8",
    )
    client2 = ColabClient(cfg)
    client2.sessions_file = client.sessions_file
    assert client2.is_current_session_adopted() is True


def test_job_payload_disables_orphan_kernel_reclaim_on_adopted_session(tmp_path: Path):
    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200

        # 1. 本项目 new 的会话允许清理孤儿内核
        fake_colab.adopted = False
        r1 = client.post(
            "/api/jobs",
            json={"model_key": "realvis", "prompt": "owned session", "count": 1, "aspect": "portrait"},
        )
        j1 = r1.json()["id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            if client.get(f"/api/jobs/{j1}").json()["status"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert fake_colab.last_job_payload is not None
        assert fake_colab.last_job_payload["reclaim_orphan_kernels"] is True

        # 2. 接管自网页端的会话禁止清理远端其他内核
        fake_colab.adopted = True
        r2 = client.post(
            "/api/jobs",
            json={"model_key": "realvis", "prompt": "adopted session", "count": 1, "aspect": "portrait"},
        )
        j2 = r2.json()["id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            if client.get(f"/api/jobs/{j2}").json()["status"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert fake_colab.last_job_payload is not None
        assert fake_colab.last_job_payload["reclaim_orphan_kernels"] is False


def test_startup_retries_with_backoff_and_succeeds(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.colab.start_max_retries = 3
    cfg.colab.start_retry_max_seconds = 30
    cfg.colab.start_retry_base_delay_seconds = 0.05
    fake_colab = FakeColabClient()
    fake_colab.start_side_effects = [
        ColabError("创建 Colab L4 会话失败 (rc=1)", "HTTP 503"),
        ColabError("安装 Colab 依赖失败 (rc=1)", "Connection was lost."),
        "started",
    ]
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        r = client.post(
            "/api/jobs",
            json={"model_key": "realvis", "prompt": "startup retry ok", "count": 1, "aspect": "portrait"},
        )
        job_id = r.json()["id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            j = client.get(f"/api/jobs/{job_id}").json()
            if j["status"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert j["status"] == "done"
        assert fake_colab.start_calls == 3


def test_startup_retries_exhausted_reports_retry_count(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.colab.start_max_retries = 2
    cfg.colab.start_retry_max_seconds = 30
    cfg.colab.start_retry_base_delay_seconds = 0.05
    fake_colab = FakeColabClient()
    fake_colab.start_side_effects = [
        ColabError("创建 Colab L4 会话失败 (rc=1)", "HTTP 503"),
        ColabError("创建 Colab L4 会话失败 (rc=1)", "HTTP 503"),
        ColabError("创建 Colab L4 会话失败 (rc=1)", "HTTP 503"),
    ]
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        r = client.post(
            "/api/jobs",
            json={"model_key": "realvis", "prompt": "startup retry fail", "count": 1, "aspect": "portrait"},
        )
        job_id = r.json()["id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            j = client.get(f"/api/jobs/{job_id}").json()
            if j["status"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert j["status"] == "failed"
        assert fake_colab.start_calls == 3
        assert "已重试 2 次" in (j["error"] or "")


def _wait_job(client: TestClient, job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "failed"):
            return j
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} timed out")


def test_config_forbids_bnb_nf4_and_defaults_adopt(tmp_path: Path):
    cfg = _make_config(tmp_path)
    assert cfg.colab.adopt_web_sessions is True
    assert cfg.colab.edit_max_reference_images == 3
    assert cfg.server.upload_max_mb == 20

    with pytest.raises(ValueError, match="禁止使用 bnb NF4"):
        ModelPreset(name="Bad", family="qwen21", qwen_variant="bnb_nf4")
    with pytest.raises(ValueError, match="禁止使用 bnb NF4"):
        ModelPreset(name="Bad2", family="qwen21", qwen_variant="nf4")

    ok_official = ModelPreset(
        name="Qwen Official",
        family="qwen21",
        qwen_variant="official_bf16",
        base_hf_repo="Qwen/Qwen-Image-2.1-Turbo",
        supports_edit=True,
    )
    assert ok_official.qwen_variant == "official_bf16"


def test_upload_image_validation_exif_strip_and_orientation(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.server.upload_max_mb = 1
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        # 未登录拦截
        unauth = client.post("/api/images/upload", files={"file": ("a.png", b"abc", "image/png")})
        assert unauth.status_code == 401

        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200

        # 伪造扩展名（文本伪装成 jpg）
        fake_jpg = client.post(
            "/api/images/upload",
            files={"file": ("evil.jpg", b"not an image payload", "image/jpeg")},
        )
        assert fake_jpg.status_code == 400

        # 不支持的格式（GIF 伪装成 .png）
        gif_buf = io.BytesIO()
        Image.new("RGB", (32, 32), color=(10, 20, 30)).save(gif_buf, format="GIF")
        bad_fmt = client.post(
            "/api/images/upload",
            files={"file": ("fake.png", gif_buf.getvalue(), "image/png")},
        )
        assert bad_fmt.status_code == 400

        # 超大文件（>1MB）
        oversized = client.post(
            "/api/images/upload",
            files={"file": ("big.png", b"\x89PNG" + b"0" * (1024 * 1024 + 100), "image/png")},
        )
        assert oversized.status_code == 413

        # 带 EXIF Orientation=6 (90°旋转) 与 GPS 信息的 JPEG -> 应转正并彻底剥离 EXIF
        jpg_buf = io.BytesIO()
        raw_img = Image.new("RGB", (120, 80), color=(200, 100, 50))
        exif = Image.Exif()
        exif[0x0112] = 6  # Orientation = Rotate 90 CW -> 转正后 80x120
        exif[0x010F] = "TestCameraMaker"
        exif[0x0110] = "TestModel"
        exif[0x8825] = {1: "N", 2: (31.0, 14.0, 0.0)}  # GPS IFD
        raw_img.save(jpg_buf, format="JPEG", exif=exif.tobytes())

        up = client.post(
            "/api/images/upload",
            files={"file": ("photo.jpg", jpg_buf.getvalue(), "image/jpeg")},
        )
        assert up.status_code == 200
        body = up.json()
        assert body["source"] == "upload"
        assert body["model_key"] == "upload"
        assert body["width"] == 80 and body["height"] == 120

        saved_path = cfg.images_path / body["file_path"]
        assert saved_path.exists()
        with Image.open(saved_path) as saved:
            assert saved.format == "PNG"
            assert saved.size == (80, 120)
            assert len(saved.getexif()) == 0
            assert "exif" not in saved.info

        # 上传记录不污染近期任务列表
        jobs_list = client.get("/api/jobs").json()["items"]
        assert all(j["job_type"] != "upload" for j in jobs_list)


def test_edit_chain_multi_reference_and_qwen_txt2img(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.colab.edit_max_long_side = 1024
    cfg.colab.edit_max_reference_images = 3
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200

        # 1. SDXL 出源图
        j0 = client.post(
            "/api/jobs",
            json={"model_key": "realvis", "prompt": "portrait", "count": 1, "aspect": "portrait", "seed": 11},
        ).json()
        assert _wait_job(client, j0["id"])["status"] == "done"
        img_root = client.get("/api/images").json()["items"][0]
        assert img_root["source"] == "txt2img"

        # 2. 上传一张超大本地图（2000x1500）用于验证编辑缩放和引用上传图
        big_buf = io.BytesIO()
        Image.new("RGB", (2000, 1500), color=(40, 160, 220)).save(big_buf, format="PNG")
        img_upload = client.post(
            "/api/images/upload",
            files={"file": ("ref_clothes.png", big_buf.getvalue(), "image/png")},
        ).json()
        assert img_upload["source"] == "upload"

        # 3. 边界校验：引用不存在的图 -> 404（与跨用户引用统一返回 404，避免暴露存在性）
        bad_missing = client.post(
            "/api/jobs",
            json={
                "job_type": "edit",
                "prompt": "change dress",
                "source_image_id": "nonexistent-id",
            },
        )
        assert bad_missing.status_code == 404

        # 4. 边界校验：超过参考图上限（4 张 > 3 张）-> 400
        too_many = client.post(
            "/api/jobs",
            json={
                "job_type": "edit",
                "prompt": "merge",
                "source_image_id": img_root["id"],
                "reference_image_ids": [img_upload["id"], "extra1", "extra2"],
            },
        )
        assert too_many.status_code == 400
        assert "上限" in too_many.json()["detail"]

        # 5. 第 1 次单图改图（以 SDXL 图为源）
        fake_colab.uploaded_files.clear()
        j1 = client.post(
            "/api/jobs",
            json={
                "job_type": "edit",
                "prompt": "change the dress to red",
                "source_image_id": img_root["id"],
            },
        ).json()
        assert j1["job_type"] == "edit"
        assert j1["model_key"] == "qwen21"
        assert j1["source_image_id"] == img_root["id"]
        assert j1["reference_image_ids"] == [img_root["id"]]
        assert _wait_job(client, j1["id"])["status"] == "done"
        assert fake_colab.last_job_payload is not None
        assert fake_colab.last_job_payload["job_type"] == "edit"
        assert len(fake_colab.uploaded_files) == 1
        assert fake_colab.uploaded_files[0][0] == "/content/input_0.png"

        img_edit1 = client.get("/api/images").json()["items"][0]
        assert img_edit1["source"] == "edit"
        assert img_edit1["source_image_id"] == img_root["id"]
        assert img_edit1["edit_instruction"] == "change the dress to red"

        # 6. 第 2 次多图改图（主图=img_edit1，图2=img_upload 2000x1500 应等比缩放到长边 <= 1024）
        fake_colab.uploaded_files.clear()
        j2 = client.post(
            "/api/jobs",
            json={
                "job_type": "edit",
                "prompt": "把图2的衣服换到图1的人身上",
                "source_image_id": img_edit1["id"],
                "reference_image_ids": [img_edit1["id"], img_upload["id"]],
            },
        ).json()
        # 原始 prompt 保持中文，effective_prompt 规范化为 Picture 1/2
        assert j2["prompt"] == "把图2的衣服换到图1的人身上"
        assert j2["effective_prompt"] == "把Picture 2的衣服换到Picture 1的人身上"
        j2_done = _wait_job(client, j2["id"])
        assert j2_done["status"] == "done"
        assert "[manager] KERNEL_TIMING " in (j2_done["log"] or "")
        assert fake_colab.last_job_payload["effective_prompt"] == "把Picture 2的衣服换到Picture 1的人身上"
        assert [p for p, _ in fake_colab.uploaded_files] == [
            "/content/input_0.png",
            "/content/input_1.png",
        ]
        ref1_size = dict(fake_colab.uploaded_files)["/content/input_1.png"]
        assert ref1_size is not None
        assert max(ref1_size) <= 1024
        assert ref1_size[0] % 8 == 0 and ref1_size[1] % 8 == 0

        img_edit2 = client.get("/api/images").json()["items"][0]
        assert img_edit2["reference_image_ids"] == [img_edit1["id"], img_upload["id"]]
        assert img_edit2["prompt"] == "把图2的衣服换到图1的人身上"
        assert img_edit2["edit_instruction"] == "把图2的衣服换到图1的人身上"

        # 7. 详情接口返回 3 步主图历史链 + 2 张有序参考图
        detail = client.get(f"/api/images/{img_edit2['id']}").json()
        assert [n["id"] for n in detail["chain"]] == [
            img_root["id"],
            img_edit1["id"],
            img_edit2["id"],
        ]
        assert [n["id"] for n in detail["references"]] == [img_edit1["id"], img_upload["id"]]

        # 8. 上传图直接作为主图改图
        j3 = client.post(
            "/api/jobs",
            json={
                "job_type": "edit",
                "prompt": "make background sunny",
                "source_image_id": img_upload["id"],
            },
        ).json()
        assert _wait_job(client, j3["id"])["status"] == "done"

        # 9. Qwen-2.1 直接文生图（固定 8 步，CFG 1.0）
        j4 = client.post(
            "/api/jobs",
            json={
                "model_key": "qwen21",
                "prompt": "a cat wearing sunglasses",
                "count": 1,
                "aspect": "square",
                "seed": 77,
            },
        ).json()
        assert j4["job_type"] == "txt2img"
        assert j4["steps"] == 8 and j4["cfg"] == 1.0
        assert _wait_job(client, j4["id"])["status"] == "done"
        assert fake_colab.last_job_payload["family"] == "qwen21"


def test_instance_status_reports_waiting_gpu_and_attempting_gpu(tmp_path: Path):
    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        app.state.manager.state = "starting"
        fake_colab.attempting_gpu = "A100:highmem"
        inst = client.get("/api/instance").json()
        assert inst["waiting_gpu"] is True
        assert inst["attempting_gpu"] == "A100:highmem"
        assert inst["adopt_web_sessions"] is True
        assert inst["upload_max_mb"] == 20
        assert inst["edit_max_reference_images"] == 3


def test_worker_vram_scheduling_and_input_cleanup(tmp_path: Path, monkeypatch):
    import sys
    import types

    # 避免本地虚拟环境无 torch 时导入失败：若未安装 torch，用轻量桩测试调度与清理逻辑
    if "torch" not in sys.modules:
        fake_torch = types.ModuleType("torch")
        fake_torch.bfloat16 = "bf16"
        fake_torch.float16 = "fp16"

        class _Cuda:
            @staticmethod
            def is_available():
                return False

            @staticmethod
            def empty_cache():
                pass

            @staticmethod
            def max_memory_allocated():
                return 0

        fake_torch.cuda = _Cuda
        monkeypatch.setitem(sys.modules, "torch", fake_torch)
    if "requests" not in sys.modules:
        monkeypatch.setitem(sys.modules, "requests", types.ModuleType("requests"))

    import importlib
    import worker.gen as wg

    wg = importlib.reload(wg)

    # 1. 参考图通过 comm base64 直接解码到内存（不落盘）
    b0 = io.BytesIO()
    Image.new("RGB", (32, 32), color=(1, 2, 3)).save(b0, format="PNG")
    b1 = io.BytesIO()
    Image.new("RGB", (48, 32), color=(4, 5, 6)).save(b1, format="PNG")
    loaded = wg._decode_input_images(
        [
            {"name": "input_0.png", "b64": base64.b64encode(b0.getvalue()).decode("ascii")},
            {"name": "input_1.png", "b64": base64.b64encode(b1.getvalue()).decode("ascii")},
        ]
    )
    assert len(loaded) == 2
    assert loaded[0].size == (32, 32) and loaded[1].size == (48, 32)

    # 2. 禁止 bnb NF4
    with pytest.raises(RuntimeError, match="禁止使用 bnb NF4"):
        wg._load_qwen21_pipeline({"model_key": "qwen21", "qwen_variant": "bnb_nf4"})

    # 3. 小卡（L4 22GB）禁止 official_bf16
    monkeypatch.setattr(wg, "_gpu_total_vram_gb", lambda: 22.0)
    with pytest.raises(RuntimeError, match="不支持 Qwen-Image-2.1 BF16"):
        wg._load_qwen21_pipeline({"model_key": "qwen21", "qwen_variant": "official_bf16"})

    # 4. 解耦显存决策测试：
    #    - 80GB (>=60GB): 双常驻 + 不 offload
    #    - A100-40GB (39.49GB, >=36GB 且 <60GB): 卸载 SDXL 按需切换 + 不 offload
    #    - L4 (22GB, <36GB): 卸载 SDXL 按需切换 + offload=True
    qwen_job = {
        "model_key": "qwen21",
        "qwen_variant": "chatrlabs_fp8",
        "base_hf_repo": "Qwen/Qwen-Image-2.1-Turbo",
        "transformer_hf_repo": "repo",
        "transformer_subfolder": "sub",
        "lora_weight_name": "lora",
    }
    base_key = "qwen21:chatrlabs_fp8:Qwen/Qwen-Image-2.1-Turbo:repo:sub:lora"

    # 80GB：双常驻，不卸载 SDXL，不 offload
    wg._sdxl_pipe = object()
    wg._sdxl_model = "realvis"
    wg._qwen_pipe = object()
    wg._qwen_key = f"{base_key}:offload=False"
    monkeypatch.setattr(wg, "_gpu_total_vram_gb", lambda: 79.25)
    wg._load_qwen21_pipeline(qwen_job)
    assert wg._sdxl_pipe is not None
    assert wg._pipe_meta["switched"] is False
    assert wg._pipe_meta["offload"] is False

    # A100-40GB (39.49GB)：切换 SDXL 到 CPU 内存（可用 RAM 充足）或卸载，且 Qwen 不 offload（全上卡）
    class _DummyPipe:
        def __init__(self, fail_cpu: bool = False):
            self.device = "cuda"
            self.fail_cpu = fail_cpu

        def to(self, dev: str):
            if dev == "cpu" and self.fail_cpu:
                raise RuntimeError("fp8 cpu unsupported")
            self.device = dev
            return self

    monkeypatch.setattr(wg, "_available_ram_gb", lambda: 60.0)
    sdxl_dummy = _DummyPipe()
    wg._sdxl_pipe = sdxl_dummy
    wg._sdxl_model = "realvis"
    wg._sdxl_dev = "cuda"
    wg._qwen_pipe = object()
    wg._qwen_key = f"{base_key}:offload=False"
    wg._qwen_dev = "cuda"
    monkeypatch.setattr(wg, "_gpu_total_vram_gb", lambda: 39.49)
    wg._load_qwen21_pipeline(qwen_job)
    # 主机 RAM 充足时 SDXL 挪到 CPU 内存常驻而不是直接释放
    assert wg._sdxl_pipe is sdxl_dummy
    assert wg._sdxl_dev == "cpu"
    assert sdxl_dummy.device == "cpu"
    assert wg._pipe_meta["switched"] is True
    assert wg._pipe_meta["offload"] is False

    # 当可用 RAM 不足时回退彻底释放 SDXL
    monkeypatch.setattr(wg, "_available_ram_gb", lambda: 4.0)
    wg._sdxl_pipe = _DummyPipe()
    wg._sdxl_dev = "cuda"
    wg._load_qwen21_pipeline(qwen_job)
    assert wg._sdxl_pipe is None

    # 当 .to("cpu") 抛出异常（如 FP8 不支持）时也安全回退释放
    monkeypatch.setattr(wg, "_available_ram_gb", lambda: 60.0)
    wg._sdxl_pipe = _DummyPipe(fail_cpu=True)
    wg._sdxl_dev = "cuda"
    wg._load_qwen21_pipeline(qwen_job)
    assert wg._sdxl_pipe is None

    # L4 (22GB)：卸载 SDXL，且 offload=True
    wg._sdxl_pipe = _DummyPipe()
    wg._sdxl_model = "realvis"
    wg._sdxl_dev = "cuda"
    wg._qwen_pipe = object()
    wg._qwen_key = f"{base_key}:offload=True"
    wg._qwen_dev = "cuda"
    monkeypatch.setattr(wg, "_gpu_total_vram_gb", lambda: 22.0)
    wg._load_qwen21_pipeline(qwen_job)
    assert wg._sdxl_dev == "cpu"
    assert wg._pipe_meta["switched"] is True
    assert wg._pipe_meta["offload"] is True

    # 5. HF token helper 永不返回 None（无 token 必须显式 False）
    assert wg._resolve_hf_token_arg({}) is False
    assert wg._resolve_hf_token_arg({"hf_token": "   "}) is False
    assert wg._resolve_hf_token_arg({"hf_token": "hf_dummy"}) == "hf_dummy"


def test_multiref_prompt_normalization():
    from backend.manager import normalize_multiref_prompt

    assert normalize_multiref_prompt("把图2的衣服换到图1的人身上", 2) == "把Picture 2的衣服换到Picture 1的人身上"
    assert (
        normalize_multiref_prompt("把第 2 张参考图的红色西装换给第1张图的人物，背景参考图片3", 3)
        == "把Picture 2的红色西装换给Picture 1的人物，背景参考Picture 3"
    )
    # 超过参考图数量的编号与“构图1”不误替换
    assert normalize_multiref_prompt("保持构图1不变，把图3放到图1", 2) == "保持构图1不变，把图3放到Picture 1"
    # 单图不替换
    assert normalize_multiref_prompt("把图1的裙子换成红色", 1) == "把图1的裙子换成红色"


def test_progress_line_parsing_and_filtering():
    from backend.manager import parse_progress_line

    # 正常进度行
    p = parse_progress_line(
        '[progress] {"stage":"generate","detail":"第 2/4 张 · 第 5/8 步","i":2,"n":4,"step":5,"steps":8,"pct":62,"hf_token":"SECRET"}'
    )
    assert p is not None
    assert p["stage"] == "generate"
    assert p["i"] == 2 and p["n"] == 4 and p["step"] == 5 and p["steps"] == 8 and p["pct"] == 62
    # 敏感字段必须被过滤
    assert "hf_token" not in p

    # 非进度行 / 非法 stage 返回 None
    assert parse_progress_line("[worker] normal log line") is None
    assert parse_progress_line('[progress] {"stage":"unknown","detail":"x"}') is None
    assert parse_progress_line("[progress] not-json") is None


def test_estimate_remaining_seconds_median():
    from backend.manager import estimate_remaining_seconds

    assert estimate_remaining_seconds([], "load", 5.0, count=1) is None

    history = [
        {"count": 1, "stage_timings": {"gpu": 10.0, "env": 6.0, "load": 20.0, "generate": 8.0, "transfer": 4.0}},
        {"count": 2, "stage_timings": {"gpu": 12.0, "env": 8.0, "load": 24.0, "generate": 20.0, "transfer": 6.0}},
        {"count": 1, "stage_timings": {"gpu": 14.0, "env": 4.0, "load": 16.0, "generate": 12.0, "transfer": 5.0}},
    ]
    # 中位数：gpu=12, env=6, load=20, generate单张=10(8,10,12), transfer=5
    # 当前在 load 已过 5s，count=2 -> load 剩 15 + generate 20 + transfer 5 = 40.0
    rem_load = estimate_remaining_seconds(history, "load", cur_stage_elapsed=5.0, count=2)
    assert rem_load == 40.0

    # 当前在 generate 第 1/2 张 第 4/8 步 -> 已完成 25%，generate 剩 20*0.75=15 + transfer 5 = 20.0
    rem_gen = estimate_remaining_seconds(
        history, "generate", cur_stage_elapsed=3.0, count=2, i=1, n=2, step=4, steps=8
    )
    assert rem_gen == 20.0


def test_stage_progression_timings_and_stopped_gpu_empty(tmp_path: Path):
    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    observed_stages: list[str] = []

    orig_submit = fake_kernel.submit_job

    async def submit_with_progress(job_payload: dict, inputs: list[dict]) -> None:
        jid = job_payload["job_id"]
        if fake_kernel._on_event:
            await fake_kernel._on_event(
                {"op": "progress", "job_id": jid, "stage": "load", "detail": "下载模型 50%", "pct": 50, "cold_load": True, "load_mode": "download"}
            )
            await fake_kernel._on_event(
                {"op": "progress", "job_id": jid, "stage": "generate", "detail": "第 1/1 张 · 第 4/8 步", "i": 1, "n": 1, "step": 4, "steps": 8, "pct": 50}
            )
            await fake_kernel._on_event(
                {"op": "progress", "job_id": jid, "stage": "transfer", "detail": "正在回传结果...", "pct": 50}
            )
            observed_stages.append("emitted")
        fake_kernel.auto_complete = False
        await orig_submit(job_payload, inputs)
        res = fake_kernel._build_result(job_payload)
        res["load_mode"] = "download"
        res["pull_s"] = 12.0
        if fake_kernel._on_event:
            await fake_kernel._on_event(res)

    fake_kernel.submit_job = submit_with_progress  # type: ignore[method-assign]
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200

        # 1. 未开机时 /api/instance 的 gpu 必须为空（不再误报 "L4"）
        inst0 = client.get("/api/instance").json()
        assert inst0["state"] == "stopped"
        assert inst0["gpu"] == ""

        # 2. 执行任务，验证阶段推进与结构化 stage_timings 入库
        j = client.post(
            "/api/jobs",
            json={"model_key": "qwen21", "prompt": "a cat", "count": 1, "aspect": "square", "seed": 9},
        ).json()
        done_job = _wait_job(client, j["id"])
        assert done_job["status"] == "done"
        assert observed_stages == ["emitted"]
        assert isinstance(done_job["stage_timings"], dict)
        assert "gpu" in done_job["stage_timings"] and "transfer" in done_job["stage_timings"]
        assert done_job["gpu_name"] == "A100"
        assert done_job["cold_load"] is True
        assert "[progress]" not in (done_job["log"] or "")

        # 3. 停卡后 /api/instance 的 gpu 必须重新为空
        stopped = client.post("/api/instance/stop").json()
        assert stopped["state"] == "stopped"
        assert stopped["gpu"] == ""


def test_cancel_queued_and_waiting_gpu_and_retry(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.colab.start_max_retries = 2
    cfg.colab.start_retry_base_delay_seconds = 5.0
    fake_colab = FakeColabClient()

    started_wait = asyncio.Event()

    async def slow_start(on_progress=None, cancel_event=None, attempt_round=1, max_rounds=1) -> str:
        if on_progress:
            on_progress({"stage": "gpu", "detail": "尝试申请 H100", "cli_gpu_unavailable": True})
        started_wait.set()
        for _ in range(100):
            if cancel_event and cancel_event.is_set():
                from backend.colab import JobCancelledError

                raise JobCancelledError("用户已取消")
            await asyncio.sleep(0.02)
        return "started"

    fake_colab.start_session = slow_start  # type: ignore[method-assign]
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200

        # 提交两个任务：j1 进入等卡（gpu 阶段），j2 留在 queued
        j1 = client.post(
            "/api/jobs",
            json={"model_key": "realvis", "prompt": "first job", "count": 1, "aspect": "portrait"},
        ).json()
        j2 = client.post(
            "/api/jobs",
            json={"model_key": "realvis", "prompt": "second job", "count": 1, "aspect": "portrait"},
        ).json()

        # 1. 取消 queued 的 j2 -> 立即 cancelled
        c2 = client.post(f"/api/jobs/{j2['id']}/cancel")
        assert c2.status_code == 200
        assert c2.json()["status"] == "cancelled"

        # 2. 等 j1 进入 gpu 等卡阶段后取消 j1 -> 立即中断等卡并标记 cancelled
        deadline = time.time() + 3
        while time.time() < deadline:
            cur1 = client.get(f"/api/jobs/{j1['id']}").json()
            if cur1["status"] == "running" and cur1["progress"]["stage"] == "gpu":
                break
            time.sleep(0.03)
        c1 = client.post(f"/api/jobs/{j1['id']}/cancel")
        assert c1.status_code == 200
        deadline = time.time() + 3
        while time.time() < deadline:
            cur1 = client.get(f"/api/jobs/{j1['id']}").json()
            if cur1["status"] == "cancelled":
                break
            time.sleep(0.03)
        assert cur1["status"] == "cancelled"

        # 3. 已进入 generate 阶段的任务不允许取消 -> 409
        app.state.db.update_job(j2["id"], status="running")
        app.state.manager._job_progress[j2["id"]] = {"stage": "generate", "stage_timings": {}, "stage_started_at": time.time()}
        c_busy = client.post(f"/api/jobs/{j2['id']}/cancel")
        assert c_busy.status_code == 409
        app.state.manager._job_progress.pop(j2["id"], None)
        app.state.db.update_job(j2["id"], status="cancelled")

        # 4. 对已取消的 j1 点重试 -> 按原参数创建新任务
        retried = client.post(f"/api/jobs/{j1['id']}/retry")
        assert retried.status_code == 200
        new_j = retried.json()
        assert new_j["id"] != j1["id"]
        assert new_j["prompt"] == "first job"
        assert new_j["model_key"] == "realvis"
        # 清理避免测试结束卡在 slow_start
        client.post(f"/api/jobs/{new_j['id']}/cancel")


def test_big_vs_small_gpu_idle_timeout_and_fail_preserves_big_card(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.colab.idle_timeout_minutes = 30
    cfg.colab.idle_timeout_minutes_big = 240
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200

        # 小卡 L4 -> 30 分钟
        fake_colab.running = True
        fake_colab.active_gpu = "L4"
        app.state.manager.state = "idle"
        app.state.manager.last_activity_at = time.time()
        inst_l4 = client.get("/api/instance").json()
        assert inst_l4["idle_timeout_minutes"] == 30

        # 大卡 A100 -> 240 分钟
        fake_colab.active_gpu = "A100"
        inst_a100 = client.get("/api/instance").json()
        assert inst_a100["idle_timeout_minutes"] == 240
        assert inst_a100["idle_remaining_seconds"] > 200 * 60

        # 大卡上单个任务失败（内核报错）-> 绝不自动停大卡，实例保持 idle
        app.state.manager._deps_installed = True
        orig_submit = app.state.manager.kernel.submit_job

        async def fail_submit(payload: dict, inputs: list[dict]) -> None:
            app.state.manager.kernel.fail_job_ids[payload["job_id"]] = "worker error: boom"
            await orig_submit(payload, inputs)

        app.state.manager.kernel.submit_job = fail_submit  # type: ignore[method-assign]
        j = client.post(
            "/api/jobs",
            json={"model_key": "realvis", "prompt": "fail test", "count": 1, "aspect": "portrait"},
        ).json()
        done_j = _wait_job(client, j["id"])
        assert done_j["status"] == "failed"
        assert fake_colab.stop_calls == 0
        assert client.get("/api/instance").json()["state"] == "idle"


def test_eta_distinguishes_hot_disk_download_load_modes(tmp_path: Path):
    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        db = app.state.db
        now = "2026-12-16T10:00:00+00:00"
        # 写入同模型、同卡型的 download(load=90s) 与 disk(load=15s) 历史记录
        for jid, mode, load_s in [("h_dl", "download", 90.0), ("h_disk", "disk", 15.0), ("h_hot", "hot", 0.0)]:
            db.create_job(
                {
                    "id": jid,
                    "status": "done",
                    "job_type": "txt2img",
                    "model_key": "realvis",
                    "model_name": "RealVisXL",
                    "prompt": "p",
                    "effective_prompt": "p",
                    "negative_prompt": "",
                    "width": 832,
                    "height": 1216,
                    "count": 1,
                    "seed": 1,
                    "steps": 30,
                    "cfg": 5.0,
                    "sampler": "dpmpp",
                    "clip_skip": 1,
                    "source_image_id": None,
                    "reference_image_ids": [],
                    "stage_timings": {"exec_v2": 1, "gpu": 0.0, "env": 5.0, "net_load_s": load_s, "load": load_s, "generate": 10.0, "transfer": 4.0},
                    "gpu_name": "A100",
                    "cold_load": mode != "hot",
                    "load_mode": mode,
                    "failed_stage": None,
                    "error": None,
                    "log": f"[manager] KERNEL_TIMING load_mode={mode}",
                    "created_at": now,
                    "started_at": now,
                    "finished_at": now,
                }
            )

        # 模拟运行中任务处于 load 阶段，上报 load_mode="disk"
        fake_colab.active_gpu = "A100"
        app.state.manager.state = "busy"
        cur_job = db.get_job("h_disk")
        assert cur_job is not None
        cur_job["status"] = "running"
        app.state.manager._job_progress["h_disk"] = {
            "stage": "load",
            "detail": "从磁盘加载...",
            "load_mode": "disk",
            "stage_timings": {},
            "stage_started_at": time.time(),
            "started_ts": time.time(),
            "n": 1,
            "steps": 30,
        }
        decorated = app.state.manager.decorate_job(cur_job)
        # 应按 disk 历史（load=15 + generate=10 + transfer=4 = 29s）估算，而不是 download 的 104s
        eta = decorated["progress"]["estimated_remaining_sec"]
        assert eta is not None and 25.0 <= eta <= 32.0


def test_gallery_excludes_uploads_by_default_and_protects_referenced_upload(tmp_path: Path):
    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200

        # 1. 上传一张本地原图
        buf = io.BytesIO()
        Image.new("RGB", (128, 192), color=(50, 120, 200)).save(buf, format="PNG")
        up = client.post(
            "/api/images/upload",
            files={"file": ("src.png", buf.getvalue(), "image/png")},
        ).json()
        assert up["source"] == "upload"

        # 默认画廊不包含 upload，total 为 0
        g0 = client.get("/api/images").json()
        assert g0["total"] == 0 and g0["items"] == []

        # include_uploads=true 可查出 upload，total 为 1
        g_inc = client.get("/api/images?include_uploads=true").json()
        assert g_inc["total"] == 1 and g_inc["items"][0]["id"] == up["id"]

        # 2. 用该上传图做改图，产生结果图 r1
        j = client.post(
            "/api/jobs",
            json={"job_type": "edit", "prompt": "make it sunny", "source_image_id": up["id"]},
        ).json()
        assert _wait_job(client, j["id"])["status"] == "done"

        # 画廊默认只显示结果图（total=1），include_uploads=true 显示 2 张
        g1 = client.get("/api/images").json()
        assert g1["total"] == 1
        res_img = g1["items"][0]
        assert res_img["source"] == "edit" and res_img["source_image_id"] == up["id"]
        assert client.get("/api/images?include_uploads=true").json()["total"] == 2

        # 3. 上传原图仍被结果图引用时，禁止直接删除（409）
        del_up_blocked = client.delete(f"/api/images/{up['id']}")
        assert del_up_blocked.status_code == 409

        # 4. 删除结果图不级联删除上传原图，上传原图仍可通过详情与文件接口访问
        assert client.delete(f"/api/images/{res_img['id']}").status_code == 200
        assert client.get(f"/api/images/{up['id']}").status_code == 200
        assert client.get(f"/api/images/{up['id']}/file").status_code == 200

        # 5. 无引用后允许删除上传原图
        assert client.delete(f"/api/images/{up['id']}").status_code == 200
        assert client.get("/api/images?include_uploads=true").json()["total"] == 0


def test_worker_daemon_comm_idempotent_cancel_and_query(monkeypatch):
    import sys
    import types
    import importlib

    fake_torch = types.ModuleType("torch")
    fake_torch.cuda = types.SimpleNamespace(
        is_available=lambda: False,
        reset_peak_memory_stats=lambda: None,
        empty_cache=lambda: None,
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "requests", types.ModuleType("requests"))
    import worker.gen as wg

    wg = importlib.reload(wg)

    sent_msgs: list[dict] = []

    class DummyComm:
        def __init__(self):
            self._cb = None

        def on_msg(self, cb):
            self._cb = cb

        def send(self, data):
            sent_msgs.append(data)

    run_calls: list[str] = []

    def fake_run_body(job: dict, input_imgs: list):
        run_calls.append(job["job_id"])
        return {
            "job_id": job["job_id"],
            "effective_prompt": job["prompt"],
            "load_mode": "hot",
            "images": [{"filename": "00_1.png", "seed": 1, "width": 64, "height": 64, "elapsed_sec": 0.5, "b64": ""}],
        }

    monkeypatch.setattr(wg, "_run_job_body", fake_run_body)
    daemon = wg.ImgenWorkerDaemon()
    comm = DummyComm()
    daemon.attach_comm(comm)

    # 1. ping -> pong
    comm._cb({"content": {"data": {"op": "ping", "ping_id": "p1", "ts": 123}}})
    assert any(m.get("op") == "pong" and m.get("ping_id") == "p1" for m in sent_msgs)

    # 2. submit -> 完成并缓存结果；重复 submit 幂等返回缓存结果不重跑
    comm._cb({"content": {"data": {"op": "submit", "job": {"job_id": "dj1", "prompt": "hi"}, "inputs": []}}})
    dl = time.time() + 3.0
    while time.time() < dl and not any(m.get("op") == "result" and m.get("job_id") == "dj1" for m in sent_msgs):
        time.sleep(0.02)
    assert run_calls == ["dj1"]

    # query 返回 done + result
    comm._cb({"content": {"data": {"op": "query", "job_id": "dj1"}}})
    st_msgs = [m for m in sent_msgs if m.get("op") == "state" and m.get("job_id") == "dj1"]
    assert st_msgs and st_msgs[-1]["status"] == "done" and st_msgs[-1]["result"]["job_id"] == "dj1"

    # 重复 submit 幂等不重跑
    comm._cb({"content": {"data": {"op": "submit", "job": {"job_id": "dj1", "prompt": "hi"}, "inputs": []}}})
    assert run_calls == ["dj1"]

    # ack 后释放记录，再 query 返回 unknown
    comm._cb({"content": {"data": {"op": "ack", "job_id": "dj1"}}})
    comm._cb({"content": {"data": {"op": "query", "job_id": "dj1"}}})
    st_after = [m for m in sent_msgs if m.get("op") == "state" and m.get("job_id") == "dj1"]
    assert st_after[-1]["status"] == "unknown"


def test_batch_grouping_rules_and_priority_order(tmp_path: Path):
    from backend.db import Database

    db = Database(tmp_path / "batch_group.db")
    base_ts = "2026-12-16T10:00:0"

    def _add(jid: str, model_key: str, job_type: str, idx: int) -> None:
        db.create_job(
            {
                "id": jid,
                "status": "queued",
                "job_type": job_type,
                "model_key": model_key,
                "model_name": model_key,
                "prompt": f"p-{jid}",
                "effective_prompt": f"p-{jid}",
                "negative_prompt": "",
                "width": 1024,
                "height": 1024,
                "count": 1,
                "seed": idx,
                "steps": 8,
                "cfg": 1.0,
                "sampler": "flowmatch_turbo",
                "clip_skip": 1,
                "created_at": f"{base_ts}{idx}Z",
            }
        )

    # 队列：q1(qwen21 txt2img), q2(qwen21 edit), q3(realvis), q4(qwen21 txt2img)
    _add("q1", "qwen21", "txt2img", 1)
    _add("q2", "qwen21", "edit", 2)
    _add("q3", "realvis", "txt2img", 3)
    _add("q4", "qwen21", "txt2img", 4)

    # 连续同 model_key（含 txt2img + edit 混合）合为一批，遇到不同 model_key 截断
    b1 = db.next_queued_batch(max_jobs=8)
    assert [j["id"] for j in b1] == ["q1", "q2"]

    # 受 max_jobs 上限约束
    b_cap = db.next_queued_batch(max_jobs=1)
    assert [j["id"] for j in b_cap] == ["q1"]

    # 置顶 q4 后，q4 排在最前，与 q1/q2 连续同模型一起合批
    assert db.move_job_to_top("q4") is not None
    b2 = db.next_queued_batch(max_jobs=8)
    assert [j["id"] for j in b2] == ["q4", "q1", "q2"]


def test_unfinished_job_actions_move_top_discard_dismiss_clear_queue(tmp_path: Path):
    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    release_flag = {"go": False}
    fake_kernel.hold_release_flag = release_flag
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)
    app.state.manager._pipeline_depth = 1

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        # 1. 提交第 1 个任务，挂起在 running 状态
        orig_submit = fake_kernel.submit_job

        async def hold_first_submit(payload: dict, inputs: list[dict]) -> None:
            if not fake_kernel.hold_job_ids:
                fake_kernel.hold_job_ids.add(payload["job_id"])
            await orig_submit(payload, inputs)

        fake_kernel.submit_job = hold_first_submit  # type: ignore[assignment]
        j_run = client.post(
            "/api/jobs",
            json={"model_key": "qwen21", "prompt": "will discard", "count": 1, "aspect": "square", "seed": 1},
        ).json()
        deadline = time.time() + 5.0
        while time.time() < deadline:
            cur = client.get(f"/api/jobs/{j_run['id']}").json()
            if cur["status"] == "running" and cur["progress"]["stage"] == "generate":
                break
            time.sleep(0.03)
        assert cur["status"] == "running"

        # 2. 连续提交 2 个排队任务，验证 queue_position 与 move-top
        q1 = client.post(
            "/api/jobs",
            json={"model_key": "realvis", "prompt": "q1", "count": 1, "aspect": "portrait", "seed": 2},
        ).json()
        q2 = client.post(
            "/api/jobs",
            json={"model_key": "realvis", "prompt": "q2", "count": 1, "aspect": "portrait", "seed": 3},
        ).json()
        assert client.get(f"/api/jobs/{q1['id']}").json()["queue_position"] == 1
        assert client.get(f"/api/jobs/{q2['id']}").json()["queue_position"] == 2

        moved = client.post(f"/api/jobs/{q2['id']}/move-top")
        assert moved.status_code == 200
        assert moved.json()["queue_position"] == 1
        assert client.get(f"/api/jobs/{q1['id']}").json()["queue_position"] == 2
        # running 任务不能置顶
        assert client.post(f"/api/jobs/{j_run['id']}/move-top").status_code == 409

        # 3. 清空排队：2 个 queued 任务全部变为 cancelled
        cleared = client.post("/api/jobs/clear-queue")
        assert cleared.status_code == 200
        assert cleared.json()["cancelled"] == 2
        assert client.get(f"/api/jobs/{q1['id']}").json()["status"] == "cancelled"
        assert client.get(f"/api/jobs/{q2['id']}").json()["status"] == "cancelled"

        # 4. 对执行中任务点“不要了”软取消
        disc = client.post(f"/api/jobs/{j_run['id']}/discard")
        assert disc.status_code == 200
        assert disc.json()["discarded"] is True

        # 放行 exec 完成，结果应被丢弃，任务记 cancelled，画廊无图
        release_flag["go"] = True
        fin = None
        dl2 = time.time() + 5.0
        while time.time() < dl2:
            fin = client.get(f"/api/jobs/{j_run['id']}").json()
            if fin["status"] in ("done", "failed", "cancelled"):
                break
            time.sleep(0.03)
        assert fin is not None and fin["status"] == "cancelled"
        assert client.get("/api/images").json()["total"] == 0

        # 5. 失败任务 dismiss：只标记 dismissed=True，不删除记录；非失败任务返回 409
        mgr = app.state.manager
        mgr.db.create_job(
            {
                "id": "failed_dismiss_1",
                "status": "failed",
                "job_type": "txt2img",
                "model_key": "qwen21",
                "model_name": "Qwen",
                "prompt": "fail test",
                "effective_prompt": "fail test",
                "negative_prompt": "",
                "width": 1024,
                "height": 1024,
                "count": 1,
                "seed": 9,
                "steps": 8,
                "cfg": 1.0,
                "sampler": "flowmatch_turbo",
                "clip_skip": 1,
                "failed_stage": "generate",
                "error": "boom",
                "created_at": "2026-12-16T12:00:00Z",
            }
        )
        assert client.post(f"/api/jobs/{j_run['id']}/dismiss").status_code == 409
        dis = client.post("/api/jobs/failed_dismiss_1/dismiss")
        assert dis.status_code == 200
        assert dis.json()["dismissed"] is True
        assert mgr.db.get_job("failed_dismiss_1") is not None


def test_kernel_keepalive_escalates_errors_and_exposes_status(tmp_path: Path, caplog):
    import logging

    cfg = _make_config(tmp_path)
    # 连续 3 次长连保活失败升级为 ERROR，并在 /api/instance 暴露最近保活时间与结果
    fake_colab = FakeColabClient()
    fake_colab.running = True
    fake_colab.active_gpu = "A100"
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    fake_kernel.keepalive_results = [False, False, False, True]

    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        mgr = app.state.manager
        mgr.state = "idle"
        mgr.last_activity_at = time.time()

        with caplog.at_level(logging.WARNING, logger="colab_studio.manager"):
            # 第 1、2 次失败 -> WARNING
            assert client.portal.call(mgr._run_keepalive_once) is False
            assert client.portal.call(mgr._run_keepalive_once) is False
            err_logs_before = [r for r in caplog.records if r.levelno == logging.ERROR and "保活失败" in r.message]
            assert len(err_logs_before) == 0

            # 第 3 次失败 -> 升级为 ERROR
            assert client.portal.call(mgr._run_keepalive_once) is False
            err_logs_after = [r for r in caplog.records if r.levelno == logging.ERROR and "连续 3 次保活失败" in r.message]
            assert len(err_logs_after) == 1

        inst_fail = client.get("/api/instance").json()
        assert inst_fail["last_keepalive_at"] is not None
        assert inst_fail["last_keepalive_ok"] is False
        assert inst_fail["keepalive_fail_streak"] == 3
        assert "连接中断" in (inst_fail["last_keepalive_error"] or "")

        # 第 4 次保活恢复成功 -> 清零 streak 与 error
        assert client.portal.call(mgr._run_keepalive_once) is True
        inst_ok = client.get("/api/instance").json()
        assert inst_ok["last_keepalive_at"] is not None
        assert inst_ok["last_keepalive_ok"] is True
        assert inst_ok["keepalive_fail_streak"] == 0
        assert inst_ok["last_keepalive_error"] is None


def test_grabber_ws_auth_timeout_and_single_connection(tmp_path: Path):
    from starlette.websockets import WebSocketDisconnect
    from backend.config import GrabberConfig

    cfg = _make_config(tmp_path)
    cfg.grabber = GrabberConfig(enabled=True, token="test-grabber-secret-token")
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)
    app.state.grabber._hello_timeout_s = 0.15

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200

        # 1. 错误 token -> 4401
        with client.websocket_connect("/api/grabber/ws") as ws_bad:
            ws_bad.send_json({"type": "hello", "token": "wrong-token", "version": "0.1"})
            with pytest.raises(WebSocketDisconnect) as exc_bad:
                ws_bad.receive_text()
            assert exc_bad.value.code == 4401

        # 2. 不发 hello 超时 -> 4401
        with client.websocket_connect("/api/grabber/ws") as ws_to:
            with pytest.raises(WebSocketDisconnect) as exc_to:
                ws_to.receive_text()
            assert exc_to.value.code == 4401

        # 3. 合法 hello -> hello_ok，且新连接踢掉旧连接 (4409)
        with client.websocket_connect("/api/grabber/ws") as ws1:
            ws1.send_json(
                {
                    "type": "hello",
                    "token": "test-grabber-secret-token",
                    "version": "1.0.0",
                    "account": "ext@example.com",
                    "notebook_url": "https://colab.research.google.com/drive/abc",
                }
            )
            ok1 = ws1.receive_json()
            assert ok1["type"] == "hello_ok"
            inst1 = client.get("/api/instance").json()
            assert inst1["grabber"]["online"] is True
            assert inst1["grabber"]["account"] == "ext@example.com"

            with client.websocket_connect("/api/grabber/ws") as ws2:
                ws2.send_json(
                    {
                        "type": "hello",
                        "token": "test-grabber-secret-token",
                        "version": "1.0.1",
                        "account": "ext2@example.com",
                    }
                )
                ok2 = ws2.receive_json()
                assert ok2["type"] == "hello_ok"

                # 旧连接应收到 4409 关闭
                with pytest.raises(WebSocketDisconnect) as exc_kicked:
                    ws1.receive_text()
                assert exc_kicked.value.code == 4409

                inst2 = client.get("/api/instance").json()
                assert inst2["grabber"]["online"] is True
                assert inst2["grabber"]["account"] == "ext2@example.com"


def test_grabber_grab_acquired_adopt_fail_then_success_and_cancel(tmp_path: Path):
    import threading
    from backend.colab import JobCancelledError
    from backend.config import GrabberConfig
    from backend.grabber import GrabberHub

    cfg = _make_config(tmp_path)
    cfg.grabber = GrabberConfig(
        enabled=True,
        token="grab-token-123",
        notebook_url="https://colab.research.google.com/drive/nb1",
        targets=["H100", "A100"],
        accept=["H100", "A100", "G4"],
        select_order=["H100", "G4"],
        interval_s=60,
        max_minutes=5,
    )
    fake_colab = FakeColabClient()
    app = create_app(cfg=cfg, colab_client=fake_colab)
    hub: GrabberHub = app.state.grabber
    hub._adopt_retry_attempts = 1
    hub._adopt_retry_delay_s = 0.01

    adopt_returns: list[str | None] = [None, "H100"]

    class DummyColab:
        def __init__(self):
            self.cfg = cfg

        async def adopt_best_web_gpu_session(self, on_progress=None):
            return adopt_returns.pop(0)

        def _read_session_endpoint(self, name: str):
            return "gpu-h100-s-test-ep"

    dummy_colab = DummyColab()
    progress_events: list[dict] = []

    with TestClient(app) as client:
        with client.websocket_connect("/api/grabber/ws") as ws:
            ws.send_json({"type": "hello", "token": "grab-token-123", "version": "1.0"})
            assert ws.receive_json()["type"] == "hello_ok"

            fut = client.portal.start_task_soon(
                hub.grab_and_adopt, dummy_colab, progress_events.append
            )

            grab_msg = ws.receive_json()
            assert grab_msg["type"] == "grab"
            req_id = grab_msg["request_id"]
            assert grab_msg["targets"] == ["H100", "A100"]
            assert grab_msg["select_order"] == ["H100", "G4"]

            # 扩展上报 captcha 状态，验证 progress 映射
            ws.send_json(
                {
                    "type": "status",
                    "request_id": req_id,
                    "state": "captcha",
                    "gpu": None,
                    "attempt": 1,
                    "detail": "请完成 reCAPTCHA",
                }
            )
            # 第 1 次 acquired -> adopt 返回 None -> 服务端回 adopt_failed
            ws.send_json({"type": "acquired", "request_id": req_id, "gpu": "A100"})
            msg_fail = ws.receive_json()
            assert msg_fail["type"] == "adopt_failed" and msg_fail["request_id"] == req_id

            # 模拟断线重连：新连接 hello 后应自动重发同一 request_id 的 grab
            with client.websocket_connect("/api/grabber/ws") as ws_re:
                ws_re.send_json({"type": "hello", "token": "grab-token-123", "version": "1.0"})
                assert ws_re.receive_json()["type"] == "hello_ok"
                re_grab = ws_re.receive_json()
                assert re_grab["type"] == "grab" and re_grab["request_id"] == req_id

                # 第 2 次 acquired -> adopt 返回 H100 -> 服务端回 adopted
                ws_re.send_json({"type": "acquired", "request_id": req_id, "gpu": "H100"})
                msg_ok = ws_re.receive_json()
                assert msg_ok["type"] == "adopted"
                assert msg_ok["request_id"] == req_id
                assert msg_ok["gpu"] == "H100"
                assert msg_ok["endpoint"] == "gpu-h100-s-test-ep"

                assert fut.result(timeout=5.0) == "H100"
                assert any("验证码" in (ev.get("detail") or "") for ev in progress_events)

                # 测试取消：触发 cancel_event -> 扩展收到 cancel，协程抛 JobCancelledError
                cancel_ev_holder: dict = {}

                async def _run_cancel():
                    ev = asyncio.Event()
                    cancel_ev_holder["ev"] = ev
                    return await hub.grab_and_adopt(dummy_colab, cancel_event=ev)

                fut2 = client.portal.start_task_soon(_run_cancel)
                grab2 = ws_re.receive_json()
                assert grab2["type"] == "grab"
                client.portal.call(cancel_ev_holder["ev"].set)
                cancel_msg = ws_re.receive_json()
                assert cancel_msg["type"] == "cancel" and cancel_msg["request_id"] == grab2["request_id"]
                with pytest.raises(JobCancelledError):
                    fut2.result(timeout=5.0)


def test_grabber_offline_falls_back_to_cli_start_session(tmp_path: Path):
    from backend.config import GrabberConfig
    from backend.grabber import GrabberHub

    cfg = _make_config(tmp_path)
    cfg.colab.adopt_web_sessions = False
    cfg.colab.gpu_preference = ["L4"]
    cfg.colab.pip_packages = []
    cfg.grabber = GrabberConfig(enabled=True, token="tok")

    colab = ColabClient(cfg)
    hub = GrabberHub(cfg)
    assert hub.is_online() is False

    calls: list[tuple[str, ...]] = []

    async def fake_run(*args, timeout=120):
        calls.append(tuple(str(a) for a in args))
        if len(args) >= 2 and args[1] == "sessions":
            return 0, "[colab] No active sessions found on server."
        if len(args) >= 2 and args[1] == "new":
            return 0, "Session created"
        return 0, ""

    colab._run = fake_run  # type: ignore[assignment]
    asyncio.run(colab.start_session(grabber=hub))
    assert any("new" in c and "--gpu" in c and "L4" in c for c in calls)


def test_wecom_notifier_all_events_dedupe_and_error_isolation(tmp_path: Path):
    from backend.config import GrabberConfig, NotifyConfig
    from backend.notify import Notifier

    cfg = _make_config(tmp_path)
    cfg.grabber = GrabberConfig(enabled=True, token="tok")
    cfg.notify = NotifyConfig(
        enabled=True,
        wecom_webhook="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=fake-unit-test-key",
        public_url="https://colab-studio.example.com",
        grabber_offline_alert_minutes=10,
        error_dedupe_minutes=10,
        wecom_events=[
            "grabber", "grabber_offline_waiting", "big_gpu_acquired", "big_gpu_lost",
            "keepalive_error", "job_failed", "batch_done",
        ],
    )

    sent: list[tuple[str, dict]] = []

    async def fake_post(url: str, payload: dict):
        sent.append((url, payload))
        return {"errcode": 0, "errmsg": "ok"}

    notifier = Notifier(cfg, post_fn=fake_post)

    # 1. captcha + 去重（窗口内第 2 次跳过）
    assert asyncio.run(notifier.notify_grabber_alert("req1", "captcha", "ext-user@example.com", "reCAPTCHA")) is True
    assert asyncio.run(notifier.notify_grabber_alert("req1", "captcha", "ext-user@example.com", "reCAPTCHA")) is False
    assert len(sent) == 1
    md1 = sent[0][1]["markdown"]["content"]
    assert "运行抢卡扩展的浏览器" in md1 and "ext-user" in md1 and "https://colab-studio.example.com" in md1
    assert sent[0][1]["msgtype"] == "markdown"

    # 2. 同类任务失败（仅数字/ID 不同）在 10 分钟窗口内合并为 1 条
    assert asyncio.run(notifier.notify_job_failed("qwen21", "Qwen-2.1", "edit", "CUDA OOM allocating 2.40 GiB job abcdef1234")) is True
    assert asyncio.run(notifier.notify_job_failed("qwen21", "Qwen-2.1", "edit", "CUDA OOM allocating 3.10 GiB job 9988776655")) is False
    assert len(sent) == 2

    # 3. Webhook 异常不影响主流程
    async def broken_post(url: str, payload: dict):
        raise RuntimeError("network down")

    bad_notifier = Notifier(cfg, post_fn=broken_post)
    assert asyncio.run(bad_notifier.notify_big_gpu_lost("A100", "远端回收")) is False
    assert bad_notifier.get_latest_event() is not None

    # 4. 集成测试：抢到大卡 + 2 个排队任务只发 1 次批次汇总 + 保活连续失败 + 扩展离线超 10 分钟 + 大卡意外丢失
    sent.clear()
    notifier._last_sent.clear()
    fake_colab = FakeColabClient()
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    app = _raw_create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel, notifier=notifier)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        mgr = app.state.manager
        # 同时入队 2 个任务形成一波，验证：拿到 A100 大卡发 1 条 + 全部完成后只发 1 条汇总（完成 2 张）
        for idx, jid in enumerate(("w1", "w2")):
            mgr.db.create_job(
                {
                    "id": jid,
                    "status": "queued",
                    "job_type": "txt2img",
                    "model_key": "qwen21",
                    "model_name": "Qwen-Image-2.1 Uncensored (FP8)",
                    "prompt": f"wave {idx + 1}",
                    "effective_prompt": f"wave {idx + 1}",
                    "negative_prompt": "",
                    "width": 1024,
                    "height": 1024,
                    "count": 1,
                    "seed": idx + 1,
                    "steps": 8,
                    "cfg": 1.0,
                    "sampler": "flowmatch_turbo",
                    "clip_skip": 1,
                    "created_at": f"2026-12-16T12:00:0{idx}Z",
                }
            )
        mgr._wake_event.set()
        assert _wait_job(client, "w1")["status"] == "done"
        assert _wait_job(client, "w2")["status"] == "done"

        contents = [p["markdown"]["content"] for _, p in sent]
        assert sum("已接管大卡 GPU" in c for c in contents) == 1
        assert sum("排队任务已全部完成" in c for c in contents) == 1
        assert any("完成：2 张" in c for c in contents)

        # 验证 /api/instance 暴露 latest_notification 供前端共用
        inst = client.get("/api/instance").json()
        assert inst["latest_notification"] is not None
        assert "排队任务已全部完成" in inst["latest_notification"]["title"]

        # 验证保活连续 3 次失败 -> 触发保活 ERROR 通知；若此时远端失联 -> 触发大卡意外丢失通知
        fake_kernel.keepalive_results = [False, False, False]
        assert client.portal.call(mgr._run_keepalive_once) is False
        assert client.portal.call(mgr._run_keepalive_once) is False
        fake_colab.running = False  # 第 3 次失败同时远端消失
        assert client.portal.call(mgr._run_keepalive_once) is False
        contents2 = [p["markdown"]["content"] for _, p in sent]
        assert any("大卡保活连续失败" in c for c in contents2)
        assert any("大卡会话意外丢失" in c for c in contents2)

        # 验证扩展离线超过 10 分钟且有任务等卡 -> 触发离线超时通知
        app.state.grabber._offline_since = time.monotonic() - 700.0
        mgr.state = "starting"
        client.portal.call(mgr._check_grabber_offline_alert)
        contents3 = [p["markdown"]["content"] for _, p in sent]
        assert any("抢卡扩展离线超时" in c for c in contents3)


def test_dynamic_queue_eta_ordering_move_top_switch_no_gpu_and_legacy_exclusion(tmp_path: Path):
    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    fake_kernel.auto_complete = False
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        mgr = app.state.manager
        db = mgr.db
        now = "2026-12-17T01:00:00+00:00"

        # 1. 插入旧执行层样本（无 KERNEL_TIMING / exec_v2，单张 18s）和新执行层样本（净推理 5.5s + transfer 0.5s = 6.0s，哪怕 load 含流水线等待 12s 也不污染）
        db.create_job(
            {
                "id": "legacy_old_1",
                "status": "done",
                "job_type": "txt2img",
                "model_key": "qwen21",
                "model_name": "Qwen",
                "prompt": "old",
                "effective_prompt": "old",
                "negative_prompt": "",
                "width": 1024,
                "height": 1024,
                "count": 1,
                "seed": 1,
                "steps": 8,
                "cfg": 1.0,
                "sampler": "flowmatch_turbo",
                "clip_skip": 1,
                "stage_timings": {"queued": 30.0, "load": 4.0, "generate": 16.0, "transfer": 2.0},
                "gpu_name": "A100",
                "cold_load": False,
                "load_mode": "hot",
                "log": "[manager] TIMING total_s=18.0",
                "created_at": now,
                "started_at": now,
                "finished_at": "2026-12-17T00:50:00+00:00",
            }
        )
        for idx in range(3):
            db.create_job(
                {
                    "id": f"v2_qwen_{idx}",
                    "status": "done",
                    "job_type": "txt2img",
                    "model_key": "qwen21",
                    "model_name": "Qwen",
                    "prompt": "new",
                    "effective_prompt": "new",
                    "negative_prompt": "",
                    "width": 1024,
                    "height": 1024,
                    "count": 1,
                    "seed": idx,
                    "steps": 8,
                    "cfg": 1.0,
                    "sampler": "flowmatch_turbo",
                    "clip_skip": 1,
                    "stage_timings": {
                        "exec_v2": 1,
                        "queued": 25.0,
                        "load": 12.0,  # 流水线预推等待，绝不能污染 hot 估算
                        "net_load_s": 0.0,
                        "generate": 5.5,
                        "generate_per_img_s": 5.5,
                        "transfer": 0.5,
                        "service_s": 6.0,
                    },
                    "gpu_name": "A100",
                    "cold_load": False,
                    "load_mode": "hot",
                    "log": "[manager] KERNEL_TIMING total_s=18.0 load_mode=hot",
                    "created_at": now,
                    "started_at": now,
                    "finished_at": f"2026-12-17T01:00:0{idx}+00:00",
                }
            )
        # 插入一条 SDXL 新执行层样本与一条 switch_s=20s 样本
        db.create_job(
            {
                "id": "v2_sdxl_0",
                "status": "done",
                "job_type": "txt2img",
                "model_key": "realvis",
                "model_name": "RealVis",
                "prompt": "sdxl",
                "effective_prompt": "sdxl",
                "negative_prompt": "",
                "width": 832,
                "height": 1216,
                "count": 1,
                "seed": 1,
                "steps": 30,
                "cfg": 5.0,
                "sampler": "dpmpp",
                "clip_skip": 1,
                "stage_timings": {
                    "exec_v2": 1,
                    "net_load_s": 0.0,
                    "switch_s": 20.0,
                    "generate": 7.5,
                    "generate_per_img_s": 7.5,
                    "transfer": 0.5,
                    "service_s": 8.0,
                },
                "gpu_name": "A100",
                "cold_load": False,
                "load_mode": "hot",
                "log": "[manager] KERNEL_TIMING total_s=8.0 load_mode=hot",
                "created_at": now,
                "started_at": now,
                "finished_at": "2026-12-17T01:00:05+00:00",
            }
        )

        # 验证旧样本被排除：list_completed_timings(only_kernel_v2=True) 只返回 3 条新样本
        v2_rows = db.list_completed_timings("qwen21", "txt2img", gpu_name="A100", load_mode="hot", only_kernel_v2=True)
        assert len(v2_rows) == 3

        # 2. 场景：无 GPU 且无开卡历史 -> 返回 None + "等卡中，时间不确定"
        mgr.state = "stopped"
        fake_colab.active_gpu = None
        for idx, (jid, mkey) in enumerate([("q1", "qwen21"), ("q2", "qwen21"), ("q3", "qwen21")]):
            db.create_job(
                {
                    "id": jid,
                    "status": "queued",
                    "job_type": "txt2img",
                    "model_key": mkey,
                    "model_name": mkey,
                    "prompt": jid,
                    "effective_prompt": jid,
                    "negative_prompt": "",
                    "width": 1024,
                    "height": 1024,
                    "count": 1,
                    "seed": idx,
                    "steps": 8,
                    "cfg": 1.0,
                    "sampler": "flowmatch_turbo",
                    "clip_skip": 1,
                    "created_at": f"2026-12-17T01:05:0{idx}+00:00",
                }
            )
        d_nogpu = mgr.decorate_job(db.get_job("q1"))
        assert d_nogpu["progress"]["estimated_remaining_sec"] is None
        assert "等卡中" in (d_nogpu["progress"]["eta_note"] or "")

        # 3. 场景：A100 在线（热态 qwen21 已常驻），第 1 位用完整 service_s(~6.0s)，
        #    后续流水线排队任务按净推理吞吐(~5.5s/张)累加，严格递增且不重复加回传开销
        mgr.state = "idle"
        fake_colab.active_gpu = "A100"
        mgr._resident_families = {"qwen21"}

        d1 = mgr.decorate_job(db.get_job("q1"))
        e1 = d1["progress"]["estimated_remaining_sec"]
        e2 = mgr.decorate_job(db.get_job("q2"))["progress"]["estimated_remaining_sec"]
        e3 = mgr.decorate_job(db.get_job("q3"))["progress"]["estimated_remaining_sec"]
        assert d1["progress"]["eta_computed_at"] is not None
        assert e1 == pytest.approx(6.0, abs=0.5)
        assert e2 == pytest.approx(11.5, abs=0.5)
        assert e3 == pytest.approx(17.0, abs=0.5)

        # 4. 置顶 q3 后：q3 ETA 立刻变为 ~6s，q1 变为 ~11.5s，q2 变为 ~17s
        db.move_job_to_top("q3")
        assert mgr.decorate_job(db.get_job("q3"))["progress"]["estimated_remaining_sec"] == pytest.approx(6.0, abs=0.5)
        assert mgr.decorate_job(db.get_job("q1"))["progress"]["estimated_remaining_sec"] == pytest.approx(11.5, abs=0.5)
        assert mgr.decorate_job(db.get_job("q2"))["progress"]["estimated_remaining_sec"] == pytest.approx(17.0, abs=0.5)

        # 5. 模型切换：队尾追加一个 SDXL(realvis) 任务
        #    - 在 40GB A100（非双常驻）上：应加上 switch_s=20s -> 17.0 + 20 + 7.5 = 44.5s
        #    - 在 G4 / A100:highmem（双常驻大卡）上：切换耗时为 0 -> 17.0 + 7.5 = 24.5s
        db.create_job(
            {
                "id": "q_sdxl",
                "status": "queued",
                "job_type": "txt2img",
                "model_key": "realvis",
                "model_name": "RealVis",
                "prompt": "sdxl",
                "effective_prompt": "sdxl",
                "negative_prompt": "",
                "width": 832,
                "height": 1216,
                "count": 1,
                "seed": 9,
                "steps": 30,
                "cfg": 5.0,
                "sampler": "dpmpp",
                "clip_skip": 1,
                "created_at": "2026-12-17T01:05:09+00:00",
            }
        )
        e_sdxl_40g = mgr.decorate_job(db.get_job("q_sdxl"))["progress"]["estimated_remaining_sec"]
        assert e_sdxl_40g == pytest.approx(44.5, abs=1.0)

        fake_colab.active_gpu = "G4"
        e_sdxl_g4 = mgr.decorate_job(db.get_job("q_sdxl"))["progress"]["estimated_remaining_sec"]
        assert e_sdxl_g4 == pytest.approx(24.5, abs=1.0)

        # 6. 断连重连中 -> ETA 变为不确定
        mgr._inflight["fake_run"] = {"job": db.get_job("q3")}
        mgr._recover_event.set()
        d_rec = mgr.decorate_job(db.get_job("q1"))
        assert d_rec["progress"]["estimated_remaining_sec"] is None
        assert "重连" in (d_rec["progress"]["eta_note"] or "")
        mgr._recover_event.clear()
        mgr._inflight.clear()











def test_wecom_default_only_pushes_human_action_events(tmp_path: Path):
    from backend.config import NotifyConfig
    from backend.notify import Notifier

    cfg = _make_config(tmp_path)
    cfg.notify = NotifyConfig(enabled=True, wecom_webhook="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=fake")
    sent: list[dict] = []

    async def fake_post(url: str, payload: dict):
        sent.append(payload)
        return {"errcode": 0, "errmsg": "ok"}

    n = Notifier(cfg, post_fn=fake_post)

    async def run():
        assert await n.notify_batch_completed(3, 0, 20.0) is False
        assert await n.notify_job_failed("qwen21", "Qwen", "edit", "boom") is False
        assert await n.notify_big_gpu_acquired("A100", "grabber", 300.0) is False
        assert n.get_latest_event()["event_key"].startswith("big_gpu_acquired")  # 网页通知仍可见
        assert await n.notify_grabber_alert("r1", "captcha", "someone@example.com") is True
        assert await n.notify_grabber_offline_waiting(12, 2) is True

    asyncio.run(run())
    assert len(sent) == 2


def test_sse_events_auth_snapshot_incremental_eta_and_heartbeat(tmp_path: Path):
    """验证 /api/events：鉴权 401、首帧全量 snapshot、心跳注释、增量 job 与 queue_updated ETA 推送。"""
    from backend.schemas import CreateJobRequest

    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    fake_kernel = FakeKernelClient()
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)
    mgr = app.state.manager
    mgr._sse_heartbeat_s = 0.12

    # 1. 未登录访问 /api/events 返回 401
    auth_app = create_app(cfg=cfg, colab_client=FakeColabClient(), kernel_client=FakeKernelClient())
    with TestClient(auth_app) as client:
        r_unauth = client.get("/api/events")
        assert r_unauth.status_code == 401

    # 预置 2 条历史 hot 样本，让后续队列任务能算出确定的 ETA
    now = "2026-12-17T02:00:00+00:00"
    for idx in range(2):
        mgr.db.create_job(
            {
                "id": f"sse_hist_{idx}",
                "status": "done",
                "job_type": "txt2img",
                "model_key": "qwen21",
                "model_name": "Qwen",
                "prompt": "hist",
                "effective_prompt": "hist",
                "negative_prompt": "",
                "width": 1024,
                "height": 1024,
                "count": 1,
                "seed": idx,
                "steps": 8,
                "cfg": 1.0,
                "sampler": "flowmatch_turbo",
                "clip_skip": 1,
                "stage_timings": {
                    "exec_v2": 1,
                    "net_load_s": 0.0,
                    "generate": 5.0,
                    "generate_per_img_s": 5.0,
                    "transfer": 1.0,
                    "service_s": 6.0,
                },
                "gpu_name": "A100",
                "cold_load": False,
                "load_mode": "hot",
                "log": "[manager] KERNEL_TIMING total_s=6.0 load_mode=hot",
                "created_at": now,
                "started_at": now,
                "finished_at": f"2026-12-17T02:00:0{idx + 1}+00:00",
            }
        )
    mgr.state = "idle"
    fake_colab.active_gpu = "A100"
    mgr._resident_families = {"qwen21"}

    def _parse_chunk(raw: str | bytes) -> tuple[str | None, str | None, dict | None]:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        ev_id = None
        ev_type = None
        data_lines: list[str] = []
        for line in text.splitlines():
            if line.startswith(":"):
                return (None, "__comment__", {"raw": line})
            if line.startswith("id:"):
                ev_id = line[3:].strip()
            elif line.startswith("event:"):
                ev_type = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        payload = json.loads("\n".join(data_lines)) if data_lines else None
        return (ev_id, ev_type, payload)

    sse_route = next(r for r in app.routes if getattr(r, "path", None) == "/api/events")

    class _DummyRequest:
        def __init__(self):
            self.disconnected = False

        async def is_disconnected(self) -> bool:
            return self.disconnected

    async def _run():
        req = _DummyRequest()
        resp = await sse_route.endpoint(req, user=cfg.auth.users[0])
        assert resp.media_type == "text/event-stream"
        assert resp.headers.get("X-Accel-Buffering") == "no"
        it = resp.body_iterator

        # 2. 首帧必须是 snapshot
        chunk0 = await asyncio.wait_for(it.__anext__(), timeout=2.0)
        ev_id, ev_type, payload = _parse_chunk(chunk0)
        assert ev_type == "snapshot"
        assert ev_id is not None and int(ev_id) >= 1
        assert "instance" in payload and "jobs" in payload and "server_ts" in payload
        last_id = int(ev_id)

        # 3. 空闲超过 _sse_heartbeat_s 后收到心跳注释
        chunk_hb = await asyncio.wait_for(it.__anext__(), timeout=2.0)
        _, hb_type, hb_payload = _parse_chunk(chunk_hb)
        assert hb_type == "__comment__"
        assert "heartbeat" in hb_payload["raw"]

        # 4. 提交 2 个排队任务并置顶第 2 个，验证增量 job 与 queue_updated 实时送达且 ETA 正确重算
        j1 = mgr.enqueue_job(CreateJobRequest(model_key="qwen21", prompt="p1", count=1, aspect="square", seed=11))
        j2 = mgr.enqueue_job(CreateJobRequest(model_key="qwen21", prompt="p2", count=1, aspect="square", seed=12))
        mgr.move_job_to_top(j2["id"])

        saw_job_event = False
        saw_reordered_queue = False
        for _ in range(20):
            chunk = await asyncio.wait_for(it.__anext__(), timeout=2.0)
            eid, etype, epayload = _parse_chunk(chunk)
            if etype == "__comment__":
                continue
            assert eid is not None and int(eid) > last_id
            last_id = int(eid)
            if etype == "job" and epayload and epayload.get("job", {}).get("id") in (j1["id"], j2["id"]):
                prog = epayload["job"]["progress"]
                assert prog["estimated_remaining_sec"] is not None
                assert prog["eta_computed_at"] is not None
                saw_job_event = True
            if etype == "queue_updated" and epayload:
                by_id = {x["id"]: x for x in epayload.get("jobs", [])}
                if j2["id"] in by_id and j1["id"] in by_id and by_id[j2["id"]]["queue_position"] == 1:
                    e_j2 = by_id[j2["id"]]["progress"]["estimated_remaining_sec"]
                    e_j1 = by_id[j1["id"]]["progress"]["estimated_remaining_sec"]
                    assert e_j2 == pytest.approx(6.0, abs=0.5)
                    assert e_j1 == pytest.approx(11.0, abs=0.5)
                    assert by_id[j2["id"]]["progress"]["eta_computed_at"] is not None
                    saw_reordered_queue = True
                    break

        assert saw_job_event
        assert saw_reordered_queue

        # 5. 客户端断开后生成器退出，订阅者清理
        req.disconnected = True
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(it.__anext__(), timeout=2.0)
        assert len(mgr.events._subscribers) == 0

    asyncio.run(asyncio.wait_for(_run(), timeout=10.0))


def test_session_liveness_disconnect_reconnect_idle_and_startup_loss(tmp_path: Path, caplog):
    """覆盖 4 个会话存活场景：
    1. 长连断开 → 远端确认消失 → 置 stopped + WARNING（含心跳/活动时间）+ big_gpu_lost（网页+SSE，企微默认不推）+ 清理登记；
    2. 长连断开但远端仍在 → 自动重连、保持 idle、不误报 big_gpu_lost；
    3. 服务启动时上次在用大卡已不存在 → WARNING + big_gpu_lost + 清理登记；正常 stop_instance 后重启不误报；
    4. 空闲期间 90s 轻量存活探测（无需等 8 分钟保活周期）即可发现会话静默消失。
    """
    import logging
    from backend.config import NotifyConfig
    from backend.notify import Notifier

    cfg = _make_config(tmp_path)
    cfg.notify = NotifyConfig(enabled=True, wecom_webhook="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=fake")
    wecom_sent: list[dict] = []

    async def fake_post(url: str, payload: dict):
        wecom_sent.append(payload)
        return {"errcode": 0, "errmsg": "ok"}

    notifier = Notifier(cfg, post_fn=fake_post)
    fake_colab = FakeColabClient()
    fake_colab.active_gpu = "G4"
    fake_colab.running = True
    cleaned_endpoints: list[str | None] = []
    fake_colab.get_current_endpoint = lambda *a, **kw: "gpu-g4-s-test-001"  # type: ignore[attr-defined]

    def _fake_cleanup(ep=None):
        cleaned_endpoints.append(ep)
        fake_colab.active_gpu = None
        fake_colab.session_adopted = False

    fake_colab.cleanup_lost_session_records = _fake_cleanup  # type: ignore[attr-defined]

    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)
    mgr = app.state.manager
    mgr.notifier = notifier
    notifier.set_on_event(mgr._schedule_instance_broadcast)

    async def _run():
        # --- 场景 2（先测不断卡）：空闲态长连断开，但远端会话仍在 → 自动重连、不误报 ---
        mgr.state = "idle"
        mgr._last_known_gpu = "G4"
        mgr.last_activity_at = time.time() - 30.0
        mgr._last_keepalive_ok_at = "2026-12-17T01:20:00+00:00"
        mgr._save_active_session_state("G4")
        assert cfg.active_session_path.exists()

        fake_kernel.connected = False
        fake_colab.running = True
        before_connects = fake_kernel.connect_calls
        mgr._on_kernel_disconnect()
        assert mgr._liveness_probe_task is not None
        await asyncio.wait_for(mgr._liveness_probe_task, timeout=3.0)

        assert mgr.state == "idle"
        assert fake_kernel.connect_calls == before_connects + 1
        assert fake_kernel.is_connected is True
        assert notifier.get_latest_event() is None  # 绝不误报 big_gpu_lost

        # --- 场景 1：空闲态长连断开，且远端会话已消失 → 置 stopped + WARNING + big_gpu_lost + SSE + 清理登记 ---
        async with mgr.events.subscribe() as sse_q:
            fake_kernel.connected = False
            fake_colab.running = False
            with caplog.at_level(logging.WARNING, logger="colab_studio.manager"):
                mgr._on_kernel_disconnect()
                assert mgr._liveness_probe_task is not None
                await asyncio.wait_for(mgr._liveness_probe_task, timeout=3.0)

            assert mgr.state == "stopped"
            assert not cfg.active_session_path.exists()
            assert "gpu-g4-s-test-001" in cleaned_endpoints
            latest = notifier.get_latest_event()
            assert latest is not None and latest["event_key"].startswith("big_gpu_lost:")
            assert len(wecom_sent) == 0  # 默认 wecom_events 不推 big_gpu_lost
            assert any(
                "意外丢失" in rec.message and "last_keepalive_ok_at=" in rec.message and "last_activity_at=" in rec.message
                for rec in caplog.records
            )
            # SSE 应收到 instance 事件
            await asyncio.sleep(0.05)
            got_inst = False
            while not sse_q.empty():
                _, etype, _ = sse_q.get_nowait()
                if etype == "instance":
                    got_inst = True
            assert got_inst

        # --- 场景 3a：服务启动时，active_session.json 记录了上次在用 G4，但远端已不存在 → 记 WARNING + big_gpu_lost ---
        notifier2 = Notifier(cfg, post_fn=fake_post)
        fake_colab2 = FakeColabClient()
        fake_colab2.running = False
        cleaned2: list[str | None] = []
        fake_colab2.cleanup_lost_session_records = lambda ep=None: cleaned2.append(ep)  # type: ignore[attr-defined]
        cfg.active_session_path.parent.mkdir(parents=True, exist_ok=True)
        cfg.active_session_path.write_text(
            json.dumps(
                {
                    "session_name": "imgen",
                    "gpu": "G4",
                    "endpoint": "gpu-g4-s-restart-lost",
                    "adopted": True,
                    "last_activity_at": time.time() - 120.0,
                    "last_keepalive_ok_at": "2026-12-17T01:22:00+00:00",
                }
            ),
            encoding="utf-8",
        )
        app2 = create_app(cfg=cfg, colab_client=fake_colab2, kernel_client=FakeKernelClient(fake_colab2))
        mgr2 = app2.state.manager
        mgr2.notifier = notifier2
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="colab_studio.manager"):
            await mgr2._probe_existing_session()
        assert mgr2.state == "stopped"
        assert not cfg.active_session_path.exists()
        assert "gpu-g4-s-restart-lost" in cleaned2
        ev2 = notifier2.get_latest_event()
        assert ev2 is not None and ev2["event_key"].startswith("big_gpu_lost:")
        assert any("上次在用的会话已不存在" in rec.message for rec in caplog.records)

        # --- 场景 3b：正常 stop_instance() 清理 active_session.json，随后重启探测不会误报 ---
        fake_colab2.running = True
        fake_colab2.active_gpu = "G4"
        mgr2.state = "idle"
        mgr2._last_known_gpu = "G4"
        mgr2._save_active_session_state("G4")
        assert cfg.active_session_path.exists()
        await mgr2.stop_instance(reason="手动停止")
        assert not cfg.active_session_path.exists()
        notifier3 = Notifier(cfg, post_fn=fake_post)
        mgr2.notifier = notifier3
        fake_colab2.running = False
        await mgr2._probe_existing_session()
        assert notifier3.get_latest_event() is None

        # --- 场景 4：空闲 watchdog 在 8 分钟保活周期到来之前，通过 90s 轻量存活探测快速发现静默丢失 ---
        notifier4 = Notifier(cfg, post_fn=fake_post)
        fake_colab4 = FakeColabClient()
        fake_colab4.active_gpu = "A100"
        fake_colab4.running = False  # 模拟远端静默消失，且长连未建连（例如刚重启接管）
        app4 = create_app(cfg=cfg, colab_client=fake_colab4, kernel_client=FakeKernelClient(fake_colab4))
        mgr4 = app4.state.manager
        mgr4.notifier = notifier4
        mgr4.state = "idle"
        mgr4._last_known_gpu = "A100"
        mgr4.last_activity_at = time.time() - 1.0
        mgr4._last_liveness_check_at = 0.0
        mgr4._watchdog_tick_seconds = 0.05
        mgr4._idle_liveness_interval_seconds = 0.05
        # 保持默认 480s 保活周期，验证无需等 8 分钟
        assert mgr4.cfg.colab.idle_keepalive_interval_seconds >= 300
        wd_task = asyncio.create_task(mgr4._idle_watchdog())
        try:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and mgr4.state != "stopped":
                await asyncio.sleep(0.05)
            assert mgr4.state == "stopped"
            ev4 = notifier4.get_latest_event()
            assert ev4 is not None and ev4["event_key"].startswith("big_gpu_lost:")
        finally:
            mgr4._stop_event.set()
            await asyncio.wait_for(wd_task, timeout=2.0)

    asyncio.run(asyncio.wait_for(_run(), timeout=15.0))


def test_multiuser_config_migration_plaintext_hash_and_validation(tmp_path: Path, monkeypatch):
    """覆盖配置解析与动态写回：
    - 旧 auth.password_hash 自动迁移到 users:[admin] 并保留注释与顺序；
    - 首次明文（含 Unicode）cost 12 原子写回；
    - $2a/$2b/$2y 三种合法前缀原样保留不重复生成；
    - 非法 $2* 前缀、超 72 字节（配置与登录）、未知字段、重复/非法用户名均拒绝且不改原文件；
    - 写回失败拒绝启动且不改原文件。
    """
    from backend.auth import verify_password
    from backend.config import is_valid_bcrypt_hash, load_config

    base_hash = bcrypt.hashpw(b"old-secret", bcrypt.gensalt(rounds=4)).decode("ascii")
    h_2a = "$2a$" + base_hash[4:]
    h_2b = "$2b$" + base_hash[4:]
    h_2y = "$2y$" + base_hash[4:]

    # 1. 旧 password_hash 自动迁移并保留注释
    legacy_path = tmp_path / "legacy.yaml"
    legacy_yaml = (
        "# 顶层注释保留\n"
        "server:\n"
        f"  data_dir: {tmp_path / 'd1'}\n"
        "auth:\n"
        f"  password_hash: '{h_2b}'\n"
        "  cookie_max_age_days: 15\n"
    )
    legacy_path.write_text(legacy_yaml, encoding="utf-8")
    cfg1 = load_config(legacy_path)
    assert len(cfg1.auth.users) == 1
    assert cfg1.auth.users[0].username == "admin"
    assert cfg1.auth.users[0].role == "admin"
    assert cfg1.auth.users[0].password == h_2b
    rewritten = legacy_path.read_text(encoding="utf-8")
    assert "# 顶层注释保留" in rewritten
    assert "password_hash" not in rewritten
    assert h_2b in rewritten

    # 2. 首次明文（含 Unicode）cost 12 原地写回 + 三种合法 hash 不重复生成
    plain_pw = "你好密码-Plain!2026"
    multi_path = tmp_path / "multi.yaml"
    multi_path.write_text(
        "# 注释不能丢\n"
        "server:\n"
        f"  data_dir: {tmp_path / 'd2'}\n"
        "auth:\n"
        "  users:\n"
        "    - username: admin\n"
        f"      password: '{plain_pw}'\n"
        "      role: admin\n"
        "    - username: u_2a\n"
        f"      password: '{h_2a}'\n"
        "      role: user\n"
        "    - username: u_2y\n"
        f"      password: '{h_2y}'\n"
        "      role: user\n",
        encoding="utf-8",
    )
    cfg2 = load_config(multi_path)
    admin_hash = cfg2.auth.get_user("admin").password
    assert is_valid_bcrypt_hash(admin_hash) and admin_hash.startswith("$2b$12$")
    assert verify_password(plain_pw, admin_hash)
    assert cfg2.auth.get_user("u_2a").password == h_2a
    assert cfg2.auth.get_user("u_2y").password == h_2y
    text_after = multi_path.read_text(encoding="utf-8")
    assert "# 注释不能丢" in text_after
    assert plain_pw not in text_after
    # 再次加载不重复生成 hash
    cfg2_again = load_config(multi_path)
    assert cfg2_again.auth.get_user("admin").password == admin_hash

    # 3. 72 字节边界：72 字节允许，73 字节配置与登录均拒绝
    pw_72 = "a" * 72
    pw_73 = "a" * 73
    p72 = tmp_path / "p72.yaml"
    p72.write_text(
        f"server:\n  data_dir: {tmp_path / 'd3'}\nauth:\n  users:\n    - username: admin\n      password: '{pw_72}'\n      role: admin\n",
        encoding="utf-8",
    )
    cfg72 = load_config(p72)
    h72 = cfg72.auth.get_user("admin").password
    assert verify_password(pw_72, h72) is True
    assert verify_password(pw_73, h72) is False  # 登录端拒绝被截断的超 72 字节输入

    p73 = tmp_path / "p73.yaml"
    p73_raw = f"server:\n  data_dir: {tmp_path / 'd4'}\nauth:\n  users:\n    - username: admin\n      password: '{pw_73}'\n      role: admin\n"
    p73.write_text(p73_raw, encoding="utf-8")
    with pytest.raises(ValueError, match="72"):
        load_config(p73)
    assert p73.read_text(encoding="utf-8") == p73_raw

    # 4. 非法 $2* 前缀拒绝且不改原文件
    bad_hash_path = tmp_path / "bad_hash.yaml"
    bad_hash_raw = (
        f"server:\n  data_dir: {tmp_path / 'd5'}\nauth:\n  users:\n"
        "    - username: admin\n      password: '$2x$12$invalidshort'\n      role: admin\n"
    )
    bad_hash_path.write_text(bad_hash_raw, encoding="utf-8")
    with pytest.raises(ValueError, match="非法"):
        load_config(bad_hash_path)
    assert bad_hash_path.read_text(encoding="utf-8") == bad_hash_raw

    # 5. 未知字段拒绝且不改原文件（即使有明文也不触发写回）
    unknown_path = tmp_path / "unknown.yaml"
    unknown_raw = (
        f"server:\n  data_dir: {tmp_path / 'd6'}\nunknown_top_key: 123\n"
        "auth:\n  users:\n    - username: admin\n      password: 'plaintext-should-not-write'\n      role: admin\n"
    )
    unknown_path.write_text(unknown_raw, encoding="utf-8")
    with pytest.raises(Exception):
        load_config(unknown_path)
    assert unknown_path.read_text(encoding="utf-8") == unknown_raw

    # 6. 重复用户名与非法字符集拒绝
    dup_path = tmp_path / "dup.yaml"
    dup_path.write_text(
        f"server:\n  data_dir: {tmp_path / 'd7'}\nauth:\n  users:\n"
        f"    - username: bob\n      password: '{h_2b}'\n      role: user\n"
        f"    - username: bob\n      password: '{h_2b}'\n      role: user\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="重复用户名"):
        load_config(dup_path)

    bad_user_path = tmp_path / "bad_user.yaml"
    bad_user_path.write_text(
        f"server:\n  data_dir: {tmp_path / 'd8'}\nauth:\n  users:\n"
        f"    - username: '../evil'\n      password: '{h_2b}'\n      role: user\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="用户名"):
        load_config(bad_user_path)

    # 7. 写回失败拒绝启动且不改原文件
    fail_path = tmp_path / "fail_write.yaml"
    fail_raw = f"server:\n  data_dir: {tmp_path / 'd9'}\nauth:\n  users:\n    - username: admin\n      password: 'plain-fail'\n      role: admin\n"
    fail_path.write_text(fail_raw, encoding="utf-8")
    monkeypatch.setattr("backend.config.os.replace", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        load_config(fail_path)
    assert fail_path.read_text(encoding="utf-8") == fail_raw


def test_multiuser_auth_isolation_round_robin_move_top_sse_and_stop_permission(tmp_path: Path):
    """覆盖多用户全链路：
    - 登录/会话校验/删用户后旧 cookie 失效；
    - 跨用户访问任务/图片/文件/缩略图/删除/改图引用均返回 404；
    - 停止实例权限：普通用户 403，admin 200；
    - 全局轮转调度公平性 + 个人置顶不越过他人 + 清空排队只清自己；
    - SSE /api/events 任务事件按用户隔离，实例事件共享。
    """
    cfg = _make_config(tmp_path)
    pw_alice = bcrypt.hashpw(b"alice-secret-pw", bcrypt.gensalt(rounds=4)).decode("ascii")
    cfg.auth.users.append(UserConfig(username="alice", password=pw_alice, role="user"))

    fake_colab = FakeColabClient()
    fake_colab.running = True
    fake_colab.active_gpu = "A100"
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)
    mgr = app.state.manager

    # 先用两个独立 TestClient 验证登录、跨用户 404 隔离、停止实例权限与删除用户失效
    with TestClient(app) as c_admin, TestClient(app) as c_alice:
        r_a = c_admin.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"})
        assert r_a.status_code == 200 and r_a.json()["role"] == "admin"
        r_b = c_alice.post("/api/auth/login", json={"username": "alice", "password": "alice-secret-pw"})
        assert r_b.status_code == 200 and r_b.json()["role"] == "user"

        assert c_admin.get("/api/auth/me").json() == {"authenticated": True, "username": "admin", "role": "admin"}
        assert c_alice.get("/api/auth/me").json() == {"authenticated": True, "username": "alice", "role": "user"}

        # admin 上传一张图，alice 访问/下载/删除/改图引用均返回 404（不暴露存在性）
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), color=(10, 200, 30)).save(buf, format="PNG")
        up_admin = c_admin.post("/api/images/upload", files={"file": ("a.png", buf.getvalue(), "image/png")})
        assert up_admin.status_code == 200
        admin_img_id = up_admin.json()["id"]

        assert c_alice.get("/api/images?include_uploads=true").json()["total"] == 0
        assert c_alice.get(f"/api/images/{admin_img_id}").status_code == 404
        assert c_alice.get(f"/api/images/{admin_img_id}/file").status_code == 404
        assert c_alice.get(f"/api/images/{admin_img_id}/thumb").status_code == 404
        assert c_alice.delete(f"/api/images/{admin_img_id}").status_code == 404
        cross_edit = c_alice.post(
            "/api/jobs",
            json={
                "job_type": "edit",
                "model_key": "qwen21",
                "prompt": "steal image",
                "source_image_id": admin_img_id,
            },
        )
        assert cross_edit.status_code == 404

        # 停止实例权限：alice 403，admin 200
        mgr.state = "idle"
        assert c_alice.post("/api/instance/stop").status_code == 403
        assert c_admin.post("/api/instance/stop").status_code == 200
        assert mgr.state == "stopped"

        # 删掉配置中的 alice 后，alice 的旧 cookie 立刻失效（401）
        cfg.auth.users = [u for u in cfg.auth.users if u.username != "alice"]
        assert c_alice.get("/api/auth/me").json()["authenticated"] is False
        assert c_alice.get("/api/jobs").status_code == 401
        assert c_admin.get("/api/jobs").status_code == 200

    # --- 轮转调度公平性、置顶不越过他人、清空排队只清自己、SSE 按用户隔离 ---
    cfg2 = _make_config(tmp_path / "rr")
    cfg2.auth.users.append(UserConfig(username="alice", password=pw_alice, role="user"))
    app2 = create_app(cfg=cfg2, colab_client=FakeColabClient(), kernel_client=FakeKernelClient())
    mgr2 = app2.state.manager
    db2 = app2.state.db

    # admin 连交 3 个任务，alice 后交 2 个任务
    for idx, (owner, jid, ts) in enumerate(
        [
            ("admin", "a1", "2026-12-17T03:00:01+00:00"),
            ("admin", "a2", "2026-12-17T03:00:02+00:00"),
            ("admin", "a3", "2026-12-17T03:00:03+00:00"),
            ("alice", "b1", "2026-12-17T03:00:04+00:00"),
            ("alice", "b2", "2026-12-17T03:00:05+00:00"),
        ]
    ):
        db2.create_job(
            {
                "id": jid,
                "owner": owner,
                "status": "queued",
                "job_type": "txt2img",
                "model_key": "qwen21",
                "model_name": "Qwen",
                "prompt": jid,
                "effective_prompt": jid,
                "negative_prompt": "",
                "width": 1024,
                "height": 1024,
                "count": 1,
                "seed": idx,
                "steps": 8,
                "cfg": 1.0,
                "sampler": "flowmatch_turbo",
                "clip_skip": 1,
                "created_at": ts,
            }
        )

    # 轮转顺序：a1, b1, a2, b2, a3（alice 的 b1 不会被 admin 的 a2/a3 堵在后面）
    ordered = [j["id"] for j in db2.list_queued_jobs()]
    assert ordered == ["a1", "b1", "a2", "b2", "a3"]

    # alice 置顶 b2：b2 只越过 b1，绝不越过 admin 的 a1
    mgr2.move_job_to_top("b2", owner="alice")
    ordered_after = [j["id"] for j in db2.list_queued_jobs()]
    assert ordered_after == ["a1", "b2", "a2", "b1", "a3"]

    # b2 的全局排位与前面他人任务数准确
    d_b2 = mgr2.decorate_job(db2.get_job("b2"))
    assert d_b2["queue_position"] == 2
    assert d_b2["ahead_total"] == 1
    assert d_b2["ahead_other_users"] == 1
    assert "其中 1 个来自其他用户" in d_b2["progress"]["detail"]

    # 跨用户操作任务返回 ValueError（API 映射为 404）
    with pytest.raises(ValueError):
        mgr2.cancel_job("a1", owner="alice")
    with pytest.raises(ValueError):
        mgr2.move_job_to_top("a1", owner="alice")

    # 清空排队只清自己的
    res_clear = mgr2.clear_queued_jobs(owner="alice")
    assert res_clear["cancelled"] == 2
    assert [j["id"] for j in db2.list_queued_jobs()] == ["a1", "a2", "a3"]

    # SSE 隔离：admin 与 alice 各自订阅，alice 的任务事件不会发给 admin，但 instance 共享
    async def _check_sse():
        async with mgr2.events.subscribe(owner="admin") as q_admin, mgr2.events.subscribe(owner="alice") as q_alice:
            mgr2._broadcast_job("a1")
            mgr2._broadcast_queue_eta()
            await mgr2._broadcast_instance()

            admin_events = []
            while not q_admin.empty():
                admin_events.append(q_admin.get_nowait())
            alice_events = []
            while not q_alice.empty():
                alice_events.append(q_alice.get_nowait())

            # admin 收到 a1 的 job + queue_updated(含 a1/a2/a3) + instance
            assert any(t == "job" and d["job"]["id"] == "a1" for _, t, d in admin_events)
            assert any(t == "instance" for _, t, _ in admin_events)
            # alice 绝不收到 admin 的 job，queue_updated 中也不含 admin 任务，但能收到 instance
            assert not any(t == "job" for _, t, _ in alice_events)
            for _, t, d in alice_events:
                if t == "queue_updated":
                    assert all(j["owner"] == "alice" for j in d["jobs"])
            assert any(t == "instance" for _, t, _ in alice_events)

    asyncio.run(asyncio.wait_for(_check_sse(), timeout=5.0))


def test_admin_endpoints_permissions_global_pin_sse_scope_and_audit(tmp_path: Path, caplog):
    """覆盖管理员独立视图全链路：
    - 普通用户访问全部 /api/admin/* 返回 403；
    - 管理员多维筛选 /api/admin/jobs、/api/admin/images、/api/admin/users 统计；
    - 管理员跨用户下载/删除图片与任务，且普通 /api/jobs & /api/images 仍只看自己；
    - 全局置顶越过用户轮转并记录 last_operator 与 INFO 审计日志；
    - SSE scope=all 仅对 admin 生效，普通用户传 scope=all 依然严格隔离。
    """
    import logging

    cfg = _make_config(tmp_path)
    pw_alice = bcrypt.hashpw(b"alice-secret-pw", bcrypt.gensalt(rounds=4)).decode("ascii")
    cfg.auth.users.append(UserConfig(username="alice", password=pw_alice, role="user"))

    fake_colab = FakeColabClient()
    fake_colab.running = True
    fake_colab.active_gpu = "A100"
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)
    mgr = app.state.manager
    db = app.state.db

    with TestClient(app) as c_admin, TestClient(app) as c_alice:
        assert c_admin.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        assert c_alice.post("/api/auth/login", json={"username": "alice", "password": "alice-secret-pw"}).status_code == 200

        # alice 上传 1 张图，并写入几条历史/排队任务用于验证筛选与统计
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), color=(20, 120, 220)).save(buf, format="PNG")
        up_alice = c_alice.post("/api/images/upload", files={"file": ("alice.png", buf.getvalue(), "image/png")})
        assert up_alice.status_code == 200
        alice_img_id = up_alice.json()["id"]

        for jid, owner, status, model, ts, timings in [
            ("adm_done", "admin", "done", "realvis", "2026-12-17T01:00:00+00:00", {"service_s": 12.5}),
            ("ali_fail", "alice", "failed", "qwen21", "2026-12-17T02:00:00+00:00", {}),
            ("adm_q1", "admin", "queued", "qwen21", "2026-12-17T03:00:01+00:00", {}),
            ("ali_q1", "alice", "queued", "qwen21", "2026-12-17T03:00:02+00:00", {}),
            ("ali_q2", "alice", "queued", "qwen21", "2026-12-17T03:00:03+00:00", {}),
        ]:
            db.create_job(
                {
                    "id": jid,
                    "owner": owner,
                    "status": status,
                    "job_type": "txt2img",
                    "model_key": model,
                    "model_name": model,
                    "prompt": f"prompt-{jid}",
                    "effective_prompt": f"prompt-{jid}",
                    "negative_prompt": "",
                    "width": 1024,
                    "height": 1024,
                    "count": 1,
                    "seed": 1,
                    "steps": 8,
                    "cfg": 1.0,
                    "sampler": "flowmatch_turbo",
                    "clip_skip": 1,
                    "stage_timings": timings,
                    "created_at": ts,
                    "finished_at": ts if status in ("done", "failed") else None,
                }
            )

        # 1. 普通用户访问全部 /api/admin/* 均返回 403
        assert c_alice.get("/api/admin/users").status_code == 403
        assert c_alice.get("/api/admin/jobs").status_code == 403
        assert c_alice.post("/api/admin/jobs/adm_q1/cancel").status_code == 403
        assert c_alice.post("/api/admin/jobs/adm_q1/move-top").status_code == 403
        assert c_alice.post("/api/admin/jobs/ali_fail/retry").status_code == 403
        assert c_alice.delete("/api/admin/jobs/ali_fail").status_code == 403
        assert c_alice.get("/api/admin/images").status_code == 403
        assert c_alice.get(f"/api/admin/images/{alice_img_id}").status_code == 403
        assert c_alice.get(f"/api/admin/images/{alice_img_id}/file").status_code == 403
        assert c_alice.get(f"/api/admin/images/{alice_img_id}/thumb").status_code == 403
        assert c_alice.delete(f"/api/admin/images/{alice_img_id}").status_code == 403

        # 2. 工作台普通接口对 admin 仍然只看自己
        wb_admin_jobs = {j["id"] for j in c_admin.get("/api/jobs").json()["items"]}
        assert "adm_done" in wb_admin_jobs and "ali_fail" not in wb_admin_jobs
        assert c_admin.get(f"/api/images/{alice_img_id}").status_code == 404

        # 3. 管理员 /api/admin/jobs 筛选与 /api/admin/users 统计
        all_jobs = c_admin.get("/api/admin/jobs?limit=20").json()
        assert all_jobs["total"] == 5
        alice_failed = c_admin.get("/api/admin/jobs?owner=alice&status=failed&model_key=qwen21").json()
        assert alice_failed["total"] == 1 and alice_failed["items"][0]["id"] == "ali_fail"
        time_filtered = c_admin.get(
            "/api/admin/jobs?since=2026-12-17T02:30:00%2B00:00&until=2026-12-17T03:00:02%2B00:00"
        ).json()
        assert {j["id"] for j in time_filtered["items"]} == {"adm_q1", "ali_q1"}

        users_stat = {u["username"]: u for u in c_admin.get("/api/admin/users").json()["items"]}
        assert users_stat["admin"]["job_count"] == 2
        assert users_stat["admin"]["total_gpu_service_sec"] == 12.5
        assert users_stat["alice"]["job_count"] == 3
        assert users_stat["alice"]["failed_count"] == 1

        # 4. 管理员查看与下载他人图片
        assert c_admin.get("/api/admin/images?owner=alice&include_uploads=true").json()["total"] == 1
        assert c_admin.get(f"/api/admin/images/{alice_img_id}").status_code == 200
        assert c_admin.get(f"/api/admin/images/{alice_img_id}/file").status_code == 200
        assert c_admin.get(f"/api/admin/images/{alice_img_id}/thumb").status_code == 200

        # 5. 全局置顶（越过轮转）：原顺序 adm_q1, ali_q1, ali_q2 -> 全局置顶 ali_q2 后 ali_q2 排第 1
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="colab_studio.manager"):
            r_pin = c_admin.post("/api/admin/jobs/ali_q2/move-top")
            assert r_pin.status_code == 200
            assert r_pin.json()["queue_position"] == 1
            assert r_pin.json()["last_operator"] == "admin"
            assert [j["id"] for j in db.list_queued_jobs()] == ["ali_q2", "adm_q1", "ali_q1"]

            # 跨用户取消、删除任务、删除图片均写审计日志
            r_cancel = c_admin.post("/api/admin/jobs/ali_q1/cancel")
            assert r_cancel.status_code == 200
            assert r_cancel.json()["status"] == "cancelled"
            assert r_cancel.json()["last_operator"] == "admin"

            r_del_job = c_admin.delete("/api/admin/jobs/ali_fail")
            assert r_del_job.status_code == 200
            assert db.get_job("ali_fail") is None

            r_del_img = c_admin.delete(f"/api/admin/images/{alice_img_id}")
            assert r_del_img.status_code == 200
            assert db.get_image(alice_img_id) is None

        audit_msgs = [rec.message for rec in caplog.records if "管理员操作:" in rec.message]
        assert any("action=global_move_top" in m and "target_owner=alice" in m and "object_id=ali_q2" in m for m in audit_msgs)
        assert any("action=cancel" in m and "target_owner=alice" in m and "object_id=ali_q1" in m for m in audit_msgs)
        assert any("action=delete" in m and "object_type=job" in m and "object_id=ali_fail" in m for m in audit_msgs)
        assert any("action=delete" in m and "object_type=image" in m and f"object_id={alice_img_id}" in m for m in audit_msgs)

    # 6. SSE scope=all：仅 admin 可订阅全员事件，普通用户传 scope=all 仍只收自己
    cfg2 = _make_config(tmp_path / "sse_scope")
    cfg2.auth.users.append(UserConfig(username="alice", password=pw_alice, role="user"))
    app2 = create_app(cfg=cfg2, colab_client=FakeColabClient(), kernel_client=FakeKernelClient())
    mgr2 = app2.state.manager
    sse_route = next(r for r in app2.routes if getattr(r, "path", None) == "/api/events")

    class _DummyReq:
        def __init__(self):
            self.disconnected = False

        async def is_disconnected(self) -> bool:
            return self.disconnected

    async def _check_sse_scope():
        from backend.schemas import CreateJobRequest

        req_admin = _DummyReq()
        req_alice = _DummyReq()
        resp_admin = await sse_route.endpoint(req_admin, scope="all", user=cfg2.auth.get_user("admin"))
        resp_alice = await sse_route.endpoint(req_alice, scope="all", user=cfg2.auth.get_user("alice"))
        it_admin = resp_admin.body_iterator
        it_alice = resp_alice.body_iterator

        # 消费各自首帧 snapshot
        await asyncio.wait_for(it_admin.__anext__(), timeout=2.0)
        await asyncio.wait_for(it_alice.__anext__(), timeout=2.0)

        # admin 提交一个任务，alice（即使传了 scope=all）绝不能收到；alice 提交一个任务，admin(scope=all) 必须收到
        j_admin = mgr2.enqueue_job(CreateJobRequest(model_key="qwen21", prompt="secret-admin"), owner="admin")
        j_alice = mgr2.enqueue_job(CreateJobRequest(model_key="qwen21", prompt="secret-alice"), owner="alice")

        # admin 流应收到 j_alice 的事件
        seen_alice_in_admin = False
        for _ in range(10):
            chunk = await asyncio.wait_for(it_admin.__anext__(), timeout=2.0)
            text = chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
            if j_alice["id"] in text:
                seen_alice_in_admin = True
                break
        assert seen_alice_in_admin

        # alice 流里绝不能出现 j_admin["id"] 或 "secret-admin"
        for _ in range(4):
            try:
                chunk = await asyncio.wait_for(it_alice.__anext__(), timeout=0.3)
            except asyncio.TimeoutError:
                break
            text = chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
            assert j_admin["id"] not in text
            assert "secret-admin" not in text

        req_admin.disconnected = True
        req_alice.disconnected = True
        await it_admin.aclose()
        await it_alice.aclose()

    asyncio.run(asyncio.wait_for(_check_sse_scope(), timeout=10.0))


def test_user_preferences_crud_and_isolation(tmp_path: Path):
    """覆盖用户偏好 GET/PUT /api/me/preferences：默认值、持久化更新、多用户隔离与未登录 401。"""
    cfg = _make_config(tmp_path)
    pw_alice = bcrypt.hashpw(b"alice-secret-pw", bcrypt.gensalt(rounds=4)).decode("ascii")
    cfg.auth.users.append(UserConfig(username="alice", password=pw_alice, role="user"))
    app = create_app(cfg=cfg, colab_client=FakeColabClient(), kernel_client=FakeKernelClient())

    with TestClient(app) as c_anon, TestClient(app) as c_admin, TestClient(app) as c_alice:
        # 1. 未登录返回 401
        assert c_anon.get("/api/me/preferences").status_code == 401
        assert c_anon.put("/api/me/preferences", json={"desktop_notify": {"enabled": False}}).status_code == 401

        assert c_admin.post("/api/auth/login", json={"username": "admin", "password": "test-secret-pw"}).status_code == 200
        assert c_alice.post("/api/auth/login", json={"username": "alice", "password": "alice-secret-pw"}).status_code == 200

        # 2. 默认值：模糊缩略图关、桌面通知总开关开、两类均开
        default_expected = {
            "blur_thumbs": False,
            "desktop_notify": {"enabled": True, "jobs": True, "instance": True},
        }
        assert c_admin.get("/api/me/preferences").json() == default_expected
        assert c_alice.get("/api/me/preferences").json() == default_expected

        # 3. alice 开启模糊缩略图并关闭任务通知，不影响 admin
        r_upd = c_alice.put(
            "/api/me/preferences",
            json={"blur_thumbs": True, "desktop_notify": {"enabled": True, "jobs": False, "instance": True}},
        )
        assert r_upd.status_code == 200
        assert r_upd.json() == {
            "blur_thumbs": True,
            "desktop_notify": {"enabled": True, "jobs": False, "instance": True},
        }
        assert c_alice.get("/api/me/preferences").json() == {
            "blur_thumbs": True,
            "desktop_notify": {"enabled": True, "jobs": False, "instance": True},
        }
        assert c_admin.get("/api/me/preferences").json() == default_expected

        # 4. admin 关闭总开关，持久化且不影响 alice
        r_adm = c_admin.put(
            "/api/me/preferences",
            json={"blur_thumbs": False, "desktop_notify": {"enabled": False, "jobs": True, "instance": False}},
        )
        assert r_adm.status_code == 200
        assert c_admin.get("/api/me/preferences").json() == {
            "blur_thumbs": False,
            "desktop_notify": {"enabled": False, "jobs": True, "instance": False},
        }
        assert c_alice.get("/api/me/preferences").json() == {
            "blur_thumbs": True,
            "desktop_notify": {"enabled": True, "jobs": False, "instance": True},
        }


def test_session_check_unknown_does_not_lose_reuse_existing_and_grab_terminal(tmp_path: Path):
    """覆盖本次 14:12–14:15 连环误判的全部防线：
    1. colab sessions 返回 rc=1（凭证/网络抖动）→ check_session_state='unknown'，不判丢失、不发 big_gpu_lost；
    2. 任务执行中断连 + 查询 unknown → 重试后不判丢失，直接重连内核并续收成功；
    3. start_session() 同名 [imgen] 会话在线且有 GPU → 直接复用，绝不调 adopt 或 grabber；
    4. grab_and_adopt() 收到 blocked 终止态立即退出（不傻等 40 分钟）；收到 already_connected 直接复用/接管。
    """
    from backend.colab import ColabClient, SessionCheckError
    from backend.grabber import GrabberHub

    cfg = _make_config(tmp_path)
    cfg.grabber.enabled = True
    cfg.grabber.token = "tok-test"
    cfg.grabber.max_minutes = 60

    # --- 1. ColabClient.check_session_state 三态 & start_session 同名会话复用 ---
    client = ColabClient(cfg)

    async def fake_run_err(*args, **kwargs):
        return 1, "No valid default credentials found."

    client._run = fake_run_err  # type: ignore[assignment]
    assert asyncio.run(client.check_session_state()) == "unknown"
    with pytest.raises(SessionCheckError):
        asyncio.run(client.session_exists())

    # 同名会话在线时，start_session 直接复用，不调 adopt 也不调 grabber
    async def fake_run_alive(*args, **kwargs):
        if len(args) >= 2 and args[1] == "sessions":
            return 0, f"[{cfg.colab.session_name}] gpu-g4-s-use5a3-2x2weismsensf | Hardware: G4 | Shape: Standard | Variant: GPU\n"
        return 0, "ok"

    client._run = fake_run_alive  # type: ignore[assignment]
    adopt_called = {"n": 0}
    grab_called = {"n": 0}

    async def fail_if_adopt(*args, **kwargs):
        adopt_called["n"] += 1
        return None

    class _DummyGrabber:
        def is_online(self):
            return True

        async def grab_and_adopt(self, *args, **kwargs):
            grab_called["n"] += 1
            return "H100"

    client.adopt_best_web_gpu_session = fail_if_adopt  # type: ignore[assignment]
    out_reuse = asyncio.run(client.start_session(grabber=_DummyGrabber()))
    assert "reused G4" in out_reuse
    assert client.active_gpu == "G4"
    assert client.last_alloc_source == "复用已有会话"
    assert adopt_called["n"] == 0
    assert grab_called["n"] == 0

    # --- 2. manager 遇到 unknown：空闲断连不判丢失；任务中断连重试后仍 unknown 则直接重连续收 ---
    fake_colab = FakeColabClient()
    fake_colab.active_gpu = "G4"
    fake_colab.running = True
    check_calls = {"n": 0}

    async def unknown_check():
        check_calls["n"] += 1
        return "unknown"

    fake_colab.check_session_state = unknown_check  # type: ignore[attr-defined]
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)
    mgr = app.state.manager
    mgr._session_check_retries = 3
    mgr._session_check_retry_delay_s = 0.01

    async def _test_manager_unknown():
        mgr.state = "idle"
        mgr._last_known_gpu = "G4"
        mgr.last_activity_at = time.time() - 10.0
        await mgr._probe_liveness_and_recover("内核长连断开")
        # 应重试 3 次，且保持 idle，不触发 big_gpu_lost
        assert check_calls["n"] == 3
        assert mgr.state == "idle"
        assert mgr.notifier.get_latest_event() is None

        # 进行中任务遇到 WS 断连 + sessions 查询 unknown → 直接重连并 query 续收，绝不判失败
        mgr.db.create_job(
            {
                "id": "j_jitter",
                "owner": "admin",
                "status": "running",
                "job_type": "txt2img",
                "model_key": "qwen21",
                "model_name": "Qwen",
                "prompt": "jitter",
                "effective_prompt": "jitter",
                "negative_prompt": "",
                "width": 1024,
                "height": 1024,
                "count": 1,
                "seed": 1,
                "steps": 8,
                "cfg": 1.0,
                "sampler": "flowmatch_turbo",
                "clip_skip": 1,
                "created_at": "2026-12-17T06:12:00+00:00",
                "started_at": "2026-12-17T06:12:01+00:00",
            }
        )
        fake_kernel.query_states["j_jitter"] = {"status": "running"}
        mgr._inflight["j_jitter"] = {"job": mgr.db.get_job("j_jitter"), "payload": {}, "inputs": []}
        mgr.state = "busy"
        mgr._recover_event.set()
        await mgr._recover_inflight_after_disconnect()
        assert mgr.db.get_job("j_jitter")["status"] == "running"  # 未被误判 failed
        assert fake_kernel.is_connected is True
        assert mgr.notifier.get_latest_event() is None

    asyncio.run(asyncio.wait_for(_test_manager_unknown(), timeout=5.0))

    # --- 3. GrabberHub：收到 blocked 立即返回 None；收到 already_connected 立即复用并回 adopted ---
    async def _test_grab_states():
        hub = GrabberHub(cfg)
        sent_msgs: list[dict] = []

        class _FakeWs:
            async def send_text(self, s: str):
                sent_msgs.append(json.loads(s))

        hub._ws = _FakeWs()  # type: ignore[assignment]

        # 3a. blocked 终止态秒级返回 None（不等 60 分钟）
        async def _send_blocked():
            await asyncio.sleep(0.05)
            rid = hub._active_grab["request_id"]
            await hub._dispatch_message(
                {"type": "status", "request_id": rid, "state": "blocked", "attempt": 1, "detail": "菜单中未找到目标项"}
            )

        t_blk = asyncio.create_task(_send_blocked())
        t0 = time.monotonic()
        res_blk = await asyncio.wait_for(hub.grab_and_adopt(fake_colab), timeout=2.0)
        elapsed_blk = time.monotonic() - t0
        await t_blk
        assert res_blk is None
        assert elapsed_blk < 1.0

        # 3b. already_connected 立即复用同名在线会话并回发 adopted
        async def alive_check():
            fake_colab.active_gpu = "G4"
            return "alive"

        fake_colab.check_session_state = alive_check  # type: ignore[attr-defined]
        sent_msgs.clear()

        async def _send_already():
            await asyncio.sleep(0.05)
            rid = hub._active_grab["request_id"]
            await hub._dispatch_message(
                {"type": "status", "request_id": rid, "state": "already_connected", "gpu": "G4", "detail": "已连接 G4"}
            )

        t_ac = asyncio.create_task(_send_already())
        res_ac = await asyncio.wait_for(hub.grab_and_adopt(fake_colab), timeout=2.0)
        await t_ac
        assert res_ac == "G4"
        assert any(m.get("type") == "adopted" and m.get("gpu") == "G4" for m in sent_msgs)

    asyncio.run(asyncio.wait_for(_test_grab_states(), timeout=5.0))


def test_shutdown_stops_dispatching_queued_jobs(tmp_path: Path):
    """设置停止标志/调用 shutdown 后，调度循环绝不再从 queued 取出新任务，queued 保持 queued。"""
    cfg = _make_config(tmp_path)
    fake_colab = FakeColabClient()
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)
    mgr = app.state.manager

    async def _run():
        # 先置停止标志（模拟 shutdown 开始），再入队任务并启动 _worker_loop
        mgr._shutting_down = True
        mgr._stop_event.set()
        mgr.db.create_job(
            {
                "id": "q_stay_queued",
                "owner": "admin",
                "status": "queued",
                "job_type": "txt2img",
                "model_key": "qwen21",
                "model_name": "Qwen",
                "prompt": "do not dispatch during shutdown",
                "effective_prompt": "do not dispatch during shutdown",
                "negative_prompt": "",
                "width": 1024,
                "height": 1024,
                "count": 1,
                "seed": 1,
                "steps": 8,
                "cfg": 1.0,
                "sampler": "flowmatch_turbo",
                "clip_skip": 1,
                "created_at": "2026-12-17T06:28:00+00:00",
            }
        )
        await asyncio.wait_for(mgr._worker_loop(), timeout=2.0)
        assert mgr.db.get_job("q_stay_queued")["status"] == "queued"

        # 直接调用 _dispatch_job 也会被停止标志拦截，绝不改为 running
        ok = await mgr._dispatch_job(mgr.db.get_job("q_stay_queued"))
        assert ok is False
        assert mgr.db.get_job("q_stay_queued")["status"] == "queued"
        assert len(fake_kernel.submitted_jobs) == 0

    asyncio.run(asyncio.wait_for(_run(), timeout=5.0))



def test_colab_studio_home_decoupling_and_legacy_db_compat(tmp_path: Path, monkeypatch):
    """COLAB_STUDIO_HOME 应决定 config.yaml / .env / .gcloud / .colab / data 路径，且自动兼容旧 imgen.db。"""
    from backend.config import hash_plaintext_password, load_config

    home_dir = tmp_path / "studio_home"
    home_dir.mkdir(parents=True)
    (home_dir / ".env").write_text('HF_TOKEN="hf_test_from_home"\n', encoding="utf-8")
    cfg_file = home_dir / "config.yaml"
    cfg_file.write_text(
        "\n".join(
            [
                "server:",
                "  data_dir: ./data",
                "auth:",
                "  users:",
                "    - username: admin",
                f"      password: {hash_plaintext_password('secret123')}",
                "      role: admin",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("COLAB_STUDIO_HOME", str(home_dir))
    monkeypatch.delenv("COLAB_STUDIO_CONFIG", raising=False)
    monkeypatch.delenv("IMGEN_CONFIG", raising=False)
    monkeypatch.delenv("HF_TOKEN", raising=False)

    cfg = load_config()
    assert cfg.home_path == home_dir.resolve()
    assert cfg.data_path == (home_dir / "data").resolve()
    assert cfg.db_path == (home_dir / "data" / "colab_studio.db").resolve()
    assert cfg.resolved_hf_token == "hf_test_from_home"

    # 若存在旧 imgen.db 且尚无 colab_studio.db，应自动复用 imgen.db
    legacy_db = cfg.data_path / "imgen.db"
    legacy_db.write_bytes(b"")
    assert cfg.db_path == legacy_db.resolve()

    # ColabClient 与 ColabKernelClient 的私有路径均应指向 COLAB_STUDIO_HOME
    client = ColabClient(cfg)
    assert client.sessions_file == (home_dir / ".colab" / "sessions.json").resolve()
    env = client._base_env()
    assert env["COLAB_STUDIO_HOME"] == str(home_dir.resolve())
    assert env["CLOUDSDK_CONFIG"] == str((home_dir / ".gcloud").resolve())


def test_session_events_ws_ingest_retention_and_admin_api(tmp_path: Path):
    """验证扩展 page_event / page_events_batch 上报、幂等 ack、截图落盘、保留策略淘汰与 /api/admin/session-events 权限。"""
    import base64

    cfg = _make_config(tmp_path, password="adminpass")
    pw_alice = bcrypt.hashpw(b"alicepass", bcrypt.gensalt(rounds=4)).decode("ascii")
    cfg.auth.users.append(UserConfig(username="alice", password=pw_alice, role="user"))
    cfg.grabber.enabled = True
    cfg.grabber.token = "tok-timeline-test"
    fake_colab = FakeColabClient()
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)

    # 构造合法最小 1x1 PNG base64
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=(12, 34, 56)).save(buf, format="PNG")
    tiny_png_b64 = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    with TestClient(app) as client:
        # 1. 扩展经 WS 上报 page_event（含截图）与 page_events_batch（含重复 event_id 幂等校验）
        with client.websocket_connect("/api/grabber/ws") as ws:
            ws.send_json({"type": "hello", "token": "tok-timeline-test", "version": "1.3.0", "account": "ext@example.com"})
            hello_ok = ws.receive_json()
            assert hello_ok["type"] == "hello_ok"

            ws.send_json(
                {
                    "type": "page_event",
                    "event_id": "evt_inactivity_01",
                    "event_type": "inactivity_prompt",
                    "severity": "warning",
                    "occurred_at": "2026-12-18T03:00:00+00:00",
                    "gpu": "G4",
                    "endpoint": "gpu-g4-test-1",
                    "conn_state": "connected",
                    "tab_visible": True,
                    "tab_active": True,
                    "summary": "检测到 Colab 无活动提示",
                    "detail_text": "Are you still there?",
                    "screenshot_b64": tiny_png_b64,
                    "meta": {"dialog_kind": "inactivity"},
                }
            )
            ack1 = ws.receive_json()
            assert ack1 == {"type": "event_ack", "event_ids": ["evt_inactivity_01"]}

            # 离线补传批次（含重复 evt_inactivity_01 + 新事件 evt_drop_02）
            ws.send_json(
                {
                    "type": "page_events_batch",
                    "events": [
                        {
                            "event_id": "evt_inactivity_01",
                            "event_type": "inactivity_prompt",
                            "severity": "warning",
                            "occurred_at": "2026-12-18T03:00:00+00:00",
                            "summary": "duplicate",
                        },
                        {
                            "event_id": "evt_drop_02",
                            "event_type": "conn_state_changed",
                            "severity": "warning",
                            "occurred_at": "2026-12-18T03:01:00+00:00",
                            "gpu": "G4",
                            "conn_state": "disconnected",
                            "tab_visible": False,
                            "tab_active": False,
                            "summary": "连接断开",
                            "screenshot_note": "tab_not_active",
                        },
                    ],
                }
            )
            ack2 = ws.receive_json()
            assert ack2["type"] == "event_ack"
            assert set(ack2["event_ids"]) == {"evt_inactivity_01", "evt_drop_02"}

        # 2. 服务端写入一条会话事件
        app.state.manager._record_server_event(
            "session_lost",
            "远端会话意外丢失（G4）",
            severity="error",
            gpu="G4",
            endpoint="gpu-g4-test-1",
            conn_state="disconnected",
        )

        # 3. 普通用户无权访问（403）
        assert client.post("/api/auth/login", json={"username": "alice", "password": "alicepass"}).status_code == 200
        assert client.get("/api/admin/session-events").status_code == 403
        assert client.get("/api/admin/session-events/evt_inactivity_01/screenshot").status_code == 403

        # 4. 管理员可查询时间线、筛选并获取截图
        assert client.post("/api/auth/login", json={"username": "admin", "password": "adminpass"}).status_code == 200
        res_all = client.get("/api/admin/session-events?limit=50")
        assert res_all.status_code == 200
        body = res_all.json()
        ids = [it["id"] for it in body["items"]]
        assert ids.count("evt_inactivity_01") == 1  # 幂等去重生效
        assert "evt_drop_02" in ids
        assert any(it["source"] == "server" and it["event_type"] == "session_lost" for it in body["items"])
        assert any(it["source"] == "extension" and it["event_type"] == "ext_connected" for it in body["items"])

        # 按类型筛选
        res_inact = client.get("/api/admin/session-events?event_type=inactivity_prompt")
        assert res_inact.status_code == 200
        assert res_inact.json()["total"] == 1
        inact_item = res_inact.json()["items"][0]
        assert inact_item["has_screenshot"] is True
        assert inact_item["detail_text"] == "Are you still there?"

        # 读取截图
        shot_res = client.get("/api/admin/session-events/evt_inactivity_01/screenshot")
        assert shot_res.status_code == 200
        assert shot_res.headers["content-type"].startswith("image/png")
        assert shot_res.content.startswith(b"\x89PNG\r\n\x1a\n")

        # 无截图事件返回 404
        assert client.get("/api/admin/session-events/evt_drop_02/screenshot").status_code == 404

        # 5. 验证保留策略淘汰（max_screenshots=1 & max_rows=2）
        db = app.state.db
        for idx in range(3):
            db.record_session_event(
                event_id=f"prune_ev_{idx}",
                source="extension",
                event_type="dialog_shown",
                occurred_at=f"2099-12-18T04:0{idx}:00+00:00",
                summary=f"ev {idx}",
                screenshot_b64=tiny_png_b64,
                screenshots_dir=cfg.session_events_path,
                max_rows=2,
                max_screenshots=1,
            )
        rem_items, rem_total = db.list_session_events(limit=20)
        assert rem_total == 2
        with_shots = [x for x in rem_items if x["has_screenshot"]]
        assert len(with_shots) == 1
        assert with_shots[0]["id"] == "prune_ev_2"
        assert not (cfg.session_events_path / "prune_ev_0.png").exists()
        assert not (cfg.session_events_path / "prune_ev_1.png").exists()
        assert (cfg.session_events_path / "prune_ev_2.png").exists()


def test_grabber_session_policy_and_auto_reconnect_notifications(tmp_path: Path):
    """验证 session_policy 下发、停机切换 managed_active=False、以及自动重连成功不推企微、失败/新VM推企微告警。"""
    from backend.notify import Notifier

    cfg = _make_config(tmp_path, password="adminpass")
    cfg.grabber.enabled = True
    cfg.grabber.token = "tok-policy-test"
    cfg.grabber.auto_reconnect_on_inactivity = True
    cfg.notify.enabled = True
    cfg.notify.wecom_webhook = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=fake"

    sent_wecom: list[dict] = []
    fake_colab = FakeColabClient()
    fake_kernel = FakeKernelClient(colab_mirror=fake_colab)
    app = create_app(cfg=cfg, colab_client=fake_colab, kernel_client=fake_kernel)
    app.state.notifier._post_fn = lambda url, payload: sent_wecom.append(payload) or {"errcode": 0}

    with TestClient(app) as client:
        hub = app.state.grabber
        mgr = app.state.manager
        # 模拟服务端已托管一台 A100（真实走 manager -> grabber 同步链路）
        mgr.state = "idle"
        fake_colab.active_gpu = "A100:highmem"
        fake_colab.get_current_endpoint = lambda: "gpu-a100-ep1"  # type: ignore[method-assign]
        mgr._sync_grabber_policy()

        with client.websocket_connect("/api/grabber/ws") as ws:
            ws.send_json({"type": "hello", "token": "tok-policy-test", "version": "1.4.0", "account": "ext@example.com"})
            hello_ok = ws.receive_json()
            assert hello_ok["type"] == "hello_ok"
            pol = hello_ok["session_policy"]
            assert pol["type"] == "session_policy"
            assert pol["auto_reconnect_on_inactivity"] is True
            assert pol["managed_active"] is True
            assert pol["managed_endpoint"] == "gpu-a100-ep1"

            # 1. 成功回到同一 VM：应入库且 ack，但不推企业微信
            ws.send_json(
                {
                    "type": "page_event",
                    "event_id": "ar_ok_1",
                    "event_type": "auto_reconnect_result",
                    "severity": "info",
                    "gpu": "A100",
                    "endpoint": "gpu-a100-ep1",
                    "conn_state": "connected",
                    "summary": "自动重连成功，回到同一 VM",
                    "meta": {"before_endpoint": "gpu-a100-ep1", "after_endpoint": "gpu-a100-ep1", "same_vm": True, "duration_ms": 1200},
                }
            )
            assert ws.receive_json() == {"type": "event_ack", "event_ids": ["ar_ok_1"]}
            assert len(sent_wecom) == 0

            # 2. 变成新 VM：应触发企业微信告警
            ws.send_json(
                {
                    "type": "page_event",
                    "event_id": "ar_newvm_2",
                    "event_type": "auto_reconnect_result",
                    "severity": "warning",
                    "gpu": "A100",
                    "endpoint": "gpu-a100-ep2",
                    "conn_state": "connected",
                    "summary": "自动重连变成新 VM",
                    "meta": {"before_endpoint": "gpu-a100-ep1", "after_endpoint": "gpu-a100-ep2", "same_vm": False, "duration_ms": 5000},
                }
            )
            assert ws.receive_json() == {"type": "event_ack", "event_ids": ["ar_newvm_2"]}
            assert len(sent_wecom) == 1
            assert "新 VM" in sent_wecom[0]["markdown"]["content"]

            # 3. 连续失败（severity=error）：应触发企业微信告警
            ws.send_json(
                {
                    "type": "page_event",
                    "event_id": "ar_fail_3",
                    "event_type": "auto_reconnect_result",
                    "severity": "error",
                    "gpu": "A100",
                    "endpoint": "gpu-a100-ep1",
                    "conn_state": "disconnected",
                    "summary": "自动重连连续 2 次失败",
                    "meta": {"before_endpoint": "gpu-a100-ep1", "after_endpoint": None, "same_vm": False, "reason": "timeout"},
                }
            )
            assert ws.receive_json() == {"type": "event_ack", "event_ids": ["ar_fail_3"]}
            assert len(sent_wecom) == 2
            assert "自动重连失败" in sent_wecom[1]["markdown"]["content"]

        # 4. 服务端停机时，策略应立即切为 managed_active=False
        hub.update_session_policy(managed_active=False, managed_endpoint=None, managed_gpu=None)
        pol_stopped = hub.get_session_policy()
        assert pol_stopped["managed_active"] is False
        assert pol_stopped["managed_endpoint"] is None
