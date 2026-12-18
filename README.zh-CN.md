<div align="center">

# Colab Studio

**把 Google Colab 付费订阅 / Google AI 订阅里闲置的 GPU，变成随叫随到的私人 AI 绘图与改图工作站。**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab.svg)](https://www.python.org/)
[![React 19 + Ant Design](https://img.shields.io/badge/Frontend-React%2019%20%2B%20AntD-1677ff.svg)](https://react.dev/)
[![Docker Compose](https://img.shields.io/badge/Deploy-Docker%20Compose-2496ed.svg)](./docker-compose.example.yml)

[English](./README.md) | **简体中文**

![Colab Studio 工作台](./docs/images/workbench.webp)

</div>

---

## 为什么做 Colab Studio？

如果你已经订阅了 **Google Colab Pro / Pro+**，或包含 Colab 计算单元权益的 **Google AI 订阅（如 Google AI Pro / Ultra）**（最新档位与配额请以 [Colab 订阅页](https://colab.research.google.com/signup) 与 [Google AI 方案页](https://one.google.com/about/google-ai-plans/) 为准），多半遇到过这些痛点：

- **订阅算力长期闲置**：每月的计算单元不用就浪费，但又懒得天天手工开 Notebook 折腾环境。
- **手工 Notebook 体验脆弱**：每次断连都要重装依赖、重新拉取十几 GB 权重；运行时一回收图片就没了；想切大卡还得反复手动点选。
- **本地显存捉襟见肘**：同时流畅跑 SDXL 与 Qwen-Image-2.1 需要 40–80 GB 显存，远超绝大多数消费级显卡。

**Colab Studio** 把你自己的 Colab 订阅封装成一个自托管的多用户 Web 工作台：提交提示词或拖入参考图，后端自动完成开卡/接管、常驻内核推理、进度实时推送、本地永久画廊归档和空闲自动停机。

---

## 核心亮点

1. **按需开机与分级空闲自动停机** — 有任务才开卡，空闲后按卡型自动停机（小卡 L4/T4 默认 30 分钟，大卡 A100/H100/G4 默认 240 分钟并带低频心跳保活），既不轻易放弃难抢的大卡，也绝不整夜空烧计算单元。
2. **大卡优先轮换与网页会话接管** — 按 `H100 → A100:highmem → A100 → G4 → L4` 顺序轮换申请；支持优先接管你在 Colab 网页端开好的大卡，且严格保护你的其他网页笔记本内核不被误杀。
3. **文生图 + 一句话多图参考改图一体** — 左侧统一创作表单：无参考图即 SDXL / Pony 文生图，拖入/粘贴/从画廊加入 1–3 张参考图自动切换 **Qwen-Image-2.1**（FP8 / BF16 + 8 步 Turbo）改图模式，支持中文「图1/图2」指令自动规范化。
4. **常驻内核流水线，热态秒级出图** — 服务端通过进程内 Jupyter WebSocket + Comm 长连驱动常驻推理进程。A100-40GB 实测热态双图改图端到端约 **31s**（推理 **7.4s**）；显存 ≥ 60 GB 时 SDXL 与 Qwen 双模型同时常驻显存，零切换延迟。
5. **多用户公平队列、画廊历史链与 `/admin` 管理台** — 多用户数据与画廊严格隔离、共享 GPU 按用户轮转公平调度；提供 6 段实时进度条与 ETA、完整改图历史链、以及带全局置顶与审计日志的管理员视图。
6. **单向控制，凭证不落盘** — 服务端单向驱动 Colab，Colab 端永不回连你的服务器；短时 token、API Key 与参考图仅在内存中经 Comm 传递不落 Colab 磁盘；Google 凭证隔离在 `COLAB_STUDIO_HOME/.gcloud`，绝不污染全局 gcloud。

---

## 效果展示

<table>
  <tr>
    <td width="50%" align="center">
      <img src="./docs/images/edit-detail.webp" alt="多图参考改图与历史链" />
      <br />
      <sub><b>多图参考改图（Qwen-Image-2.1 FP8）</b> — 双图融合推理 5.4 秒出图，完整保留参考图与改图历史链</sub>
    </td>
    <td width="50%" align="center">
      <img src="./docs/images/live-progress.webp" alt="6 段实时进度与模型加载" />
      <br />
      <sub><b>6 段实时 SSE 进度</b> — 实时展示模型加载百分比、GPU 费率与分阶段耗时</sub>
    </td>
  </tr>
</table>

---

## 工作原理

![Colab Studio Architecture](./docs/architecture.svg)

所有生成的原图 PNG、WebP 缩略图、参数与改图链都会在完成后立即拉回本机 `data/` 目录持久化保存；即使 Colab 运行时随后停止清空磁盘，你的历史画廊依然完整保留在本地。

更多显存调度阈值、Comm 流水线与断线续收细节见 [架构深入说明](./docs/architecture.md)。

---

## 算力与耗时参考

*以下为 2026 年 12 月在 Google Colab 实测参考数据，实际耗时与计费费率以 Google Colab 当时资源池与所选模型为准。*

| 场景 | GPU | 实测耗时 | 说明 |
| --- | --- | --- | --- |
| 热态双图 Qwen-Image-2.1 改图（FP8 + 8 步 Turbo） | A100-40GB | **约 31s 端到端**（推理 `7.4s`） | 模型已在显存/内存热态 |
| SDXL 冷启动（含 Google Drive 并发拉取） | A100-40GB | **约 155s** | 后续同模型任务热态秒级出图 |
| Qwen-Image-2.1 首次加载（含 HF 下载） | A100-40GB | **约 180s** | 会话期间常驻复用 |
| 双模型同时常驻（SDXL + Qwen-2.1） | ≥60 GB（A100-80G / H100 / G4） | **0s 切换** | 两个模型同时驻留显存 |
| 小显存兜底 | L4（24 GB） | 支持（按需切换） | SDXL + Qwen FP8（CPU offload） |

---

## 5 分钟快速开始（Docker Compose）

### 前置条件
- 一台安装了 Docker 与 Docker Compose 的 Linux 服务器或主机
- 拥有 Colab 付费方案或包含 Colab GPU 权益的 Google 订阅账号

### 1. 准备部署目录与源码

```bash
mkdir -p colab-studio && cd colab-studio
git clone https://github.com/shellus/colab-studio.git source
cp source/docker-compose.example.yml docker-compose.yml
cp source/config.example.yaml config.yaml
chmod 600 config.yaml
mkdir -p data .gcloud .colab
```

### 2. 编辑 `config.yaml`

至少填写以下配置：
- `server.session_secret`：任意随机十六进制字符串
- `auth.users`：管理员用户名与初始密码（首次启动自动转为 bcrypt cost 12 哈希写回）
- `proxy`（可选）：受限网络环境访问 Google / Hugging Face / Civitai 所需的代理
- `huggingface.token` / `civitai.api_key`（可选）：访问受限 HF 权重或 Civitai 下载

### 3. 构建并启动容器

```bash
docker compose build
docker compose up -d
```

### 4. 完成项目级 Google ADC 授权（一次性）

凭证仅保存在部署目录的 `./.gcloud` 中，不影响宿主机全局 `~/.config/gcloud`：

```bash
docker compose exec -it colab-studio /app/bin/login
docker compose exec colab-studio /app/bin/whoami
docker compose exec colab-studio /app/bin/colab usage
```

### 5. （可选）将 Civitai 模型预入库到 Google Drive

利用低成本 Colab CPU 会话把 Civitai 模型转存至 Google Drive，后续开 GPU 时可高速并发拉取：

```bash
docker compose exec colab-studio /app/bin/ingest
```

浏览器访问 `http://<你的服务器>:3018` 登录即可开始创作！

---

## 可选组件：浏览器抢卡扩展

仓库 [`extension/`](./extension/README.md) 目录提供了一个可选的 Chrome MV3 扩展，通过 `/api/grabber/ws` 与服务端通信，在 CLI 暂时无法分配大卡时于专用 Colab Notebook 标签页协助申请运行时。

> **风险提示（自担风险）**：通过浏览器扩展与第三方网页交互可能触发人机验证或存在服务条款风险。该扩展完全可选且默认关闭（`grabber.enabled: false`）；不启用扩展时，Colab Studio 仅使用官方 Colab CLI 与手动网页会话接管（`bin/adopt`）即可完整运行。

---

## 配置速查与详细文档

- [配置与运维指南](./docs/configuration.md) — `COLAB_STUDIO_HOME` 路径规范、`config.yaml` 全量配置项、`bin/*` 工具与本地开发模式
- [架构深入说明](./docs/architecture.md) — Jupyter Comm 长连流水线、显存分级调度、会话安全边界
- [扩展通信协议](./docs/grabber-protocol.md) — 可选浏览器扩展的 WebSocket 协议说明

---

## 常见问题（FAQ）

**Q：使用 Colab Studio 会不会导致 Google 账号封号？**
Colab Studio 使用你本人授权的 Google 账号和已付费的计算单元，通过标准 Colab 运行时执行推理。但 Google 会依据其服务条款与合理使用政策（含内容合规、资源使用与自动化限制）进行管理，请务必自行审阅并遵守 Google Colab 服务条款。

**Q：计算单元（Compute Units）怎么计算？**
仅在 Colab GPU 运行时处于开启状态时由 Google 按所选 GPU 档位（T4/L4/A100/H100/G4）计费。Colab Studio 采用按需开机 + 空闲自动停机策略，可显著避免忘记关机造成的浪费；随时可通过 `bin/colab usage` 查看实时余额。

**Q：L4（24 GB）能跑什么？**
L4 可流畅运行全部 SDXL / Pony 模型预设，也支持通过 `torchao>=0.16.0` FP8 + CPU offload 运行 Qwen-Image-2.1 改图与文生图（切换模型时自动卸载）。A100 / H100 / G4 等 ≥40 GB 大卡可免除 offload 并支持双模型常驻。

**Q：是否支持自定义或无审查（Uncensored）社区模型？**
支持。所有模型均在你的私有 `config.yaml` 的 `models:` 段中声明（支持 Hugging Face 仓库与 Civitai 版本 ID）。你需自行对所选模型及生成内容负责，并确保符合当地法律法规与 Google Colab 服务条款。

---

## 免责声明与合规

- Colab Studio 为独立开源项目，**与 Google 无任何官方关联、背书或赞助关系**。
- 使用者须自行遵守 [Google Colab 服务条款与 FAQ](https://research.google.com/colaboratory/faq.html)、[Google 服务条款](https://policies.google.com/terms)、相关模型许可证以及所在地区法律法规。
- 请仅用于合法、合规的创作场景，严禁生成任何违法、非自愿或有害内容。

---

## Roadmap

- [ ] 通过 GitHub Container Registry（GHCR）提供多架构预构建 Docker 镜像
- [ ] 支持可插拔 LoRA 叠加与个人提示词预设
- [ ] 可选 S3 / 对象存储作为画廊后端
- [ ] 适配 Flux 等新一代文生图/改图管线

## 参与贡献

欢迎提交 Issue 与 Pull Request！提交前请阅读 [AGENTS.md](./AGENTS.md) 了解架构约定，并确保 `.venv/bin/pytest -v` 与 `cd frontend && npm run build` 全部通过。

## 致谢

- 模型预设与工作流参考 [uncensored-nsfw-ai-zh](https://paipiange.github.io/uncensored-nsfw-ai-zh/)
- 基于 Hugging Face [diffusers](https://github.com/huggingface/diffusers)、[Qwen-Image](https://huggingface.co/Qwen)、[FastAPI](https://fastapi.tiangolo.com/) 与 [Ant Design](https://ant.design/) 构建

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源 © 2026 [shellus](mailto:353358601@qq.com)。
