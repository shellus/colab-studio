# AGENTS.md

本项目是 **colab-studio**（基于 Google Colab GPU 的 SDXL 文生图与 Qwen-Image-2.1 改图工作台）开源代码仓库。维护时遵守以下开发与架构约定：

## 路径解耦与凭证边界

- **统一运行态根目录 `COLAB_STUDIO_HOME`**：所有私有与运行态文件（`config.yaml`、`.env`、`.gcloud/`、`.colab/`、`data/`）均相对 `COLAB_STUDIO_HOME` 解析（未设置时默认回退到代码仓库根目录，兼容本地开发）。新增代码不得硬编码假定私有文件位于 `PROJECT_ROOT`。
- **禁止使用全局 gcloud 凭证**：所有 Colab 与 gcloud 调用必须经由 `bin/colab` 或设置 `CLOUDSDK_CONFIG=$COLAB_STUDIO_HOME/.gcloud` 与 `GOOGLE_APPLICATION_CREDENTIALS=$COLAB_STUDIO_HOME/.gcloud/application_default_credentials.json`。
- **禁止提交敏感与运行态文件**：`config.yaml`、`.env`、`.gcloud/`、`.colab/`、`data/`、`README.local.md` 均不入库；提交前检查 `git diff` 排除密钥、密码哈希、代理凭据、真实域名/IP 与机器环境特征。
- 传递给 Colab worker 的任务载荷与 `ingest.json` 若含短时 access token、HF_TOKEN 或 Civitai Key，worker 读取后必须立即删除或仅驻留内存，不得在日志中打印凭据值。

## 架构与业务约定

- **单向控制与内核长连**：服务端主动管理 Colab 会话与进程内 Jupyter WebSocket + Comm 双向长连，Colab 端不回连服务端。低频启停/接管走 `bin/colab`，依赖安装统一复用唯一 `kernel_id`（避免 `colab install` 泄漏孤儿内核）。
- **单实例单队列**：`backend/manager.py` 串行消费 SQLite `jobs` 队列（多用户按轮转公平调度），启停与执行受 `_lifecycle_lock` 保护；开机阶段按 `colab.gpu_preference` 轮换卡型并带退避重试。
- **禁止误杀非本项目 Colab 会话与网页内核**：孤儿会话清理仅允许停止在 `$COLAB_STUDIO_HOME/data/colab_endpoints.json` 中记录过的本项目 endpoint；不在记录中的 `[?]` 会话只能记 WARNING 日志，不得停止（除非显式开启 `colab.adopt_web_sessions: true` 或人工运行 `bin/adopt` 接管入库）。接管自网页端的会话（记入 `$COLAB_STUDIO_HOME/data/colab_adopted_endpoints.json`）严禁执行远端孤儿内核清理。
- **HF_TOKEN 安全传递**：任务载荷若含 `hf_token` 必须显式传入，无 token 时显式 `token=False`，避免触发 Colab vault 超时。
- **模型预设不可由前端篡改**：采样器、步数、CFG、Clip skip、负向提示词、Pony 评分标签与 Qwen-2.1 8 步 Turbo 预设均以 `config.yaml` 为准；不使用 WebUI 专有语法（如 `(word:1.2)`、`BREAK`）。
- **Qwen-2.1 量化与显存调度约束**：禁止对 Qwen 模型使用 `bnb NF4` 量化（配置校验与 worker 均强制拦截）；默认使用 `chatrlabs` FP8（`torchao>=0.16.0`）+ 8 步 Turbo LoRA，大卡可选官方 BF16 并支持双模型常驻，小卡按需卸载切换。
- **本地上传与改图参考图边界**：上传图片必须按真实内容校验 JPG/PNG/WebP、限制大小（`server.upload_max_mb`）、按 EXIF 方向转正并剥离 EXIF/GPS；超长边（`colab.edit_max_long_side`）等比缩放后传递，不落盘泄露原图。
- **模型获取与 Drive 访问**：HF 托管模型优先走 HF 单文件直连，失败回退 Drive；Civitai 模型统一使用项目 ADC 的 `drive.file` scope 与 `X-Goog-User-Project`（quota project）并发 Range 下载，失败降级单流或直连下载。

## 验证要求

- 后端改动需通过 `.venv/bin/pytest -v`。
- 前端改动需通过 `cd frontend && npm run build`（含 `tsc -b`）。
- 涉及真实 Colab 会话的验证不得留下非服务管理的游离会话。
