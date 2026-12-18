<div align="center">

# Colab Studio

**Turn idle GPUs from your paid Google Colab / Google AI subscription into an on-demand private AI image generation & editing workstation.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab.svg)](https://www.python.org/)
[![React 19 + Ant Design](https://img.shields.io/badge/Frontend-React%2019%20%2B%20AntD-1677ff.svg)](https://react.dev/)
[![Docker Compose](https://img.shields.io/badge/Deploy-Docker%20Compose-2496ed.svg)](./docker-compose.example.yml)

**English** | [简体中文](./README.zh-CN.md)

![Colab Studio Workbench](./docs/images/workbench.webp)

</div>

---

## Why Colab Studio?

If you already pay for **Google Colab Pro / Pro+** or a **Google AI subscription (such as Google AI Pro / Ultra) that includes Colab compute units** (see [Colab Plans](https://colab.research.google.com/signup) and [Google AI Plans](https://one.google.com/about/google-ai-plans/) for current tier benefits), you probably know these frustrations:

- **Idle compute units go unused**: monthly compute units expire or sit idle when you don't have time to babysit notebooks.
- **Manual Colab notebooks are fragile**: re-running install cells, re-downloading 10 GB checkpoints after every disconnect, losing generated images when a runtime recycles, and clicking "Change runtime type" repeatedly just to get a high-VRAM GPU.
- **Local hardware limits**: running SDXL alongside Qwen-Image-2.1 comfortably requires 40–80 GB of VRAM — far beyond most consumer GPUs.

**Colab Studio** wraps your own Colab subscription into a self-hosted, multi-user web studio. Submit a prompt or drop in reference images, and the server handles GPU allocation, warm kernel execution, progress streaming, persistent local gallery storage, and automatic idle shutdown.

---

## Key Highlights

1. **On-Demand Boot & Tiered Idle Auto-Stop** — Spins up a GPU only when jobs arrive, keeps high-VRAM GPUs (A100/H100/G4) warm with lightweight keepalives during active sessions, and automatically shuts down idle runtimes (default 30 min for L4/T4, 240 min for >=40 GB GPUs) so you never burn compute units overnight.
2. **Big-GPU Rotation & Web Session Adoption** — Rotates through your preferred GPU list (`H100 → A100:highmem → A100 → G4 → L4`) and can automatically adopt high-tier GPUs you started in the Colab web UI without disturbing your other interactive notebooks.
3. **Unified Text-to-Image + One-Sentence Multi-Reference Editing** — Seamlessly switch between SDXL/Pony text-to-image and **Qwen-Image-2.1** (FP8 / BF16 + 8-step Turbo) image editing with up to 3 reference images (click, drag-and-drop, `Ctrl+V` paste, or pick from gallery).
4. **Resident Kernel Pipeline for Fast Warm Runs** — Keeps a persistent Python daemon connected over Jupyter WebSocket + Comm inside the runtime. On A100-40GB, warm 2-reference image editing completes end-to-end in **~31s** (inference **7.4s**); >=60 GB GPUs keep both SDXL and Qwen resident in VRAM simultaneously for zero swap latency.
5. **Multi-User Fair Queue, Gallery & `/admin` Console** — Per-user isolated galleries and upload attachments, fair round-robin job scheduling across users, full edit-history chains, live 6-stage SSE progress with ETA, and an admin console with global priority pinning and audit logs.
6. **One-Way Control & Zero-Disk Credentials** — Your server drives Colab outward only (Colab never connects back to your server). Short-lived tokens, API keys, and reference images stay in memory over the Comm channel and are never left on Colab disk; local credentials stay isolated in `COLAB_STUDIO_HOME/.gcloud`.

---

## Showcase

<table>
  <tr>
    <td width="50%" align="center">
      <img src="./docs/images/edit-detail.webp" alt="Multi-Reference Image Editing &amp; History Chain" />
      <br />
      <sub><b>Multi-Reference Image Editing (Qwen-Image-2.1 FP8)</b> — Merging 2 reference images in 5.4s with full edit history chain</sub>
    </td>
    <td width="50%" align="center">
      <img src="./docs/images/live-progress.webp" alt="Live 6-Stage Progress &amp; Model Loading" />
      <br />
      <sub><b>Live 6-Stage SSE Progress</b> — Real-time model download, GPU rate indicator, and per-stage timings</sub>
    </td>
  </tr>
</table>

---

## How It Works

![Colab Studio Architecture](./docs/architecture.svg)

All generated full-resolution PNGs, WebP thumbnails, prompt metadata, and edit chains are pulled back immediately to your local `data/` directory. Even after a Colab runtime shuts down and its ephemeral disk is wiped, your entire gallery stays permanently on your server.

See [Architecture Deep Dive](./docs/architecture.md) for VRAM scheduling thresholds, Comm pipelining, and disconnect recovery details.

---

## Measured Performance & Compute Reference

*Measured on Google Colab in December 2026; actual rates and timings vary with Google Colab capacity and model sizes.*

| Scenario | GPU | Measured Timing | Notes |
| --- | --- | --- | --- |
| Warm 2-ref Qwen-Image-2.1 edit (FP8 + 8-step Turbo) | A100-40GB | **~31s end-to-end** (`7.4s` inference) | Model already warm in memory |
| SDXL cold start (incl. Google Drive parallel pull) | A100-40GB | **~155s** | Subsequent jobs run warm in seconds |
| Qwen-Image-2.1 first load (incl. Hugging Face pull) | A100-40GB | **~180s** | Cached locally for the rest of the session |
| Dual-model residency (SDXL + Qwen-2.1) | >=60 GB (A100-80G / H100 / G4) | **0s swap** | Both models remain loaded in VRAM |
| Low-VRAM fallback | L4 (24 GB) | Supported (slower swap) | SDXL + Qwen FP8 with CPU offload |

---

## 5-Minute Quick Start (Docker Compose)

### Prerequisites
- A Linux server or workstation with Docker & Docker Compose
- A Google account with a paid Colab plan or Google AI subscription that includes Colab GPU access

### 1. Clone and prepare the deployment directory

```bash
mkdir -p colab-studio && cd colab-studio
git clone https://github.com/shellus/colab-studio.git source
cp source/docker-compose.example.yml docker-compose.yml
cp source/config.example.yaml config.yaml
chmod 600 config.yaml
mkdir -p data .gcloud .colab
```

### 2. Edit `config.yaml`

Set at minimum:
- `server.session_secret`: any random hex string
- `auth.users`: your admin username and initial password (automatically hashed with bcrypt on first start)
- `proxy` (optional): if your server needs an HTTP proxy to reach Google / Hugging Face / Civitai
- `huggingface.token` / `civitai.api_key` (optional): for gated HF models or Civitai downloads

### 3. Build and start the container

```bash
docker compose build
docker compose up -d
```

### 4. Authenticate your dedicated Google account (once)

Credentials are stored exclusively in `./.gcloud` inside your deployment directory — never touching your host's global `~/.config/gcloud`.

```bash
docker compose exec -it colab-studio /app/bin/login
docker compose exec colab-studio /app/bin/whoami
docker compose exec colab-studio /app/bin/colab usage
```

### 5. (Optional) Pre-ingest Civitai models to Google Drive

Uses a cheap Colab CPU runtime to mirror Civitai checkpoints to your Google Drive for faster parallel pulls:

```bash
docker compose exec colab-studio /app/bin/ingest
```

Open `http://<your-server>:3018`, sign in, and start generating!

---

## Optional: Browser GPU Helper Extension

This repository includes an optional Chrome MV3 extension in [`extension/`](./extension/README.md) that connects to `/api/grabber/ws` to request a runtime on a dedicated Colab notebook tab when CLI allocation returns unavailable capacity.

> **Use at your own risk**: Automated browser interaction with third-party web interfaces may violate service policies or trigger CAPTCHA challenges. The extension is completely optional and disabled by default (`grabber.enabled: false`). Colab Studio works out of the box using only the official Colab CLI and manual web session adoption (`bin/adopt`).

---

## Configuration & Documentation

- [Configuration & Operations Guide](./docs/configuration.md) — `COLAB_STUDIO_HOME`, all `config.yaml` options, CLI helper scripts (`bin/*`), and local dev workflow
- [Architecture Deep Dive](./docs/architecture.md) — Jupyter Comm protocol, VRAM thresholds, session safety boundaries
- [Grabber Extension Protocol](./docs/grabber-protocol.md) — WebSocket protocol for the optional extension

---

## FAQ

**Q: Could using Colab Studio get my Google account banned?**
Colab Studio uses your own authenticated Google account and paid Colab compute units via standard Colab APIs and runtimes. However, Google enforces its own Terms of Service and Acceptable Use policies (including content, resource usage, and automation rules). Always review and comply with Google Colab's Terms of Service.

**Q: How are Compute Units consumed?**
Compute Units are billed by Google Colab only while a GPU runtime is active, at rates determined by the GPU tier (T4/L4/A100/H100/G4). Because Colab Studio starts GPUs on demand and shuts them down automatically after idle timeout, you avoid paying for forgotten runtimes. Check your live balance anytime via `bin/colab usage`.

**Q: What can an L4 (24 GB) GPU run?**
L4 runs all SDXL and Pony presets smoothly, and can also run Qwen-Image-2.1 in FP8 (`torchao>=0.16.0`) with automatic CPU offload and on-demand model swapping. Higher-VRAM GPUs (A100/H100/G4) remove CPU offload and enable dual-model residency.

**Q: Can I configure custom or uncensored community models?**
Yes. Models are defined declaratively under `models:` in your private `config.yaml` (supporting Hugging Face repos and Civitai version IDs). You are solely responsible for the models you choose and the content you generate, and must ensure compliance with applicable laws and Google Colab's Terms of Service.

---

## Disclaimer & Compliance

- Colab Studio is an independent open-source project and is **not affiliated with, endorsed by, or sponsored by Google**.
- Users are solely responsible for complying with the [Google Colab Terms of Service](https://research.google.com/colaboratory/faq.html), [Google Terms of Service](https://policies.google.com/terms), model licenses, and all applicable local laws.
- Only generate lawful content depicting consenting/fictional adults where applicable. Never use this software to generate illegal, non-consensual, or harmful material.

---

## Roadmap

- [ ] Pre-built multi-arch Docker images via GitHub Container Registry (GHCR)
- [ ] Pluggable LoRA stack & per-user prompt presets
- [ ] Optional S3 / object storage backend for galleries
- [ ] Flux / newer diffusion pipeline adapters

## Contributing

Issues and Pull Requests are welcome! Please read [AGENTS.md](./AGENTS.md) for architecture boundaries and testing requirements (`.venv/bin/pytest -v` and `cd frontend && npm run build`) before submitting a PR.

## Acknowledgments

- Model preset guidance inspired by [uncensored-nsfw-ai-zh](https://paipiange.github.io/uncensored-nsfw-ai-zh/)
- Built on top of Hugging Face [diffusers](https://github.com/huggingface/diffusers), [Qwen-Image](https://huggingface.co/Qwen), [FastAPI](https://fastapi.tiangolo.com/), and [Ant Design](https://ant.design/)

## License

Released under the [MIT License](./LICENSE) © 2026 [shellus](mailto:353358601@qq.com).
