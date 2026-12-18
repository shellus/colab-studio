from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile, WebSocket
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .auth import (
    clear_session_cookie,
    get_current_user,
    require_admin,
    require_auth,
    set_session_cookie,
    verify_password,
)
from .colab import ColabClient
from .config import AppConfig, PROJECT_ROOT, UserConfig, load_config
from .db import Database
from .events import format_sse_event
from .grabber import GrabberHub
from .manager import InstanceManager, ResourceNotFoundError, UploadTooLargeError
from .notify import Notifier
from .schemas import CreateJobRequest, InstanceStatusResponse, LoginRequest, ModelInfoResponse, UserPreferences

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


def create_app(
    cfg: Optional[AppConfig] = None,
    colab_client: Optional[ColabClient] = None,
    kernel_client: Optional[object] = None,
    notifier: Optional[Notifier] = None,
) -> FastAPI:
    app_cfg = cfg or load_config()
    db = Database(app_cfg.db_path)
    colab = colab_client or ColabClient(app_cfg)
    app_notifier = notifier or Notifier(app_cfg)
    grabber = GrabberHub(
        app_cfg,
        notifier=app_notifier,
        db=db,
        screenshots_dir=app_cfg.session_events_path,
    )
    manager = InstanceManager(app_cfg, db, colab, grabber=grabber, kernel=kernel_client, notifier=app_notifier)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await manager.start()
        try:
            yield
        finally:
            await manager.shutdown()
            db.close()

    app = FastAPI(title="colab-studio", lifespan=lifespan)
    app.state.config = app_cfg
    app.state.db = db
    app.state.colab = colab
    app.state.notifier = app_notifier
    app.state.grabber = grabber
    app.state.manager = manager

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.websocket("/api/grabber/ws")
    async def grabber_ws(websocket: WebSocket):
        await app.state.grabber.handle_websocket(websocket)

    @app.get("/api/auth/me")
    async def auth_me(request: Request):
        user = get_current_user(request, app.state.config)
        if user is None:
            return {"authenticated": False, "username": None, "role": None}
        return {"authenticated": True, "username": user.username, "role": user.role}

    @app.post("/api/auth/login")
    async def auth_login(body: LoginRequest, request: Request, response: Response):
        user = app.state.config.auth.get_user(body.username.strip())
        if user is None or not verify_password(body.password, user.password):
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        set_session_cookie(request, response, app.state.config, user.username)
        return {"ok": True, "username": user.username, "role": user.role}

    @app.post("/api/auth/logout")
    async def auth_logout(response: Response):
        clear_session_cookie(response)
        return {"ok": True}

    @app.get("/api/me/preferences", response_model=UserPreferences)
    async def get_my_preferences(user: UserConfig = Depends(require_auth)):
        return app.state.db.get_user_preferences(user.username)

    @app.put("/api/me/preferences", response_model=UserPreferences)
    async def update_my_preferences(
        body: UserPreferences,
        user: UserConfig = Depends(require_auth),
    ):
        return app.state.db.set_user_preferences(user.username, body.model_dump())

    @app.get("/api/events")
    async def stream_events(
        request: Request,
        scope: str = Query(default="self"),
        user: UserConfig = Depends(require_auth),
    ):
        mgr = app.state.manager
        # 仅管理员显式请求 scope=all（/admin 页）时推送全员任务事件；普通用户永远只收自己的
        sub_owner: Optional[str] = None if (user.role == "admin" and scope == "all") else user.username

        async def _gen():
            async with mgr.events.subscribe(owner=sub_owner) as queue:
                snap = await mgr.build_snapshot(job_limit=30, owner=sub_owner)
                yield format_sse_event(mgr.events.next_seq(), "snapshot", snap)
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        seq, ev_type, data = await asyncio.wait_for(
                            queue.get(), timeout=mgr._sse_heartbeat_s
                        )
                        yield format_sse_event(seq, ev_type, data)
                    except asyncio.TimeoutError:
                        yield ": heartbeat\n\n"

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/models", dependencies=[Depends(require_auth)])
    async def list_models() -> list[ModelInfoResponse]:
        return [
            ModelInfoResponse(
                key=k,
                name=m.name,
                family=m.family,
                supports_edit=bool(m.supports_edit or m.family == "qwen21"),
                qwen_variant=m.qwen_variant,
                sampler=m.sampler,
                steps=m.steps,
                cfg=m.cfg,
                clip_skip=m.clip_skip,
                prompt_prefix=m.prompt_prefix,
                negative_prompt=m.negative_prompt,
            )
            for k, m in app.state.config.models.items()
        ]

    @app.get("/api/instance", dependencies=[Depends(require_auth)])
    async def get_instance(refresh: bool = Query(default=False)) -> InstanceStatusResponse:
        return await app.state.manager.get_status(refresh_usage=refresh)

    @app.post("/api/instance/start", dependencies=[Depends(require_auth)])
    async def start_instance():
        await app.state.manager.request_start()
        return await app.state.manager.get_status()

    @app.post("/api/instance/stop")
    async def stop_instance(user: UserConfig = Depends(require_admin)):
        try:
            await app.state.manager.stop_instance(reason="手动停止", operator=user.username)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        return await app.state.manager.get_status(refresh_usage=True)

    @app.post("/api/jobs")
    async def create_job(body: CreateJobRequest, user: UserConfig = Depends(require_auth)):
        try:
            job = app.state.manager.enqueue_job(body, owner=user.username)
        except ResourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return app.state.manager.decorate_job(job)

    @app.get("/api/jobs")
    async def list_jobs(
        limit: int = Query(default=30, ge=1, le=100),
        user: UserConfig = Depends(require_auth),
    ):
        items = [
            app.state.manager.decorate_job(j)
            for j in app.state.db.list_jobs(limit=limit, owner=user.username)
        ]
        return {"items": items}

    @app.post("/api/jobs/clear-queue")
    async def clear_queue(user: UserConfig = Depends(require_auth)):
        return app.state.manager.clear_queued_jobs(owner=user.username)

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str, user: UserConfig = Depends(require_auth)):
        job = app.state.db.get_job(job_id, owner=user.username)
        if not job:
            raise HTTPException(status_code=404, detail="任务不存在")
        return app.state.manager.decorate_job(job)

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str, user: UserConfig = Depends(require_auth)):
        try:
            return app.state.manager.cancel_job(job_id, owner=user.username)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.post("/api/jobs/{job_id}/move-top")
    async def move_job_to_top(job_id: str, user: UserConfig = Depends(require_auth)):
        try:
            return app.state.manager.move_job_to_top(job_id, owner=user.username)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.post("/api/jobs/{job_id}/discard")
    async def discard_job(job_id: str, user: UserConfig = Depends(require_auth)):
        try:
            return app.state.manager.discard_job(job_id, owner=user.username)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.post("/api/jobs/{job_id}/dismiss")
    async def dismiss_job(job_id: str, user: UserConfig = Depends(require_auth)):
        try:
            return app.state.manager.dismiss_job(job_id, owner=user.username)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.post("/api/jobs/{job_id}/retry")
    async def retry_job(job_id: str, user: UserConfig = Depends(require_auth)):
        try:
            return app.state.manager.retry_job(job_id, owner=user.username)
        except ResourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.get("/api/images")
    async def list_images(
        limit: int = Query(default=40, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        model_key: Optional[str] = Query(default=None),
        include_uploads: bool = Query(default=False),
        user: UserConfig = Depends(require_auth),
    ):
        items, total = app.state.db.list_images(
            limit=limit,
            offset=offset,
            model_key=model_key or None,
            include_uploads=include_uploads,
            owner=user.username,
        )
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @app.post("/api/images/upload")
    async def upload_image(
        file: UploadFile = File(...),
        user: UserConfig = Depends(require_auth),
    ):
        max_bytes = max(1, int(app.state.config.server.upload_max_mb)) * 1024 * 1024
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"图片超过上限 {app.state.config.server.upload_max_mb} MB",
                )
            chunks.append(chunk)
        try:
            return await app.state.manager.save_uploaded_image(b"".join(chunks), owner=user.username)
        except UploadTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/images/{image_id}")
    async def get_image_detail(image_id: str, user: UserConfig = Depends(require_auth)):
        img = app.state.db.get_image(image_id, owner=user.username)
        if not img:
            raise HTTPException(status_code=404, detail="图片不存在")
        chain = app.state.db.get_image_chain(image_id, owner=user.username)
        ref_ids = img.get("reference_image_ids") or []
        references = app.state.db.get_images_by_ids(ref_ids, owner=user.username) if ref_ids else []
        return {"image": img, "chain": chain, "references": references}

    @app.get("/api/images/{image_id}/file")
    async def get_image_file(image_id: str, user: UserConfig = Depends(require_auth)):
        img = app.state.db.get_image(image_id, owner=user.username)
        if not img:
            raise HTTPException(status_code=404, detail="图片不存在")
        fpath = app.state.config.images_path / img["file_path"]
        if not fpath.exists():
            raise HTTPException(status_code=404, detail="图片文件缺失")
        return FileResponse(
            fpath,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=31536000, immutable"},
        )

    @app.get("/api/images/{image_id}/thumb")
    async def get_image_thumb(image_id: str, user: UserConfig = Depends(require_auth)):
        img = app.state.db.get_image(image_id, owner=user.username)
        if not img:
            raise HTTPException(status_code=404, detail="图片不存在")
        fpath = app.state.config.thumbs_path / img["thumb_path"]
        if not fpath.exists():
            # 回退原图
            fpath = app.state.config.images_path / img["file_path"]
            if not fpath.exists():
                raise HTTPException(status_code=404, detail="缩略图缺失")
            return FileResponse(fpath, media_type="image/png")
        return FileResponse(
            fpath,
            media_type="image/webp",
            headers={"Cache-Control": "private, max-age=31536000, immutable"},
        )

    @app.delete("/api/images/{image_id}")
    async def delete_image(image_id: str, user: UserConfig = Depends(require_auth)):
        existing = app.state.db.get_image(image_id, owner=user.username)
        if not existing:
            raise HTTPException(status_code=404, detail="图片不存在")
        if existing.get("source") == "upload" and app.state.db.is_image_referenced(image_id, owner=user.username):
            raise HTTPException(status_code=409, detail="该上传原图仍被其他结果图或进行中任务引用，无法删除")
        img = app.state.db.delete_image(image_id, owner=user.username)
        if not img:
            raise HTTPException(status_code=404, detail="图片不存在")
        (app.state.config.images_path / img["file_path"]).unlink(missing_ok=True)
        (app.state.config.thumbs_path / img["thumb_path"]).unlink(missing_ok=True)
        return {"ok": True}

    # --- 管理员独立查看与管理视图 API（仅 admin，普通用户 403） ---

    @app.get("/api/admin/users")
    async def admin_list_users(_user: UserConfig = Depends(require_admin)):
        configured = [{"username": u.username, "role": u.role} for u in app.state.config.auth.users]
        return {"items": app.state.db.list_user_stats(configured)}

    @app.get("/api/admin/jobs")
    async def admin_list_jobs(
        owner: Optional[str] = Query(default=None),
        status: Optional[str] = Query(default=None),
        model_key: Optional[str] = Query(default=None),
        since: Optional[str] = Query(default=None),
        until: Optional[str] = Query(default=None),
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        _user: UserConfig = Depends(require_admin),
    ):
        rows, total = app.state.db.list_jobs_filtered(
            owner=owner or None,
            status=status or None,
            model_key=model_key or None,
            created_from=since or None,
            created_to=until or None,
            limit=limit,
            offset=offset,
        )
        items = [app.state.manager.decorate_job(j) for j in rows]
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @app.post("/api/admin/jobs/{job_id}/cancel")
    async def admin_cancel_job(job_id: str, user: UserConfig = Depends(require_admin)):
        try:
            return app.state.manager.cancel_job(job_id, owner=None, operator=user.username)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.post("/api/admin/jobs/{job_id}/move-top")
    async def admin_move_job_to_top(job_id: str, user: UserConfig = Depends(require_admin)):
        try:
            return app.state.manager.move_job_to_top(
                job_id, owner=None, global_pin=True, operator=user.username
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.post("/api/admin/jobs/{job_id}/retry")
    async def admin_retry_job(job_id: str, user: UserConfig = Depends(require_admin)):
        try:
            return app.state.manager.retry_job(job_id, owner=None, operator=user.username)
        except ResourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.delete("/api/admin/jobs/{job_id}")
    async def admin_delete_job(job_id: str, user: UserConfig = Depends(require_admin)):
        try:
            return app.state.manager.delete_job(job_id, operator=user.username)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.get("/api/admin/images")
    async def admin_list_images(
        owner: Optional[str] = Query(default=None),
        model_key: Optional[str] = Query(default=None),
        include_uploads: bool = Query(default=False),
        limit: int = Query(default=40, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        _user: UserConfig = Depends(require_admin),
    ):
        items, total = app.state.db.list_images(
            limit=limit,
            offset=offset,
            model_key=model_key or None,
            include_uploads=include_uploads,
            owner=owner or None,
        )
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @app.get("/api/admin/images/{image_id}")
    async def admin_get_image_detail(image_id: str, _user: UserConfig = Depends(require_admin)):
        img = app.state.db.get_image(image_id, owner=None)
        if not img:
            raise HTTPException(status_code=404, detail="图片不存在")
        chain = app.state.db.get_image_chain(image_id, owner=None)
        ref_ids = img.get("reference_image_ids") or []
        references = app.state.db.get_images_by_ids(ref_ids, owner=None) if ref_ids else []
        return {"image": img, "chain": chain, "references": references}

    @app.get("/api/admin/images/{image_id}/file")
    async def admin_get_image_file(image_id: str, _user: UserConfig = Depends(require_admin)):
        img = app.state.db.get_image(image_id, owner=None)
        if not img:
            raise HTTPException(status_code=404, detail="图片不存在")
        fpath = app.state.config.images_path / img["file_path"]
        if not fpath.exists():
            raise HTTPException(status_code=404, detail="图片文件缺失")
        return FileResponse(
            fpath,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=31536000, immutable"},
        )

    @app.get("/api/admin/images/{image_id}/thumb")
    async def admin_get_image_thumb(image_id: str, _user: UserConfig = Depends(require_admin)):
        img = app.state.db.get_image(image_id, owner=None)
        if not img:
            raise HTTPException(status_code=404, detail="图片不存在")
        fpath = app.state.config.thumbs_path / img["thumb_path"]
        if not fpath.exists():
            fpath = app.state.config.images_path / img["file_path"]
            if not fpath.exists():
                raise HTTPException(status_code=404, detail="缩略图缺失")
            return FileResponse(fpath, media_type="image/png")
        return FileResponse(
            fpath,
            media_type="image/webp",
            headers={"Cache-Control": "private, max-age=31536000, immutable"},
        )

    @app.delete("/api/admin/images/{image_id}")
    async def admin_delete_image(image_id: str, user: UserConfig = Depends(require_admin)):
        existing = app.state.db.get_image(image_id, owner=None)
        if not existing:
            raise HTTPException(status_code=404, detail="图片不存在")
        target_owner = existing.get("owner") or "admin"
        if existing.get("source") == "upload" and app.state.db.is_image_referenced(image_id, owner=None):
            raise HTTPException(status_code=409, detail="该上传原图仍被其他结果图或进行中任务引用，无法删除")
        img = app.state.db.delete_image(image_id, owner=None)
        if not img:
            raise HTTPException(status_code=404, detail="图片不存在")
        (app.state.config.images_path / img["file_path"]).unlink(missing_ok=True)
        (app.state.config.thumbs_path / img["thumb_path"]).unlink(missing_ok=True)
        app.state.manager._audit_admin_action(user.username, target_owner, "delete", "image", image_id)
        return {"ok": True}

    @app.get("/api/admin/session-events")
    async def admin_list_session_events(
        source: Optional[str] = Query(default=None),
        event_type: Optional[str] = Query(default=None),
        severity: Optional[str] = Query(default=None),
        since: Optional[str] = Query(default=None),
        until: Optional[str] = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        _user: UserConfig = Depends(require_admin),
    ):
        items, total = app.state.db.list_session_events(
            source=source or None,
            event_type=event_type or None,
            severity=severity or None,
            since=since or None,
            until=until or None,
            limit=limit,
            offset=offset,
        )
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @app.get("/api/admin/session-events/{event_id}/screenshot")
    async def admin_get_session_event_screenshot(
        event_id: str,
        _user: UserConfig = Depends(require_admin),
    ):
        ev = app.state.db.get_session_event(event_id)
        if not ev or not ev.get("screenshot_path"):
            raise HTTPException(status_code=404, detail="该事件无截图或已被清理")
        fpath = app.state.config.session_events_path / str(ev["screenshot_path"])
        if not fpath.exists():
            raise HTTPException(status_code=404, detail="截图文件缺失")
        suffix = fpath.suffix.lower()
        media_type = "image/png" if suffix == ".png" else ("image/webp" if suffix == ".webp" else "image/jpeg")
        return FileResponse(
            fpath,
            media_type=media_type,
            headers={"Cache-Control": "private, max-age=86400"},
        )

    dist_dir = PROJECT_ROOT / "frontend" / "dist"
    if (dist_dir / "assets").exists():
        app.mount("/assets", StaticFiles(directory=str(dist_dir / "assets")), name="assets")

    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str):
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        index_html = dist_dir / "index.html"
        if index_html.exists():
            return FileResponse(index_html)
        return JSONResponse({"detail": "Frontend not built yet"}, status_code=503)

    return app


def get_app() -> FastAPI:
    return create_app()
