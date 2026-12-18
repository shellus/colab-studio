# Configuration & Operations Guide

All private configuration and runtime state live under `COLAB_STUDIO_HOME` (defaults to the repository root for local development, or `/data/studio` in Docker):

- `config.yaml` — main configuration (permissions `600`, never committed)
- `.env` — optional fallback environment variables (e.g., `HF_TOKEN`)
- `.gcloud/` — isolated project-level Google ADC credentials (`CLOUDSDK_CONFIG`)
- `.colab/` — project-level Colab session state (`sessions.json`)
- `data/` — SQLite database (`colab_studio.db`, auto-compatible with legacy `imgen.db`), full PNGs (`images/`), WebP thumbnails (`thumbs/`), session/page timeline screenshots (`session_events/`, auto-pruned at 30 days / 5,000 events / 200 screenshots), and managed endpoint records (`colab_endpoints.json`, `colab_adopted_endpoints.json`)

## Key Sections in `config.yaml`

Copy `config.example.yaml` to `config.yaml` and customize:

### `server`
- `host`, `port`: FastAPI bind address (default `0.0.0.0:3018`).
- `data_dir`: relative to `COLAB_STUDIO_HOME` (default `./data`).
- `session_secret`: random hex string for signing session cookies.
- `upload_max_mb`: max size per uploaded reference image (default `20`).

### `auth`
- `users`: static user list with `username`, `password`, and `role` (`admin` | `user`).
  - `password` accepts either a full `$2a$/$2b$/$2y$` bcrypt hash or an initial plaintext password (UTF-8 <= 72 bytes). On startup, plaintext passwords are automatically hashed with bcrypt cost 12 and written back safely.
  - Each user's jobs, gallery, and uploaded attachments are isolated. GPU instances are shared; queued jobs run in fair round-robin order across users.
  - Only `admin` users can stop GPU instances or open the `/admin` overview (with global pin, cancel, retry, delete, and audit logging).

### `proxy`
- Optional HTTP/HTTPS/ALL proxy for reaching Google, Hugging Face, and Civitai from restricted networks.
- In Docker Compose, use `http://host.docker.internal:<port>` (with `extra_hosts: ["host.docker.internal:host-gateway"]`) to reach a host proxy.

### `colab`
- `session_name`: Colab CLI session label (default `colab-studio`).
- `gpu_preference`: ordered list of GPU targets to rotate through when allocating via CLI (e.g., `["H100", "A100:highmem", "A100", "G4", "L4"]`). Supports `:highmem`.
- `adopt_web_sessions` (default `true`): before requesting via CLI, checks for existing unbound web GPU sessions and adopts the highest-tier GPU via `bin/adopt`.
- `idle_timeout_minutes` (default `30`): idle auto-stop for smaller GPUs (L4/T4).
- `idle_timeout_minutes_big` (default `240`): idle auto-stop for >=40 GB GPUs (A100/H100/G4).
- `idle_keepalive_interval_seconds` (default `480`): lightweight Jupyter Comm `ping` keepalive interval during idle standby.
  - Observed limitation: sessions adopted from the Colab web UI are also subject to Colab's own browser-side inactivity disconnect. The Comm keepalive keeps the kernel connection alive but does not count as user activity in the notebook tab, so such sessions can be reclaimed roughly 30–50 minutes after the last interaction in the tab, long before `idle_timeout_minutes_big` expires. Treat `idle_timeout_minutes_big` as an upper bound, not a guarantee.
  - Observed on a Google AI Ultra account (2026-12): the web UI disconnected an idle A100 runtime exactly 60 minutes after the last interaction in the tab, with no "are you still there" warning beforehand. The disconnect only detached the browser frontend; the VM and all kernels (including the server's resident kernel) stayed alive for at least several minutes, and reconnecting from the dialog re-attached to the same VM. The length of this grace period before the VM is actually reclaimed has not been measured yet.
- `qwen_no_offload_min_vram_gb` (default `36.0`): VRAM threshold for keeping Qwen-2.1 FP8 fully on GPU without CPU offload.
- `dual_resident_min_vram_gb` (default `60.0`): VRAM threshold for keeping both SDXL and Qwen-2.1 resident in VRAM simultaneously.
- `edit_model_key` / `edit_max_long_side` (default `1280`) / `edit_max_reference_images` (default `3`) / `batch_max_jobs` (default `8`).

### `models`
- Fixed model presets (sampler, steps, CFG, clip skip, prompt prefix, negative prompt) enforced server-side so users cannot accidentally break model recipes.
- Supports `sdxl`, `pony`, and `qwen21` (`chatrlabs_fp8` with `torchao>=0.16.0` + 8-step Turbo LoRA, or `official_bf16`; `bnb NF4` is explicitly blocked due to visual artifacts).

### `grabber` & `notify` (Optional)
- `grabber`: enables `/api/grabber/ws` for the optional Chrome MV3 extension (see [grabber-protocol.md](./grabber-protocol.md)).
  - `auto_reconnect_on_inactivity` (default `false`): when enabled, instructs the extension to click "Reconnect" once if Colab displays the inactivity-disconnect dialog while the server is still actively managing that GPU session (`managed_active=true`, never after idle auto-stop or manual stop). **Use at your own risk**: automated interaction with Colab's inactivity dialog may violate Google Colab's Terms of Service.
- `notify`: optional WeCom group webhook for actionable alerts (captcha/blocked, grabber offline while waiting, auto-reconnect failure or unexpected new VM, etc.), bypassing overseas proxy automatically.

## CLI Helper Scripts (`bin/`)

All helper scripts honor `COLAB_STUDIO_HOME` (defaulting to the repo root):

```bash
# Authenticate isolated project ADC (Colab + drive.file scopes)
bin/login

# Inspect authenticated account & scopes
bin/whoami

# Check Colab sessions and compute unit balance
bin/colab sessions
bin/colab usage

# Pre-ingest Civitai models into Google Drive using a low-cost CPU runtime
bin/ingest
bin/ingest <model_key>

# Manually adopt an existing web Colab GPU session
bin/adopt <endpoint> [-s colab-studio]
```

## Local Development (`tmux-dev-manager.sh`)

```bash
uv venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
cd frontend && npm install && cd ..
./tmux-dev-manager.sh start   # uvicorn --reload + Vite dev server
./tmux-dev-manager.sh health
./tmux-dev-manager.sh stop
```
