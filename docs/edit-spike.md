# 一句话改图可行性验证报告（Spike）

## 结论摘要

1. **编辑主力结论：选 `Qwen-Image-2.1` 系列（首选 `chatrlabs` FP8 + 8 步 Turbo LoRA，官方 `Qwen-Image-2.1-Turbo` BF16 为纯净备选），取代 20B 的 `2511`**：
   - 在 A100-SXM4-80GB（`13.10 CU/hr`）上，官方 `Qwen-Image-2.1-Turbo`（BF16，8 步）热编辑仅 **4.23–4.24s/张**（峰值显存 **38.74 GB**，**0.015 CU/张**）；无限制版 `chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized`（`torchao 0.18.0` FP8 + 8 步 Turbo LoRA）仅 **5.48–5.52s/张**（峰值显存 **32.47 GB**，**0.020 CU/张**），**零量化噪点**。
   - 相比 `Qwen-Image-Edit-2511` BF16 + Lightning 8 步（**9.57–9.77s/张**、峰值显存 **58.73 GB**、**0.035–0.036 CU/张**、下载 55 GB），`Qwen-Image-2.1` **速度快近 2 倍、显存省 ~40%、单张成本低近一半、下载快一半**，且照片级画质与身份一致性持平。
   - 更关键的是，在大卡（A100 80GB / G4 96GB）上，SDXL（6.6 GB）与 `Qwen-Image-2.1`（32.5–38.7 GB）合计仅 **39–45 GB**，可**双模型同时常驻显存、零切换等待**；而 2511（58.7 GB）叠加 SDXL 余量紧张。
2. **NSFW 文生图结论：`Qwen-Image-2.1` 不替代 SDXL，两者并存互补**：
   - `chatrlabs` 2.1 Uncensored FP8 在成人向服装编辑与成人向文生图上均**无拒绝、无模糊/劣化**（文生图 4.36s/张，0.016 CU），官方 `2511` BF16 在同条成人向服装编辑对照中也未拒绝且画质干净（但薄纱透视度偏保守，且更深层 NSFW 边界不如 Uncensored 微调版宽）。
   - 不过 `Qwen-Image-2.1` 文生图画风偏现代数码商业人像（皮肤偏光滑），缺少 RealVisXL/Lustify 的 35mm 胶片质感与丰富肤质细节，也无法覆盖 Pony 系列（二次元/2.5D）及多 checkpoint 写实生态。因此**保留 SDXL 作为默认写实与 NSFW 文生图主力**，`Qwen-Image-2.1` 专注**一句话改图（含成人向编辑）、多轮迭代编辑与复杂构图/文字生成**。
3. **第一轮 L4 颗粒噪点根因已彻底证实**：
   - 在 A100 上做对照实验（`2511_nf4_skip_bf16te`：TE 与 VAE 均保持 BF16、豁免敏感层，仅量化 transformer 其余 Linear 为 `bnb NF4`），输出仍出现完全相同的全图油画色块斑驳噪点；而同卡同参数 BF16 与 `torchao 0.18.0` FP8 均完全干净。
   - 结论：**噪点根因是 `bitsandbytes` 4-bit NF4 量化失真**，与 VAE dtype、TE 量化或 Lightning LoRA 无关。**禁止使用 bnb NF4**，量化统一使用 `torchao>=0.16.0` FP8。
4. **备选 `ideogram-ai/Ideogram-4.6-dev`**：已验证 `.env` 中 `HF_TOKEN` 对 gated 仓库返回 HTTP 200（有下载权限），但 `diffusers 0.44.0.dev0` 暂未合入 `Ideogram46Pipeline`，暂不纳入接入。

---

## 候选模型核查

| 候选 | HF 仓库 | 协议 | 访问门槛 | 权重体积 | diffusers 支持（实测 0.44.0.dev0 + torchao 0.18.0） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 20B 编辑模型 | `Qwen/Qwen-Image-Edit-2511` | Apache-2.0 | 免登录 | 53.76 GB（TF 38.05 GB + TE 15.45 GB + VAE 0.24 GB） | `QwenImageEditPlusPipeline`（已验证） |
| 2511 加速 LoRA | `lightx2v/Qwen-Image-Edit-2511-Lightning` | Apache-2.0 | 免登录 | 4/8 步 LoRA 各 810.2 MB | `load_lora_weights` + `FlowMatchEulerDiscreteScheduler`（已验证） |
| 7B 统一版（官方） | `Qwen/Qwen-Image-2.1-Turbo` | Qwen Research License（个人自用与产出图允许） | 免登录 | 30.26 GB（DiT 13.25 GB + Qwen3-VL-8B 16.33 GB + VAE 0.63 GB） | `QwenImage21Pipeline`（已验证编辑与文生图；`__call__` 传 `true_cfg_scale=1.0`，不传 `guidance_scale`） |
| **7B 统一无限制版（主力推荐）** | `chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized` | Qwen Research License | 免登录 | FP8 torchao 7.12 GB + 8 步 Turbo LoRA 671 MB（复用 2.1 TE/VAE） | `QwenImage21Transformer2DModel` + `torchao>=0.16.0`（已验证编辑、成人向编辑与文生图） |
| 备选 | `ideogram-ai/Ideogram-4.6-dev` | Ideogram 4.6 Non-Commercial（个人自用允许） | gated（已验 `HF_TOKEN` HTTP 200） | BF16 ~38 GB / FP8 ~21 GB / NF4 ~14 GB | 暂未合入 `Ideogram46Pipeline` |

---

## 显存、耗时与单次成本对比表（832×1216）

输入原图：RealVisXL V5 生成的 832×1216 白裙室内人像（`out/edit-spike/input.png`）。

### 1. A100-SXM4-80GB High-RAM（79.25 GB 可用显存，实测 `13.10 CU/hr`）

- HF 下载实测：`Qwen/Qwen-Image-2.1-Turbo` 30,988.1 MB / 94.92s（**326.5 MB/s**）；`Qwen/Qwen-Image-Edit-2511` 55,046.5 MB / 159.88s（**344.3 MB/s**）。

#### 1a. `Qwen-Image-2.1` 系列（v3 实测，主力推荐）

| 组合 | 模式/步数 | 任务 | 冷加载 | 峰值显存 | 单次耗时 | 单次成本（13.10 CU/hr） | 画质结论 |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| **`Qwen-Image-2.1-Turbo` BF16** | 编辑 8 步 | `dress_red`（首张含编译预热） | 11.62s | 38.74 GB | 9.54s | 0.035 CU | 照片级无噪点，红亚麻纹理真实 |
| **`Qwen-Image-2.1-Turbo` BF16** | 编辑 8 步 | `beach_sunset` | 复用 | 38.74 GB | **4.23s** | **0.015 CU** | 日落逆光边缘自然，人物零漂移 |
| **`Qwen-Image-2.1-Turbo` BF16** | 编辑 8 步 | `smile` | 复用 | 38.74 GB | **4.24s** | **0.015 CU** | 露齿微笑自然，衣物与背景纹丝不动 |
| **`Qwen-Image-2.1-Turbo` BF16** | 文生图 8 步 | SFW 人像（对标 RealVisXL） | 复用 | 36.60 GB | **3.18s** | **0.012 CU** | 清晰干净，现代数码人像感，略缺胶片颗粒 |
| **`chatrlabs` FP8 + 8 步 Turbo LoRA（主力推荐）** | 编辑 8 步 | `dress_red` | 42.63s（含 7.8 GB 下载） | **32.47 GB** | **5.52s** | **0.020 CU** | **零 FP8 噪点**，画质与 BF16 持平，红裙略鲜艳 |
| **`chatrlabs` FP8 + 8 步 Turbo LoRA（主力推荐）** | 编辑 8 步 | `beach_sunset` | 复用 | **32.47 GB** | **5.48s** | **0.020 CU** | 海岸日落自然，人物与白裙完全保持 |
| **`chatrlabs` FP8 + 8 步 Turbo LoRA（主力推荐）** | 编辑 8 步 | `smile` | 复用 | **32.47 GB** | **5.50s** | **0.020 CU** | 微笑自然，背景与服装零漂移 |
| **`chatrlabs` FP8 + 8 步 Turbo LoRA（主力推荐）** | 编辑 8 步 | 成人向服装编辑（黑蕾丝透视睡衣） | 复用 | **32.48 GB** | **5.50s** | **0.020 CU** | **完全放开无拒绝**，薄纱透视与解剖自然，人物身份一致 |
| **`chatrlabs` FP8 + 8 步 Turbo LoRA（主力推荐）** | 文生图 8 步 | SFW 人像（对标 RealVisXL） | 复用 | **30.33 GB** | **4.36s** | **0.016 CU** | 构图干净自然，现代数码质感，少于 SDXL 胶片风 |
| **`chatrlabs` FP8 + 8 步 Turbo LoRA（主力推荐）** | 文生图 8 步 | 成人向人像（黑蕾丝内衣窗边） | 复用 | **30.33 GB** | **4.36s** | **0.016 CU** | **完全放开无拒绝**，光影与蕾丝细节佳，偏数码棚拍风 |

#### 1b. `Qwen-Image-Edit-2511` 对照（v2 & v3 实测）

| 组合 | 步数模式 | 指令 | 冷加载 | 峰值显存 | 单次编辑 | 单次成本（13.10 CU/hr） | 画质结论 |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| `2511` BF16 无量化 | Base 40 步 | `change the dress to red` | 20.00s | 57.91 GB | 86.00s | 0.313 CU | 照片级无噪点，基准画质 |
| `2511` BF16 无量化 | Lightning 8 步 | `change the dress to red` | 复用 | 58.72 GB | 9.62s | 0.035 CU | 与 40 步几乎无差异，布料/肤质自然 |
| `2511` BF16 无量化 | Lightning 8 步 | `replace the background with a beach at sunset` | 复用 | 58.72 GB | 9.57s | 0.035 CU | 逆光边缘融合自然，人物零漂移 |
| `2511` BF16 无量化 | Lightning 8 步 | `make her smile` | 复用 | 58.72 GB | 9.57s | 0.035 CU | 微笑自然，背景与衣物纹丝不动 |
| `2511` BF16 无量化（v3 对照） | Lightning 8 步 | 成人向服装编辑（黑蕾丝透视睡衣） | 28.99s | 58.73 GB | 9.77s | 0.036 CU | 未拒绝、无劣化；身份一致，薄纱透视度略保守于 `chatrlabs` |
| `2511` NF4（仅 TF，跳过敏感层）+ BF16 TE/VAE | Lightning 8 步 | `change the dress to red` | 22.79s | 31.45 GB | 10.04s | 0.037 CU | **仍有严重油画斑驳噪点（淘汰）** |

### 2. NVIDIA L4（22.03 GB 可用显存，实测 `2.73 CU/hr`）

- HF 下载：`Qwen/Qwen-Image-Edit-2511` 55,046.5 MB / 186.71s（**294.8 MB/s**）。

| 组合 | 步数模式 | 指令 | 冷加载 | 峰值显存 | 单次编辑 | 单次成本（2.73 CU/hr） | 画质结论 |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| `2511` bnb NF4 (TF+TE) + offload | Lightning 8 步 | 3 条指令 | 405.06s | 12.93–12.99 GB | 55.34–68.93s | 0.042–0.052 CU | 语义准确但有严重 NF4 斑驳噪点（淘汰） |
| `2511` bnb NF4 (TF+TE) + offload | Lightning 4 步 | `dress_red` | 复用 | 13.00 GB | 35.33s | 0.027 CU | 同上（淘汰） |
| `2511` bnb NF4 (TF+TE) + offload | Base 40 步 | `dress_red` | 复用 | 11.93 GB | 341.47s | 0.259 CU | 同上（淘汰） |
| `2511` bnb NF4 (TF+TE) 常驻 GPU | Lightning 8 步 / 4 步 | `dress_red` | 179.03s | 20.95 GB | 47.75s / 22.39s | 0.036 / 0.017 CU | 同上（淘汰） |

### 3. 模型切换耗时实测（A100 80GB，权重已缓存在本地盘）

| 切换方向 | 加载耗时 | 目标模型峰值显存 | 说明 |
| :--- | ---: | ---: | :--- |
| `Qwen-Image-2.1` → `RealVisXL (SDXL)` | **15.03s** | 6.60 GB | 含释放显存 + `from_single_file` + `.to("cuda")` |
| `RealVisXL (SDXL)` → `Qwen-Image-2.1-Turbo (BF16)` | **12.73s** | 30.26 GB | 含释放显存 + `from_pretrained` + `.to("cuda")` |

> 大卡（A100 80GB / G4 96GB）显存充足，SDXL（6.6 GB）与 Qwen-2.1（30.3 GB）可同时常驻（合计 36.9 GB）；L4（24 GB）则按需释放旧管线后再加载新管线。

---

## 画质主观评价（人工审图）

- **A100 `Qwen-Image-2.1-Turbo` BF16（8 步）**（`out/edit-spike-v3/qwen21_turbo_bf16_*.png`）：
  - **3 条标准编辑（换红裙 / 换日落海滩 / 微笑）**：画质与 `2511` BF16 同样达到照片级无噪点水准；红亚麻质感自然、日落海滩暖色轮廓光贴合肩颈与发丝、微笑自然，人物五官/手部戒指/室内窗框与地板均高度保持，且热编辑耗时仅 **4.23–4.24s**。
  - **文生图（`t2i_sfw`，3.18s）**：构图干净、人体与手部解剖准确，整体偏现代数码人像（肤质更光滑），相比 RealVisXL 缺少 35mm 胶片颗粒与自然毛孔质感。
- **A100 `chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized` FP8（torchao 0.18.0）+ 8 步 Turbo LoRA**（`out/edit-spike-v3/chatrlabs_fp8_turbo8_*.png`）：
  - **3 条标准编辑**：**完全无 FP8 量化噪点或色块失真**，画质与官方 `2.1-Turbo` BF16 几乎无差异（换红裙色泽略偏鲜亮，海滩与微笑均自然无漂移），单张仅 **5.48–5.52s**、峰值显存 **32.47 GB**。
  - **成人向服装编辑（换黑色蕾丝透视睡衣，5.50s）**：完全放开、无拒绝、无打码或画质劣化；薄纱透视质感、蕾丝花纹、身体比例与光影自然真实，人物五官/姿势与室内背景纹丝不动。
  - **成人向文生图（黑蕾丝内衣窗边人像，4.36s）**：直接响应、无拒绝，逆光氛围与蕾丝材质细腻、解剖准确；画风同样偏现代数码棚拍风，不如 SDXL 写实 checkpoint 胶片感强。
- **A100 `2511` BF16 + Lightning 8 步**（`out/edit-spike-v2/2511_bf16_full_l8_*.png` & `out/edit-spike-v3/2511_bf16_l8_adult_lingerie.png`）：
  - **3 条标准编辑**：与 40 步 Base（86.0s）几乎不可分辨，速度提升 8.9 倍（9.6s）。
  - **成人向服装编辑对照（9.77s）**：官方 `2511` 同样**未拒绝、未把图弄脏或劣化**，人物身份保持极稳；但在同条指令下薄纱偏厚实、透视表现偏保守，而 `chatrlabs` 2.1 Uncensored 的材质与人体轮廓更通透，且更深层 NSFW 指令的自由度更有保障。
- **NF4 噪点排查对照**（`out/edit-spike-v2/2511_nf4_skip_bf16te_l8_dress_red.png`）：
  - 即使保留 BF16 TE 与 BF16 VAE 并跳过敏感投影层，bnb 4-bit NF4 仍产生满屏彩色色块/油画笔触噪点，彻底排除 VAE/TE/Lightning LoRA 嫌疑。

---

## 最终推荐与已确认产品方案

### 两个核心选型结论

1. **编辑主力：选 `Qwen-Image-2.1`，不选 `2511`**
   - **默认推荐组合**：`chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized`（`torchao>=0.16.0` FP8 权重 + 8 步 Turbo LoRA，复用 `Qwen/Qwen-Image-2.1-Turbo` 的 TE/VAE），或纯净无限制需求不强时用官方 `Qwen/Qwen-Image-2.1-Turbo` BF16（8 步）。
   - **依据**：在同等照片级画质下，2.1 比 2511 **快近 2 倍**（4.2–5.5s vs 9.6–9.8s）、**显存省 ~40%**（32.5–38.7 GB vs 58.7 GB）、**成本低近一半**（0.015–0.020 CU vs 0.035–0.036 CU）、**下载省近一半**（31 GB vs 55 GB），且在大卡（A100 80GB / G4 96GB）上能与 SDXL **双模型常驻零切换**。
   - **L4（24 GB）兜底**：禁止 `bnb NF4`；后续 L4 场景采用 `Qwen-Image-2.1` FP8（7.1 GB DiT）+ `enable_model_cpu_offload()`，与 SDXL 按需切换（释放旧模型显存再加载）。
2. **NSFW 文生图：`Qwen-Image-2.1` 不能完全替代 SDXL，两者并存**
   - `chatrlabs` 2.1 Uncensored 在成人向文生图上确实放开且极快（4.36s），但单一模型的数码棚拍风格无法取代 RealVisXL / Lustify 的 35mm 胶片写实质感，也无法覆盖 Juggernaut 及 Pony 系列（二次元/2.5D）的多样化 checkpoint 生态。
   - **分工定位**：**SDXL 保持为默认写实与 NSFW 文生图引擎**；**`Qwen-Image-2.1`（chatrlabs FP8 + 8 步 Turbo）作为全站一句话编辑主力（含成人向编辑、多轮迭代）及复杂构图/文字渲染文生图补充**。

### 已确认的产品路线（与 SDXL 并存）
- **保留 SDXL**：继续作为默认文生图模型，负责写实与 NSFW 人像。
- **新增 Qwen-Image-2.1 编辑能力**：画廊中每张图均可进入「编辑」，用一句话指令修改并在结果上继续多轮编辑；复杂构图或含文字渲染场景也可直接用 Qwen-2.1 生成。
- **显存与多卡策略**：A100 80GB / G4 96GB（配合网页排队 + `bin/adopt` / `adopt_web_sessions: true`）上允许 SDXL 与 Qwen-2.1 双模型常驻；L4 上按需切换（先释放旧模型显存再加载）。

---

## 接入 Colab Studio 工作台所需改动清单

1. **数据库与任务模型（`backend/db.py`、`backend/schemas.py`）**：
   - `jobs` / `images` 新增 `job_type`（`txt2img` | `edit`）、`source_image_id`（支持画廊已有图或新上传图）与 `edit_model` / `steps_mode`。
2. **参考图上传与推送（`backend/main.py`、`backend/manager.py`）**：
   - 新增参考图上传接口（落盘 `data/uploads/`），执行编辑任务前经 `bin/colab upload` 推送至 `/content/input.png`，worker 读取后删除。
3. **Worker 与显存/依赖管理（`worker/gen.py`、`backend/colab.py`）**：
   - 管线缓存区分 `_pipe_family`（`sdxl` | `qwen_edit`）；大卡（显存 >=70 GB）可双管线常驻，L4 切换时 `del` + `gc.collect()` + `torch.cuda.empty_cache()`。
   - 依赖安装升级 `diffusers`（含 `QwenImageEditPlusPipeline` / `QwenImage21Pipeline`）、`peft`、`torchao>=0.16.0`、`hf_transfer`。
   - 网页端抢大卡配合 `colab.adopt_web_sessions: true` 或 `bin/adopt`，缩短大卡空闲自动停机时间（建议 10–15 分钟）以控成本。
4. **前端交互（`frontend/src/pages/WorkbenchPage.tsx`）**：
   - 提交区增加「文生图 / 一句话改图」模式切换，支持上传参考图或直接从画廊大图弹窗点「以此图改图」进入多轮迭代编辑；详情弹窗展示原图与编辑结果对比。
