# DSH 会话 transcript 性能实验方法论审计：M1 N-CARS 空分并行 / TickDomain 窗口合并

> 审计范围：`/tmp/dw/` 下 5 份完整会话 + 4 份用户提问时间线 + `files/` 中还原的报告原文。
> 证据标注格式：`文件名:行号`（`files/` 内文件已用 `PATH:` 头标出原仓库路径）。
> 凡资料未覆盖处显式写「资料未覆盖」，不做推测性补全。

---

## 1. 基线的精确定义

### 1.1 两条公式的原文

**逐字原文（延迟口径）** — `_Users_user_..._M1_WINDOW_MERGE_DETAILED_REPORT_ZH.md:37-46`：

```text
serial_pair_ms = single_top.request_latency.mean_ms + single_bottom.request_latency.mean_ms
```

```text
serial_throughput = (single_top.task_requests + single_bottom.task_requests) * 1000
                    / (single_top.elapsed_ms + single_bottom.elapsed_ms)
```

紧随其后的语义声明（同文件 `:48`）：

> 也就是说，我们假设"没有空分并行时的替代方案"是：两个任务先后各自跑完整个输入流。

**逐字原文（吞吐加速比口径）** — `_Users_user_..._docs_2026-08-28_M1-stable-window-2-4-8-report.md:34-41`：

```text
T_serial = T_isolated_top + T_isolated_bottom
aggregate_speedup = T_serial / T_dual
```

> 即两个 isolated single 各自跑完整 105 tick 的耗时之和作为串行基线，不把平均耗时乘 2。
> 每个 block 内独立计算串行基线，再对 `dp_uncached` / `dp_cached` 逐 run 计算 speedup。

**代码级实现**（`full_Release__session-5cfbc059-....md:314`，`probe_ncars_data_parallel.py` 的 `main()`）：

```python
serial_pair_ms = float(top["request_latency"]["mean_ms"]) + float(bottom["request_latency"]["mean_ms"])
serial_elapsed_ms = float(top["elapsed_ms"]) + float(bottom["elapsed_ms"])
serial_task_requests = int(top["task_requests"]) + int(bottom["task_requests"])
serial_throughput = serial_task_requests * 1000.0 / serial_elapsed_ms
...
latency_speedup    = serial_pair_ms / pair_ms
throughput_speedup = summaries[mode]["aggregate_task_throughput_per_s"] / serial_throughput
```

注意口径分裂是有意为之：**延迟**用 `mean_top + mean_bottom`（一个"串行 pair 请求"就是两次请求背靠背，延迟可加），**吞吐**用 `(N_top+N_bottom)*1000/(E_top+E_bottom)`（池化速率，不是均值乘 2）。

### 1.2 为什么是「两个 isolated single 各自跑完整 105 tick 的耗时之和」

三重理由，均可从资料取证：

1. **工作量等价 + 基线同期重测**。`_Users_user_..._docs_2026-08-28_M1-stable-window-2-4-8-report.md:41`
   明确"每个 block 内独立计算串行基线"——基线在同一 block 内重测，不与历史数值混用；
   同一原则也写在 `_Users_user_..._2026-08-28_driver-batch-task-list.md:7`（把目标表述为
   "消除 8.27 实验中确认的『用户态 RX 线程化无法回本』的串行尾部"，即基线口径固定不变）。
2. **两个副本成本并不相同，不能对单侧乘 2**。真板实测两侧并不对称：
   - 参考组 `single_top` `task/s = 48.500289902168554`、`elapsed_ms = 721.645171`
   - 参考组 `single_bottom` `task/s = 48.27866609389225`、`elapsed_ms = 724.957892`
   （`full_Release-darwin-spatial-multitasking-lab__session-61d2aee0-....md:70`，`reference runner.log`）

   两侧差约 0.46%。若用 `2 × mean_top` 会把这一差异系统性计入基线。
3. **保留每 run 的固定开销**。`105` tick 里有 `5` 个 drain tick（`:19`/`:53`），部署、使能、reset、cache warmup 都被排除在计时之外（`full_Release__session-5cfbc059-....md:422` 的 `timing_boundary`：
   > "Deployment, reset, and cache warmup are excluded. Request latency starts before one Fixed-1 RPC and ends after its complete decoded reply. Aggregate throughput uses full 105-request windows and includes both DP outputs."）
   因此"各自跑完整流"测到的就是**同等工作量真实串行代价**，没有可被乘 2 摊薄的残余项。

### 1.3 用户在哪一轮质疑变量控制（原话）

**原话 1**（`users_Release__session-3b99986b-....txt:213`）：

> 注意工作的限制，在相同窗口大小下共驻两个任务的时间应该最大为两个任务依次进行时间的两倍？你是否遵循了空分并行测试时候的变量控制

这是**第一次**把"变量控制"作为独立质疑提出，直接质疑 `5.946x` 的有效性（因为同一窗口下双任务共驻时间不可能优于串行之和的 1/2）。

**原话 2**（同一时间线 `:241`）：

> 为什么会出现 3，5这种窗口的模式？窗口不应该是 2的幂次吗 ，我说的窗口指的是虚拟 tick 时间窗口也就是曾经说的tickdomain时间批处理

**处理结果**：会话压缩摘要已把这次纠正写死为既定背景
（`users_Release__session-3b99986b-....txt:262`）：

> Later user gave Vibe Coding task: "空分并行性能优化" from 1x to 2x, **with corrected fair variable control after user pointed out 5.946x bulk is not spatial parallel.**

纪律落到文档与代码上：
- `_Users_user_..._darwin-virt-incomplete_darwin-cluster-rs_docs_MULTITASK_PARALLELISM.md:6-8`
  > "上一节 `1.008x` 是纯空间并行的正确基线。为不破坏变量控制，新增的 Node 路径仍使用两个独立 task，不把它们合并为 TickDomain member，只做有界物理 round 合并"
- 同文件 `:15-20` 给出 5 条准入条件（均 Deploy、tick_length 相同、time_parity 相同、tick_count 相同、所有 tick/enable/disable/DMA port 两两不相交），任一不满足 → 自动回退逐 task 串行。
- 同文件 `:30-31`
  > "公平纯空间并行为 `1.008x`，correctness 通过、吞吐无提升；TickDomain bulk 为 `5.946x`，但它是时间窗口批处理，不是空分并行。"

---

## 2. 被测配置全参数表

| 维度 | 值 | 证据 |
|---|---|---|
| 硬件 | Darwin3 单板，`board_kernel = Linux 5.10.0-xilinx-v2021.1 SMP PREEMPT` | `full_Release__session-5cfbc059-....md:422`（`hardware` 段） |
| ARM CPU | `2x ARMv7 Cortex-A9` | 同上 |
| 可分配核 / 常驻核 | `allocatable_compute_cores = 575`，`resident_compute_cores = 116` | 同上 |
| Host | `Intel Core Ultra 5 225`，`host_logical_cpus = 10` | 同上 |
| 网络 | 板 `192.0.2.35`，Host `lab-host` `192.0.2.37` | `_Users_user_..._docs_2026-08-28_M1-stable-window-2-4-8-report.md:7` |
| 模型 | N-CARS-LowLatency-1ms | 同文件 `:50` |
| slot 分配 | top → slot 0（语义 background），bottom → slot 3（语义 car） | 同文件 `:50`；类别语义见 `full_Release__session-5cfbc059-....md:422` `distinct_inputs` |
| 每副本核数 | 58（双驻留 116） | 同文件 `:51`；资源门 `0→116→0` 见 `:151-153` |
| DMA 端口 | `dma_ports = [2, 3]`，DMA2/DMA3 | 同文件 `:52` |
| tick 长度 | 1 ms | 同文件 `:53` |
| tick 数 | 100 data + 5 drain = **105** | 同文件 `:53`；`parameters.data_ticks=100`, `drain_ticks=5` |
| 窗口（虚拟 TickDomain） | 1 / 2 / 4 / 8 / 16，强制 2 的幂 | `full_Release__session-5cfbc059-....md:308`（`chunk_ticks` 校验）；`_Users_user_..._M1_WINDOW_MERGE_RESULT.md:61-65` |
| 物理拆分 | `DARWIN_NODE_RS_SYNC_SPLIT_TICKS=2`（2-tick 一个物理 DMA 子传输） | `_Users_user_..._M1_WINDOW_MERGE_RESULT.md:37`；runner 自动注入见 `full_Release__session-5cfbc059-....md:1162` |
| RPC 模式 | `json`（`rust_task_infer_many`）/ `compact`（`rust_task_infer_many_v2`，二进制 body） | `_Users_user_..._docs_2026-08-28_M1-stable-window-2-4-8-report.md:24-26,56` |
| 重复次数 | R5 归档：`repeats=5`；A/B：每块 5 repeats，每模式 10 repeats | `_Users_user_..._M1_WINDOW_MERGE_DETAILED_REPORT_ZH.md:188`；`_..._2026-08-28_..._report.md:58` |
| trace 开关 | `no_trace`（生产态）；`DARWIN_TRACE`/`DARWIN_TRACE_JSONL`/`DARWIN_NODE_RS_RX_BREAKDOWN` 均 unset | `_Users_user_..._M1_WINDOW_MERGE_DETAILED_REPORT_ZH.md:20,189`；`full_Release__session-5cfbc059-....md:422` `normal_runtime` |
| 正确性门 | 逐 tick `raster_sha256` / `counts==expected_counts` / `prediction==expected_predictions`，全 `all_exact=true` | `_..._DETAILED_REPORT_ZH.md:64-68` |
| 资源门 | 初始 `0 task / 0 core` → 常驻 `2 task / 116 core` → 最终 `0 task / 0 core` | `_..._2026-08-28_..._report.md:149-153` |

### 环境变量清单

Node 侧启动横幅（`full_Release__session-3b99986b-....md:3345`）：

```text
rust-node ready: listen=tcp://192.0.2.35:9217 data=tcp://192.0.2.37:49389
manage=tcp://192.0.2.37:49390 dma=linux-dma dma_ports=4
max_parallel_batch=2 batch_wait_us=0 deploy_cache_bytes=0
experimental_spike_sync_ports=Some([2, 3]) experimental_keep_enabled=true success_log=false
```

| 变量 | 取值 | 作用 / 证据 |
|---|---|---|
| `DARWIN_CLUSTER_RS_EXPLICIT_COMMAND_BATCH` | `1` | Cluster 侧显式命令批；`full_Release__session-3b99986b-....md:3855` |
| `DARWIN_CLUSTER_RS_MAX_INFERENCE_BATCH` | `1` | 同上 |
| `DARWIN_CLUSTER_RS_WAIT_US` | `0`（等价 `cluster_wait_us=0`） | `full_Release__session-5cfbc059-....md:422` |
| `DARWIN_NODE_RS_MAX_PARALLEL_BATCH` | `2` | Node 允许的最大并行 SPK batch；`full_Release__session-3b99986b-....md:3855` |
| `DARWIN_NODE_RS_PARALLEL_BATCH_WAIT_US` | `0` | 不等窗口直接执行 |
| `DARWIN_NODE_RS_SYNC_SPLIT_TICKS` | `2`（默认值即 2） | `full_Release__session-5cfbc059-....md:116`（`DEFAULT_SYNC_SPLIT_TICKS: usize = 2`） |
| `experimental_spike_sync_ports` | `Some([2,3])` | 双端口同步组 |
| `experimental_keep_enabled` | `true` | 跨 epoch 保持使能（见 §6.5） |
| `DARWIN_NODE_RS_COORDINATED_RX_COMPLETION` | `sequential` / `persistent-workers` / `single-helper` | `full_Release-darwin-spatial-multitasking-lab__session-fd914cef-....md:340,382` |
| `DARWIN_NODE_RS_MULTI_PORT_DMA_MODE` | `coordinated-split` / `scoped-workers` | `full_Release-...-session-61d2aee0-....md:40` |
| `DARWIN_NODE_RS_COORDINATED_FINISH_ORDER` | `ascending` / `descending` | 同上 |
| `DARWIN_NODE_RS_RX_MODE` / `DARWIN_NODE_RS_LEGACY_RX_ARMING_US` | 默认（`1000 us` 缺省） | 同上 |
| `DARWIN_NODE_RS_DRIVER_BATCH` | `0|1`，默认 `0` | 驱动级 batch，未上线；`_Users_user_..._2026-08-29_driver-batch-strategy.md:119` |

> **资料未覆盖**：R5 归档 run 中 `deploy_cache_bytes` 的实际非零值、`DARWIN_TRACE_JSONL` 的具体文件路径；完整端到端环境变量 dump 在本批 transcript 中未完整出现。

---

## 3. 各阶段实验时间线（按日期）

| 日期 | 阶段 | 关键动作 | 结果数字 | 证据 |
|---|---|---|---|---|
| 2026-08-18→19 | **T6/T7/T8/T9：TickDomain bulk 时间窗口** | 空分并行为 1x；TickDomain bulk 把一整个 epoch 窗口合并为 1 个物理 SPK + 1 个 READ；跑 bulk 窗口 1/2/4/8/16；长期 drift 1M epochs 正确性门 | bulk throughput **4.0927x**（窗口 4/8/16 分别 `3.037/5.075/6.270`）；1M roundtrip + fanout 各 1042/1042 shard `passed`、0 divergence | `full_Release__session-3b99986b-....md:2400`；`_..._darwin-virt_reports_phase-4-t6-9-long-drift-summary-20260819.md:14-18` |
| 2026-08-21 | **口径差异：5.946x vs 1.008x** | 成员感知 `tick_domain_input_spikes_bulk` 硬门（threshold 2.0）；同时单独测纯空间 DP 吞吐 | bulk `speedup=5.946315330081082`，`largest_window=7.7813133643713215`，窗口 `[4,8,16]→[3.431,5.490,7.781]`，`bit_exact=true`；纯空间 DP `speedup_mean=1.008048246407126`，95% CI `[-0.659,1.527]` 跨 0 → `verdict: no measurable throughput gain` | `full_Release__session-3b99986b-....md:1982,2054,2103`；`_..._MULTITASK_PARALLELISM.md:31,33` |
| 2026-08-21 | **公平 HIL 失败（first tick shift）** | 新增 Node `ParallelSpike` 有界 round 合并，Mock 单测通过后上真板 | `failed AssertionError({'actual': ([[1025]×8], [[1025],[],[1025]...]), 'golden': ([[] ,[1025],...], [[], [1025],...])})` → 输出整体前移一格 | `full_Release__session-3b99986b-....md:2899,2904` |
| 2026-08-21 | **leading-empty-tick 二次尝试** | 并行 SPK 前插一个空 tick 再剥离 | 仍失败，"真板输出仍整体前移一位" | `full_Release__session-3b99986b-....md:3079` |
| 2026-08-22→24 | **空分并行 2x 任务书** | 用户下发 Vibe Coding 任务书：现有"时间分片并行"，空分并行仅 1x，目标 2x | — | `users_Release__session-3b99986b-....txt:172-209` |
| 2026-08-25 | **窗口合并 chunk=2** | runner 新增 `--chunk-ticks`；双任务 2 tick 合并一次 SPK | `dp_uncached 1.829x / 1.844x`，`dp_cached 1.852x / 1.867x`，`443.59 / 449.23 task/s`，265 wire requests，`repeats=5` | `full_Release__session-3b99986b-....md:3375` |
| 2026-08-25 | **chunk=3/4/5 DMA timeout** | 未拆分大窗口单次 DMA | `request=15 cmd=Spk task=Some(1) failed error_code=7: DMA TX on port 2 timed out`；`hardware recovery required after DMA Spike { ticks: 4/5 }` | `full_Release__session-3b99986b-....md:3345,3736` |
| 2026-08-25 | **split=2 后 4/8/16 通过** | 每 2 tick 一个物理子传输，每子传输独立 `BeforeSpike→DMA→AfterSpike`，输出按 port 合并 | 窗口 4 `1.899/1.917`；8 `1.874/1.876`；16 `1.888/1.893`（2 repeats） | `_Users_user_..._M1_WINDOW_MERGE_RESULT.md:21-29` |
| 2026-08-25 | **5 次重复统计（R5）** | `repeats=5`，窗口 4/8/16 × `dp_uncached/dp_cached` | 见 §4.1 全表；window16 uncached `1.92018` 最高 | `_Users_user_..._M1_WINDOW_MERGE_R5_STATS.csv:4-33` |
| 2026-08-27 | **persistent-workers 负优化** | 双常驻线程并行 RX completion | uncached `1.919809 → 1.880639`（-2.0403%）；cached `1.906847 → 1.889042`（-0.9338%）→ **拒绝** | `full_Release-...-session-61d2aee0-....md:34,58` |
| 2026-08-27 | **single-helper 负优化** | 主线程做第 1 个 RX、单 helper 做第 2 个 | 合并 10 repeats：uncached `1.9299 → 1.8800`（-2.59%）；cached `1.9212 → 1.9027`（-0.96%）→ **拒绝，方向放弃** | `full_Release-darwin-spatial-multitasking-lab__session-fd914cef-....md:934,960` |
| 2026-08-28 | **窗口 2/4/8 的 json vs compact A/B** | 同会话 A-B-A-B，4 block × 5 repeats | window8 唯一可信：uncached `1.9076→1.9373`（+1.6%），cached `1.9052→1.9490`（+2.3%）；window4 `-6.8%/-7.4%`、window2 `+4.0%/+1.7%` 均判为噪声不可用 | `_Users_user_..._docs_2026-08-28_M1-stable-window-2-4-8-report.md:71-114` |
| 2026-08-28→29 | **驱动级多端口 batch：phase 0** | 恢复 `dma_proxy` 源码 + 交叉编译 + CRC/vermagic 门 | `oracle modules: 5`、`recovered target CRCs: 43`、`candidate imported symbols: 27`、`exact candidate CRC matches: 27/27`、`candidate-only symbols: 0`、`vermagic: 5.10.0-xilinx-v2021.1 SMP preempt mod_unload modversions ARMv7 p2v8`、`sha256: 6205227b…764b9` | `full_Release__session-96be583d-....md:36,42` |
| 2026-08-29 | **phase 0.5 冻结 + 策略定稿** | 把 phase 0 固化为可评审基线；标记 HZ / 设备树映射 / 模块签名策略为 blocker | 任务清单 + 6 阶段 exit criteria | `_Users_user_..._2026-08-29_driver-batch-strategy.md:17-24,188-190` |
| 2026-08-31 | **0.5 执行 + 用户 READ/state 质疑** | 用户审批策略改 `never`，但仍要求先出中文清单再改码；随后提出 READ/state 证据不足 | 见 §7.8 | `users_Release__session-96be583d-....txt:8,126`；`users_Release__session-3b99986b-....txt:397` |

---

## 4. 全部关键数据

### 4.1 R5 五次重复统计（window 4/8/16 × dp_uncached/dp_cached）

来源：`_Users_user_..._M1_WINDOW_MERGE_R5_STATS.csv:4-33`（原值，未四舍五入）。

**吞吐加速比（aggregate throughput speedup over serial singles）**

| window | mode | mean | variance | min | max |
|---:|---|---:|---:|---:|---:|
| 4 | dp_uncached | 1.827690 | 0.000560 | 1.808538 | 1.867851 |
| 4 | dp_cached | 1.813134 | 0.006009 | 1.703099 | 1.915067 |
| 8 | dp_uncached | 1.870340 | 0.003040 | 1.782668 | 1.924712 |
| 8 | dp_cached | 1.911412 | 0.002230 | 1.870815 | 1.986499 |
| 16 | dp_uncached | **1.920180** | 0.000352 | 1.894495 | 1.936447 |
| 16 | dp_cached | 1.907018 | 0.000716 | 1.861392 | 1.926761 |

**请求延迟加速比**

| window | mode | mean | variance | min | max |
|---:|---|---:|---:|---:|---:|
| 4 | dp_uncached | 1.858197 | 0.002104 | 1.820446 | 1.926670 |
| 4 | dp_cached | 1.840129 | 0.010308 | 1.705667 | 1.977726 |
| 8 | dp_uncached | 1.880920 | 0.003131 | 1.794638 | 1.941757 |
| 8 | dp_cached | 1.917946 | 0.001847 | 1.879035 | 1.984563 |
| 16 | dp_uncached | 1.931898 | 0.000207 | 1.914084 | 1.949364 |
| 16 | dp_cached | 1.921322 | 0.000348 | 1.888699 | 1.932732 |

**task/s 与基线两侧（同表）**

| window | mode | dp_task_per_s mean (var / min~max) | serial_task_per_s mean (var / min~max) | dp_elapsed_ms mean (var / min~max) |
|---:|---|---:|---:|---:|
| 4 | dp_uncached | 270.374187 (200.922555 / 255.373~289.278) | 147.988467 (76.444078 / 136.720~158.195) | 200.160921 (109.055435 / 186.671~211.455) |
| 4 | dp_cached | 267.802206 (36.282823 / 261.230~274.670) | 147.988467 (同上) | 201.723224 (20.703041 / 196.600~206.714) |
| 8 | dp_uncached | 166.823537 (16.045659 / 160.207~170.244) | 89.206958 (0.477135 / 88.452~89.869) | 167.921168 (16.979946 / 164.470~174.774) |
| 8 | dp_cached | 170.487735 (9.373109 / 168.034~175.709) | 89.206958 (同上) | 164.276288 (8.386021 / 159.354~166.633) |
| 16 | dp_uncached | 92.957641 (6.740247 / 88.598~95.558) | 48.405413 (0.961142 / 46.766~49.347) | 150.702797 (18.687861 / 146.508~158.017) |
| 16 | dp_cached | 92.303541 (3.698536 / 89.130~93.738) | 48.405413 (同上) | 151.727220 (10.393672 / 149.352~157.073) |

> 观察：`dp_task_per_s` 随窗口增大而**单调下降**（270→167→93），因为窗口越大每 run 的请求数越少（`105/4≈27` → `105/8≈14` → `105/16≈7`），固定摊薄效应反转；`serial_task_per_s` 同步下降（148→89→48），两者比值即 speedup，这才是跨窗口可比量。

**window16 的两个常被引用的数**：`1.920`（uncached 吞吐，`CSV:24`）与 `1.907`（cached 吞吐，`CSV:29`）；延迟侧为 `1.931898` / `1.921322`。
用户口述的"1.92 左右"对应 uncached 吞吐均值；文档旧值"1.89"来自 2-repeat 单次 run 的 `M1_WINDOW_MERGE_RESULT.md:28-29`（`1.888 / 1.899`）。

### 4.2 window 8 的 json vs compact A/B（唯一判定可信的窗口）

来源：`_Users_user_..._docs_2026-08-28_M1-stable-window-2-4-8-report.md:71-78`；原始汇总 `full_Release__session-5cfbc059-....md:2077`。

| 指标 | json（同会话控制组） | compact（新优化） | delta |
|---|---:|---:|---:|
| uncached mean±std [min~max] | 1.9076 ± 0.0274 [1.8658~1.9621] | **1.9373 ± 0.0365** [1.8770~2.0152] | **+0.0297（+1.6%）** |
| cached mean±std [min~max] | 1.9052 ± 0.0237 [1.8707~1.9561] | **1.9490 ± 0.0275** [1.9081~2.0028] | **+0.0439（+2.3%）** |

逐 block（`full_Release__session-5cfbc059-....md:2083`）：

| block | 模式 | uncached mean±std | cached mean±std |
|---:|---|---:|---:|
| b1 | json | 1.9096±0.0315 | 1.8924±0.0157 |
| b2 | compact | 1.9674±0.0250 | 1.9730±0.0166 |
| b3 | json | 1.9056±0.0224 | 1.9180±0.0234 |
| b4 | compact | 1.9073±0.0154 | 1.9251±0.0094 |

> 注意 b4 的 compact uncached 只有 `1.9073`，低于 b2 的 `1.9674`——这正是"顺序漂移"在同一窗口内部也会出现的直接证据，因此判定依赖 4 块合并而非单块。

### 4.3 window 2 / 4 为何不可信

| window | json uncached | compact uncached | json cached | compact cached | 判定 |
|---:|---:|---:|---:|---:|---|
| 2 | 1.7949±0.1794 [1.5171~2.0741] | 1.8661±0.1595 [1.5104~2.0101] | 1.8392±0.1977 [1.5049~2.0701] | 1.8700±0.1507 [1.5450~2.0943] | **不可信** |
| 4 | 1.9386±0.0910 [1.7524~2.0949] | 1.8067±0.0636 [1.6813~1.9092] | 1.9664±0.0739 [1.8961~2.1114] | 1.8205±0.0890 [1.6784~1.9741] | **不可信** |
| 8 | 1.9076±0.0274 [1.8658~1.9621] | 1.9373±0.0365 [1.8770~2.0152] | 1.9052±0.0237 [1.8707~1.9561] | 1.9490±0.0275 [1.9081~2.0028] | **可信** |

三条判废理由（原文 `_..._2026-08-28_..._report.md:88-96,106-114`）：

1. **请求数太少**：window2 `105/2 ≈ 53` 请求、window4 `105/4 ≈ 27` 请求 → 每 run 噪声大，std 达 `±0.18` / `±0.09`，而 window8 仅 `±0.027`。
2. **板温/负载顺序漂移**：4 block 串行 `json(b1)→compact(b2)→json(b3)→compact(b4)`；b1/b3 落在板温较低的前半段，b2/b4 落在后半段 → window4 的 json 偏高、compact 偏低是时间顺序，不是优化效果（`-6.8%/-7.4%` 不代表回退）。
3. **speedup>2 的异常**：window2 出现 `2.074`、`2.094`，window4 出现 `2.0949`、`2.1114`。`> 2x` 在物理上不可能（理想上限就是 2x），说明该 run 的**串行基线被拖慢**，比值被放大 —— 这是基线侧噪声污染分子的典型信号，直接判该窗数据不可用。

> 补充：window4 的 b1 (1.9870) 与 b3 (1.8903) 同为一个模式却相差 5%，"说明小窗口下单次 5 重复不足以稳定测量"（`:95-96`）。

### 4.4 persistent-workers：1.9198 → 1.8806 的拒绝过程

来源：`full_Release-...-session-61d2aee0-....md:34,58,64,70`；报告 `docs/2026-08-27_M1-parallel-completion-H3-report.md`。

| 指标 | 参考（sequential） | 候选（persistent-workers） | 变化 |
|---|---:|---:|---:|
| 串行基线 ms/次 | 289.320613 | 288.578113 | **-0.2566%** |
| 未缓存双任务 ms/次 | 150.702797 | 153.446832 | +1.8208% |
| **未缓存 aggregate speedup** | **1.919809x** | **1.880639x** | **-2.0403% → 拒绝** |
| 未缓存 task/s | 92.898077 | 91.236814 | -1.7883% |
| 缓存双任务 ms/次 | 151.727220 | 152.764299 | +0.6835% |
| **缓存 aggregate speedup** | **1.906847x** | **1.889042x** | **-0.9338% → 拒绝** |
| 缓存 task/s | 92.270853 | 91.644449 | -0.6789% |

**为什么基线没漂**：串行基线 `-0.2566%` 属于"两次真板采集间的小幅漂移，不是 baseline 公式变化"。
**为什么负提升**（`:58`）："两个 DMA 在 TX start 后已经同时工作。顺序路径第一次 `FINISH_TRANSFER` 等待约 `974.7 us`，第二次只剩约 `27.1 us`；因此可回收的不是两个约 1 ms 等待之和，而只是第二次等待和后处理尾部。"
**统计边界的自我披露**（报告原文）："参考组和候选组来自不同日期，且候选二进制同时包含常驻 RX worker、切片路径的重复缓冲区消除、split 配置快照三项改动。因此这是**工作负载公平的组合候选比较**，不是同一进程内随机化 A-B-B-A 的单变量因果实验。"
**回归测试固化**：`tests/test_archived_results.py::test_persistent_rx_completion_candidate_is_rejected` 断言 `accept_parallel_completion_optimization == False`、`1.9198091739202303`、`1.8806391056675575`（`full_Release-...-session-61d2aee0-....md:82`）。

### 4.5 single-helper：第二次负提升

来源：`full_Release-darwin-spatial-multitasking-lab__session-fd914cef-....md:934,960`。

| Block | 模式 | dp_uncached speedup | dp_cached speedup | uncached mean ms | cached mean ms |
|---:|---|---:|---:|---:|---:|
| 1 | sequential | 1.9471 | 1.9403 | 21.232 | 21.324 |
| 2 | single-helper | 1.8824 | 1.9011 | 21.485 | 21.343 |
| 3 | sequential | 1.9126 | 1.9020 | 21.151 | 21.191 |
| 4 | single-helper | 1.8775 | 1.9044 | 21.705 | 21.419 |

合并（两块 sequential vs 两块 single-helper，各 10 repeats）：

| 指标 | sequential | single-helper | delta | delta% |
|---|---:|---:|---:|---:|
| dp_uncached speedup | 1.9299 | 1.8800 | -0.0499 | **-2.59%** |
| dp_uncached mean ms | 21.192 | 21.595 | +0.404 | +1.90% |
| dp_cached speedup | 1.9212 | 1.9027 | -0.0185 | **-0.96%** |
| dp_cached mean ms | 21.258 | 21.381 | +0.123 | +0.58% |

**理论上限核算**（`:960`）：可回收尾部 `≈27 us`，请求延迟 `21.2~21.7 ms`，理论上限占比 `≈0.13%`；实测额外开销 `123~404 us` **显著大于**理论上限 → "即使只补偿一次进程/线程通信，也无法回本"。

---

## 5. 失败与负优化清单

| # | 假设 | 做法 | 结果数字 | 结论 | 学到的东西 |
|---|---|---|---|---|---|
| F1 | 纯空间并行（两个独立 task 各自 SPK）能突破 2x | 双 97-core 副本独立 DMA2/DMA3；4 个 H2 窗口 × (1 warmup + 6 samples) | 串行 `54.370 ms / 36.785 samples/s`；DP `53.936 ms / 37.081 samples/s`；`1.008x`，配对延迟 95% CI `[-0.659, 1.527]` 跨 0 | correctness PASS，**不能签发吞吐提升** | 全局 tick owner 使物理 SPK 强制保序；应用层并发排队 ≠ 硬件并行（`_..._MULTITASK_PARALLELISM.md:31`） |
| F2 | Node 侧合并两个无关 task 的 SPK 为一个物理 round 能拿到公平 2x | `ParallelSpike` + 5 条准入条件；Mock 单测 `spike_batch_merges_aligned_disjoint_ports_into_one_parallel_round` 通过后上真板 | `actual=[[1025]×8]` vs `golden=[[] ,[1025]...]`；首个物理 tick 由空变非空 | **真板失败**，`ParallelSpike` 不得作为 2x 签收，`max_parallel_batch=1` 安全边界保留 | Mock 通过 ≠ 硬件时序正确；多端口 SPK 的输出 tick 会丢失/偏移（`full_...3b99986b.md:2904`） |
| F3 | 并行 SPK 前插一个 leading empty tick 可抵消偏移 | 并行前多发一个空 tick，reply 中剥离 | 仍失败，"输出仍整体前移一位" | **二次失败，方向关闭** | 偏移不是"缺一个 lead-in"，而是物理 tick 推进与输出 marker 的语义绑定问题（`:3079`） |
| F4 | 大 TickDomain 窗口可一次性写入 DMA | `chunk_ticks = 3 / 4 / 5` 直接单次传输 | `error_code=7: DMA TX on port 2 timed out`；`hardware recovery required after DMA Spike { ticks: 4 }` | 硬件/驱动传输边界，非协议错误 | 单次 DMA 有长度上限；且**单任务路径与同步双任务路径都要拆**——首版只改了 `execute_synchronized_spike`，`run_spike` 未改导致单任务模式仍 timeout（`users_...3b99986b.txt:308`） |
| F5 | 用户态线程化可吃掉双 DMA RX 尾部的串行等待 | `persistent-workers`：两常驻线程并行 RX completion | uncached `1.919809→1.880639`；cached `1.906847→1.889042` | **拒绝**，默认仍 `sequential` | 两个 DMA 本来就在硬件中同时推进；可回收量只有第 2 次 `FINISH` 的 ~27 us 尾部，而线程消息/唤醒/调度 > 27 us |
| F6 | 减少到"一次通信"就能回本（主线程 + 1 helper） | `single-helper`：主线程做第 1 个 RX，单 worker 做第 2 个 | uncached `1.9299→1.8800`（-2.59%）；cached `1.9212→1.9027`（-0.96%） | **拒绝并放弃该方向** | 理论上限 0.13% vs 实测开销 0.58~1.90% → "用户态线程化两次证明唤醒开销大于可回收的 20~30us 尾部" |
| F7 | window 2/4 上的 compact RPC 可判定 | 同会话 json/compact A-B-A-B，各 10 repeats | window4 `-6.8%/-7.4%`；window2 `+4.0%/+1.7%`；std 达 `±0.09~±0.18`，出现 `speedup>2` | **数据不足以判定**，不得解读为回退 | 小窗口请求数 `105/2≈53`、`105/4≈27`，基线噪声会放大成假 delta；需更多 repeats + 随机/镜像交错（`:138-141`） |
| F8 | `5.946x` 可作为空分并行成绩 | 成员感知 bulk 窗口硬门 | `speedup=5.946315330081082`，`largest_window=7.7813133643713215` | **口径错误，被用户当场否掉** | 这是**时间窗口批处理**（1 SPK + 1 READ 取代 N SPK + N READ），不是空间并行；纯空间基线仍是 `1.008x`（`_..._MULTITASK_PARALLELISM.md:31,33`） |

---

## 6. 测量方法论

### 6.1 为什么必须同会话 A/B 交替（板温/负载漂移）

- 跨日/跨进程比较会引入不可控漂移：`_..._2026-08-28_..._report.md:91-93` 明确指出 4 个 block 串行执行时，"b1/b3（json）落在板温较低的前半段，b2/b4（compact）落在后半段"，导致 window4 的 `-6.8%` 是**顺序伪影**。
- 唯一可信的 window8 A/B 恰好是块间差异被 4 块平均化后的结果。
- 同一模式内部也会漂移：window8 的 compact b2 uncached `1.9674` vs b4 `1.9073`（`full_...5cfbc059.md:2083`）。
- 官方"六块对称矩阵"是同一思想的更强版本：`--sequence full_trace cluster_trace_only no_trace no_trace cluster_trace_only full_trace`（A-B-C-C-B-A），"用于抵消首块/末块的进程与板状态漂移"，且"真正的生产加速比只读取两个 `no_trace` 块"（`full_...3b99986b.md:3105`）。
- persistent-workers 那轮**做不到**同会话，报告自己写明"来自不同日期……不是同一进程内随机化 A-B-B-A 的单变量因果实验"——这是它结论范围被限定的原因，也是后续 single-helper 改为同会话 A/B/A/B 的动因（`full_...fd914cef.md:934`）。

### 6.2 为什么小窗口噪声大

| window | 每 run wire requests | 观测 std（A/B 合并） | 可用性 |
|---:|---:|---:|---|
| 2 | `105/2 ≈ 53` | ±0.1595 ~ ±0.1977 | 不可用 |
| 4 | `105/4 ≈ 27` | ±0.0636 ~ ±0.0910 | 不可用 |
| 8 | `105/8 ≈ 14` | ±0.0237 ~ ±0.0365 | **可用** |
| 16 | `105/16 ≈ 7` | ±0.000352（variance，R5） | 可用（R5 口径） |

机制：请求数越少，**分母（串行基线）的抖动越难被平均掉**；同时单次请求成本越高（`dp_task_per_s` window4 `270` → window16 `93`），单次抖动占总量的比例上升。注意 window16 的 R5 variance 最小（`0.000352`）而 window8 的 std 约 `0.027`——两者不是同一批采集（R5 = 每窗口单会话 5 repeats；A/B = 4 块 × 5 repeats），不可直接比方差。

### 6.3 为什么个别 run 的 speedup 会 > 2

理想上限是 2x（两个任务并行，时间最多减半）。出现 `2.074 / 2.094 / 2.0949 / 2.1114` 只可能是：
- **基线被拖慢**：该 run 的 `single_top`/`single_bottom` 撞上板温高/外部负载，`T_serial` 虚大；
- **分子被偶然加速**：短窗口下控制面开销摊薄效应反转，某次 run 恰好少了重试/唤醒。
报告的原话把它当作**判废信号**而非成绩："个别 run 出现 `speedup > 2.0`（如 2.074、2.094），说明短窗口下串行基线被拖慢，放大并扭曲了 speedup"（`_..._2026-08-28_..._report.md:111-112`）。
面试可直接讲：**`>2x` 是噪声指纹，不是更强的优化**——真提升不会越过物理上限。

### 6.4 uncached 与 cached 的区别

- `cached` 走 `rust_task_infer_many` 的 `control_cache: true` 参数（`full_...3b99986b.md:3829`：`"args": {"task_ids": ..., "control_cache": control_cache}`；`MODES = ("single_top","single_bottom","dp_uncached","dp_cached")`，`control_cache=mode == "dp_cached"`（`full_...5cfbc059.md:308`）。
- 语义：复用 Host 侧已解析好的控制计划（task→port 绑定、enable/disable flit、tick_length），省掉每轮的 JSON 解析与 plan 重建；`compact` RPC 把 `task_ticks` 与输出改成二进制 body，进一步降低编解码（`_..._2026-08-28_..._report.md:21-26`）。
- 实测收益很小：window8 cached 比 uncached 高 `1.911 vs 1.870`（R5），但 window4/16 几乎持平甚至 uncached 略高 → 报告结论："在当前'任务已常驻、已经 warm'的配置下，控制面缓存带来的额外收益有限，主要收益来自窗口合并本身"（`_..._DETAILED_REPORT_ZH.md:235-238`）。
- 注意 `dp_cached` 的 `speedup_over_uncached` 是用**延迟**算的：`uncached_ms / cached_ms`（`full_...5cfbc059.md:314`），不是吞吐比。

### 6.5 keep_enabled 与 control_cache 的语义边界

两者是**不同层**的东西，容易混：

| 机制 | 层 | 语义 | 证据 |
|---|---|---|---|
| `control_cache` | Host/Cluster RPC 参数 | 复用控制面**计划**（plan / flit / 端口绑定），不重复编解码 | `DataParallelInferenceClient.infer(..., control_cache=)` |
| `experimental_keep_enabled` | Node 运行时 | 跨 epoch **保持任务使能**，用 `EnabledTaskLease` 记录 `reuse`/`acquire`，避免每轮 Disable→Enable | `full_...3b99986b.md:3534`：`self.trace_keep_enabled(if reuse_enabled { "reuse" } else { "acquire" })`；`synchronized_task_lease()` / `single_task_lease()` 在 `full_...5cfbc059.md:622` |

`keep_enabled` 的账本逻辑：`prepare_enabled_task_lease` 用 `same_execution_group` 判断能否复用；不能复用则先 `release_enabled_task_lease`；非 SPK 命令批必须强制释放（`full_...3b99986b.md:3827`：`release_enabled_task_lease("non-SPK command batch", ...)`）。这也是为什么"每块结束必须回到 `0 task / 0 core`"是硬门——lease 没释放会污染下一个 block 的基线。

### 6.6 no-trace 的意义

- trace 会串行化并在请求路径上做 mutex 保护的写盘：`"Cluster and Node JSONL tracing serialize each event and perform a mutex-protected write on the request path. Node RX breakdown is enabled only with Node trace in the full-trace condition."`（`full_...5cfbc059.md:422`）。
- 所以 trace 条件是**观测者效应对照**，不是生产配置：`"Production inference leaves DARWIN_TRACE, DARWIN_TRACE_JSONL, and DARWIN_NODE_RS_RX_BREAKDOWN unset."`（同上）。
- 归档矩阵用 `full_trace → cluster_only → no_trace → no_trace → cluster_only → full_trace`，用两端对称块量化 observer effect，只用中间两个 `no_trace` 块签生产加速比。
- 在 R5 与 A/B 中一律 `no_trace`，所以 `1.65x~1.92x` 全部是"纯运行性能"，不含追踪开销。

### 6.7 正确性门为什么不止 raster

`all_exact` 由三项构成（`_..._DETAILED_REPORT_ZH.md:64-68`）：`raster_sha256` 一致、`counts == expected_counts`、`prediction == expected_predictions`；且每个 block 的 4 个 mode 各自 `checks` 计数固定（`dp_*: checks=10`、`single_*: checks=5`，见 `full_...3b99986b.md:1919`）。

---

## 7. 被用户纠正 / 质疑过的点（完整清单）

### C1 「你是否遵循了空分并行测试时候的变量控制」
- **原话**（`users_...3b99986b.txt:213`）："注意工作的限制，在相同窗口大小下共驻两个任务的时间应该最大为两个任务依次进行的时间的两倍？你是否遵循了空分并行测试时候的变量控制"
- **当时状态**：团队刚用 TickDomain bulk 拿到 `5.946x` 并把它当作空分并行 2x 的成绩。
- **处理/最终修正**：
  1. 文档新增"公平空分并行 2x 尚未签收"小节，明确 `5.946x` 是时间批处理（`_..._MULTITASK_PARALLELISM.md:26-34`）。
  2. 代码新增 `ParallelSpike` 路径并写死 5 条准入条件，保证两个 task 保持独立物理身份、tick/parity/count 一致、端口两两不相交（同文件 `:9-20`）。
  3. README 插入澄清段（`full_...3b99986b.md:2387`）："上述 `5.946x` 是 TickDomain 时间窗口批处理结果，不是纯空分并行签收值。公平空分并行测试的当前真板基线为 `1.008x`。"

### C2 「为什么会出现 3、5 这种窗口」
- **原话**（`users_...3b99986b.txt:241`）："为什么会出现 3，5这种窗口的模式？窗口不应该是 2的幂次吗，我说的窗口指的是虚拟 tick 时间窗口也就是曾经说的 tickdomain 时间批处理"
- **当时状态**：`M1_WINDOW_MERGE_RESULT.md` 的"边界"写的是"`chunk_ticks=3/4/5` 在当前 N-CARS 58-core 模型上触发 DMA TX timeout；因此当前安全窗口为 `chunk_ticks=2`"（`full_...3b99986b.md:3410` 的写入版本），即把 3/5 当成"可用性边界"而非"非法配置"。
- **最终修正**（三步）：
  1. 文档改为"3、5 这类非 2 的幂窗口不是有效配置，不进入正式结果"（`full_...3b99986b.md:4375`）。
  2. runner 加硬校验：`if args.chunk_ticks & (args.chunk_ticks - 1) != 0: parser.error("chunk-ticks must be a power of two (virtual TickDomain bulk window)")`（`full_...5cfbc059.md:308`，对应 `probe_ncars_data_parallel.py:128`）。
  3. runner 侧也校验（`full_...fd914cef.md:821`，`run_ncars_dp_trace_matrix.py:125-126`）。
  4. 提交 `328717e fix: enforce power-of-two TickDomain bulk windows`（`full_...3b99986b.md:4550` 附近 git log）。
- **注**：3/5 之所以"出现"，是因为早期 explorer 把它们当普通整型试过；4 后来靠 split 救回来，3/5 从设计上就不存在合法语义（TickDomain 原子 bulk 窗口按 2 的幂切分 epoch）。

### C3 「tickdomain 窗口大小为什么会影响 DMA」
- **原话**（`users_...3b99986b.txt:245`）："为什么这种tickdomain窗口大小会对dma产生影响，在真机上测试并说明这种影响能否修改"
- **回答与修正**：定位为**硬件/驱动传输边界**，不是 Rust 轮询超时——`error_code=7` 且 `status=2` 才映射为 `DMA TX on port X timed out`（`users_...3b99986b.txt:276`）。
- **可修改**：引入 `DARWIN_NODE_RS_SYNC_SPLIT_TICKS=2`，把大虚拟窗口拆成多个 2-tick 物理 DMA 子传输，每个子传输独立 `BeforeSpike→DMA→AfterSpike`，输出按 port 合并后由 NodeReply 统一追加终止符（`_..._M1_WINDOW_MERGE_RESULT.md:37-40`）。拆分后 4/8/16 全部 PASS。

### C4 「window16 我测的是 1.92 为什么你写 1.89」
- **原话两连**（`users_Release__session-5cfbc059-....txt:40,44`）：
  - "window16我测的结果是1.9左右，为什么你这里使用的是 1.89？"
  - "window16我测的结果是1.92左右，为什么你这里使用的是 1.89？"
- **根因**：文档里的 `1.89` 来自 **2 repeats 单次 run**（`M1_WINDOW_MERGE_RESULT.md:28-29`：`16 dp_uncached 1.888x / dp_cached 1.899x`），而用户手里是 **R5 五次平均** 的 `1.92018`。
- **最终修正**：改为以 5-run 统计为准（CSV + 详细报告），文档统一写"窗口 16 uncached 平均约 **1.92x**"（`_..._DETAILED_REPORT_ZH.md:205,265`），并在图表说明里标注"具体数字以 CSV 为准"。

### C5 「你是否采用了多次测试求平均」
- **原话**（`users_Release__session-5cfbc059-....txt:48`）："你是否采用了多次测试求平均的方法？将你现在的数据和我在原始项目周 16x 窗口测试的数据进行比较"
- **处理**：确认为**没有**（当时是 2 repeats 的单值），随即执行 `--repeats 5` 并对 4/8/16 做 mean/variance/min/max 统计，产出 CSV。
- **用户后续指令固化方法**（`users_...3b99986b.txt:353,357`）：
  - "执行 5次测试 取出平均值给出结果"
  - "执行 5次4/8/16测试 取出平均值、方差和最大最小值，以csv表格的方式给出结果"
- **产物**：`docs/M1_WINDOW_MERGE_R5_STATS.csv`（CSV 首列即 `window,mode,metric,mean,variance,min,max`）。

### C6 「uncached 和 cached 有什么区别」
- **原话**（`users_...3b99986b.txt:365` / `full_...3b99986b.md:4550`）。
- **处理**：解释为 RPC 侧 `control_cache` 与 Node 侧 `experimental_keep_enabled` 两层机制，并给出实测差异（window8 cached 略高、window4/16 持平）→ 结论"控制面缓存收益有限，主收益来自窗口合并"（`_..._DETAILED_REPORT_ZH.md:235-238`）。资料未覆盖更细的分阶段拆解（如 control_cache 单独消融）。

### C7 「5.946x 不是空分并行」
- **原话锚点**：会话压缩摘要（`users_...3b99986b.txt:262`）：
  > "with corrected fair variable control after user pointed out 5.946x bulk is not spatial parallel."
- **处理**：见 C1。最终在 `_..._MULTITASK_PARALLELISM.md:30-31` 与 README 中并存两个数字且**明确各自语义**：
  > "公平纯空间并行为 `1.008x`，correctness 通过、吞吐无提升；TickDomain bulk 为 `5.946x`，但它是时间窗口批处理，不是空分并行。"

### C8 「READ/state 隔离证据不足」
- **原话**（`users_...3b99986b.txt:397`）：
  > "READ/state 隔离｜证据不足 ｜summarize_output() 已返回 read_values/read_records，但窗口 runner 后续只累计 raster，没有把 READ 结果纳入 correctness；也没有任务状态快照或独立 continuation 验证 这是对你的代码的质疑……你需要根据你的实验数据来说明你是否真正隔离了READ和state？"
- **核查结果（据 transcript 里的实际代码）**：质疑**部分成立**：
  - `summarize_output()` 确实返回 `read_values` 与 `read_records`，且 `read_values` 参与 `semantic_sha256`（`full_...3b99986b.md:5026,5038`：`semantic_sha256(raw_output_ticks, read_values)`）。
  - `prediction` 在 `read_values` 非空时由 `first_argmax(read_values)` 得出，否则退化到 `first_argmax(output_counts)`（同处）→ READ 通过 prediction **间接**进门禁。
  - `matches_reference()` 只有在 `profile.expected_read_values is not None` 时才比对 read_values；而 N-CARS 的 `load_dvs_profiles()` 把 `expected_read_values` 置 `None`（`full_...3b99986b.md:5049` 段代码）→ **N-CARS 没有独立的 READ 期望向量比对**，也没有 continuation/state 快照。
- **最终修正**：资料在此处截断。该轮为会话末轮，transcript 记录到代码检索（`grep read_values|read_records|summarize_output|raster_summary`、读 `inputs.npz` keys、`sed -n '100,230p' runners/hil_m1_real_workload_sync.py`）后结束，**未见最终结论落盘**。
- **面试口径建议**：承认这是真实缺口，正确补法是 (a) 为 N-CARS 生成 `expected_read_values` 参考向量并纳入 `all_exact`；(b) 增加 `task_state` 快照 + 一次 continuation 重放（同输入、同 registry、不 reset）验证 state 未被前一任务污染。

### C9 「single-helper 是否只是补偿一次通信消耗」
- **原话**（`users_Release-darwin-spatial-multitasking-lab__session-fd914cef-....txt:12`）：
  > "评估 single-helper 启动的效果是否有可能是补偿一次process 通信的消耗？如果不能可以暂时放弃这个想法"
- **处理**：做了理论上限 vs 实测开销的核算（`full_...fd914cef.md:960`）：可回收 `≈27 us`（占总延迟 `≈0.13%`），实测增加 `123~404 us`（`+0.58%~+1.90%`）→ 结论"即使只补偿一次进程/线程通信，也无法回本"，**方向放弃**，并把结论写回日志（用户指令 `users_...fd914cef.txt:15`："将结论写回日志"）。

### C10 「预测这个行为能提升多少」
- **原话**（`users_Release__session-5cfbc059-....txt:20`）："先根据我们的检测，预测这个行为能够提升多少性能，预计 speedup 能到多少"
- **处理**：用户要求在动手前给出**先验预测**，事后与实测对账。资料未覆盖该预测的具体数值原文（预测段落未在 `files/` 中还原），但后续实测为 window8 `+1.6%/+2.3%`。**资料未覆盖预测值**。

---

## 8. 驱动级多端口 batch：动机与阶段划分

### 8.1 为什么用户态绕不过去

两条硬约束，均有原文：

1. **阻塞式 ioctl 无法并行等待**
   > "驱动级多端口 batch completion / batch start：需要修改 `dma_proxy*` 内核驱动，增加一次 syscall 等待多个端口完成；**当前用户态无法绕过 blocking `FINISH_TRANSFER` ioctl**。"
   （`full_Release-darwin-spatial-multitasking-lab__session-fd914cef-....md:934`，`2026-08-27_M1-single-helper-H3-report.md` §"没有优化的部分与困难"）
2. **2 核 ARM 上线程化已经两次被证伪**
   > "**reply/merge 纯 CPU 并行**：2 核 ARM 上线程唤醒/通信开销已经两次证明大于可回收的几十微秒尾部。"
   （同处）
   量化依据：第 2 次 `FINISH_TRANSFER` 只剩 `≈27 us`（`full_Release-...-session-61d2aee0-....md:58`），而 `persistent-workers` / `single-helper` 两轮的实测额外开销为 `123~404 us`（`full_...fd914cef.md:960`）。

外加上层约束：`BeforeSpike`/`AfterSpike` 全局同步写共享 tick/phase 状态，**不能并行写**，必须保持单 owner 串行（同处）；Host 侧输出处理若要并行需改 ZMQ REQ/REP 协议，风险高于收益。

> 因此唯一剩下可动的是"**一次 syscall 同时 arm/start 多个端口、一次等 group completion**"，这必须进内核。

### 8.2 阶段划分

来源：`_Users_user_..._2026-08-28_driver-batch-task-list.md`（原始清单）+ `_Users_user_..._2026-08-29_driver-batch-strategy.md`（具体化版）。

| 阶段 | 内容 | 退出条件 |
|---|---|---|
| **0** 前置调研 | 0.1 恢复 `dma_proxy*` 源码（含逆向）；0.2 板端内核构建环境；0.3 冻结现有 ABI | 有可编译源码 + `DRIVER_ABI.md` |
| **0.5** 冻结 phase 0 | 提交 `kernel/`、`DRIVER_ABI.md`、handoff 到 GitLab；固化复现命令；标记 blocker；写 evidence README | 新机器可按文档复现全部门禁（`strategy:17-24`） |
| **1** 多端口 ABI 设计 | `dma_proxy_multi.h`（`DMA_MULTI_MAX_PORTS 4`、`dma_multi_start`/`dma_multi_wait`、`DMA_MULTI_IOCTL_ARM_START`/`_WAIT`）；layout 断言；**只准用 43-symbol oracle 内符号**；group completion 设计 | ABI 冻结 + layout 测试过 + 无需 oracle 外符号 |
| **2** 驱动实现 | 新增 `/dev/dma_proxy_multi` 控制设备；旧 `/dev/dma_proxy_{rx,tx}` 行为不变；`ARM_START_MANY` 无半提交；`WAIT_MANY` 一次弱唤醒；错误 fence + `dmaengine_terminate_all` | 编译过 + CRC/vermagic 兼容 + 无半提交路径 |
| **3** Rust 接入 | `dma_batch.rs`；`linux_dma.rs` 新增 `DARWIN_NODE_RS_DRIVER_BATCH=0\|1`，默认关，`ENOENT/ENOTTY/EOPNOTSUPP` 自动回退 sequential；runner `--driver-batch` | 默认路径不变 + 可 A/B |
| **4** 离线/模拟 | `MockDma` batch 路径；错误注入（单端口启动失败、部分完成、超时）；与 sequential 输出等价 | 离线等价性通过 |
| **5** 真板 HIL | 可达性 → H3 checklist → `insmod`/`rmmod` → A/B（`sequential` vs `driver-batch`，window 8/16，no-trace，同会话交替，每模式 10+ repeats）→ 正确性/资源门 → 性能门 | 输出 exact + `0→116→0` + speedup 优于同会话 sequential |
| **6** 归档提交 | ABI 文档、HIL 报告、证据 SHA256SUMS、GitLab PR | 可审计复现 |

### 8.3 phase 0 的验证门（43 symbols / 27-27 CRC / vermagic）

原文 `_Users_user_..._docs` — 实际来自 `full_Release__session-96be583d-....md:36,42` 与
`kernel/research/driver-batch-phase0/evidence/build-verification.txt`：

```text
Build VM: Lima default / Ubuntu 24.04 arm64
Cross compiler: arm-linux-gnueabihf-gcc-9 9.5.0
Kernel tag: xlnx_rebase_v5.10_2021.1
Kernel commit: c830a552a6c34931352afd41415a2e02cca3310d
Config baseline: xilinx_zynq_defconfig
CONFIG_LOCALVERSION: -xilinx-v2021.1
CONFIG_STACKPROTECTOR_PER_TASK: y
CONFIG_GCC_PLUGIN_ARM_SSP_PER_TASK: y

CRC recovery:
  oracle modules: 5 (dma_proxy.ko, dma_proxy1.ko, dma_proxy3.ko, dma_proxy4.ko, axi-regs.ko)
  recovered target CRCs: 43
  candidate imported symbols: 27
  exact candidate CRC matches: 27/27
  candidate-only symbols: 0

sha256: 6205227bb650dd348d796ee7655f73e4f65157a5809423092952a74db08764b9
vermagic: 5.10.0-xilinx-v2021.1 SMP preempt mod_unload modversions ARMv7 p2v8
__versions size: 0x6c0
```

**这个门为什么难**（`docs/2026-08-29_driver-gate-handoff.md`，见 `full_...96be583d.md:36`）：
- `CONFIG_MODVERSIONS` 要求 `__versions` 里带**目标内核**的符号 CRC；普通 `modules_prepare` 树产出的 `__versions` 为空 → 不可加载。
- 第二个隐藏门：出货模块用 per-task stack protector，编译器/配置不对会引入 `__stack_chk_guard`，该符号**不在** oracle 里 → 必须 GCC 9 + `arm_ssp_per_task_plugin`。
- 因此 resolved gate = `correct Xilinx 5.10 tag + exact LOCALVERSION + GCC 9 ARM cross + ARM SSP per-task plugin + target-compatible Module.symvers CRCs + post-build CRC/vermagic verifier`。
- 反例记在案：通用 `xilinx_zynq_defconfig` 完整构建的已知 CRC 只有 **13/29** 匹配目标，"不能冒充板端配置"（`full_...5cfbc059.md:2227`）。

**ABI 硬事实**（`docs/DRIVER_ABI.md`，`full_...5cfbc059.md:2233,2239`）：mmap 固定 `0x400400`（data 4 MiB + `status@0x400000` + `length@0x400004`）；ioctl `FINISH=0x40046161`、`START=0x40046162`、`XFER=0x80046163`；逻辑端口 2/3 用 suffix 3/4 是既有板级布线，"不得在兼容层重编号"。

### 8.4 DRIVER_ABI 的 blocker

`_Users_user_..._2026-08-29_driver-batch-strategy.md:21`（任务 0.5.3）：

> 在 `docs/DRIVER_ABI.md` 中标记 **HZ、设备树映射、模块签名策略** 为 blocker

三项的含义与风险：
- **HZ**：驱动内 timeout/延迟若按 jiffies 换算，`HZ` 与目标内核不一致会直接改变超时语义（错杀掉合法大窗口）。
- **设备树映射**：新 control 设备如何挂到已有 channel（`dma_request_chan` 的 of 名字）未冻结；端口 2/3 的 suffix 3/4 布线不得重编号。
- **模块签名策略**：目标板是否强制 signed module 未确认——若强制，即使 CRC/vermagic 全绿也不能 `insmod`。

对应策略里还有一条硬约束：**不得在 oracle 之外引入新导出符号**，否则要先扩充 oracle（阶段 2.5：取目标板完整 `Module.symvers`，或补同内核 shipped `.ko` 到 `artifacts/original/` 后重跑 `build_lima.sh`）。

> **资料未覆盖**：phase 2 及以后的实际执行结果（是否已 `insmod`）。截至 transcript 末尾，官方口径仍是 "This is an offline compatibility pass. No board-side `insmod` or `rmmod` has been performed."（`full_...96be583d.md:36`）。

---

## 9. 面试官可能追问的实验设计问题 + 标准回答要点

**Q1 你怎么证明 1.9x 是真的，不是测量误差？**
三层：①每 run 逐 tick 三项 exact（raster SHA / counts / prediction）+ 资源 `0→116→0`，性能数字与正确性同源；②5 repeats 报 mean/variance/min/max，window16 variance `0.000352`、window8 `0.0022~0.0030`，std 远小于效应量（`1.9 vs 1.65` 差 15%）；③同会话 A/B 交替抵消漂移，window8 compact 相对同会话 json 的 `+1.6%/+2.3%` 是在**同一天同一会话**里测的。诚实边界：cached/uncached 差异（<1~2%）在我们的噪声内，不作为结论。

**Q2 为什么不是 2x？**
因为剩下的不是"并行度不够"，而是**不可并行的串行段**：全局 tick owner 使物理 SPK 保序；`BeforeSpike`/`AfterSpike` 写共享 tick/phase 状态必须单 owner；第 2 次 `FINISH_TRANSFER` 有 `≈27 us` 尾部无法用用户态线程吃掉（两次实验证伪）。2x 的差距可拆为：控制面/同步固定开销 + 驱动层串行 completion 尾部 + Host 侧双输出处理。

**Q3 如果窗口无限大是不是就 2x 了？**
不是。有天花板且已被实测打出来：窗口 4/8/16 的 speedup 分别是 `1.827 / 1.870 / 1.920`（R5），呈**饱和**趋势而非线性逼近 2。原因：(a) 每窗请求数变少（`105/16≈7`），固定开销占比反而上升；(b) DMA 单次传输有硬件长度上限（`chunk=3/4/5` 直接 `DMA TX timeout`），必须按 2-tick 拆分，拆分的 `BeforeSpike/AfterSpike` 又变成新的固定成本；(c) 全局 tick 语义不随窗口增大而消失。

**Q4 基线为什么不能直接用历史数字？**
因为串行基线两侧并不对称（`48.5003` vs `48.2787` task/s，差 0.46%），且板温/负载会漂。所以基线在**每个 block 内独立重测**（`2026-08-28` 报告 `:41`），跨日期只做对照不做拼接。persistent-workers 那轮正是因为跨日期，报告自己把结论限定为"组合候选比较"，不宣称单变量因果。

**Q5 `5.946x` 和 `1.008x` 到底哪个是你们的成绩？**
都不是"空分并行"的成绩，是两个不同实验：`1.008x` 是公平纯空间并行（两个独立 task 各自 SPK，全局 tick 保序 → 无提升，95% CI 跨 0）；`5.946x` 是 TickDomain 时间窗口批处理（N SPK+N READ → 1 SPK+1 READ，是协议合并收益）。**这正是用户当场纠正我们的地方**，之后文档里两个数字并存且各自标注语义。

**Q6 为什么 window 2 会出现 speedup > 2？**
物理上限就是 2x，`>2` 只能是噪声：`105/2≈53` 个请求，串行基线被单次抖动拖慢，比值被等比放大。我们把它当**判废信号**，不是成绩——window2/4 的 A/B 数据整体判为不可用。

**Q7 怎么保证"两个任务真的不同输入"？**
A 是 dense 输入、B 是 alternating 输入，且 runner 在默认严格模式下**拒绝**把神经等价类当 DP 证据（`fanout_input_b_dense_neuron_1.json` 会让 neuron 0/1 产生相同输出 → 被拒）。真实 N-CARS 用 slot 0（background）与 slot 3（car）两个不同样本，`distinct_input=True` 写入 report（`full_...3b99986b.md:3375`）。

**Q8 你们怎么防止"改了好几处、只归因给一处"？**
承认做不到单一归因时就明确写出来。persistent-workers 报告原文："候选二进制同时包含常驻 RX worker、切片路径的重复缓冲区消除、split 配置快照三项改动……不能把全部回退量精确分摊给其中某一行代码"。要单变量就得同会话 A-B-B-A + 单 diff，single-helper 那轮就是这么做的。

**Q9 为什么 window 8 能判定而 window 4 不能？**
噪声/信号比：window8 std `±0.027`，效应 `+0.030`（signal/noise ≈ 1.1）；window4 std `±0.064~±0.091`，而两种模式差 `-0.13`，且 block 顺序与板温完全共线（json 在前半段、compact 在后半段）→ 无法区分"模式效应"与"时间效应"。

**Q10 你们怎么知道是"板温/负载漂移"而不是别的？**
证据链：①同模式不同 block 内部就漂（window4 json b1 `1.9870` vs b3 `1.8903`，差 5%）；②漂移方向与 block 时间顺序一致（前高后低）；③换到 4 块合并后 window8 一致为正；④长期 drift 实验里同 shard 的 inference-only 时长稳定（`p50 1595.76 / p95 1632.27 / p99 1648.06 ms`），说明板本身不是随机抖，而是**慢变漂移**。这条也解释了为什么必须同会话 A/B。

**Q11 负优化是怎么处理成"资产"的？**
三条落地：①默认值不换（`sequential` 仍是生产默认，新路径默认关闭）；②把结论写成回归测试（`test_persistent_rx_completion_candidate_is_rejected` 断言 `accept_parallel_completion_optimization == False` 与两个具体数值）；③把"为什么不行"量化成可复用的判据（可回收 `≈27 us` vs 线程开销 `123~404 us`），并据此把下一步导向驱动层。

**Q12 驱动级 batch 为什么必须进内核？不能用户态绕？**
`FINISH_TRANSFER` 是 blocking ioctl，用户态无法"同时等两个完成"；用户态线程化两次实测为负（`-2.04%` / `-2.59%`）。所以唯一出路是一次 syscall 做 `ARM_START_MANY` + 一次 group completion `WAIT_MANY`，这只能在 `dma_proxy*` 里加。

**Q13 内核模块怎么保证能加载？**
`CONFIG_MODVERSIONS` 要求 `__versions` 带目标 CRC。我们从 5 个出货 `.ko` 恢复 43 个目标 CRC 作为 oracle，候选模块的 27 个 import **27/27 精确匹配**、0 个 oracle 外符号，vermagic 逐字节一致（`5.10.0-xilinx-v2021.1 SMP preempt mod_unload modversions ARMv7 p2v8`），SHA 固定为 `6205227b…764b9`，全部离线、未 `insmod`。

**Q14 你的正确性门有没有漏洞？**
有，且被用户指出过：READ 侧 `read_values` 只进了 `semantic_sha256`，N-CARS 的 `expected_read_values` 是 `None`，所以 READ 只通过 `prediction=argmax(read_values)` 间接进门禁；也没有 task state 快照与独立 continuation 验证。修法是给 N-CARS 造 READ 期望向量 + 加 state 快照与 continuation 重放。

**Q15 如果让你重做一遍，哪三件事最先改？**
①先写测量协议再写优化（窗口必须 2 的幂、每模式 ≥10 repeats、镜像/随机交错、`>2x` 自动判废）；②所有基线在 block 内重测且记录两侧不对称；③正确性门从一开始就包含 READ 期望向量与 state continuation。

**Q16 这套结论的可复现性靠什么？**
每 run 落盘 `report.json`（含 `samples`、`runs`、`summary`、`initial/resident/final_resources`、`correctness`）+ `node.log`/`cluster.log`/`runner.log` + `manifest.json`（含 node/cluster/probe 三者 sha256 与 git_head）+ `SHA256SUMS`；分析脚本必须从 `runs[*].samples` **重算** pooled throughput/延迟/speedup 并与 summary 对账，"不会只抄写 summary"（`full_Release-...-session-61d2aee0-....md:58`）。

---

## 附：本文引用的主要证据文件

| 文件 | 用途 |
|---|---|
| `files/_Users_user_..._docs_M1_WINDOW_MERGE_DETAILED_REPORT_ZH.md` | baseline 公式、配置、R5 汇总、局限 |
| `files/_Users_user_..._docs_M1_WINDOW_MERGE_RESULT.md` | 窗口口径、拆分实现要点、2-repeat 早期值（1.888/1.899） |
| `files/_Users_user_..._docs_M1_WINDOW_MERGE_R5_STATS.csv` | 5-run mean/variance/min/max 原始数据 |
| `files/_Users_user_..._docs_2026-08-28_M1-stable-window-2-4-8-report.md` | json vs compact A/B、小窗口判废理由 |
| `files/_Users_user_..._darwin-virt-incomplete_..._MULTITASK_PARALLELISM.md` | 1.008x / 5.946x 口径、ParallelSpike 准入条件 |
| `files/_Users_user_..._reports_phase-4-t6-9-long-drift-summary-20260819.md` | 1M epochs 正确性门与时长分布 |
| `files/_Users_user_..._docs_2026-08-28_driver-batch-task-list.md` | 驱动 batch 阶段 0–6 需求与 exit criteria |
| `files/_Users_user_..._docs_2026-08-29_driver-batch-strategy.md` | 0.5 冻结、ABI 设计、43-symbol 约束、blocker |
| `full_Release__session-3b99986b-....md` | 5.946x/1.008x 证据、fair HIL 失败、chunk=4/5 timeout、node 横幅 |
| `full_Release__session-5cfbc059-....md` | metadata/参数、A/B 逐 block 数、power-of-two 校验、driver phase 0 原文 |
| `full_Release-darwin-spatial-multitasking-lab__session-61d2aee0-....md` | persistent-workers 全表与 reference/candidate 原始 JSON |
| `full_Release-darwin-spatial-multitasking-lab__session-fd914cef-....md` | single-helper 报告、理论上限核算、runner 改动 |
| `full_Release__session-96be583d-....md` | phase 0 handoff、build-verification 原文、0.5 任务 |
