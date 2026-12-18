# Google Colab 高端 GPU（L4 以上：G4 / A100 / H100）可用性与实战调研

> 调研截止日期：2026-12-16  
> 调研范围：Google Colab 官方文档与 Issue 追踪（`googlecolab/colabtools`、`googlecolab/google-colab-cli`）、Reddit `r/GoogleColab` / `r/comfyui`、独立实测文章、Linux.do（登录态阅读 10+ 篇）、NodeSeek（登录态阅读 8 篇）。

---

## 一、结论速览

1. **当前阵容与准入门槛（2026 年 12 月现状）**：Colab 在 L4（24GB）之上提供 **A100 40GB / 80GB**、**G4（NVIDIA RTX PRO 6000 Blackwell Server Edition，96GB GDDR7）** 与 **H100 80GB**。自 2026 年 8 月起，**G4 与 H100 仅对 Colab Pro+ 与 Google AI Ultra 订阅开放**；A100 40GB/80GB 面向 Pay As You Go（PAYG）、Colab Pro、Pro+ 及 Google AI Pro/Ultra 开放（[colabtools#6076](https://github.com/googlecolab/colabtools/issues/6076)，2026-08-10；[Fastero GPU Guide](https://fastero.com/blog/google-colab-gpu)，2026-12-13）。
2. **可用性现状（2026 年 11–12 月）**：2026 年 9 月 Google AI Pro/Ultra 订阅捆绑 Colab 算力单元（Ultra 每月赠送 2,000 CU）后，需求激增导致 11 月下旬至 12 月进入高强度竞争期。**高端卡可通过选时段 + 脚本轮询稳定获取，纯手动单次点击成功率偏低**：
   - **A100（40G/80G）**：非高峰时段 CLI 单路轮询或并发申请 10–30 分钟内多可拿到，CLI 实测单次成功率约 3 成（~1/3）；40GB 较 80GB（High-RAM）更容易分配（[colabtools#6318](https://github.com/googlecolab/colabtools/issues/6318)，2026-11-26；[NodeSeek 1121930](https://www.nodeseek.com/post-1121930-1)，2026-12-11）。
   - **G4（RTX PRO 6000 96GB）**：性价比最高（FP8 原生支持、bf16 实测约 423 TFLOPS，较 A100 80G 快约 1.6 倍），因此竞争最激烈；白天脚本轮询常见 10–40 分钟出卡，高峰期需 1–3 小时（[colab-gpu-runner](https://github.com/bockybocky/colab-gpu-runner)，2026-12；[Linux.do 3326374](https://linux.do/t/topic/3326374)，2026-12-09）。
   - **H100 80GB**：供应池最小、消耗最高（~18 CU/h），白天借助自动轮询脚本约 10–50 分钟偶发命中，晚间高峰期命中率极低（[Linux.do 3326374](https://linux.do/t/topic/3326374)，2026-12-09；[NodeSeek 1126276](https://www.nodeseek.com/post-1126276-1)，2026-12-13）。
3. **黄金窗口时段**：**北京时间 08:00–12:00（美西 PST 16:00–20:00）** 与 **北京时间 03:00–07:00（美西 PST 11:00–15:00）** 成功率最高；**北京时间 21:00–次日 02:00（美西 PST 05:00–10:00，欧美工作时段与亚洲晚间叠加）** 竞争最激烈（[Linux.do 3326374](https://linux.do/t/topic/3326374)，2026-12-09；[Linux.do 3147257](https://linux.do/t/topic/3147257)，2026-11-10）。
4. **最有效的提速手段**：① **CLI 并发多路抢卡 + 命中即停其余**（实测从单路 2 小时 26 分缩短至 12 分钟）；② **Web 端跨档点选诱导降级**（要 G4 点 H100、要 A100 点 G4）；③ **低频自动蹲卡 + 被塞 L4/T4 自动秒释放**；④ 固定生产负载直接切 **Colab Enterprise / GCP 按量实例** 换取确定性配额。
5. **价格与性价比**：2026 年 10 月底至 11 月底 Colab 经历两轮 CU 费率上调（A100 80G 从 6.77 升至 8.88 再至 ~10.99 CU/h；G4 从初期 6.71 升至 8.90 再至 10–13 CU/h），但按 Pro+（$0.083/CU）或 AI Ultra 5x（$0.05/CU）折算，**G4 约 $0.50–$1.08/h、A100 80G 约 $0.55–$0.92/h**，仍仅为 Colab Enterprise / GCP 按需价（A100 80G $4.71/h、H100 $11.76/h）的 **1/5 至 1/8**（[Fastero CU Guide](https://fastero.com/blog/colab-compute-units)，2026-12-13；[Colab Enterprise Pricing](https://cloud.google.com/colab/pricing)，2026-12）。

---

## 二、2025–2026 年型号与计价最新变化

| 时间 | 变更内容 | 来源 |
| --- | --- | --- |
| 2025-10-14 | A100 / L4 / T4 费率下调最高 13%；上线 **A100 80GB**（通过 High-RAM 开关切换 40GB / 80GB） | [Fastero GPU Guide](https://fastero.com/blog/google-colab-gpu)（2026-12-13） |
| 2026-01-20 | **NVIDIA H100 80GB HBM3** 向更多付费用户推送，实测约 18.05 CU/h | [r/GoogleColab 1poecwg](https://www.reddit.com/r/GoogleColab/comments/1poecwg/we_got_h100_gpu_in_colab_now/)（2026-01）；[Fastero GPU Guide](https://fastero.com/blog/google-colab-gpu) |
| 2026-03-25 | 上线 **G4（NVIDIA RTX PRO 6000 Blackwell Server Edition，96GB GDDR7，600W TDP，支持 FP8）**；早期约 6.71–8.71 CU/h | [Google Colab X 公告](https://x.com/GoogleColab/status/2029331896409464974)（2026-03-25）；[r/GoogleColab 1r6pt7n](https://www.reddit.com/r/GoogleColab/comments/1r6pt7n/colab_g4_new_card_nvidia_rtx_pro_6000_blackwell/)（2026-03） |
| 2026-06-18 | 开源发布官方命令行工具 **`google-colab-cli`**（Apache 2.0），支持终端直接申请 T4/L4/G4/A100/H100/TPU 并执行脚本 | [google-colab-cli GitHub](https://github.com/googlecolab/google-colab-cli)（2026-06）；[CoderCops CLI 教程](https://blog.codercops.com/blog/google-colab-cli-remote-gpu-tpu-tutorial-2026) |
| 2026-08-10 | Colab 产品经理 `spencersgoogle` 确认：**H100 与 G4 调整为仅限 Pro+ 用户**（H100 预计长期保持，G4 计划后续评估回归 Pro） | [colabtools#6076](https://github.com/googlecolab/colabtools/issues/6076)（2026-08-10） |
| 2026-09-16~22 | Colab 算力单元正式并入 **Google AI 订阅体系**：AI Plus（50–80 CU/月）、AI Pro（$19.99，200 CU/月）、AI Ultra 5x/20x（$99.99/$199.99，均含 2,000 CU/月与 Pro+ 同级高端卡权限） | [Flavio Copes Ultra 实测](https://flaviocopes.com/google-ai-ultra-gpus/)（2026-12-05）；[Fastero GPU Guide](https://fastero.com/blog/google-colab-gpu) |
| 2026-10-29~11-03 | 第一轮 CU 费率上调（涨幅约 25%–32%）：L4 1.54→1.94、A100 40G 5.30→7.00、A100 80G 6.77→8.88、G4 8.90→10+ CU/h | [Fastero CU Guide](https://fastero.com/blog/colab-compute-units)（2026-12-13） |
| 2026-11-25~12-13 | 社区持续观测到第二轮费率微调与单号并发收紧：A100 80G 升至 **10.99 CU/h**，G4 升至 **~10–13 CU/h**；G4 单账号同时持有上限由 3 台收紧至 1 台 | [Linux.do 3239566#3](https://linux.do/t/topic/3239566/3)（2026-11-25）；[NodeSeek 1126276](https://www.nodeseek.com/post-1126276-1)（2026-12-13）；[NodeSeek 1127741#10](https://www.nodeseek.com/post-1127741-1)（2026-12-14） |

---

## 三、各型号可用性与时段规律

### 1. 各型号实测可用性画像（2026 年 11–12 月）

| 显卡型号 | 显存与关键特性 | 2026-12 可用性现状与社区经验预期 | 典型来源与日期 |
| --- | --- | --- | --- |
| **A100 40GB** | 40GB HBM2e，支持 bf16（无 FP8） | 高端卡中**最易获得**的一档。工作日上午（北京时间）通过脚本轮询 10–25 分钟命中率高；CLI 实测单次请求成功率约 30%（~1/3）。 | [colabtools#6318](https://github.com/googlecolab/colabtools/issues/6318)（2026-11-26）；[NodeSeek 1121930](https://www.nodeseek.com/post-1121930-1)（2026-12-11） |
| **A100 80GB** | 80GB HBM2e（High-RAM 开关） | 较 40GB 更紧俏；2026 年 9 月可随开随用，11 月底至 12 月中旬单路 5 分钟低频轮询可能耗时数小时，改为并发轮询或清晨窗口可在 10–30 分钟内获得。 | [Linux.do 3326374#34](https://linux.do/t/topic/3326374)（2026-12-09）；[NodeSeek 1127741](https://www.nodeseek.com/post-1127741-1)（2026-12-14） |
| **G4（RTX PRO 6000 Blackwell）** | 96GB GDDR7，支持 FP8，bf16 实测 ~423 TFLOPS（较 A100 80G 快 ~1.6x） | 综合性价比最高、FP8 大模型/生图/视频用户首选。白天自动轮询常见 **10–40 分钟** 拿到（4 路并发实测 **12 分钟 / 14 轮**）；晚间高峰需 1–3 小时。 | [colab-gpu-runner](https://github.com/bockybocky/colab-gpu-runner)（2026-12）；[Linux.do 3326374#22,#25,#33](https://linux.do/t/topic/3326374)（2026-12-09）；[Linux.do 3308612#2](https://linux.do/t/topic/3308612)（2026-12-05） |
| **H100 80GB** | 80GB HBM3，989 TFLOPS BF16，支持 FP8 / FlashAttention-3 | 供应池最小。北京时间白天借助自动轮询脚本约 **几分钟至 50 分钟** 有机会命中；欧美白天高峰期持续返回 503，命中率极低。 | [Linux.do 3326374#33](https://linux.do/t/topic/3326374)（2026-12-09）；[NodeSeek 1126276#3](https://www.nodeseek.com/post-1126276-1)（2026-12-13）；[colabtools#6318](https://github.com/googlecolab/colabtools/issues/6318)（2026-11-26） |
| **L4（对照基线）** | 24GB GDDR6 | 日常主力保底卡。北京时间早间秒开，但 2026 年 11 月下旬至 12 月初的极端高峰期也会出现 30 秒超时或降级 T4 的情况。 | [Linux.do 3326374#16,#22](https://linux.do/t/topic/3326374)（2026-12-09）；[r/GoogleColab 1y86fb7](https://www.reddit.com/r/GoogleColab/comments/1y86fb7/even_l4_is_unavailable/)（2026-11） |

### 2. 时段规律对照（北京时间 vs 美西时间）

> 换算说明：冬季采用美西标准时间 **PST（UTC-8）**，与北京时间 **CST（UTC+8）** 相差 16 小时（夏令时 PDT 为 15 小时）。

| 时段分级 | 北京时间（UTC+8） | 美西时间（PST, UTC-8） | 实际供需特征与实测反馈 | 来源与日期 |
| --- | --- | --- | --- | --- |
| **黄金窗口（最易分配）** | **08:00–12:00**（工作日早间至午休） | 前一日 **16:00–20:00**（美西下班后、欧洲深夜） | 多位中文社区用户一致反馈最好抢：L4 秒开，A100/G4 挂脚本 5–30 分钟命中率高。 | [Linux.do 3326374#4,#8,#19,#30](https://linux.do/t/topic/3326374)（2026-12-09）；[Linux.do 3308612#11](https://linux.do/t/topic/3308612)（2026-12-09）；[Linux.do 3276399#5](https://linux.do/t/topic/3276399)（2026-11-30） |
| **次优窗口（凌晨低谷）** | **03:00–07:00**（国内深夜至清晨） | 前一日 **11:00–15:00** | 国内大规模脚本占卡潮回落；美区正价 Ultra 用户实测凌晨 04:00 左右 G4 约 10 分钟拿到、A100 随开；另有用户实测凌晨连续申请 2 张 G4。 | [Linux.do 3326374#25](https://linux.do/t/topic/3326374)（2026-12-09）；[NodeSeek 1071126#5](https://www.nodeseek.com/post-1071126-1)（2026-11-22） |
| **周末欧洲早间窗口** | 周六 **15:00–17:00** | 周五 **23:00–次日 01:00**（欧洲周六 08:00–09:00） | 欧洲用户在 Reddit 实测周六早 8–9 点（CET）可较顺利分配到 A100。 | [r/GoogleColab 1yf21s4](https://www.reddit.com/r/GoogleColab/comments/1yf21s4/no_h100_or_g4_gpu_allocations_on_colab_pro/)（2026-11） |
| **中等竞争窗口** | **13:00–18:00** | 前一日 **21:00–次日 02:00** | 亚洲下午活跃期：脚本轮询 G4 约 30 分钟、H100 约 50 分钟可出卡；手动单点成功率下降。 | [Linux.do 3326374#33](https://linux.do/t/topic/3326374)（2026-12-09）；[Linux.do 3147257#30](https://linux.do/t/topic/3147257)（2026-11-27） |
| **拥堵高峰（最难分配）** | **21:00–次日 02:00**（尤其 23:00 以后） | 当日 **05:00–10:00**（美东已上班、欧洲下午、亚洲晚间三重叠加） | 欧美工作时段与亚洲晚间重叠：A100/G4/H100 大面积 503，手抢基本无果，需提前在白天占卡或依赖自动化脚本持续蹲守。 | [Linux.do 3147257#19,#24](https://linux.do/t/topic/3147257)（2026-11-10）；[Linux.do 3237032#7](https://linux.do/t/topic/3237032)（2026-11-24）；[Linux.do 3168661#7](https://linux.do/t/topic/3168661/7)（2026-11-13） |

### 3. 抢不到时 Colab 的实际处理机制

Colab 在目标 GPU 池满载时按接入入口表现出三种典型行为：

1. **Web 端自动级联降级（最常见）**：点击 H100 → 池满时常直接弹出 `"The selected GPU type is not available. You are connected to a G4 / A100 / L4 / T4"`，沿 **H100 → G4 → A100 → L4 → T4 → 纯 CPU（2 vCPU）** 逐级回落，并直接开始按降级后的机器计费（[colabtools#6457](https://github.com/googlecolab/colabtools/issues/6457)，2026-12；[colabtools#6281](https://github.com/googlecolab/colabtools/issues/6281)，2026-11；[Linux.do 3282737#26](https://linux.do/t/topic/3282737)，2026-12-01）。
2. **Web 端长时间挂起（Connecting / Allocating runtime）**：部分时段界面停留在 `Connecting` 数十分钟甚至数小时后才回落到 L4/T4 或断开（[colabtools#6460](https://github.com/googlecolab/colabtools/issues/6460)，2026-12-14）。
3. **CLI 端明确失败返回 HTTP 503**：`google-colab-cli` 执行 `colab new --gpu G4|A100|H100` 时，`GET /tun/m/assign` 正常返回 200 OK，随后 `POST /tun/m/assign` 挂起约 **30 秒** 后返回 `HTTP 503 Service Unavailable`，默认重试 3 次后退出，**不会静默降级扣费**（[colabtools#6014](https://github.com/googlecolab/colabtools/issues/6014)，2026-12-14；[colabtools#6318](https://github.com/googlecolab/colabtools/issues/6318)，2026-11-26）。

---

## 四、订阅档位与账号差异

### 1. 各付费档位权益对比（2026 年 12 月）

| 订阅方案 | 美区标价 | 月度 Colab CU | 折算单价（USD/CU） | 可选高端卡范围 | 最长连续运行时长 | 附加权益 |
| --- | --- | --- | --- | --- | --- | --- |
| **Pay As You Go (PAYG)** | $9.99 / 100 CU<br>$49.99 / 500 CU | 按需购买（90 天有效） | $0.100 | L4、A100（40G/80G） | 12–24h（按余额） | 无月费 |
| **Colab Pro** | $9.99 / 月 | 100 CU / 月 | $0.100 | L4、A100（40G/80G） | 12–24h | 优先队列基础档 |
| **Colab Pro+** | $49.99 / 月 | 600 CU / 月（首月含基础 100+500） | $0.083 | L4、A100、**G4、H100** | **24h + 后台执行** | 高端卡准入 + 更高优先级 |
| **Google AI Pro** | $19.99 / 月 | 200 CU / 月 | $0.100（仅计 CU） | L4、A100（40G/80G） | 同 Pro | 含 Gemini Pro、5TB 存储、$10/月 GCP 额度 |
| **Google AI Ultra 5x** | $99.99 / 月 | **2,000 CU / 月** | **$0.050**（仅计 CU） | L4、A100、**G4、H100** | **24h + 后台执行** | 含 Gemini Ultra 5x、20TB 存储、$40/月 GCP 额度 |
| **Google AI Ultra 20x** | $199.99 / 月 | **2,000 CU / 月** | $0.100（仅计 CU） | L4、A100、**G4、H100** | **24h + 后台执行** | 含 Gemini Ultra 20x、30TB 存储、$100/月 GCP 额度 |

> 资料来源：[Colab Signup](https://colab.research.google.com/signup)（2026-12）；[Fastero CU Guide](https://fastero.com/blog/colab-compute-units)（2026-12-13）；[Flavio Copes Ultra 实测](https://flaviocopes.com/google-ai-ultra-gpus/)（2026-12-05）。**重要细节**：若 Ultra 订阅失效但账号仍残留 2,000+ CU，余额仅能以付费方式开 T4，无法开启 G4/A100 等高端卡，需保持有效订阅资格（[NodeSeek 1121930#7](https://www.nodeseek.com/post-1121930-1)，2026-12-11）。

### 2. 社区并列观点：订阅等级、账号区域与动态权重的影响

社区对“付费档位 / 账号区域是否影响抢卡优先级”存在两组并存实测，呈现如下：

- **观点 A：正价美区/日区/新加坡订阅及 Pro+/Ultra 显著好抢**
  - **美区老号 / 正价订阅优势**：NodeSeek 用户（2026-12-14）实测美区 Pro 老号开 A100 80G / G4 / H100 接近秒开，而土区账号连 L4 都常降级为 T4（[NodeSeek 1127741#2,#6,#7](https://www.nodeseek.com/post-1127741-1)）；Linux.do 多位用户（2026-12-01、2026-12-09）同样反馈日本/新加坡/美区正价 Ultra 轻松拿到 G4 甚至 H100，而土区低价 Ultra 长期 503（[Linux.do 3282737#4,#30,#32](https://linux.do/t/topic/3282737)；[Linux.do 3326374#25](https://linux.do/t/topic/3326374)）。
  - **订阅高于 PAYG**：Reddit 用户（2026-11）从 PAYG 升级至 Pro+/Ultra 后立即拿到 G4，而此前 PAYG 连续 5 天无法拿到 A100/G4（[r/GoogleColab 1xwr6dh](https://www.reddit.com/r/GoogleColab/comments/1xwr6dh/cant_use_a100_or_other_gpu_beside_l4/)）。
- **观点 B：全线池子共享拥堵，美区正价 Ultra 20x 同样需排队 30 分钟以上**
  - NodeSeek 美区 Ultra 用户（2026-12-14）在同帖回复称美区 Ultra 仍需每天抢 30 分钟以上（[NodeSeek 1127741#3](https://www.nodeseek.com/post-1127741-1)）；正价 Ultra 用户在 2026-11-22 凌晨 01:30 同样反馈被分流至 L4（[NodeSeek 1071126#3](https://www.nodeseek.com/post-1071126-1)）。
  - Reddit 上 Ultra 20x 与 Pro+ 用户（2026-11）均报告高峰期连 A100 难以分配、仅能拿到 L4（[r/GoogleColab 1yf21s4](https://www.reddit.com/r/GoogleColab/comments/1yf21s4/no_h100_or_g4_gpu_allocations_on_colab_pro/)）。
- **动态用量权重现象（双方均观察到的共同规律）**：多位用户记录到**新号或近期低消耗账号极易出卡**，在连续消耗 200–300 CU 后，同一脚本的命中所需次数从约 10 次升至约 100 次（[Linux.do 3276399#7](https://linux.do/t/topic/3276399)，2026-11-30）。

---

## 五、抢卡窍门与实操方案（按有效程度排序）

### 第 1 名：CLI 并发多路抢卡 + 命中即停其余（最有效，实测提速 >10 倍）

- **原理与实测数据**：`google-colab-cli` 在目标卡池满时固定阻塞约 30 秒返回 503 且不会静默降级。开源项目 `bockybocky/colab-gpu-runner`（2026-12）实测：**单路每分钟轮询 1 次耗时 2 小时 26 分（126 次）**才拿到 1 张大卡；改为**每轮并发发起 4 路（如 `G4×2 + A100×2`）**、每 20–30 秒一轮、任一路成功即保留该会话并立即 `colab stop` 释放其余会话，实测 **12 分钟（14 轮）** 即成功（[colab-gpu-runner](https://github.com/bockybocky/colab-gpu-runner)，2026-12）。
- **轮流申卡变体**：NodeSeek 用户实测通过 CLI 每 1 分钟按 `G4 → A100 → H100` 顺序轮流申请，约十几次（~20 分钟）稳定命中 A100 或 G4（[NodeSeek 1121930#3,#8](https://www.nodeseek.com/post-1121930-1)，2026-12-11）。
- **可操作 Bash 脚本思路**（适配本项目 `bin/colab` 或标准 `google-colab-cli`）：

```bash
#!/usr/bin/env bash
# 并发多路申请高端 GPU：每轮同时尝试 G4 与 A100，命中其一立即保留并释放其余会话
set -u
COLAB_BIN="${COLAB_BIN:-colab}"   # 本项目可设为 ./bin/colab
TARGETS=("G4" "G4" "A100" "A100")
MAX_ROUNDS=40
SLEEP_SEC=10

for round in $(seq 1 "$MAX_ROUNDS"); do
  echo "[$(date +%T)] Round $round: requesting ${TARGETS[*]} ..."
  pids=()
  names=()
  for i in "${!TARGETS[@]}"; do
    gpu="${TARGETS[$i]}"
    sname="grab-r${round}-${i}"
    names+=("$sname")
    "$COLAB_BIN" new -s "$sname" --gpu "$gpu" >/tmp/"${sname}".log 2>&1 &
    pids+=($!)
  done

  # 仅等待本轮显式记录的 PID，避免阻塞其他后台任务
  for pid in "${pids[@]}"; do wait "$pid" || true; done

  # 检查已成功分配的会话，保留第一个，其余立即释放
  winner=""
  for sname in "${names[@]}"; do
    if "$COLAB_BIN" status -s "$sname" >/dev/null 2>&1; then
      if [ -z "$winner" ]; then
        winner="$sname"
        echo "[$(date +%T)] SUCCESS: allocated session $winner"
      else
        "$COLAB_BIN" stop -s "$sname" >/dev/null 2>&1 || true
      fi
    fi
  done

  if [ -n "$winner" ]; then
    "$COLAB_BIN" status -s "$winner"
    echo "后续执行请使用: $COLAB_BIN exec -s $winner -f your_script.py"
    exit 0
  fi
  sleep "$SLEEP_SEC"
done
echo "Reached max rounds without allocation."
exit 1
```

- **CLI 关键配合技巧**：
  1. **抢到后用 `colab exec -s <session>` 接管执行**，不要用 `colab run`（`colab run` 会重新创建新 VM，导致刚抢到的卡被闲置）（[colab-gpu-runner](https://github.com/bockybocky/colab-gpu-runner)，2026-12）。
  2. **新账号首次用 CLI 前，务必先在浏览器打开一次 `https://colab.research.google.com/` 接受 TOS**：未在 Web 端确认条款的新账号，`GET /tun/m/ccu-info` 与 `GET /tun/m/assign` 虽返回 200，但 `POST /tun/m/assign` 会持续挂起 30 秒报 503，极易被误判为无卡（[google-colab-cli#273](https://github.com/googlecolab/google-colab-cli/issues/273)，2026-11）。

### 第 2 名：锁定黄金时段 + 提前占坑

- 优先在 **北京时间 08:00–12:00（美西 PST 16:00–20:00）** 或 **03:00–07:00（美西 PST 11:00–15:00）** 发起申请；若任务在晚间执行，可提前在白天或下午完成申请并持续运行真实计算任务（Pro+ / Ultra 支持最长 24 小时连续运行，配合定时 checkpoint 写入 Google Drive 实现跨天续跑）（[Linux.do 3147257#24](https://linux.do/t/topic/3147257)，2026-11-10；[Linux.do 3326374#8,#25](https://linux.do/t/topic/3326374)，2026-12-09）。

### 第 3 名：Web 端跨档点选（利用自动降级机制）

- 在 Colab Web 端 `Runtime → Change runtime type` 中**刻意选择比目标高一档的卡**：
  - 目标 **G4** → 选择 **H100**（H100 池满时常直接自动分配 G4）；
  - 目标 **A100** → 选择 **G4**（G4 池满时常自动回落到 A100）；
  - 目标 **L4** → 选择 **A100**。
- 多位 Ultra / Pro 用户在 2026 年 11–12 月实测该方式比直选目标卡更快拿到次一档显卡（[Linux.do 3308612#4,#5](https://linux.do/t/topic/3308612)，2026-12-05；[Linux.do 3282737#26](https://linux.do/t/topic/3282737)，2026-12-01；[NodeSeek 1081411](https://www.nodeseek.com/post-1081411-1)，2026-11-26）。

### 第 4 名：Chrome 自动蹲卡扩展（自动轮换 + 被塞 L4/T4 秒释放）

- 面向习惯浏览器 Notebook 的用户，可使用开源扩展 **`liraelcelebrate-beep/colab-gpu-grabber`**（[Linux.do 3311637](https://linux.do/t/topic/3311637)，2026-12-06）：
  - 按预设顺序自动轮换尝试 H100 / G4 / A100；
  - 检测到被 Colab 静默降级到 L4 / T4 时**自动断开并释放**，避免白扣 CU；
  - 默认低频 5 分钟轮询一次，遇到验证码弹窗自动暂停等待人工确认。

### 第 5 名：账号区域与网络节点优化

- 优先使用**美区 / 日区 / 新加坡正价订阅账号**（AI Ultra 5x 在 $99.99/月即包含完整的 2,000 CU/月 + Pro+ 同级 G4/H100 权限，单 CU 成本最低）；
- 若使用跨区订阅，搭配**美国节点**实测在部分案例中可改善区域后端路由（[Linux.do 3282737#10](https://linux.do/t/topic/3282737)，2026-12-01）；
- 单账号连续高强度消耗后命中率下降时，切换低消耗账号或在空闲时段再申（[Linux.do 3276399#7](https://linux.do/t/topic/3276399)，2026-11-30）。

### 第 6 名：确定性替代路径（Colab Enterprise / Vertex AI Workbench / 专业 GPU 云）

当业务需要**零排队、确定 SLA、超过 24 小时连续运行或持久化磁盘**时，直接切换按小时计费的专用算力：

1. **Colab Enterprise / Vertex AI Workbench（GCP）**：在自有 GCP 项目内选定区域（如 `us-central1`）按需拉起固定规格 VM，可直接使用 Google AI Pro（$10/月）或 AI Ultra（$40/$100/月）附带的 Google Cloud 开发者赠金池（12 个月有效），但单价显著高于消费级 Colab（[Colab Enterprise Pricing](https://cloud.google.com/colab/pricing)，2026-12；[Flavio Copes Ultra 实测](https://flaviocopes.com/google-ai-ultra-gpus/)，2026-12-05）。
2. **第三方按秒/按分计费 GPU 云**（如 Thunder Compute、Lambda、Jarvislabs、Modal 等）：A100 40G/80G 常见 $0.72–$1.99/h、H100 常见 $1.49–$3.79/h，适合长期稳定批处理且可随时拉起（[Thunder Compute 对比](https://www.thundercompute.com/blog/colab-alternatives-for-cheap-deep-learning-in-2025)，2026-12；[GPUNex 2026 价格](https://www.gpunex.com/blog/cloud-gpu-pricing-comparison-2026/)，2026-12）。

---

## 六、算力单位消耗（CU/小时）与性价比对比表

> Google 官方不公开各卡固定 CU 费率表，以下数值均来自社区实测并标注观测时间；美元单价按 **PAYG/Pro = $0.100/CU**、**Pro+ = $0.083/CU**、**AI Ultra 5x = $0.050/CU** 折算。

### 1. Colab 各型号 CU 消耗演变与折算小时价

| GPU 型号 | 显存 | 2026-07 实测（CU/h） | 2026-10底 实测（CU/h） | 2026-11底–12月 实测（CU/h） | PAYG/Pro 折算（$/h，按最新） | Pro+ 折算（$/h，按最新） | AI Ultra 5x 折算（$/h，按最新） | 100 CU 可用时长（最新） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **T4（标准）** | 16GB | 1.07 | ~1.07–1.27 | ~1.1–1.3 | $0.11–$0.13 | $0.09–$0.11 | $0.06–$0.07 | ~77–91 h |
| **L4** | 24GB | 1.54 | 1.94 | ~1.94 | $0.19 | $0.16 | $0.10 | ~51.5 h |
| **A100 40GB** | 40GB | 5.30 | 7.00 | ~7.00 | $0.70 | $0.58 | $0.35 | ~14.3 h |
| **A100 80GB** | 80GB | 6.77 | 8.88 | **~8.88–10.99** | $0.89–$1.10 | $0.74–$0.92 | $0.44–$0.55 | ~9.1–11.3 h |
| **G4（RTX PRO 6000）** | 96GB | 8.90（3月初期 6.71） | 10.0+ | **~10.0–13.0** | —（限 Pro+/Ultra） | $0.83–$1.08 | $0.50–$0.65 | ~7.7–10.0 h |
| **H100 80GB** | 80GB | 18.05 | ~18.05+ | **~18.05–20+** | —（限 Pro+/Ultra） | $1.50–$1.67+ | $0.90–$1.00+ | ~5.0–5.5 h |

> 数据来源：[Fastero CU Guide](https://fastero.com/blog/colab-compute-units)（2026-12-13）；[r/GoogleColab 1r6pt7n](https://www.reddit.com/r/GoogleColab/comments/1r6pt7n/colab_g4_new_card_nvidia_rtx_pro_6000_blackwell/)（2026-03）；[Linux.do 3239566#3](https://linux.do/t/topic/3239566/3)（2026-11-25）；[NodeSeek 1126276](https://www.nodeseek.com/post-1126276-1)（2026-12-13）。

### 2. 横向性价比对比：消费级 Colab vs Colab Enterprise vs 第三方 GPU 云（2026 年 12 月）

| GPU 型号 | 消费级 Colab Pro+（$/h） | 消费级 Colab AI Ultra 5x（$/h） | Colab Enterprise / GCP 按需（仅 GPU 费，$/h） | 第三方 GPU 云按需参考（$/h） | 适用定位 |
| --- | --- | --- | --- | --- | --- |
| **L4 (24GB)** | ~$0.16 | ~$0.10 | $0.672 | ~$0.40–$0.70 | 高可用日常生图、轻量推理 |
| **A100 40GB** | ~$0.58 | ~$0.35 | $3.521 | ~$0.72–$1.99 | 40GB 内训练/生图，抢卡难度低于 G4 |
| **A100 80GB** | ~$0.74–$0.92 | ~$0.44–$0.55 | $4.714 | ~$1.20–$2.50 | 大显存 bf16 训练/推理 |
| **G4 (96GB Blackwell)** | ~$0.83–$1.08 | ~$0.50–$0.65 | ~$4.50（按 GCP G4 8 卡 $36.00/h 折算单卡） | 稀缺 / $1.80–$3.50 | **综合性价比之王**：96GB + FP8 + ~1.6x A100 速度 |
| **H100 80GB** | ~$1.50–$1.67+ | ~$0.90–$1.00+ | $11.756 | ~$1.49–$3.79 | 极限吞吐训练/FP8 推理，Colab 端稀缺度最高 |

> 价格来源：[Colab Enterprise Pricing](https://cloud.google.com/colab/pricing)（2026-12）；[GCP Accelerator-Optimized VM Pricing](https://cloud.google.com/products/compute/pricing/accelerator-optimized)（2026-12）；[Thunder Compute 2026 对比](https://www.thundercompute.com/blog/google-cloud-gpu-instances)（2026-11-27）；[GPUNex 2026 价格](https://www.gpunex.com/blog/cloud-gpu-pricing-comparison-2026/)（2026-12）。

---

## 七、来源列表

### 官方文档、公告与 GitHub Issues
1. Google Colab Paid Services Pricing（2026-12）：https://colab.research.google.com/signup
2. Google Colab Enterprise Pricing（2026-12）：https://cloud.google.com/colab/pricing
3. Google Cloud Accelerator-Optimized VM Pricing（2026-12）：https://cloud.google.com/products/compute/pricing/accelerator-optimized
4. Google Colab X 官方 G4 上线公告（2026-03-25）：https://x.com/GoogleColab/status/2029331896409464974
5. `googlecolab/google-colab-cli` 官方仓库（2026-06 起更新）：https://github.com/googlecolab/google-colab-cli
6. `googlecolab/colabtools#6076` — G4 and H100 unavailable（官方 PM 确认 Pro+ 专属，2026-08-10）：https://github.com/googlecolab/colabtools/issues/6076
7. `googlecolab/colabtools#6318` — 2026-11-26 CLI 0.8.0 实测 503 与 A100 ~1/3 成功率（2026-11-26）：https://github.com/googlecolab/colabtools/issues/6318
8. `googlecolab/colabtools#6014` — `POST /tun/m/assign` 30s 503 报告（2026-12-14）：https://github.com/googlecolab/colabtools/issues/6014
9. `googlecolab/colabtools#6281` — G4/A100 级联降级至 L4（2026-11）：https://github.com/googlecolab/colabtools/issues/6281
10. `googlecolab/colabtools#6457` — Pro+ 无法分配 H100/A100/G4 并降级 L4/T4（2026-12）：https://github.com/googlecolab/colabtools/issues/6457
11. `googlecolab/colabtools#6460` — Connecting 长时间挂起与降级 2-vCPU（2026-12-14）：https://github.com/googlecolab/colabtools/issues/6460
12. `googlecolab/google-colab-cli#273` — CLI 503 与 Web TOS 激活机制（2026-11）：https://github.com/googlecolab/google-colab-cli/issues/273

### 英文社区与深度实测
13. Fastero — Google Colab GPU Guide（2026-12-13）：https://fastero.com/blog/google-colab-gpu
14. Fastero — Colab Compute Units 2026 费率实测与 10 月底涨价对照（2026-12-13）：https://fastero.com/blog/colab-compute-units
15. Flavio Copes — Running cloud GPUs with Google AI Ultra（2026-12-05）：https://flaviocopes.com/google-ai-ultra-gpus/
16. CoderCops — Colab CLI: Remote GPUs From Your Terminal（2026）：https://blog.codercops.com/blog/google-colab-cli-remote-gpu-tpu-tutorial-2026
17. `bockybocky/colab-gpu-runner` — G4/A100 并发抢卡脚本与 2026-10~12 实测数据（2026-12）：https://github.com/bockybocky/colab-gpu-runner
18. Reddit `r/GoogleColab` — Colab G4 New Card RTX PRO 6000 Blackwell（2026-03）：https://www.reddit.com/r/GoogleColab/comments/1r6pt7n/colab_g4_new_card_nvidia_rtx_pro_6000_blackwell/
19. Reddit `r/GoogleColab` — We got H100 GPU in colab now（2026-01）：https://www.reddit.com/r/GoogleColab/comments/1poecwg/we_got_h100_gpu_in_colab_now/
20. Reddit `r/GoogleColab` — No H100 or G4 GPU allocations on Colab Pro+（2026-11）：https://www.reddit.com/r/GoogleColab/comments/1yf21s4/no_h100_or_g4_gpu_allocations_on_colab_pro/
21. Reddit `r/GoogleColab` — No A100 GPU（2026-11）：https://www.reddit.com/r/GoogleColab/comments/1y5cuje/no_a100_gpu/
22. Reddit `r/GoogleColab` — Can't use A100 or other GPU beside L4（PAYG vs 订阅对比，2026-11）：https://www.reddit.com/r/GoogleColab/comments/1xwr6dh/cant_use_a100_or_other_gpu_beside_l4/
23. Reddit `r/GoogleColab` — Even L4 is unavailable（2026-11）：https://www.reddit.com/r/GoogleColab/comments/1y86fb7/even_l4_is_unavailable/
24. Thunder Compute — Google Cloud GPU Instances & Colab Alternatives（2026-11~12）：https://www.thundercompute.com/blog/google-cloud-gpu-instances 与 https://www.thundercompute.com/blog/colab-alternatives-for-cheap-deep-learning-in-2025
25. GPUNex — Cloud GPU Pricing Comparison 2026（2026-12）：https://www.gpunex.com/blog/cloud-gpu-pricing-comparison-2026/

### Linux.do（登录态阅读）
26. 谷歌Colab抢卡玄学（2026-12-09，39 回复）：https://linux.do/t/topic/3326374
27. 【开源】Colab 自动蹲 H100/G4/A100 防降级 Chrome 扩展（2026-12-06，10 回复）：https://linux.do/t/topic/3311637
28. 问问各位佬colab G4什么时候比较好抢（2026-12-05，11 回复）：https://linux.do/t/topic/3308612
29. colab能开到机器吗（2026-12-01，51 回复）：https://linux.do/t/topic/3282737
30. colab现在gpu这么难抢吗，A100都抢不到（2026-11-30，7 回复）：https://linux.do/t/topic/3276399
31. Ultra订阅与 Colab G4 争抢讨论（2026-11-29，25 回复）：https://linux.do/t/topic/3268052
32. A100 80G 涨价至 10.99 CU/h 实测（2026-11-25，#3 楼）：https://linux.do/t/topic/3239566/3
33. 今天的Colab情况：G4/H100 503 与时段反馈（2026-11-24，10 回复）：https://linux.do/t/topic/3237032
34. google订阅泛滥之后，colab资源也不够了（2026-11-23，8 回复）：https://linux.do/t/topic/3227593
35. 收 Google Ultra Colab CLI 交付与 24h/250GB 实测（2026-11-15，49 回复）：https://linux.do/t/topic/3180907
36. 租显卡与 Colab 时段/成本对比（2026-11-13，#7 楼）：https://linux.do/t/topic/3168661/7
37. 貌似colab被薅炸了，开不出GPU了（2026-11-09，29 回复）：https://linux.do/t/topic/3147257

### NodeSeek（登录态阅读）
38. 老号开colab A100 80G还是爽（美区 vs 土区与 G4 并发上限变化，2026-12-14）：https://www.nodeseek.com/post-1127741-1
39. 为什么选择谷歌 Colab（G4 ~13 CU/h、白天抢 H100 与成本核算，2026-12-13）：https://www.nodeseek.com/post-1126276-1
40. 谷歌 Colab A100 跑 GLM-5.3 Flash（FP8 仅 H100/G4 支持与蹲卡控制台，2026-12-13）：https://www.nodeseek.com/post-1125382-1
41. 兄弟们，colab是咋抢到g4 h100 a100的（手抢 vs 脚本与闲置回收，2026-12-12）：https://www.nodeseek.com/post-1123226-1
42. 请问现在Colab抢得到卡吗（CLI 轮流申卡与停订余额限制，2026-12-11）：https://www.nodeseek.com/post-1121930-1
43. colab第一次选到g4 之前都是没有然后跳到a100（2026-11-26）：https://www.nodeseek.com/post-1081411-1
44. 谷歌 Colab 似乎被薅空了（跨区 503 与 CLI 行为汇总，2026-11-24）：https://www.nodeseek.com/post-1077847-1
45. Colab 根本抢不到卡（Pro vs Ultra 凌晨与晚间多卡对照，2026-11-22）：https://www.nodeseek.com/post-1071126-1
