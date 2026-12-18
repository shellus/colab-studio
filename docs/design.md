# Colab Studio 工作台设计（第一阶段）

## 目标

在自托管服务器上提供网页工作台（例如 `https://colab-studio.example.com`）：选择模型、提交文生图任务、按需启停 Colab GPU 实例，生成结果自动拉回服务端并以画廊展示。

## 架构

```text
浏览器 ──HTTPS──> 中心 Nginx ──> FastAPI（任务队列 / SQLite / 图片目录）
                                     │  bin/colab new|exec|download|stop
                                     ▼
                           Colab L4 会话：diffusers 常驻 worker
                                     │  启动时从 Drive 复制模型到本地盘
                                     ▼
                           Google Drive：模型库
```

- **Colab worker**：diffusers，统一支持 SDXL 系（SDXL / Pony）与 `Qwen-Image-2.1`（文生图 + 单图/多图改图）。显存决策解耦为两个阈值（可配置）：≥ **36 GB**（含 A100-40GB 39.49 GB）时 Qwen FP8 全上卡免 offload；≥ **60 GB**（A100-80GB / H100 / G4）时 SDXL 与 Qwen-2.1 双管线同时常驻、零切换；低于 60 GB 时按需卸载旧管线并记录切换耗时（`switch_s`）到 SUMMARY 日志；小卡（如 L4 24 GB）上 Qwen 仅允许 `torchao>=0.16.0` FP8 + CPU offload（禁止 `bnb NF4`）。仅本项目 `bin/colab new` 创建的会话允许清理孤儿 `colab_kernel_launcher` 内核，接管自网页端的会话严禁清理其他内核。
- **A100-40GB 端到端实测耗时**：热态双图换衣约 **31s**（合并 `job_bundle.zip` 上传 `6s` / `exec 20s` 含全上卡推理 `7.4s` / `download+ingest 5s`）；SDXL 冷启含 Drive 拉取约 **155s**；首次 Qwen-2.1 加载含 HF 下载约 **180s**。
- **模型获取与 Drive 访问（最终方案）**：实测 `colab drivemount` 触发 `dfs_ephemeral` 交互式浏览器授权，不可用于无人值守守护进程。最终策略：
  - **HF 托管模型**（如 `realvis`，配置 `hf_repo` + `hf_filename`）：默认走 Hugging Face 单文件直连（开启 `HF_XET_HIGH_PERFORMANCE=1` / `HF_HUB_ENABLE_HF_TRANSFER=1`，直接下载与 `filename` 一致的单文件权重），失败时回退到 Google Drive。
  - **Civitai 来源模型**（如 `lustify`、`juggernaut`、`ponyrealism`、`cyberpony`）：使用项目 ADC 的 `drive.file` scope（完整 `drive` scope 属受限权限，gcloud 公共 OAuth 客户端申请会被 Google 拦截；`drive.file` 只能访问本应用创建的文件，模型须经 `bin/ingest` 入库）并附带 `X-Goog-User-Project`（quota project），worker 通过 Google Drive v3 REST API 分段并行下载（并发数由 `colab.drive_download_workers` 配置，默认 8；实测 8 并发略快于 16 并发），失败时降级单流或回退 Civitai 直连。
  - 同体积单文件（6616.7 MB）实测拉取速度对比：

| 方案 | 实测样本（单文件） | 耗时 | 平均速度 |
| :--- | :--- | ---: | ---: |
| Drive 单连接 | `lustify_zenith_v9.safetensors`（6616.7 MB，L4） | 403.4s | 16.4 MB/s |
| Drive 8 并发 Range（默认） | `lustify_zenith_v9.safetensors`（6616.7 MB，CPU / L4） | 49.0s / 27.2s | 134.9 / 243.4 MB/s |
| HF 单文件直连（默认，HF 模型） | `RealVisXL_V5.0_fp16.safetensors`（6616.7 MB，CPU / L4） | 45.4s / 21.7s | 145.7 / 305.2 MB/s |

- **通信**：服务端推送。依赖安装与任务执行统一走 `bin/colab exec`（复用唯一 `kernel_id`，避免 `colab install` 泄漏孤儿内核），带首输出/无输出超时强杀进程组、秒级检测 `RuntimeError: Connection was lost.` 强杀挂死 CLI 进程、断连时经 HTTP 读取 `/content/worker_state.json` 防并发双跑（远端仍在跑/已完成则直接续收 `/content/out.zip`）、远端 `/content/job.json` 清理及自动重试；完成后 `bin/colab download` 取回。Colab 不回连服务端。
- **GPU**：默认按 `colab.gpu_preference` 列表轮换申请（示范：`[H100, A100:highmem, A100, G4, L4]`，支持 `:highmem` 后缀传 `--high-mem`；留空时仅用 `colab.gpu`）。实测 Colab 网页端能排队抢到大卡（如 A100 80GB High-RAM），而 CLI 单次 `colab new` 在池满时直接 503（耗时约 1.5–3 分钟，无缩短超时参数）；可配置 `colab.adopt_web_sessions: true` 或手动执行 `bin/adopt <endpoint> [-s name]` 接管网页端已开的大卡会话，接管后登记进 `data/colab_endpoints.json` 并在用完后正常停机。一轮全失败后再按 `start_retry_*` 退避重试，并在状态接口与日志中记录实际分配到的卡型。
- **实例生命周期与运维**：有任务且实例未开时自动 `new` → 安装依赖 → 拉取模型 → 执行；队列空闲 30 分钟自动 `stop`。`colab new` 成功后把 endpoint 记录在 `data/colab_endpoints.json`，正常 `stop` 后移除；开机前与 `precondition failed` 时，仅清理**记录在 `data/colab_endpoints.json` 中**且当前显示为 `[?]` 的本项目孤儿 GPU 会话，未记录的 `[?]` 会话（如用户在网页手动开启的会话）仅记 WARNING 日志，绝不误杀。网页保留手动启停，并显示实际 GPU 型号、费率、算力余额。
- **单实例单队列**：任务按提交顺序串行执行。

## 模型

- **入库**：一条 `bin/` 命令开 Colab **CPU** 会话，从 Civitai / Hugging Face 直接下载到 Drive。第一阶段不做网页入口。
- **首批**（Civitai 版本号）：

| 键 | 模型 | 来源 |
| :--- | :--- | :--- |
| `lustify` | Lustify ZENITH V9 | Civitai `3045803` |
| `realvis` | RealVisXL V5.0 fp16 | Civitai `789646`（或 HF `SG161222/RealVisXL_V5.0`） |
| `juggernaut` | Juggernaut XL Ragnarok | Civitai `1759168` |
| `ponyrealism` | Pony Realism v2.2 | Civitai `914390` |
| `cyberpony` | CyberRealistic Pony v18 fp16 | Civitai `2884631` |

- Civitai 下载地址：`https://civitai.com/api/download/models/<版本号>?token=<CIVITAI_KEY>`
- **预设**：每个模型固定采样器、步数、CFG、Clip skip、负向提示词，Pony 系自动前置评分标签。参数取自 [uncensored-nsfw-ai-zh](https://paipiange.github.io/uncensored-nsfw-ai-zh/) 教程，写在配置文件中，网页不可修改。
- WebUI 专有语法（`(word:1.2)`、`BREAK`）在 diffusers 中不生效，预设中不使用。

## 网页功能

- **统一左侧「创作」表单**：顺序为模型 → 参考图（可选，最多 `colab.edit_max_reference_images` 默认 3 张，槽位标 `图1（主图）/图2/图3`）→ 提示词/改图指令 → 画幅/张数/种子（仅文生图显示）→ 生成。参考图支持点击上传、拖入表单任意位置、`Ctrl+V` 粘贴剪贴板图片、从画廊加入，支持悬停预览、删除重排与拖拽调序。无参考图自动为文生图，有参考图自动为改图（选 SDXL/Pony 时自动切到 `qwen21` 并提示，清空参考图后恢复原模型）；多图中文 `图1/图2` 自动规范化为 `Picture 1/2/3` 写入 `effective_prompt`。所有模型预设由 `config.yaml` 决定，前端不可篡改。
- **上传原图作为附件（不混入画廊）**：支持 JPG/PNG/WebP 上传（单张上限 `server.upload_max_mb` 默认 20 MB），后端按内容校验（不看扩展名）、按 EXIF 转正并剥离 EXIF/GPS 后重编码为 PNG 入库（`source=upload`）。`/api/images` 默认排除 `source=upload`（可传 `include_uploads=true` 包含）；删除结果图不级联删除上传原图，仍被引用的上传原图受 409 删除保护；送到 Colab 前超长边（默认 1280）等比缩放并与 `job.json` 合并为 `/content/job_bundle.zip` 一次推送，worker 用完即删。
- **画廊与卡片操作**：卡片悬停显示圆形毛玻璃图标栏（移动端常显）：下载、放大查看、详情与历史链、继续改（设为图1并聚焦表单）、加为参考图、复制到工作台（回填提示词/参数及原参考图）、删除；右下角 `参考图 N` 角标可弹窗预览全部参考图（含上传原图）并一键放回表单；改图结果底部低调标注“由 #源图 改图：<指令>”。顶部保留一键模糊全部缩略图（按设备记住）。
- **任务级进度与实例管理**：
  - 任务卡片展示 6 段进度条（排队 → 获取 GPU → 准备环境 → 加载模型 → 出图 → 回传），已完成段显示耗时，当前段显示下载百分比、第 `i/N` 张与第 `k/steps` 步、卡型尝试轮次及基于历史结构化 `stage_timings` 中位数估算的剩余秒数；
  - 等卡阶段提供 Colab 网页开卡指引与新标签页入口，检测到网页大卡即时提示接管；支持排队/等卡取消、失败一键重试与折叠查看原始日志；
  - 实例面板收拢为页头小标签（点击展开弹层查看余额/费率/倒计时并启停，停卡后 GPU 显式为空）；
  - 画廊顶部为活动任务显示占位卡（改图用源图+半透明蒙版，出一张替换一张），配合动态 `document.title` 与浏览器 `Notification` 提醒。
- **画廊**：缩略图、来源标签、改图入口；点开看大图、参数、参考图与历史链；"同参数再生成"；删除。顶部一键模糊全部缩略图（默认不模糊，按设备记住）。
- **登录与多用户隔离**：`config.yaml` 静态配置 `auth.users`（`username`、`password`、`role: admin | user`，首次明文自动 cost 12 哈希原地原子写回；旧 `password_hash` 启动时自动迁移为 `admin`）。`jobs` / `images` 按 `owner` 隔离（跨用户访问或引用统一返回 404），工作台保持只看自己；SSE `/api/events` 默认按用户过滤任务事件（仅 `admin` 在 `/admin` 页传 `scope=all` 接收全员事件）；Colab 实例全员共享，全局队列按用户轮转（round-robin）公平调度，仅 `admin` 可手动停止实例。
- **管理员独立管理视图（`/admin`）**：仅 `admin` 角色可访问（普通用户隐藏入口且直访跳回 `/`），提供全员任务表（多维筛选与分页同步 URL query 与 `localStorage`）、全员画廊（缩略图标注用户名，复用公共图片详情弹窗含参考图与历史链预览）、用户概览（任务/图片/失败数、最近活动与累计 GPU 净服务时长）及跨用户管理操作（全局置顶越过轮转、取消、重试、删除，全部写入 `INFO` 审计日志与 `last_operator`）。
- **存储**：图片永久保存在服务端数据目录，参数与改图链记录在 SQLite。

## 路线图状态

- **[已实现] 保留 SDXL + 新增 Qwen-Image-2.1 能力**：SDXL 保持为默认写实与 NSFW 文生图引擎；`Qwen-Image-2.1`（默认 `chatrlabs` FP8 + 8 步 Turbo LoRA，可在 `config.yaml` 切官方 BF16）支持一句话改图、多轮迭代链条与 Qwen 直接文生图。
- **[已实现] 多图参考改图**：第一版支持最多 3 张参考图（主图 + 2 张参考图，可来自画廊或现场上传），按序传给 `QwenImage21Pipeline(image=[...])`。
- **[已实现] 本地上传图片改图**：按内容校验 JPG/PNG/WebP、去 EXIF/GPS、按 EXIF 转正后入库画廊并参与单图/多图改图。
- **[已实现] 多模型显存策略与网页大卡接管**：≥40 GB 大卡双模型常驻、L4 按需卸载切换（仅 FP8 + offload）；默认 `adopt_web_sessions: true` 优先接管网页大卡。
- **[已实现] 多用户隔离与共享实例公平调度**：静态 `auth.users` 配置、bcrypt 原子写回、任务/图片/SSE 按用户隔离、全局队列按用户轮转、普通用户隐藏/禁止停止实例。
- **[后续考虑]** 网页模型管理、局部遮罩重绘、Chroma、Wan 视频、ADetailer、高清修复。

## 运行与配置

- 生产：systemd；开发：`tmux-dev-manager.sh`，会话 `colab-studio-dev`。
- 配置：`config.yaml`（gitignore）+ `config.example.yaml`，承载代理、Civitai Key、管理员密码、监听端口、空闲超时、模型预设。现有 `.env` 迁移进来。
- 凭证：沿用项目级 ADC（`.gcloud/`）与会话状态（`.colab/`）。

## 里程碑

| # | 内容 | 验收 |
| :--- | :--- | :--- |
| M0 | 验证 `colab drivemount` 在项目 ADC 下可用 | CPU 会话内能读写 Drive 目录；不可用则补 Drive scope 重新 `bin/login` |
| M1 | 模型入库命令 + worker（从 Drive 复制、加载、按预设出图） | 5 个模型均在 Drive；L4 会话按预设各出 1 张图 |
| M2 | FastAPI：配置加载、登录、任务队列、实例生命周期、结果回传 | 命令行调 API 能完成提交→自动开实例→出图→取回→空闲关闭 |
| M3 | 前端：提交、实例面板、画廊 | 浏览器完整走通 |
| M4 | systemd、Nginx、穿透映射发布 HTTPS 工作台 | 外网 HTTPS 登录后可用 |
