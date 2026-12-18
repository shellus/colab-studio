from __future__ import annotations

import base64
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

SESSION_EVENTS_MAX_AGE_DAYS = 30
SESSION_EVENTS_MAX_ROWS = 5000
SESSION_EVENTS_MAX_SCREENSHOTS = 200
SESSION_EVENT_MAX_SCREENSHOT_BYTES = 768 * 1024  # 单张截图上限 768 KB


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_id_list(raw: Any) -> List[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw if x]
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return [str(x) for x in data if x]
        except Exception:
            pass
    return []


def _dump_id_list(val: Any) -> str:
    return json.dumps(_parse_id_list(val), ensure_ascii=False)


def _parse_json_dict(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _hydrate_job(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["owner"] = d.get("owner") or "admin"
    d["job_type"] = d.get("job_type") or "txt2img"
    d["source_image_id"] = d.get("source_image_id") or None
    d["reference_image_ids"] = _parse_id_list(d.get("reference_image_ids"))
    d["stage_timings"] = _parse_json_dict(d.get("stage_timings"))
    d["gpu_name"] = d.get("gpu_name") or None
    d["cold_load"] = bool(d.get("cold_load")) if d.get("cold_load") is not None else None
    d["load_mode"] = d.get("load_mode") or None
    d["failed_stage"] = d.get("failed_stage") or None
    d["priority"] = int(d.get("priority") or 0)
    d["global_priority"] = int(d.get("global_priority") or 0)
    d["last_operator"] = d.get("last_operator") or None
    d["batched"] = bool(d.get("batched"))
    d["discarded"] = bool(d.get("discarded"))
    d["dismissed"] = bool(d.get("dismissed"))
    return d


def _hydrate_image(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["owner"] = d.get("owner") or "admin"
    d["source"] = d.get("source") or "txt2img"
    d["source_image_id"] = d.get("source_image_id") or None
    d["reference_image_ids"] = _parse_id_list(d.get("reference_image_ids"))
    d["edit_instruction"] = d.get("edit_instruction") or None
    return d


def order_queued_jobs_round_robin(
    rows: List[Dict[str, Any]],
    last_dispatched_owner: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """按用户轮转（round-robin）排布全局排队任务：
    - 管理员全局置顶（global_priority > 0）的任务优先排在最前，越过用户轮转；
    - 其余任务在同一用户内部严格保持 priority DESC, created_at ASC（个人置顶与提交顺序）；
    - 用户间按各用户最早待执行任务的 created_at 升序轮转；若刚调度过 last_dispatched_owner，
      则将其顺延到本轮末尾，避免单用户提交大量任务堵死其他用户。
    """
    if len(rows) <= 1:
        return list(rows)
    global_pinned = [j for j in rows if int(j.get("global_priority") or 0) > 0]
    global_pinned.sort(key=lambda x: (-int(x.get("global_priority") or 0), str(x.get("created_at") or "")))
    normal_rows = [j for j in rows if int(j.get("global_priority") or 0) <= 0]
    if len(normal_rows) <= 1:
        return global_pinned + normal_rows

    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for j in normal_rows:
        owner = str(j.get("owner") or "admin")
        buckets.setdefault(owner, []).append(j)
    if len(buckets) <= 1:
        return global_pinned + normal_rows

    # 每个用户的初始顺序按其队列中最早创建任务时间排序（确定性、不受个人 priority 抢跑影响）
    owner_order = sorted(
        buckets.keys(),
        key=lambda u: min(str(x.get("created_at") or "") for x in buckets[u]),
    )
    if last_dispatched_owner and last_dispatched_owner in owner_order:
        idx = owner_order.index(last_dispatched_owner)
        owner_order = owner_order[idx + 1 :] + owner_order[: idx + 1]

    result: List[Dict[str, Any]] = list(global_pinned)
    pos = 0
    while True:
        progressed = False
        for u in owner_order:
            b = buckets[u]
            if pos < len(b):
                result.append(b[pos])
                progressed = True
        if not progressed:
            break
        pos += 1
    return result


class Database:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA foreign_keys=ON;

                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL DEFAULT 'admin',
                    status TEXT NOT NULL,
                    job_type TEXT NOT NULL DEFAULT 'txt2img',
                    model_key TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    effective_prompt TEXT NOT NULL,
                    negative_prompt TEXT NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    count INTEGER NOT NULL,
                    seed INTEGER,
                    steps INTEGER NOT NULL,
                    cfg REAL NOT NULL,
                    sampler TEXT NOT NULL,
                    clip_skip INTEGER NOT NULL,
                    source_image_id TEXT,
                    reference_image_ids TEXT NOT NULL DEFAULT '[]',
                    stage_timings TEXT NOT NULL DEFAULT '{}',
                    gpu_name TEXT,
                    cold_load INTEGER,
                    load_mode TEXT,
                    failed_stage TEXT,
                    priority INTEGER NOT NULL DEFAULT 0,
                    global_priority INTEGER NOT NULL DEFAULT 0,
                    last_operator TEXT,
                    batched INTEGER NOT NULL DEFAULT 0,
                    discarded INTEGER NOT NULL DEFAULT 0,
                    dismissed INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    log TEXT,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT
                );

                CREATE TABLE IF NOT EXISTS images (
                    id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL DEFAULT 'admin',
                    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    model_key TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    effective_prompt TEXT NOT NULL,
                    negative_prompt TEXT NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    seed INTEGER NOT NULL,
                    steps INTEGER NOT NULL,
                    cfg REAL NOT NULL,
                    sampler TEXT NOT NULL,
                    clip_skip INTEGER NOT NULL,
                    elapsed_sec REAL,
                    source TEXT NOT NULL DEFAULT 'txt2img',
                    source_image_id TEXT,
                    reference_image_ids TEXT NOT NULL DEFAULT '[]',
                    edit_instruction TEXT,
                    file_path TEXT NOT NULL,
                    thumb_path TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_preferences (
                    username TEXT PRIMARY KEY,
                    preferences TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS session_events (
                    id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    severity TEXT NOT NULL DEFAULT 'info',
                    occurred_at TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    gpu TEXT,
                    endpoint TEXT,
                    conn_state TEXT,
                    tab_visible INTEGER,
                    tab_active INTEGER,
                    summary TEXT NOT NULL DEFAULT '',
                    detail_text TEXT NOT NULL DEFAULT '',
                    screenshot_path TEXT,
                    screenshot_note TEXT,
                    meta_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_jobs_status_created ON jobs(status, created_at);
                CREATE INDEX IF NOT EXISTS idx_images_created ON images(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_images_model ON images(model_key, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_session_events_occurred ON session_events(occurred_at DESC);
                CREATE INDEX IF NOT EXISTS idx_session_events_type ON session_events(event_type, occurred_at DESC);
                CREATE INDEX IF NOT EXISTS idx_session_events_source ON session_events(source, occurred_at DESC);
                """
            )
            self._migrate_columns()
            self._conn.commit()

    def _migrate_columns(self) -> None:
        job_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "owner" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN owner TEXT NOT NULL DEFAULT 'admin'")
        if "job_type" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN job_type TEXT NOT NULL DEFAULT 'txt2img'")
        if "source_image_id" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN source_image_id TEXT")
        if "reference_image_ids" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN reference_image_ids TEXT NOT NULL DEFAULT '[]'")
        if "stage_timings" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN stage_timings TEXT NOT NULL DEFAULT '{}'")
        if "gpu_name" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN gpu_name TEXT")
        if "cold_load" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN cold_load INTEGER")
        if "load_mode" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN load_mode TEXT")
        if "failed_stage" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN failed_stage TEXT")
        if "priority" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN priority INTEGER NOT NULL DEFAULT 0")
        if "global_priority" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN global_priority INTEGER NOT NULL DEFAULT 0")
        if "last_operator" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN last_operator TEXT")
        if "batched" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN batched INTEGER NOT NULL DEFAULT 0")
        if "discarded" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN discarded INTEGER NOT NULL DEFAULT 0")
        if "dismissed" not in job_cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN dismissed INTEGER NOT NULL DEFAULT 0")

        img_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(images)").fetchall()}
        if "owner" not in img_cols:
            self._conn.execute("ALTER TABLE images ADD COLUMN owner TEXT NOT NULL DEFAULT 'admin'")
        if "source" not in img_cols:
            self._conn.execute("ALTER TABLE images ADD COLUMN source TEXT NOT NULL DEFAULT 'txt2img'")
        if "source_image_id" not in img_cols:
            self._conn.execute("ALTER TABLE images ADD COLUMN source_image_id TEXT")
        if "reference_image_ids" not in img_cols:
            self._conn.execute("ALTER TABLE images ADD COLUMN reference_image_ids TEXT NOT NULL DEFAULT '[]'")
        if "edit_instruction" not in img_cols:
            self._conn.execute("ALTER TABLE images ADD COLUMN edit_instruction TEXT")

        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_owner_created ON jobs(owner, created_at DESC)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_images_owner_created ON images(owner, created_at DESC)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_images_owner_model ON images(owner, model_key, created_at DESC)")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def fail_interrupted_jobs(self) -> int:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE jobs SET status='failed', error='服务重启导致任务中断', finished_at=? WHERE status='running'",
                (now,),
            )
            self._conn.commit()
            return cur.rowcount

    def create_job(self, job: Dict[str, Any]) -> Dict[str, Any]:
        record = dict(job)
        record.setdefault("owner", "admin")
        record.setdefault("job_type", "txt2img")
        record.setdefault("source_image_id", None)
        record["reference_image_ids"] = _dump_id_list(record.get("reference_image_ids"))
        record["stage_timings"] = json.dumps(record.get("stage_timings") or {}, ensure_ascii=False)
        record.setdefault("gpu_name", None)
        record.setdefault("cold_load", None)
        record.setdefault("load_mode", None)
        record.setdefault("failed_stage", None)
        record.setdefault("priority", 0)
        record.setdefault("global_priority", 0)
        record.setdefault("last_operator", None)
        record["batched"] = 1 if record.get("batched") else 0
        record["discarded"] = 1 if record.get("discarded") else 0
        record["dismissed"] = 1 if record.get("dismissed") else 0
        record.setdefault("error", None)
        record.setdefault("log", None)
        record.setdefault("started_at", None)
        record.setdefault("finished_at", None)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO jobs (
                    id, owner, status, job_type, model_key, model_name, prompt, effective_prompt, negative_prompt,
                    width, height, count, seed, steps, cfg, sampler, clip_skip,
                    source_image_id, reference_image_ids,
                    stage_timings, gpu_name, cold_load, load_mode, failed_stage,
                    priority, global_priority, last_operator, batched, discarded, dismissed,
                    error, log, created_at, started_at, finished_at
                ) VALUES (
                    :id, :owner, :status, :job_type, :model_key, :model_name, :prompt, :effective_prompt, :negative_prompt,
                    :width, :height, :count, :seed, :steps, :cfg, :sampler, :clip_skip,
                    :source_image_id, :reference_image_ids,
                    :stage_timings, :gpu_name, :cold_load, :load_mode, :failed_stage,
                    :priority, :global_priority, :last_operator, :batched, :discarded, :dismissed,
                    :error, :log, :created_at, :started_at, :finished_at
                )
                """,
                record,
            )
            self._conn.commit()
        return self.get_job(job["id"])  # type: ignore[return-value]

    def get_job(self, job_id: str, owner: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            if owner is not None:
                row = self._conn.execute(
                    "SELECT * FROM jobs WHERE id = ? AND owner = ?", (job_id, owner)
                ).fetchone()
            else:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return _hydrate_job(row) if row else None

    def next_queued_job(self, last_dispatched_owner: Optional[str] = None) -> Optional[Dict[str, Any]]:
        ordered = self.list_queued_jobs(last_dispatched_owner=last_dispatched_owner)
        return ordered[0] if ordered else None

    def next_queued_batch(
        self, max_jobs: int = 8, last_dispatched_owner: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """按全局轮转顺序取队首起连续同 model_key 的 queued 任务合成一批。"""
        limit = max(1, int(max_jobs))
        ordered = self.list_queued_jobs(last_dispatched_owner=last_dispatched_owner)
        if not ordered:
            return []
        first = ordered[0]
        target_model = first["model_key"]
        batch = [first]
        for j in ordered[1:limit]:
            if j["model_key"] != target_model:
                break
            batch.append(j)
        return batch

    def list_queued_jobs(
        self,
        last_dispatched_owner: Optional[str] = None,
        owner: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            if owner is not None:
                rows = self._conn.execute(
                    "SELECT * FROM jobs WHERE status = 'queued' AND owner = ? ORDER BY priority DESC, created_at ASC, rowid ASC",
                    (owner,),
                ).fetchall()
                return [_hydrate_job(r) for r in rows]
            rows = self._conn.execute(
                "SELECT * FROM jobs WHERE status = 'queued' ORDER BY priority DESC, created_at ASC, rowid ASC"
            ).fetchall()
            hydrated = [_hydrate_job(r) for r in rows]
        return order_queued_jobs_round_robin(hydrated, last_dispatched_owner=last_dispatched_owner)

    def move_job_to_top(
        self,
        job_id: str,
        owner: Optional[str] = None,
        *,
        global_pin: bool = False,
        operator: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            if owner is not None:
                row = self._conn.execute(
                    "SELECT * FROM jobs WHERE id = ? AND owner = ?", (job_id, owner)
                ).fetchone()
            else:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                return None
            if row["status"] != "queued":
                raise RuntimeError("仅排队中的任务支持置顶")
            if global_pin:
                max_gp = self._conn.execute(
                    "SELECT COALESCE(MAX(global_priority), 0) AS m FROM jobs WHERE status = 'queued'"
                ).fetchone()["m"]
                new_gp = int(max_gp) + 1
                if operator:
                    self._conn.execute(
                        "UPDATE jobs SET global_priority = ?, last_operator = ? WHERE id = ?",
                        (new_gp, operator, job_id),
                    )
                else:
                    self._conn.execute("UPDATE jobs SET global_priority = ? WHERE id = ?", (new_gp, job_id))
            else:
                job_owner = row["owner"] or "admin"
                max_p = self._conn.execute(
                    "SELECT COALESCE(MAX(priority), 0) AS m FROM jobs WHERE status = 'queued' AND owner = ?",
                    (job_owner,),
                ).fetchone()["m"]
                new_p = int(max_p) + 1
                self._conn.execute("UPDATE jobs SET priority = ? WHERE id = ?", (new_p, job_id))
            self._conn.commit()
        return self.get_job(job_id, owner=owner)

    def clear_queued_jobs(self, owner: Optional[str] = None) -> int:
        now = utc_now_iso()
        with self._lock:
            if owner is not None:
                cur = self._conn.execute(
                    "UPDATE jobs SET status='cancelled', error='用户已清空排队', failed_stage='queued', finished_at=? WHERE status='queued' AND owner=?",
                    (now, owner),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE jobs SET status='cancelled', error='用户已清空排队', failed_stage='queued', finished_at=? WHERE status='queued'",
                    (now,),
                )
            self._conn.commit()
            return cur.rowcount

    def count_queued_jobs(self, owner: Optional[str] = None) -> int:
        with self._lock:
            if owner is not None:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS c FROM jobs WHERE status = 'queued' AND owner = ?", (owner,)
                ).fetchone()
            else:
                row = self._conn.execute("SELECT COUNT(*) AS c FROM jobs WHERE status = 'queued'").fetchone()
            return int(row["c"]) if row else 0

    def list_jobs(self, limit: int = 30, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            if owner is not None:
                rows = self._conn.execute(
                    "SELECT * FROM jobs WHERE job_type != 'upload' AND owner = ? ORDER BY created_at DESC LIMIT ?",
                    (owner, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM jobs WHERE job_type != 'upload' ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [_hydrate_job(r) for r in rows]

    def list_jobs_filtered(
        self,
        *,
        owner: Optional[str] = None,
        status: Optional[str] = None,
        model_key: Optional[str] = None,
        created_from: Optional[str] = None,
        created_to: Optional[str] = None,
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[List[Dict[str, Any]], int]:
        conds = ["job_type != 'upload'"]
        params: List[Any] = []
        if owner:
            conds.append("owner = ?")
            params.append(owner)
        if status:
            conds.append("status = ?")
            params.append(status)
        if model_key:
            conds.append("model_key = ?")
            params.append(model_key)
        if created_from:
            conds.append("created_at >= ?")
            params.append(created_from)
        if created_to:
            conds.append("created_at <= ?")
            params.append(created_to)
        where = f"WHERE {' AND '.join(conds)}"
        with self._lock:
            total = int(
                self._conn.execute(f"SELECT COUNT(*) AS c FROM jobs {where}", params).fetchone()["c"]
            )
            rows = self._conn.execute(
                f"SELECT * FROM jobs {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
            return [_hydrate_job(r) for r in rows], total

    def list_images_by_job(self, job_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM images WHERE job_id = ?", (job_id,)).fetchall()
            return [_hydrate_image(r) for r in rows]

    def delete_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        job = self.get_job(job_id)
        if not job:
            return None
        with self._lock:
            self._conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            self._conn.commit()
        return job

    def list_user_stats(self, configured_users: List[Dict[str, str]]) -> List[Dict[str, Any]]:
        """汇总每个用户的任务数、图片数、失败数、最近活动时间与累计 GPU 净服务时长。"""
        with self._lock:
            job_rows = self._conn.execute(
                "SELECT owner, status, job_type, stage_timings, created_at, finished_at FROM jobs"
            ).fetchall()
            img_rows = self._conn.execute(
                "SELECT owner, source, created_at FROM images"
            ).fetchall()

        role_map = {u["username"]: u.get("role", "user") for u in configured_users}
        stats: Dict[str, Dict[str, Any]] = {}

        def _ensure(u: str) -> Dict[str, Any]:
            if u not in stats:
                stats[u] = {
                    "username": u,
                    "role": role_map.get(u, "removed"),
                    "job_count": 0,
                    "image_count": 0,
                    "failed_count": 0,
                    "last_active_at": None,
                    "total_gpu_service_sec": 0.0,
                }
            return stats[u]

        for u in configured_users:
            _ensure(u["username"])

        for r in job_rows:
            owner = r["owner"] or "admin"
            st = _ensure(owner)
            ts = r["finished_at"] or r["created_at"]
            if ts and (st["last_active_at"] is None or str(ts) > str(st["last_active_at"])):
                st["last_active_at"] = ts
            if (r["job_type"] or "txt2img") == "upload":
                continue
            st["job_count"] += 1
            if r["status"] == "failed":
                st["failed_count"] += 1
            if r["status"] == "done":
                timings = _parse_json_dict(r["stage_timings"])
                svc = timings.get("service_s")
                if isinstance(svc, (int, float)) and svc > 0:
                    st["total_gpu_service_sec"] += float(svc)
                else:
                    gen_s = float(timings.get("generate") or 0.0)
                    net_l = float(timings.get("net_load_s") or timings.get("load") or 0.0)
                    if gen_s > 0 or net_l > 0:
                        st["total_gpu_service_sec"] += gen_s + net_l

        for r in img_rows:
            owner = r["owner"] or "admin"
            st = _ensure(owner)
            if (r["source"] or "txt2img") != "upload":
                st["image_count"] += 1
            ts = r["created_at"]
            if ts and (st["last_active_at"] is None or str(ts) > str(st["last_active_at"])):
                st["last_active_at"] = ts

        out = []
        for s in stats.values():
            s["total_gpu_service_sec"] = round(float(s["total_gpu_service_sec"]), 1)
            out.append(s)
        # 配置中的用户优先按配置顺序，历史已删除用户排在后面
        order_idx = {u["username"]: idx for idx, u in enumerate(configured_users)}
        out.sort(key=lambda x: (order_idx.get(x["username"], 9999), x["username"]))
        return out

    def update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        if "reference_image_ids" in fields:
            fields["reference_image_ids"] = _dump_id_list(fields["reference_image_ids"])
        if "stage_timings" in fields and isinstance(fields["stage_timings"], dict):
            fields["stage_timings"] = json.dumps(fields["stage_timings"], ensure_ascii=False)
        if "cold_load" in fields and fields["cold_load"] is not None:
            fields["cold_load"] = 1 if fields["cold_load"] else 0
        for bcol in ("batched", "discarded", "dismissed"):
            if bcol in fields and fields[bcol] is not None:
                fields[bcol] = 1 if fields[bcol] else 0
        cols = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [job_id]
        with self._lock:
            self._conn.execute(f"UPDATE jobs SET {cols} WHERE id = ?", vals)
            self._conn.commit()

    def list_completed_timings(
        self,
        model_key: str,
        job_type: str,
        gpu_name: Optional[str] = None,
        cold_load: Optional[bool] = None,
        load_mode: Optional[str] = None,
        exclude_batched: bool = False,
        only_kernel_v2: bool = True,
        limit: int = 15,
    ) -> List[Dict[str, Any]]:
        """查询最近已完成任务的结构化阶段耗时（用于近期加权估算剩余时间）。

        only_kernel_v2=True 时仅取新内核长连架构（KERNEL_TIMING / exec_v2）样本，
        避免旧子进程架构（~18s/张）污染热态估算。
        """
        conds = ["status = 'done'", "model_key = ?", "job_type = ?", "stage_timings != '{}'"]
        params: list[Any] = [model_key, job_type]
        if only_kernel_v2:
            conds.append("(log LIKE '%KERNEL_TIMING%' OR stage_timings LIKE '%\"exec_v2\"%')")
        if exclude_batched:
            conds.append("batched = 0")
        if gpu_name:
            conds.append("gpu_name = ?")
            params.append(gpu_name)
        if load_mode:
            conds.append("load_mode = ?")
            params.append(load_mode)
        elif cold_load is not None:
            conds.append("cold_load = ?")
            params.append(1 if cold_load else 0)
        params.append(limit)
        sql = f"SELECT count, stage_timings, gpu_name, cold_load, load_mode FROM jobs WHERE {' AND '.join(conds)} ORDER BY finished_at DESC LIMIT ?"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                timings = _parse_json_dict(r["stage_timings"])
                if timings:
                    out.append(
                        {
                            "count": int(r["count"] or 1),
                            "stage_timings": timings,
                            "gpu_name": r["gpu_name"],
                            "cold_load": bool(r["cold_load"]) if r["cold_load"] is not None else None,
                            "load_mode": r["load_mode"] or None,
                        }
                    )
            return out

    def list_recent_gpu_startup_seconds(self, limit: int = 10) -> List[float]:
        """查询近期真实发生过开卡/接管的 gpu 阶段耗时（秒）。"""
        sql = (
            "SELECT stage_timings FROM jobs WHERE status = 'done' "
            "AND stage_timings LIKE '%\"gpu\"%' ORDER BY finished_at DESC LIMIT ?"
        )
        with self._lock:
            rows = self._conn.execute(sql, (limit * 3,)).fetchall()
        vals: List[float] = []
        for r in rows:
            t = _parse_json_dict(r["stage_timings"])
            g = t.get("gpu")
            if isinstance(g, (int, float)) and g >= 2.0:
                vals.append(float(g))
                if len(vals) >= limit:
                    break
        return vals

    def list_recent_switch_seconds(self, gpu_name: Optional[str] = None, limit: int = 10) -> List[float]:
        """查询近期模型切换耗时 switch_s（秒）。"""
        conds = ["status = 'done'", "stage_timings LIKE '%\"switch_s\"%'"]
        params: list[Any] = []
        if gpu_name:
            conds.append("gpu_name = ?")
            params.append(gpu_name)
        params.append(limit * 3)
        sql = f"SELECT stage_timings FROM jobs WHERE {' AND '.join(conds)} ORDER BY finished_at DESC LIMIT ?"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        vals: List[float] = []
        for r in rows:
            t = _parse_json_dict(r["stage_timings"])
            sw = t.get("switch_s")
            if isinstance(sw, (int, float)) and sw >= 0.5:
                vals.append(float(sw))
                if len(vals) >= limit:
                    break
        return vals

    def create_image(self, image: Dict[str, Any]) -> Dict[str, Any]:
        record = dict(image)
        record.setdefault("owner", "admin")
        record.setdefault("source", "txt2img")
        record.setdefault("source_image_id", None)
        record["reference_image_ids"] = _dump_id_list(record.get("reference_image_ids"))
        record.setdefault("edit_instruction", None)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO images (
                    id, owner, job_id, model_key, model_name, prompt, effective_prompt, negative_prompt,
                    width, height, seed, steps, cfg, sampler, clip_skip, elapsed_sec,
                    source, source_image_id, reference_image_ids, edit_instruction,
                    file_path, thumb_path, created_at
                ) VALUES (
                    :id, :owner, :job_id, :model_key, :model_name, :prompt, :effective_prompt, :negative_prompt,
                    :width, :height, :seed, :steps, :cfg, :sampler, :clip_skip, :elapsed_sec,
                    :source, :source_image_id, :reference_image_ids, :edit_instruction,
                    :file_path, :thumb_path, :created_at
                )
                """,
                record,
            )
            self._conn.commit()
        return self.get_image(image["id"])  # type: ignore[return-value]

    def get_image(self, image_id: str, owner: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            if owner is not None:
                row = self._conn.execute(
                    "SELECT * FROM images WHERE id = ? AND owner = ?", (image_id, owner)
                ).fetchone()
            else:
                row = self._conn.execute("SELECT * FROM images WHERE id = ?", (image_id,)).fetchone()
            return _hydrate_image(row) if row else None

    def get_image_chain(
        self, image_id: str, max_depth: int = 50, owner: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """沿主图 source_image_id 往回追溯，返回从最早源图到当前图的有序链条。"""
        chain: List[Dict[str, Any]] = []
        visited: set[str] = set()
        cur_id: Optional[str] = image_id
        while cur_id and cur_id not in visited and len(chain) < max_depth:
            visited.add(cur_id)
            img = self.get_image(cur_id, owner=owner)
            if not img:
                chain.append({"id": cur_id, "deleted": True})
                break
            chain.append(img)
            cur_id = img.get("source_image_id")
        chain.reverse()
        return chain

    def get_images_by_ids(
        self, image_ids: List[str], owner: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for iid in image_ids:
            img = self.get_image(iid, owner=owner)
            if img:
                result.append(img)
            else:
                result.append({"id": iid, "deleted": True})
        return result

    def list_images(
        self,
        limit: int = 40,
        offset: int = 0,
        model_key: Optional[str] = None,
        include_uploads: bool = False,
        owner: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], int]:
        conds: List[str] = []
        params: List[Any] = []
        if owner is not None:
            conds.append("owner = ?")
            params.append(owner)
        if model_key:
            conds.append("model_key = ?")
            params.append(model_key)
            if not include_uploads and model_key != "upload":
                conds.append("source != 'upload'")
        elif not include_uploads:
            conds.append("source != 'upload'")
        where = f"WHERE {' AND '.join(conds)}" if conds else ""
        with self._lock:
            total = int(
                self._conn.execute(f"SELECT COUNT(*) AS c FROM images {where}", params).fetchone()["c"]
            )
            rows = self._conn.execute(
                f"SELECT * FROM images {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
            return [_hydrate_image(r) for r in rows], total

    def is_image_referenced(self, image_id: str, owner: Optional[str] = None) -> bool:
        """检查图片是否仍被其他结果图或排队/运行中的任务引用。"""
        like_pat = f'%"{image_id}"%'
        with self._lock:
            if owner is not None:
                img_ref = self._conn.execute(
                    "SELECT 1 FROM images WHERE owner = ? AND id != ? AND (source_image_id = ? OR reference_image_ids LIKE ?) LIMIT 1",
                    (owner, image_id, image_id, like_pat),
                ).fetchone()
            else:
                img_ref = self._conn.execute(
                    "SELECT 1 FROM images WHERE id != ? AND (source_image_id = ? OR reference_image_ids LIKE ?) LIMIT 1",
                    (image_id, image_id, like_pat),
                ).fetchone()
            if img_ref:
                return True
            if owner is not None:
                job_ref = self._conn.execute(
                    "SELECT 1 FROM jobs WHERE owner = ? AND status IN ('queued', 'running') AND (source_image_id = ? OR reference_image_ids LIKE ?) LIMIT 1",
                    (owner, image_id, like_pat),
                ).fetchone()
            else:
                job_ref = self._conn.execute(
                    "SELECT 1 FROM jobs WHERE status IN ('queued', 'running') AND (source_image_id = ? OR reference_image_ids LIKE ?) LIMIT 1",
                    (image_id, like_pat),
                ).fetchone()
            return bool(job_ref)

    def delete_image(self, image_id: str, owner: Optional[str] = None) -> Optional[Dict[str, Any]]:
        img = self.get_image(image_id, owner=owner)
        if not img:
            return None
        with self._lock:
            if owner is not None:
                self._conn.execute("DELETE FROM images WHERE id = ? AND owner = ?", (image_id, owner))
            else:
                self._conn.execute("DELETE FROM images WHERE id = ?", (image_id,))
            self._conn.commit()
        return img

    def get_user_preferences(self, username: str) -> Dict[str, Any]:
        default_prefs: Dict[str, Any] = {
            "blur_thumbs": False,
            "desktop_notify": {
                "enabled": True,
                "jobs": True,
                "instance": True,
            },
        }
        with self._lock:
            row = self._conn.execute(
                "SELECT preferences FROM user_preferences WHERE username = ?",
                (username,),
            ).fetchone()
        if not row:
            return default_prefs
        raw = _parse_json_dict(row["preferences"])
        dn_raw = raw.get("desktop_notify") if isinstance(raw.get("desktop_notify"), dict) else {}
        return {
            "blur_thumbs": bool(raw.get("blur_thumbs", False)),
            "desktop_notify": {
                "enabled": bool(dn_raw.get("enabled", True)),
                "jobs": bool(dn_raw.get("jobs", True)),
                "instance": bool(dn_raw.get("instance", True)),
            },
        }

    def set_user_preferences(self, username: str, prefs: Dict[str, Any]) -> Dict[str, Any]:
        dn = prefs.get("desktop_notify") if isinstance(prefs.get("desktop_notify"), dict) else {}
        normalized = {
            "blur_thumbs": bool(prefs.get("blur_thumbs", False)),
            "desktop_notify": {
                "enabled": bool(dn.get("enabled", True)),
                "jobs": bool(dn.get("jobs", True)),
                "instance": bool(dn.get("instance", True)),
            },
        }
        now = utc_now_iso()
        payload = json.dumps(normalized, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO user_preferences (username, preferences, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(username) DO UPDATE SET preferences = excluded.preferences, updated_at = excluded.updated_at
                """,
                (username, payload, now),
            )
            self._conn.commit()
        return normalized

    # --- 会话与 Colab 网页观测时间线 ---

    @staticmethod
    def _hydrate_session_event(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["tab_visible"] = None if d.get("tab_visible") is None else bool(d["tab_visible"])
        d["tab_active"] = None if d.get("tab_active") is None else bool(d["tab_active"])
        d["has_screenshot"] = bool(d.get("screenshot_path"))
        d["meta"] = _parse_json_dict(d.pop("meta_json", "{}"))
        return d

    @staticmethod
    def _decode_screenshot(b64_raw: Optional[str]) -> tuple[Optional[bytes], str, Optional[str]]:
        if not b64_raw or not isinstance(b64_raw, str):
            return None, "", None
        s = b64_raw.strip()
        if not s:
            return None, "", None
        ext = ".jpg"
        if s.startswith("data:"):
            head, _, body = s.partition(",")
            if "image/png" in head.lower():
                ext = ".png"
            elif "image/webp" in head.lower():
                ext = ".webp"
            s = body
        try:
            raw = base64.b64decode(s, validate=True)
        except Exception:
            return None, "", "invalid_base64"
        if not raw:
            return None, "", "empty_screenshot"
        if len(raw) > SESSION_EVENT_MAX_SCREENSHOT_BYTES:
            return None, "", "screenshot_too_large"
        if raw.startswith(b"\xff\xd8\xff"):
            ext = ".jpg"
        elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
            ext = ".png"
        elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
            ext = ".webp"
        else:
            return None, "", "unsupported_image_format"
        return raw, ext, None

    def record_session_event(
        self,
        *,
        source: str,
        event_type: str,
        severity: str = "info",
        occurred_at: Optional[str] = None,
        gpu: Optional[str] = None,
        endpoint: Optional[str] = None,
        conn_state: Optional[str] = None,
        tab_visible: Optional[bool] = None,
        tab_active: Optional[bool] = None,
        summary: str = "",
        detail_text: str = "",
        screenshot_b64: Optional[str] = None,
        screenshot_note: Optional[str] = None,
        screenshots_dir: Optional[Path] = None,
        meta: Optional[Dict[str, Any]] = None,
        event_id: Optional[str] = None,
        max_age_days: int = SESSION_EVENTS_MAX_AGE_DAYS,
        max_rows: int = SESSION_EVENTS_MAX_ROWS,
        max_screenshots: int = SESSION_EVENTS_MAX_SCREENSHOTS,
    ) -> Dict[str, Any]:
        eid = (event_id or "").strip()[:64] or uuid.uuid4().hex
        src = (source or "server").strip().lower()
        if src not in ("extension", "server"):
            src = "server"
        sev = (severity or "info").strip().lower()
        if sev not in ("info", "warning", "error"):
            sev = "info"
        etype = (event_type or "unknown").strip().lower()[:64]
        now_iso = utc_now_iso()
        occ_iso = (occurred_at or "").strip() or now_iso
        sum_str = str(summary or "").strip()[:500]
        det_str = str(detail_text or "").strip()[:4000]
        note_str = str(screenshot_note or "").strip()[:200] or None
        meta_str = json.dumps(meta if isinstance(meta, dict) else {}, ensure_ascii=False)[:8000]

        shot_filename: Optional[str] = None
        shot_bytes: Optional[bytes] = None
        shot_ext = ""
        if screenshot_b64 and screenshots_dir is not None:
            raw_bytes, ext, decode_err = self._decode_screenshot(screenshot_b64)
            if decode_err:
                note_str = note_str or decode_err
            elif raw_bytes is not None:
                shot_bytes = raw_bytes
                shot_ext = ext

        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM session_events WHERE id = ?",
                (eid,),
            ).fetchone()
            if existing is not None:
                return self._hydrate_session_event(existing)

            if shot_bytes is not None and screenshots_dir is not None:
                screenshots_dir.mkdir(parents=True, exist_ok=True)
                safe_name = f"{eid}{shot_ext}"
                (screenshots_dir / safe_name).write_bytes(shot_bytes)
                shot_filename = safe_name

            self._conn.execute(
                """
                INSERT INTO session_events (
                    id, source, event_type, severity, occurred_at, received_at,
                    gpu, endpoint, conn_state, tab_visible, tab_active,
                    summary, detail_text, screenshot_path, screenshot_note, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid,
                    src,
                    etype,
                    sev,
                    occ_iso,
                    now_iso,
                    (gpu or "").strip() or None,
                    (endpoint or "").strip() or None,
                    (conn_state or "").strip() or None,
                    None if tab_visible is None else (1 if tab_visible else 0),
                    None if tab_active is None else (1 if tab_active else 0),
                    sum_str,
                    det_str,
                    shot_filename,
                    note_str,
                    meta_str,
                ),
            )
            self._prune_session_events_locked(
                screenshots_dir=screenshots_dir,
                max_age_days=max_age_days,
                max_rows=max_rows,
                max_screenshots=max_screenshots,
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM session_events WHERE id = ?",
                (eid,),
            ).fetchone()
        if row is None:
            return {
                "id": eid,
                "source": src,
                "event_type": etype,
                "severity": sev,
                "occurred_at": occ_iso,
                "received_at": now_iso,
                "gpu": (gpu or "").strip() or None,
                "endpoint": (endpoint or "").strip() or None,
                "conn_state": (conn_state or "").strip() or None,
                "tab_visible": tab_visible,
                "tab_active": tab_active,
                "summary": sum_str,
                "detail_text": det_str,
                "screenshot_path": None,
                "screenshot_note": note_str,
                "has_screenshot": False,
                "meta": meta if isinstance(meta, dict) else {},
            }
        return self._hydrate_session_event(row)

    def _prune_session_events_locked(
        self,
        *,
        screenshots_dir: Optional[Path] = None,
        max_age_days: int = SESSION_EVENTS_MAX_AGE_DAYS,
        max_rows: int = SESSION_EVENTS_MAX_ROWS,
        max_screenshots: int = SESSION_EVENTS_MAX_SCREENSHOTS,
    ) -> None:
        deleted_shots: List[str] = []

        if max_age_days > 0:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat(timespec="seconds")
            old_rows = self._conn.execute(
                "SELECT id, screenshot_path FROM session_events WHERE occurred_at < ?",
                (cutoff,),
            ).fetchall()
            if old_rows:
                for r in old_rows:
                    if r["screenshot_path"]:
                        deleted_shots.append(str(r["screenshot_path"]))
                self._conn.execute("DELETE FROM session_events WHERE occurred_at < ?", (cutoff,))

        if max_rows > 0:
            total = int(self._conn.execute("SELECT COUNT(*) FROM session_events").fetchone()[0])
            if total > max_rows:
                excess = total - max_rows
                old_rows = self._conn.execute(
                    "SELECT id, screenshot_path FROM session_events ORDER BY occurred_at ASC, received_at ASC LIMIT ?",
                    (excess,),
                ).fetchall()
                if old_rows:
                    ids = [str(r["id"]) for r in old_rows]
                    for r in old_rows:
                        if r["screenshot_path"]:
                            deleted_shots.append(str(r["screenshot_path"]))
                    placeholders = ",".join("?" for _ in ids)
                    self._conn.execute(f"DELETE FROM session_events WHERE id IN ({placeholders})", ids)

        if max_screenshots > 0:
            shot_count = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM session_events WHERE screenshot_path IS NOT NULL AND screenshot_path != ''"
                ).fetchone()[0]
            )
            if shot_count > max_screenshots:
                excess_shots = shot_count - max_screenshots
                shot_rows = self._conn.execute(
                    """
                    SELECT id, screenshot_path FROM session_events
                    WHERE screenshot_path IS NOT NULL AND screenshot_path != ''
                    ORDER BY occurred_at ASC, received_at ASC
                    LIMIT ?
                    """,
                    (excess_shots,),
                ).fetchall()
                if shot_rows:
                    ids = [str(r["id"]) for r in shot_rows]
                    for r in shot_rows:
                        if r["screenshot_path"]:
                            deleted_shots.append(str(r["screenshot_path"]))
                    placeholders = ",".join("?" for _ in ids)
                    self._conn.execute(
                        f"UPDATE session_events SET screenshot_path = NULL, screenshot_note = COALESCE(screenshot_note, 'pruned_by_quota') WHERE id IN ({placeholders})",
                        ids,
                    )

        if screenshots_dir is not None and deleted_shots:
            for name in set(deleted_shots):
                try:
                    (screenshots_dir / name).unlink(missing_ok=True)
                except OSError:
                    pass

    def get_session_event(self, event_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM session_events WHERE id = ?",
                (event_id,),
            ).fetchone()
        return self._hydrate_session_event(row) if row else None

    def list_session_events(
        self,
        *,
        source: Optional[str] = None,
        event_type: Optional[str] = None,
        severity: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[List[Dict[str, Any]], int]:
        where: List[str] = []
        params: List[Any] = []
        if source:
            where.append("source = ?")
            params.append(source)
        if event_type:
            where.append("event_type = ?")
            params.append(event_type)
        if severity:
            where.append("severity = ?")
            params.append(severity)
        if since:
            where.append("occurred_at >= ?")
            params.append(since)
        if until:
            where.append("occurred_at <= ?")
            params.append(until)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        with self._lock:
            total = int(
                self._conn.execute(
                    f"SELECT COUNT(*) FROM session_events {clause}",
                    tuple(params),
                ).fetchone()[0]
            )
            rows = self._conn.execute(
                f"""
                SELECT * FROM session_events {clause}
                ORDER BY occurred_at DESC, received_at DESC
                LIMIT ? OFFSET ?
                """,
                tuple(params + [limit, offset]),
            ).fetchall()
        return [self._hydrate_session_event(r) for r in rows], total
