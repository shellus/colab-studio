"""Colab CPU 会话内执行：从 Civitai 下载模型并通过 Drive v3 API 上传到 Google Drive。

输入文件：/content/ingest.json（读取后立即删除）。
"""
import json
import time
from pathlib import Path

import requests

INGEST_PATH = Path("/content/ingest.json")
TMP_DIR = Path("/content/ingest_tmp")
MIN_MODEL_BYTES = 100 * 1024 * 1024
CHUNK_SIZE = 32 * 1024 * 1024


def _ensure_folder(headers: dict, folder_name: str) -> str:
    q = f"mimeType='application/vnd.google-apps.folder' and name='{folder_name}' and trashed=false"
    r = requests.get(
        "https://www.googleapis.com/drive/v3/files",
        headers=headers,
        params={"q": q, "fields": "files(id,name)", "pageSize": 5},
        timeout=30,
    )
    r.raise_for_status()
    files = r.json().get("files") or []
    if files:
        return files[0]["id"]
    r2 = requests.post(
        "https://www.googleapis.com/drive/v3/files",
        headers={**headers, "Content-Type": "application/json"},
        json={"name": folder_name, "mimeType": "application/vnd.google-apps.folder"},
        timeout=30,
    )
    r2.raise_for_status()
    return r2.json()["id"]


def _find_existing(headers: dict, folder_id: str, filename: str) -> int | None:
    q = f"'{folder_id}' in parents and name='{filename}' and trashed=false"
    r = requests.get(
        "https://www.googleapis.com/drive/v3/files",
        headers=headers,
        params={"q": q, "fields": "files(id,name,size)", "pageSize": 5},
        timeout=30,
    )
    r.raise_for_status()
    files = r.json().get("files") or []
    if not files:
        return None
    return int(files[0].get("size") or 0)


def _download_civitai(ver: int, api_key: str, dst: Path) -> int:
    url = f"https://civitai.com/api/download/models/{ver}"
    if api_key:
        url = f"{url}?token={api_key}"
    t0 = time.time()
    with requests.get(url, stream=True, timeout=(30, 300), allow_redirects=True) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        done = 0
        last_log = t0
        with open(dst, "wb") as f:
            for chunk in r.iter_content(chunk_size=8 * 1024 * 1024):
                if not chunk:
                    continue
                f.write(chunk)
                done += len(chunk)
                now = time.time()
                if now - last_log >= 15:
                    pct = f"{done * 100 / total:.1f}%" if total else f"{done / 1024 / 1024:.0f}MB"
                    print(f"[ingest] 下载 {dst.name}: {pct} ({now - t0:.0f}s)", flush=True)
                    last_log = now
    size = dst.stat().st_size
    if size < MIN_MODEL_BYTES:
        dst.unlink(missing_ok=True)
        raise RuntimeError(f"下载文件异常过小（{size} bytes），请检查 CIVITAI_KEY 或版本号 {ver}")
    print(f"[ingest] 下载完成 {dst.name}: {size / 1024 / 1024:.0f} MB ({time.time() - t0:.1f}s)", flush=True)
    return size


def _upload_resumable(headers: dict, folder_id: str, src: Path) -> None:
    size = src.stat().st_size
    init_headers = {
        **headers,
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "application/octet-stream",
        "X-Upload-Content-Length": str(size),
    }
    r = requests.post(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable",
        headers=init_headers,
        json={"name": src.name, "parents": [folder_id]},
        timeout=30,
    )
    r.raise_for_status()
    upload_url = r.headers["Location"]

    t0 = time.time()
    last_log = t0
    offset = 0
    with open(src, "rb") as f:
        while offset < size:
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            end = offset + len(chunk) - 1
            put_headers = {
                "Content-Length": str(len(chunk)),
                "Content-Range": f"bytes {offset}-{end}/{size}",
            }
            resp = None
            for attempt in range(1, 4):
                try:
                    resp = requests.put(upload_url, headers=put_headers, data=chunk, timeout=300)
                    if resp.status_code in (200, 201, 308):
                        break
                    if resp.status_code >= 500 and attempt < 3:
                        time.sleep(attempt * 3)
                        continue
                    resp.raise_for_status()
                except requests.RequestException:
                    if attempt >= 3:
                        raise
                    time.sleep(attempt * 3)
            offset += len(chunk)
            now = time.time()
            if now - last_log >= 15 or offset >= size:
                print(f"[ingest] 上传 Drive {src.name}: {offset * 100 / size:.1f}% ({now - t0:.0f}s)", flush=True)
                last_log = now


def run():
    if not INGEST_PATH.exists():
        raise SystemExit("缺少 /content/ingest.json")
    task = json.loads(INGEST_PATH.read_text(encoding="utf-8"))
    INGEST_PATH.unlink(missing_ok=True)

    token = task["drive_access_token"]
    quota_project = task.get("drive_quota_project") or ""
    folder_name = task.get("drive_folder") or "imgen-models"
    civitai_key = task.get("civitai_key") or ""
    models = task.get("models") or []

    headers = {"Authorization": f"Bearer {token}"}
    if quota_project:
        headers["X-Goog-User-Project"] = quota_project
    folder_id = _ensure_folder(headers, folder_name)
    print(f"[ingest] Drive 目录就绪: {folder_name} ({folder_id})", flush=True)

    TMP_DIR.mkdir(parents=True, exist_ok=True)
    for m in models:
        key = m["key"]
        filename = m["filename"]
        ver = m.get("civitai_version_id")
        existing = _find_existing(headers, folder_id, filename)
        if existing is not None and existing >= MIN_MODEL_BYTES:
            print(f"[ingest] 跳过已存在模型 {key}: {filename} ({existing / 1024 / 1024:.0f} MB)", flush=True)
            continue
        if not ver:
            print(f"[ingest] 跳过无 Civitai 版本号的模型 {key}", flush=True)
            continue
        dst = TMP_DIR / filename
        try:
            _download_civitai(int(ver), civitai_key, dst)
            _upload_resumable(headers, folder_id, dst)
            print(f"[ingest] 入库完成: {key} -> {folder_name}/{filename}", flush=True)
        finally:
            dst.unlink(missing_ok=True)


run()
