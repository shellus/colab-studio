# 通义千问 Qwen-Image / Qwen-Image-Edit 图像编辑模型调研

> 调研日期：2026-12-16 ｜ 覆盖来源：HuggingFace、ModelScope、GitHub、ComfyUI 官方文档、Unsloth 文档、Reddit（r/StableDiffusion、r/LocalLLaMA）、Civitai、linux.do（8 篇实测帖）、nodeseek.com（4 篇有效帖）。所有仓库链接均于 2026-12-16 通过 HuggingFace / hf-mirror API 核实在线。

---

## 1. 结论速览

1. **当前两条开源主线**：
   - **20B 经典编辑线**：`Qwen-Image-Edit-2511`（2025-12-23，Apache 2.0），配套 `Qwen2.5-VL-7B` 文本编码器，多图编辑、人物一致性与社区 LoRA 生态最成熟。
   - **7B 新一代统一线**：`Qwen-Image-2.1`（2026-09-20）与 `Qwen-Image-2.1-Turbo`（2026-10-09，8 步），视觉 DiT 压缩至 **7B** + `Qwen3-VL-8B` 文本编码器，单权重统一文生图、最多 10 张参考图编辑与原生 RGBA 透明图层输出，显存门槛大幅下降。
2. **Colab L4（24GB VRAM）最优选型**：
   - **首选（性能/显存/生态最均衡）**：`Qwen-Image-2.1-Turbo`（INT8-ConvRot 6.76 GB 或 BF16 13.25 GB）或无限制版 `chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized`（FP8/INT8 6.63 GB + 8 步/4 步 Turbo LoRA），单卡 24GB 轻松常驻、出图快。
   - **次选（20B 生态 / Apache 2.0 商用）**：`Qwen-Image-Edit-2511`（GGUF Q4_K_M 11.96 GB 或 Nunchaku 4-bit SVDQuant ~10 GB）+ `lightx2v/Qwen-Image-Edit-2511-Lightning` 4 步 LoRA + CPU offload；或在 ComfyUI 直接用一体化 FP8 合并包 `Phr00t/Qwen-Image-Edit-Rapid-AIO`（v19/v23）。
3. **无限制 / NSFW 方案**：官方在线 API（Qwen Chat / 阿里云百炼）审查严格；开源本地权重本身无硬拦截，但原版在成人解剖细节上训练覆盖有限。社区现成可用方案：
   - 2.1 统一架构：`chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized`（Rank-128 全能合并权重，147 万次下载，提供 BF16/FP8/INT8/NF4/GGUF 及 4/8 步 Turbo LoRA）与 `Noct Q`（`Creola/Noct-Q-Uncensored-Qwen-Image-2.1-bucket`）。
   - 20B 2511 架构：`Phr00t/Qwen-Image-Edit-Rapid-AIO`（NSFW v19/v23 FP8 一体包）、`ScottzillaSystems/qwen-image-edit-plus-nsfw-lora`，以及去拒答文本编码器 `martossien/qwen_2.5_vl_7b_uncensored_comfy_ready`、`ethanfel/Qwen2.5-VL-7B-Huihui-Abliterated-ComfyUI-ConvRot-INT8`。
4. **国内加速下载**：HF 仓库统一设置 `HF_ENDPOINT=https://hf-mirror.com` 配合 `hf download`；官方权重也可直接走 `modelscope download --model Qwen/...` 高速直连。

---

## 2. 模型版本清单与演进

| 版本名称 | 发布日期 | 开源状态 / 许可 | 参数规模与编码器 | 核心定位与相对上一代的主要变化 | 官方来源 |
| --- | --- | --- | --- | --- | --- |
| **Qwen-Image** | 2025-08-04 | 开源（Apache 2.0） | 20B MMDiT + Qwen2.5-VL 7B | 文生图基座；中英文复杂文字排版与渲染能力突出 | [HF](https://huggingface.co/Qwen/Qwen-Image) · [GitHub](https://github.com/QwenLM/Qwen-Image) |
| **Qwen-Image-Edit** | 2025-08-19 | 开源（Apache 2.0） | 20B MMDiT + Qwen2.5-VL 7B | 初代图像编辑模型；支持语义编辑、外观修改与中英文字体级局部改字 | [HF](https://huggingface.co/Qwen/Qwen-Image-Edit) |
| **Qwen-Image-Edit-2509** | 2025-09-22 | 开源（Apache 2.0） | 20B MMDiT + Qwen2.5-VL 7B | 支持多图输入（1–3 张参考图，人物+场景/商品融合）、单人/物体一致性大幅增强、原生支持 ControlNet（深度/边缘/关键点） | [HF](https://huggingface.co/Qwen/Qwen-Image-Edit-2509) |
| **Qwen-Image-Layered** | 2025-12-19 | 开源（Apache 2.0） | 20B MMDiT + Qwen2.5-VL 7B | 图像分层拆解专用模型，将输入图拆分为多层独立 RGBA 透明图层 | [HF](https://huggingface.co/Qwen/Qwen-Image-Layered) |
| **Qwen-Image-Edit-2511** | 2025-12-23 | 开源（Apache 2.0） | 20B MMDiT + Qwen2.5-VL 7B | 20B 线最终旗舰编辑版：显著缓解画面漂移、强化多人合照一致性、内置社区热门 LoRA（打光/多视角）、增强工业设计与几何辅助线推理 | [HF](https://huggingface.co/Qwen/Qwen-Image-Edit-2511) · [Blog](https://qwen.ai/blog?id=qwen-image-edit-2511) |
| **Qwen-Image-2512** | 2025-12-31 | 开源（Apache 2.0） | 20B MMDiT + Qwen2.5-VL 7B | 20B 文生图基座年度升级：人物真实感大增、自然纹理更细腻、文字排版更准 | [HF](https://huggingface.co/Qwen/Qwen-Image-2512) |
| **Qwen-Image-2.0** | 2026-02-10 | 托管 API（Qwen Chat / 百炼） | 轻量化统一架构 | 首次统一文生图与图像编辑、原生 2K 分辨率、支持 1k token 专业信息图/PPT/海报排版 | [GitHub News](https://github.com/QwenLM/Qwen-Image) |
| **Qwen-Image-3.0 / 3.0-Pro** | 2026-07-22 | 托管 API（百炼 / OpenRouter） | 闭源旗舰架构 | 支持 4.5k token 长指令，擅长报纸/分镜/试卷等高密度知识排版 | [Blog](https://qwen.ai/blog?id=qwen-image-3.0) · [OpenRouter](https://openrouter.ai/qwen/qwen-image-3) |
| **Qwen-Image-2.1** | 2026-09-20 | 开源（Qwen Research License） | **7B** 单流 DiT（32 层）+ **Qwen3-VL 8B** | 新一代统一开源基座：单模型兼顾文生图、多图编辑（最多 10–16 张参考图）、原生 RGBA 透明图生成/抠图/编辑、画圈/遮罩局部编辑、前缀 KV 缓存加速 | [HF](https://huggingface.co/Qwen/Qwen-Image-2.1) · [GitHub](https://github.com/QwenLM/Qwen-Image-2.1) |
| **Qwen-Image-2.1-Turbo** | 2026-10-09 | 开源（Qwen Research License） | 7B DiT + Qwen3-VL 8B | `Qwen-Image-2.1` 官方 8 步蒸馏权重，自带推荐采样 sigma，文生图与编辑均 8 步出图 | [HF](https://huggingface.co/Qwen/Qwen-Image-2.1-Turbo) |

> **许可说明**：20B 系列（至 2512）采用 **Apache 2.0**；`Qwen-Image-2.1` / `2.1-Turbo` 采用 **Qwen Research License Agreement**（研究与个人使用开放，模型本身商用需另行申请许可，官方已澄清产出图像本身可正常使用，见 [linux.do #2927794](https://linux.do/t/topic/2927794) 与 [GitHub](https://github.com/QwenLM/Qwen-Image-2.1)）。

---

## 3. 硬件需求、量化显存与显卡实测对照

### 3.1 权重体积与显存需求（按量化方案）

#### A. 20B 架构（Qwen-Image-Edit / 2509 / 2511）

完整推理包含三部分：DiT 主体（20B）+ `Qwen2.5-VL-7B` 文本编码器（BF16 ~15 GB / FP8 ~8.5 GB / GGUF Q4_K_XL ~4.7 GB + mmproj 1.3 GB）+ VAE（0.25 GB）。下表为 2026-12-16 实测文件体积与运行显存：

| 量化格式 | DiT 权重体积 | 推荐最低 VRAM（含 offload） | 舒适全驻留 VRAM | 系统 RAM 建议 | 画质与特点 | 来源 |
| --- | --- | --- | --- | --- | --- | --- |
| **原版 BF16** | 38.05 GB | 24 GB（激进分层 offload） | 48–60 GB（A100 80G / 双 4090） | 64–128 GB | 无损基准，40 步参考画质最高 | [Comfy-Org](https://huggingface.co/Comfy-Org/Qwen-Image-Edit) · [Oxen.ai](https://www.oxen.ai/blog/how-we-cut-inference-costs-from-46k-to-7-5k-fine-tuning-qwen-image-edit) |
| **FP8 / INT8-ConvRot** | 19.03–19.12 GB | 12–16 GB（搭配 CPU offload） | 24 GB（4090 / 3090 / L4） | 32–64 GB | 接近 BF16 画质；16GB 卡实测占显存 ~15GB、内存 40GB+ | [Comfy-Org](https://huggingface.co/Comfy-Org/Qwen-Image-Edit) · [linux.do #959803](https://linux.do/t/topic/959803) |
| **GGUF Q8_0** | 20.82 GB | 16 GB | 24 GB | 32–64 GB | 几乎无损，适合 GGUF 生态 | [unsloth/2511-GGUF](https://huggingface.co/unsloth/Qwen-Image-Edit-2511-GGUF) |
| **GGUF Q6_K** | 16.72 GB | 12–16 GB | 24 GB | 32–64 GB | 社区实测与 FP8 肉眼几乎一致，显存压力更小 | [unsloth/2511-GGUF](https://huggingface.co/unsloth/Qwen-Image-Edit-2511-GGUF) · [linux.do #959803](https://linux.do/t/topic/959803) |
| **GGUF Q5_K_M** | 14.34 GB | 12 GB | 16–24 GB | 32 GB | 16GB 显卡均衡之选 | [unsloth/2511-GGUF](https://huggingface.co/unsloth/Qwen-Image-Edit-2511-GGUF) |
| **GGUF Q4_K_M** | 11.96 GB | 8–12 GB（可 CPU 跑） | 16 GB | 24–32 GB | 12GB/16GB 卡主流低显存方案，配合 Lightning 4 步实用性强 | [unsloth/2511-GGUF](https://huggingface.co/unsloth/Qwen-Image-Edit-2511-GGUF) · [lilting.ch](https://lilting.ch/en/articles/qwen-image-edit-2511-local-specs) |
| **GGUF Q3_K_M / Q2_K** | 9.24 / 7.21 GB | 6–8 GB | 12 GB | 16–24 GB | 极限低显存可用，文字与细节精度有所下降 | [unsloth/2511-GGUF](https://huggingface.co/unsloth/Qwen-Image-Edit-2511-GGUF) |
| **Nunchaku / SVDQuant 4-bit (INT4 / FP4)** | ~10–11 GB（r128） | **8 GB**（异步 offload 可压至 ~3–6 GB） | 12–16 GB | 16–32 GB | 推理速度显著快于 GGUF，支持融合 4/8 步 Lightning；30/40 系用 INT4，50 系 Blackwell 用 FP4 | [nunchaku-ai](https://huggingface.co/nunchaku-ai/nunchaku-qwen-image-edit-2509) · [ComfyUI Wiki](https://comfyui-wiki.com/en/news/2025-09-26-nunchaku-4bit-lightning-qwen-image-edit-2509-models-released) |
| **Lightning 加速 LoRA（4 / 8 步）** | 0.22–0.85 GB | 叠加于上述任意权重，几乎不增显存 | 同基础模型 | 同基础模型 | 步数从 40 步降至 **4 步或 8 步**，CFG 降至 1.0，整体提速 5–10× | [lightx2v/2511-Lightning](https://huggingface.co/lightx2v/Qwen-Image-Edit-2511-Lightning) |

#### B. 7B 统一架构（Qwen-Image-2.1 / 2.1-Turbo）

包含：DiT 主体（7B）+ `Qwen3-VL-8B` 文本编码器（BF16 16.33 GB / INT8-ConvRot 8.71 GB / W4A8 5.88 GB / GGUF Q4_K_XL ~5 GB）+ VAE（0.63 GB）。

| 量化格式 | DiT 权重体积 | 推荐最低 VRAM | 舒适全驻留 VRAM | 量化保真度（Unsloth 实测） | 来源 |
| --- | --- | --- | --- | --- | --- |
| **原版 BF16** | 13.25 GB | 16 GB（编码器 INT8 + 串行加载） | 24 GB（L4 / 3090 / 4090） | 基准（100%） | [Comfy-Org/2.1](https://huggingface.co/Comfy-Org/Qwen-Image-2.1) |
| **INT8-ConvRot（推荐）** | 6.76 GB（Unsloth 7.26 GB） | 12 GB | 16–24 GB | LPIPS 0.064 / SSIM 0.936（优于 FP8） | [Unsloth 2.1 Guide](https://unsloth.ai/docs/models/qwen-image-2.1) |
| **FP8** | 6.63 GB（Unsloth 7.12 GB） | 12 GB | 16–24 GB | LPIPS 0.112 / SSIM 0.899 | [Unsloth 2.1 Guide](https://unsloth.ai/docs/models/qwen-image-2.1) |
| **GGUF Q8_0 / Q6_K** | 7.12 / 5.84 GB | 8–12 GB | 16 GB | 与 BF16 差距 < 1 分 | [unsloth/2.1-GGUF](https://huggingface.co/unsloth/Qwen-Image-2.1-GGUF) · [chatrlabs](https://huggingface.co/chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized) |
| **GGUF Q4_K_M** | 3.91 GB（chatrlabs 4.17 GB） | **6–8 GB**（sd.cpp 实测文生图 9.1 GB / 编辑 10.2 GB） | 12 GB | 综合评测与 BF16 差距约 1 分 | [Unsloth 2.1 Guide](https://unsloth.ai/docs/models/qwen-image-2.1) |
| **NF4（bitsandbytes）** | 3.42 GB | 8–12 GB | 12–16 GB | Diffusers 最小体积，画质接近 BF16 | [chatrlabs](https://huggingface.co/chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized) |

### 3.2 常见显卡实测表现与出图耗时参考

| 显卡 / 显存 | 实测模型与量化方案 | 步数 / 分辨率 | 实测耗时参考 | 备注与来源 |
| --- | --- | --- | --- | --- |
| **A100 80GB / H100** | 20B 2511 BF16 原版 | 40 步 / 1024×1024 | ~15–25 秒 | 全量驻留无 offload，[Oxen.ai](https://www.oxen.ai/blog/how-we-cut-inference-costs-from-46k-to-7-5k-fine-tuning-qwen-image-edit) |
| **RTX PRO 6000 96GB** | 2.1 FP8(INT8) / Q4_K_M | 25 步 / 1024×1024 | **3 秒**（INT8）/ **6 秒**（Q4_K_M） | [Unsloth 2.1 官方基准](https://unsloth.ai/docs/models/qwen-image-2.1) |
| **RTX 4090 24GB** | 20B 2511 FP8 + Lightning 4 步 | 4 步 / 1024×1024 | **~4–8 秒** | 40 步完整推理约 60–90 秒；[lilting.ch](https://lilting.ch/en/articles/qwen-image-edit-2511-local-specs) |
| **RTX 3090 24GB** | 20B Edit + bitsandbytes NF4 + 8 步 LoRA | 8 步 / 1024×1024 | **~36 秒**（显存 ~17 GB） | [HF Discussion #6](https://huggingface.co/Qwen/Qwen-Image-Edit/discussions/6)；2.1 BF16/INT8 同样可流畅运行（[NodeSeek #940092](https://www.nodeseek.com/post-940092-1)） |
| **Colab L4 24GB** | 2.1-Turbo INT8 / 2511 NF4+Lightning 4 步 | 4–8 步 / 1024×1024 | **~8–18 秒**（2.1-Turbo 8 步）；**~15–30 秒**（2511 4 步） | L4 属 Ada 架构原生支持 BF16 与 FP8，详见第 6 节专配方案 |
| **RTX 4060Ti / 5060Ti 16GB** | 20B FP8 或 GGUF Q6_K | 4–8 步 / 1024×1024 | ~20–45 秒 | 实测显存占用 ~15 GB，系统内存需 32–64 GB（[linux.do #959803](https://linux.do/t/topic/959803)） |
| **RTX 3060 12GB** | 20B 2509 FP8 / Nunchaku 4-bit | 4 步 / 1024×1024 | ~25–50 秒 | Nunchaku INT4 或 FP8 + offload 流畅运行（[linux.do #977288](https://linux.do/t/topic/977288)、[Medium](https://medium.com/coding-nexus/nunchaku-made-ai-image-editing-possible-on-mid-range-gpu-nvidia-rtx-3060-12gb-605589b5467c)） |
| **RTX 5060 Laptop 8GB** | 2.1 GGUF Q4_K_M（4.2 GB）全卸载 CPU | 25 步 / 1024×1024 | **~70 秒** | ≥16 GB 内存即可稳定运行 1K 图（[linux.do #2947073](https://linux.do/t/topic/2947073)） |
| **Colab T4 15GB（无 BF16）** | 2.1 FP16 / GGUF Q4_K_M | 25 步 / 1024×1024（编辑 1248×832） | 文生图 **~120 秒** / 编辑 **~149 秒** | 峰值约 14 GB 显存 + 24 GB 内存；搭配 8 步 Turbo 可缩至 ~40 秒（[Unsloth 2.1 Guide](https://unsloth.ai/docs/models/qwen-image-2.1)） |

---

## 4. 下载来源与镜像加速命令

### 4.1 官方仓库（HuggingFace & ModelScope）

| 模型 | HuggingFace 仓库（已核实） | ModelScope 仓库（国内直连） |
| --- | --- | --- |
| Qwen-Image（20B 文生图） | `https://huggingface.co/Qwen/Qwen-Image` | `https://www.modelscope.cn/models/Qwen/Qwen-Image` |
| Qwen-Image-2512（20B 文生图新版） | `https://huggingface.co/Qwen/Qwen-Image-2512` | `https://www.modelscope.cn/models/Qwen/Qwen-Image-2512` |
| Qwen-Image-Edit（初代） | `https://huggingface.co/Qwen/Qwen-Image-Edit` | `https://www.modelscope.cn/models/Qwen/Qwen-Image-Edit` |
| Qwen-Image-Edit-2509 | `https://huggingface.co/Qwen/Qwen-Image-Edit-2509` | `https://www.modelscope.cn/models/Qwen/Qwen-Image-Edit-2509` |
| Qwen-Image-Edit-2511（20B 旗舰编辑） | `https://huggingface.co/Qwen/Qwen-Image-Edit-2511` | `https://www.modelscope.cn/models/Qwen/Qwen-Image-Edit-2511` |
| Qwen-Image-Layered（透明分层） | `https://huggingface.co/Qwen/Qwen-Image-Layered` | `https://www.modelscope.cn/models/Qwen/Qwen-Image-Layered` |
| Qwen-Image-2.1（7B 统一版） | `https://huggingface.co/Qwen/Qwen-Image-2.1` | `https://www.modelscope.cn/models/Qwen/Qwen-Image-2.1` |
| Qwen-Image-2.1-Turbo（7B 8 步版） | `https://huggingface.co/Qwen/Qwen-Image-2.1-Turbo` | `https://www.modelscope.cn/models/Qwen/Qwen-Image-2.1-Turbo` |

### 4.2 ComfyUI 打包版、GGUF 量化、Nunchaku 4-bit 与 Lightning LoRA

| 分类 | 仓库地址（已核实） | 关键文件与说明 |
| --- | --- | --- |
| **Comfy-Org 20B 编辑打包版** | `https://huggingface.co/Comfy-Org/Qwen-Image-Edit`（旧路径 `Qwen-Image-Edit_ComfyUI` 自动跳转） | `split_files/diffusion_models/qwen_image_edit_2511_fp8mixed.safetensors`（19.12 GB）、`qwen_image_edit_2511_int8_convrot.safetensors`（19.09 GB）、`qwen_image_edit_2511_bf16.safetensors`（38.05 GB） |
| **Comfy-Org 20B 基座 / VAE / CLIP** | `https://huggingface.co/Comfy-Org/Qwen-Image`（旧路径 `Qwen-Image_ComfyUI`） | `split_files/vae/qwen_image_vae.safetensors`、`split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors` |
| **Comfy-Org 2.1 全家桶** | `https://huggingface.co/Comfy-Org/Qwen-Image-2.1` | `diffusion_models/qwen_image_2.1_turbo_int8_convrot.safetensors`（6.76 GB）、`qwen_image_2.1_turbo_bf16.safetensors`（13.25 GB）、`text_encoders/qwen3vl_8b_int8_convrot.safetensors`（8.71 GB）、`vae/qwen_image_2.1_vae_bf16.safetensors`（0.63 GB） |
| **GGUF 量化（2511）** | `https://huggingface.co/unsloth/Qwen-Image-Edit-2511-GGUF` | Unsloth Dynamic 2.0 量化：`Q8_0`（20.82 GB）、`Q6_K`（16.72 GB）、`Q5_K_M`（14.34 GB）、`Q4_K_M`（11.96 GB） |
| **GGUF 量化（2509）** | `https://huggingface.co/QuantStack/Qwen-Image-Edit-2509-GGUF` | 2509 全档 GGUF 量化（14.5 万次下载） |
| **GGUF / FP8（2.1 & Turbo）** | `https://huggingface.co/unsloth/Qwen-Image-2.1-GGUF` · `https://huggingface.co/unsloth/Qwen-Image-2.1-Turbo-GGUF` · `https://huggingface.co/unsloth/Qwen-Image-2.1-FP8` · `https://huggingface.co/unsloth/Qwen-Image-2.1-Turbo-FP8` | `qwen-image-2.1-Q4_K_M.gguf`（3.91 GB）、`Q8_0`（7.12 GB）、INT8-ConvRot（7.26 GB） |
| **Nunchaku SVDQuant 4-bit** | `https://huggingface.co/nunchaku-ai/nunchaku-qwen-image-edit-2509`（官方） · `https://huggingface.co/QuantFunc/Nunchaku-Qwen-Image-EDIT-2511`（社区 2511） | 含 `svdq-int4_r128-qwen-image-edit-2509-lightningv2.0-4steps.safetensors` 等 4 步/8 步融合权重；配合 [nunchux-ai/nunchaku](https://github.com/nunchux-ai/nunchaku) 推理引擎 |
| **Lightning 加速 LoRA（2511）** | `https://huggingface.co/lightx2v/Qwen-Image-Edit-2511-Lightning` | `Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors`（4 步 LoRA）、`qwen_image_edit_2511_fp8_e4m3fn_scaled_lightning.safetensors`（FP8 融合 4 步直出） |
| **Lightning 加速 LoRA（20B 基座 / 2.1）** | `https://huggingface.co/lightx2v/Qwen-Image-Lightning` · `https://huggingface.co/lightx2v/Qwen-Image-2.1-Lightning` | 4 步 / 8 步蒸馏 LoRA |

### 4.3 社区无限制 / 去审查 / NSFW 版本清单

#### 审查现状
- **官方托管服务**（Qwen Chat、阿里云百炼 API）：前后置内容审核严格，常规泳装或成人提示词会直接拒答或拦截（[linux.do #3194762](https://linux.do/t/topic/3194762)）。
- **官方开源权重本地运行**：扩散权重本身无硬性安全过滤器，可响应 NSFW 提示词；但原版未针对成人解剖细节做专项训练，直接出图易出现细节模糊、油腻/塑料感或局部畸形（[Reddit r/StableDiffusion](https://www.reddit.com/r/StableDiffusion/comments/1pvco6n/qwen_image_edit_2511_can_do_nsfw_by_itself/)、[linux.do #2927794](https://linux.do/t/topic/2927794)）。社区通过 **NSFW 微调合并底模 + 去拒答（Abliterated）VL 文本编码器 + 专用 LoRA** 补齐解剖精度与指令响应。

#### 可直接下载的无限制资源清单

| 适用基座 | 名称与下载地址（已核实） | 类型 | 特点与社区评价 |
| --- | --- | --- | --- |
| **Qwen-Image-2.1（7B 统一）** | **[chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized](https://huggingface.co/chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized)** | Rank-128 合并底模 + 4/8 步 Turbo LoRA | **2.1 最强无限制方案**（147 万次下载，1,811 赞，2026-11 发布）。单权重同时支持无限制文生图与图像编辑，提供 BF16（13.25 GB）、FP8（6.63 GB）、INT8-ConvRot（6.76 GB）、NF4（3.42 GB）及全档 GGUF（Q4_K_M 4.17 GB）；配套 [8 步 Turbo LoRA](https://huggingface.co/chatrlabs/Qwen-Image-2.1-Uncensored-Omni-LoRA-v0.1/blob/main/chatrlabs-omni-turbo-8step-fp32.safetensors) 与同仓 4 步 Turbo LoRA（CFG 1.0，提速 6–7×）。官方评测显示 FP8 / INT8-ConvRot / NF4 / Q4_K_M 均在 BF16 基准 1 分以内（NVFP4 掉点明显，优先选 FP8/INT8/Q5_K_M/NF4） |
| **Qwen-Image-2.1（7B 统一）** | **[Creola/Noct-Q-Uncensored-Qwen-Image-2.1-bucket](https://huggingface.co/buckets/Creola/Noct-Q-Uncensored-Qwen-Image-2.1-bucket)**（Civitai 搜 `Noct Q`） | 去审查完整权重 | 无需外挂 LoRA 即可直出成人与无限制编辑场景，在 Civitai 与 Reddit 评价活跃 |
| **Qwen-Image-Edit-2511（20B）** | **[Phr00t/Qwen-Image-Edit-Rapid-AIO](https://huggingface.co/Phr00t/Qwen-Image-Edit-Rapid-AIO)**（重点文件：`v19/` 与 `v23/Qwen-Rapid-AIO-NSFW-v23.safetensors`） | FP8 一体化 Checkpoint（内置 DiT + CLIP + VAE + 4 步加速器 + NSFW LoRA 融合） | **20B 编辑线最省心方案**（2,678 赞）。作者明确推荐：**v19 编辑一致性最佳，v23 提示词遵循最佳**。融合了 SNOFS、GNASS、qwen-skin-edit 等多款 NSFW 与去塑料感 LoRA；ComfyUI 单 `Load Checkpoint` 节点加载，4 步 + CFG 1.0 + `euler_ancestral/beta` 即可兼顾文生图与多图编辑 |
| **Qwen-Image-Edit-2509 / 2511** | **[ScottzillaSystems/qwen-image-edit-plus-nsfw-lora](https://huggingface.co/ScottzillaSystems/qwen-image-edit-plus-nsfw-lora)**（10.6 万下载，691 赞）· **[mojoj1853/qwen-image-edit-plus-nsfw-lora](https://huggingface.co/mojoj1853/qwen-image-edit-plus-nsfw-lora)** | Diffusers / ComfyUI 通用 NSFW LoRA | 直接挂载到官方 `Qwen-Image-Edit-2511` 即可解锁高质量成人编辑，支持 `pipe.load_lora_weights(...)` |
| **Qwen2.5-VL-7B 文本编码器（去拒答）** | **[martossien/qwen_2.5_vl_7b_uncensored_comfy_ready](https://huggingface.co/martossien/qwen_2.5_vl_7b_uncensored_comfy_ready)**（Heretic Abliteration，保留 Vision Tower）· **[ethanfel/Qwen2.5-VL-7B-Huihui-Abliterated-ComfyUI-ConvRot-INT8](https://huggingface.co/ethanfel/Qwen2.5-VL-7B-Huihui-Abliterated-ComfyUI-ConvRot-INT8)**（Huihui Abliterated INT8） | ComfyUI 即用去审查多模态文本编码器 | 直接替换官方 `qwen_2.5_vl_7b` 编码器，彻底消除 VL 侧对敏感提示词或参考图的隐性拒答/弱化；兼容 `Qwen-Image-Edit-2511`，且完整保留视觉编码塔（Vision Tower） |
| **Civitai 生态补齐** | Civitai 检索：`SNOFS`、`GNASS`、`Qwen Image NSFW Adv`、`Qwen-Rapid-AIO` | 专项 NSFW / 质感 LoRA | 用于给原版 2511/2512 补齐皮肤真实质感、去除油腻/塑料感及强化解剖细节（见 `Phr00t` README 与 [Civitai 2026 指南](https://civitai.com/articles/30487/guide-to-the-general-ai-scene-in-2026)） |

### 4.4 国内镜像高速下载命令

#### 方式一：hf-mirror（适用于全部 HuggingFace 仓库，含社区量化与无限制版）

```bash
pip install -U huggingface_hub hf_transfer
export HF_ENDPOINT=https://hf-mirror.com
export HF_HUB_ENABLE_HF_TRANSFER=1

# 示例 1：下载 Qwen-Image-2.1 无限制 INT8-ConvRot 权重与 4 步 Turbo LoRA
hf download chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized \
  qwen-image-2.1-step90000-INT8-ConvRot-comfy.safetensors \
  chatrlabs-omni-turbo-4step-fp32.safetensors \
  --local-dir ./models/qwen21-uncensored

# 示例 2：下载 Qwen-Image-2.1 配套编码器与 VAE（Comfy-Org）
hf download Comfy-Org/Qwen-Image-2.1 \
  text_encoders/qwen3vl_8b_int8_convrot.safetensors \
  vae/qwen_image_2.1_vae_bf16.safetensors \
  --local-dir ./models/comfy-qwen21

# 示例 3：下载 Qwen-Image-Edit-2511 GGUF Q4_K_M 与 4 步 Lightning LoRA
hf download unsloth/Qwen-Image-Edit-2511-GGUF qwen-image-edit-2511-Q4_K_M.gguf --local-dir ./models/unet
hf download lightx2v/Qwen-Image-Edit-2511-Lightning Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors --local-dir ./models/loras
```

#### 方式二：ModelScope CLI（适用于阿里云官方全套权重，国内满速）

```bash
pip install -U modelscope

# 下载 Qwen-Image-2.1-Turbo 完整仓库
modelscope download --model Qwen/Qwen-Image-2.1-Turbo --local_dir ./models/Qwen-Image-2.1-Turbo

# 下载 Qwen-Image-Edit-2511 完整仓库
modelscope download --model Qwen/Qwen-Image-Edit-2511 --local_dir ./models/Qwen-Image-Edit-2511
```

---

## 5. 推理方式：Diffusers 与 ComfyUI 要点

### 5.1 Diffusers 管线类名与最小可运行代码

| 模型版本 | Diffusers 管线类名 | 依赖要求 |
| --- | --- | --- |
| `Qwen-Image` / `Qwen-Image-2512` | `QwenImagePipeline` | `diffusers >= 0.35`（建议 git main） |
| `Qwen-Image-Edit`（初代单图） | `QwenImageEditPipeline` | `diffusers >= 0.35` |
| `Qwen-Image-Edit-2509` / `2511`（多图） | `QwenImageEditPlusPipeline` | `pip install git+https://github.com/huggingface/diffusers` |
| `Qwen-Image-2.1` / `2.1-Turbo`（统一） | `QwenImage21Pipeline` | `torch>=2.4.0`、`transformers>=5.17`、`diffusers` git main（PR #14804） |

#### 示例 A：`Qwen-Image-2.1-Turbo`（8 步统一文生图与图像编辑）

```python
import torch
from diffusers import QwenImage21Pipeline
from diffusers.utils import load_image

pipe = QwenImage21Pipeline.from_pretrained(
    "Qwen/Qwen-Image-2.1-Turbo",
    dtype=torch.bfloat16,
)
# 24GB 显存（L4/3090/4090）开启 CPU offload 保证无 OOM
pipe.enable_model_cpu_offload()

img = load_image("input.png")
out = pipe(
    image=[img],  # 可传 1~10 张参考图；不传 image 即为纯文生图
    prompt="将人物的黑色外套改为酒红色风衣，保持人脸与背景完全一致",
    num_inference_steps=8,
    guidance_scale=1.0,
    generator=torch.Generator("cuda").manual_seed(42),
).images[0]
out.save("edit_21_turbo.png")
```

#### 示例 B：`Qwen-Image-Edit-2511` + 4 步 Lightning LoRA（含可选 NSFW LoRA）

```python
import torch
from PIL import Image
from diffusers import QwenImageEditPlusPipeline

pipe = QwenImageEditPlusPipeline.from_pretrained(
    "Qwen/Qwen-Image-Edit-2511",
    torch_dtype=torch.bfloat16,
)
# 加载 4 步加速 LoRA（可选再叠加社区 NSFW LoRA）
pipe.load_lora_weights(
    "lightx2v/Qwen-Image-Edit-2511-Lightning",
    weight_name="Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
    adapter_name="lightning",
)
pipe.set_adapters(["lightning"], adapter_weights=[1.0])
pipe.enable_model_cpu_offload()  # 24GB 卡必备

img1 = Image.open("input1.png").convert("RGB")
img2 = Image.open("input2.png").convert("RGB")

with torch.inference_mode():
    out = pipe(
        image=[img1, img2],
        prompt="让图1中的人物穿上图2中的服装，站在东京街头夜景中",
        num_inference_steps=4,     # 无 Lightning LoRA 时使用 40 步
        true_cfg_scale=1.0,        # 无 Lightning LoRA 时使用 4.0
        guidance_scale=1.0,
        negative_prompt=" ",       # 必须保留单个空格以正确触发 CFG 逻辑
        generator=torch.manual_seed(0),
    ).images[0]
out.save("edit_2511.png")
```

> **Diffusers 关键参数细节**：`negative_prompt` 若留空字符串 `""` 会跳过 `true_cfg_scale`，常规多步推理务必设为单个空格 `" "`；使用 Lightning / Turbo 4–8 步蒸馏 LoRA 时 `true_cfg_scale` 设为 `1.0`。

### 5.2 ComfyUI 工作流要点

#### 目录映射

```text
ComfyUI/models/
├── diffusion_models/   # 2511 FP8/GGUF 或 2.1 BF16/INT8-ConvRot/GGUF
├── checkpoints/        # Phr00t Rapid-AIO 一体化 safetensors（直接用 Load Checkpoint）
├── text_encoders/      # 2511 用 qwen_2.5_vl_7b（或 abliterated 版）；2.1 用 qwen3vl_8b_int8_convrot
├── vae/                # 2511 用 qwen_image_vae.safetensors；2.1 用 qwen_image_2.1_vae_bf16.safetensors
└── loras/              # Lightning 4/8 步 LoRA、chatrlabs Turbo LoRA、NSFW/多角度 LoRA
```

#### 核心节点与采样参数

1. **20B 2509 / 2511 工作流**（需更新 ComfyUI 至支持 2509/2511 内核版本，[ComfyUI 官方教程](https://docs.comfy.org/tutorials/image/qwen/qwen-image-edit-2511)）：
   - 编码节点：使用 **`TextEncodeQwenImageEditPlus`**（连接 1–3 张参考图与提示词；旧版单图节点会导致 2509/2511 效果大幅劣化）。
   - 加载器：FP8/BF16 用原生 `UNETLoader`；GGUF 用 `city96/ComfyUI-GGUF` 的 `Unet Loader (GGUF)`；Nunchaku 4-bit 用 `NunchakuQwenImageDiTLoader`；`Phr00t Rapid-AIO` 直接用 `Load Checkpoint`。
   - 推荐采样：原版 40 步 / CFG 4.0；叠加 Lightning 4 步 LoRA 或 Rapid-AIO 时设为 **4–8 步、CFG 1.0、`euler_ancestral` 或 `er_sde` + `beta`/`simple` 调度器**。
2. **7B `Qwen-Image-2.1` 工作流**（需 ComfyUI ≥ 0.39.0，[ComfyUI 2.1 官方教程](https://docs.comfy.org/tutorials/image/qwen/qwen-image-2-1)）：
   - 内置节点：**`TextEncodeQwenImage21`**（统一处理纯文生图与多图编辑）+ **`QwenImage21Cache`**（开启前缀 KV Cache 复用，多参考图场景提速显著）+ `CLIPLoader`（type 选 `qwen_image`）。
   - 推荐采样：常规版 25–35 步 / CFG 4.0–5.0 / `er_sde` + `simple`；Turbo 8 步版或 `chatrlabs` 4/8 步 Turbo LoRA 设为 **8 步或 4 步 / CFG 1.0**。

---

## 6. Colab L4（24GB VRAM）推荐配置

Colab L4 基于 NVIDIA Ada Lovelace 架构，具备 **24 GB 显存**、原生 **BF16 / FP8 Tensor Core** 加速，配合本仓库现有的 `worker/gen.py`（diffusers 常驻管线）架构，推荐按优先级选用以下 3 套方案：

### 方案 1（首选：最快、最省显存、原生无限制）：`Qwen-Image-2.1` Uncensored + Turbo LoRA

- **权重组合**：
  - Transformer：`chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized` 下的 **FP8 (`torchao`)**（6.63 GB，Diffusers 最高保真）或 **NF4 (`bitsandbytes`)**（3.42 GB，下载最小）；ComfyUI 场景选 `INT8-ConvRot`（6.76 GB）。
  - Text Encoder / VAE：复用 `Qwen/Qwen-Image-2.1`（`Qwen3-VL-8B` 量化或开启 `enable_model_cpu_offload()`）。
  - 加速 LoRA：`chatrlabs-omni-turbo-8step-fp32.safetensors`（8 步，画质更稳）或 `chatrlabs-omni-turbo-4step-fp32.safetensors`（4 步，极速）。
- **显存与耗时**：峰值 VRAM ~14–18 GB，1024×1024 单图编辑约 **8–18 秒**，同时覆盖文生图、多图换装/换背景与原生透明图层。
- **适用场景**：适合直接接入 `imgen` 的单卡 L4 worker，单模型统一替代文生图 + 修图。

### 方案 2（官方最新开源轻量版）：`Qwen/Qwen-Image-2.1-Turbo`（8 步）

- **权重组合**：`Qwen/Qwen-Image-2.1-Turbo`（BF16 DiT 13.25 GB）+ `enable_model_cpu_offload()`，或 Unsloth `unsloth/Qwen-Image-2.1-Turbo-FP8`（INT8-ConvRot 7.26 GB）。
- **显存与耗时**：峰值 VRAM ~15–19 GB，8 步 / CFG 1.0，1024×1024 约 **10–15 秒**。
- **适用场景**：中文海报改字、人物换装、多图合成、抠图/透明背景编辑。

### 方案 3（20B 旗舰编辑线 / Apache 2.0）：`Qwen-Image-Edit-2511` + 4 步加速

- **Diffusers 路线**：`Qwen/Qwen-Image-Edit-2511` 配合 `bitsandbytes` NF4（4-bit 量化加载 DiT 至 ~11 GB）或 `nunchaku` INT4（~10 GB）+ `lightx2v/Qwen-Image-Edit-2511-Lightning`（4 步 LoRA）+ `ScottzillaSystems/qwen-image-edit-plus-nsfw-lora`（按需）+ `enable_model_cpu_offload()`。峰值 VRAM ~16–20 GB，4 步约 **15–30 秒**。
- **ComfyUI 路线**：单文件下载 `Phr00t/Qwen-Image-Edit-Rapid-AIO` 的 `v19`（一致性优先）或 `v23`（指令遵循优先）NSFW FP8 合并包，4 步 / CFG 1.0 / `euler_ancestral` + `beta`，单卡 L4 直接跑通。

---

## 7. 社区实测纪要（linux.do 与 NodeSeek）

### 7.1 linux.do 实测精选（共深读 8 篇）

1. **8GB 显存 5060 稳定跑 `Qwen-Image-2.1`**（[topic/2947073](https://linux.do/t/topic/2947073)，2026-09-24）：实测 `unsloth/Qwen-Image-2.1-GGUF` `Q4_K_M`（~4.2 GB）在 RTX 5060 Laptop 8GB + ≥16 GB 内存下稳定出图，1024×1024 约 **70 秒**，原生功能与 NSFW 能力均保留；评论区另有 8GB 显存跑 INT8 方案及配合 `sd-server` + `llama-swap` 按需加载的实战经验。
2. **`Qwen-Image-2.1` 开源首测反馈**（[topic/2927794](https://linux.do/t/topic/2927794)，2026-09-20）：7B 视觉参数编辑能力达到闭源 2.0 约八成以上，支持多参考图与透明图；首测原版原生支持 NSFW 但下半身解剖易畸形，需叠加社区微调或 LoRA；同时确认官方配套发布了 `Qwen-Image-2.1-PE-I2I`（编辑指令重写模型）以及研究许可仅限制模型本身商用、产出图像可商用。
3. **`Qwen-Image-Edit-2511` 发布讨论**（[topic/1359702](https://linux.do/t/topic/1359702)，2025-12-25）：社区认可 2511 相比 2509 一致性明显提升，同时普遍反馈 20B 体积偏大，等待 NSFW LoRA 与低显存量化方案。
4. **`Qwen-Image-Edit-2509`（edit-plus）本地实测**（[topic/977288](https://linux.do/t/topic/977288)，2025-09-23）：实测 3060 12GB 跑 `qwen_image_edit_2509_fp8_e4m3fn.safetensors` 完全流畅；彻底修复初代多图忽略问题，中文海报改字与换字体极强，且可兼作纯文生图（达 `Qwen-Image` 80–90% 水准）；实测指出更新 ComfyUI 内核至支持新节点是出图质量的关键。
5. **16GB 显存本地部署 `Qwen-Image` 内存瓶颈实测**（[topic/959803](https://linux.do/t/topic/959803)，2025-09-16）：4060Ti 16GB / 5060Ti 16GB 跑 20B FP8 显存占用约 15 GB，但**系统内存会吃满 32 GB（实测占 40 GB+）**；改用 GGUF `Q6_K` 画质几乎无损且内存压力更小，同时加载 ControlNet + LoRA 时建议 64 GB 系统内存。
6. **初代 `Qwen-Image-Edit` 发布评测**（[topic/881702](https://linux.do/t/topic/881702)，2025-08-19）：确认中文文字修改断层领先，但初代单图一致性偏弱，复杂局部修改易整体重绘（后续在 2509/2511 中被重点修复）。
7. **本地角色一致性 NSFW 生图方案讨论**（[topic/2662774](https://linux.do/t/topic/2662774)，2026-07-27）与 **二次元角色换装审查讨论**（[topic/3194762](https://linux.do/t/topic/3194762)，2026-11-18）：多人实测线上闭源 API 审查极严，本地换装/成人编辑主力转向 `Qwen-Image-2.1` 本地部署或搭配专项微调模型。

### 7.2 NodeSeek 实测精选（共检索并深读 4 篇）

> 说明：NodeSeek 社区主体聚焦 VPS、中转 API 与网络运维，关于 Qwen-Image 本地部署的原创长帖较少，站内检索共命中并完整阅读以下 4 篇有效帖子。

1. **`Qwen-Image-2.1` 7B 开源发布讨论**（[post-940092-1](https://www.nodeseek.com/post-940092-1)）：总结 7B 视觉基座可在 RTX 3090 级显卡流畅运行，重点亮点为多人合照自然融合、原生 RGBA 透明图抠图与排版、最多 10 张参考图及 KV 缓存提速。
2. **`Z-Image` vs `Qwen-Image-2512` 实测对比**（[post-576720-1](https://www.nodeseek.com/post-576720-1)）：社区实测认为 `Qwen-Image-2512` 在多步推理下细节与泛化能力强，但默认真人质感偏 AI 感且原版 NSFW 响应弱于 Z-Image 特调版，需要 LoRA 补齐人物与成人知识。
3. **`Qwen-Image` / `Qwen-Image-Edit` API 渠道与中转实测**（[post-512084-1](https://www.nodeseek.com/post-512084-1)、[post-460404-1](https://www.nodeseek.com/post-460404-1)）：记录通过硅基流动、阿里云百炼及中转站调用 `Qwen/Qwen-Image-Edit` 的接口格式与按次计费（约 ¥0.06/次），以及中转上游仍受百炼内容审核约束的现状。

---

## 8. 来源列表

- 官方仓库与博客（2025-08 至 2026-10）：
  - https://github.com/QwenLM/Qwen-Image
  - https://github.com/QwenLM/Qwen-Image-2.1
  - https://huggingface.co/Qwen/Qwen-Image-Edit-2511
  - https://huggingface.co/Qwen/Qwen-Image-2.1
  - https://huggingface.co/Qwen/Qwen-Image-2.1-Turbo
  - https://qwen.ai/blog?id=qwen-image-edit-2511
  - https://qwen.ai/blog?id=qwen-image-2.1
  - https://qwen.ai/blog?id=qwen-image-3.0
- 量化、加速与推理文档（2025-09 至 2026-12）：
  - https://docs.comfy.org/tutorials/image/qwen/qwen-image-edit-2511
  - https://docs.comfy.org/tutorials/image/qwen/qwen-image-2-1
  - https://unsloth.ai/docs/models/qwen-image-2.1
  - https://unsloth.ai/docs/models/qwen-image-2512
  - https://huggingface.co/Comfy-Org/Qwen-Image-Edit
  - https://huggingface.co/Comfy-Org/Qwen-Image-2.1
  - https://huggingface.co/unsloth/Qwen-Image-Edit-2511-GGUF
  - https://huggingface.co/lightx2v/Qwen-Image-Edit-2511-Lightning
  - https://huggingface.co/nunchaku-ai/nunchaku-qwen-image-edit-2509
  - https://huggingface.co/QuantFunc/Nunchaku-Qwen-Image-EDIT-2511
  - https://lilting.ch/en/articles/qwen-image-edit-2511-local-specs
  - https://huggingface.co/Qwen/Qwen-Image-Edit/discussions/6
- 无限制与去审查仓库（2025-10 至 2026-12）：
  - https://huggingface.co/chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized
  - https://huggingface.co/buckets/Creola/Noct-Q-Uncensored-Qwen-Image-2.1-bucket
  - https://huggingface.co/Phr00t/Qwen-Image-Edit-Rapid-AIO
  - https://huggingface.co/ScottzillaSystems/qwen-image-edit-plus-nsfw-lora
  - https://huggingface.co/martossien/qwen_2.5_vl_7b_uncensored_comfy_ready
  - https://huggingface.co/ethanfel/Qwen2.5-VL-7B-Huihui-Abliterated-ComfyUI-ConvRot-INT8
  - https://www.reddit.com/r/StableDiffusion/comments/1pvco6n/qwen_image_edit_2511_can_do_nsfw_by_itself/
  - https://civitai.com/articles/30487/guide-to-the-general-ai-scene-in-2026
- 社区论坛实测（2025-08 至 2026-11）：
  - https://linux.do/t/topic/2947073
  - https://linux.do/t/topic/2927794
  - https://linux.do/t/topic/1359702
  - https://linux.do/t/topic/977288
  - https://linux.do/t/topic/959803
  - https://linux.do/t/topic/881702
  - https://linux.do/t/topic/2662774
  - https://linux.do/t/topic/3194762
  - https://www.nodeseek.com/post-940092-1
  - https://www.nodeseek.com/post-576720-1
  - https://www.nodeseek.com/post-512084-1
  - https://www.nodeseek.com/post-460404-1
