# Architecture Deep Dive

![Colab Studio Architecture](./architecture.svg)

## 1. One-Way Control & In-Process Jupyter Comm Pipeline

Colab Studio never requires Google Colab runtimes to connect back to your server (no reverse tunnels or exposed public ports needed on the GPU side):

- **Low-frequency lifecycle (`bin/colab`)**: session creation, web session adoption (`bin/adopt`), usage balance queries, and shutdown are driven via the isolated project ADC in `$COLAB_STUDIO_HOME/.gcloud`.
- **High-frequency execution (`backend/kernel_client.py` + `worker/gen.py`)**: the server connects directly over `httpx` + `websockets` to a dedicated Jupyter `kernel_id` inside the Colab runtime and launches a resident daemon via Jupyter Comm (`target_name="imgen_worker"`).
- **In-memory payload & pipelining**: job parameters, short-lived tokens, and base64 reference images travel over the Comm channel in memory without being written to Colab disk. Up to 3 jobs are pre-pushed into the kernel queue for seamless pipelining, with per-job fault isolation.
- **Disconnect recovery**: if the WebSocket drops mid-generation, the backend reconnects and calls `query` to retrieve cached results from the kernel without re-running inference.

## 2. Dual-Model VRAM Scheduling

VRAM scheduling is controlled by two configurable thresholds in `config.yaml`:

| Available VRAM | Behavior |
| --- | --- |
| **>= 60 GB** (e.g., A100-80GB / H100 / G4) | SDXL/Pony and Qwen-Image-2.1 stay resident in VRAM simultaneously — zero model swap latency. |
| **36–59 GB** (e.g., A100-40GB) | Qwen-2.1 FP8 runs fully on GPU with no CPU offload; inactive model is moved to host RAM when memory permits and swapped back to GPU on demand. |
| **< 36 GB** (e.g., L4 24GB) | On-demand model unloading; Qwen-2.1 uses FP8 (`torchao>=0.16.0`) + CPU offload. (`bnb NF4` is blocked by config validation and worker checks.) |

## 3. Session Safety & Web Runtime Protection

- Only endpoints explicitly created or adopted by Colab Studio (recorded in `data/colab_endpoints.json`) may be stopped during orphan cleanup.
- Unbound web sessions (`[?]`) are never terminated unless adopted (`colab.adopt_web_sessions: true` or manual `bin/adopt`).
- Adopted web sessions (recorded in `data/colab_adopted_endpoints.json`) are strictly protected from remote kernel cleanup so your interactive browser notebooks are never killed.

## 4. Unified Studio Workflow & Storage

- **Auto mode switching**: empty reference slots = Text-to-Image (`txt2img`); adding 1–3 reference images (upload, drag-and-drop, `Ctrl+V` paste, or from gallery) switches to Image Editing (`edit`) and auto-selects the edit-capable model (restoring the previous model when cleared).
- **Clean gallery separation**: uploaded reference photos are validated by magic bytes (JPG/PNG/WebP), EXIF-oriented, stripped of EXIF/GPS metadata, stored as attachments (`source=upload`), hidden from the main gallery by default, and protected from deletion (`409 Conflict`) while referenced.
- **Real-time SSE progress**: `/api/events` streams 6-stage progress (`queued → gpu → env → load → generate → transfer`), step/download percentages, and historical-median ETA directly to the browser.
