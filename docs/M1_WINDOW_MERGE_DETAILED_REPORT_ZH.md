# M1 N-CARS 空分并行优化详细报告（窗口合并 + DMA 拆分）

> 本文档用于详细说明实验的 **Baseline 是什么、我们优化了哪一部分、优化方法是什么、测试数据与图表**，并分析当前方法的局限与后续改进空间。
>
> 配套摘要版见根目录 `README.md`，统计数据见 `docs/M1_WINDOW_MERGE_R5_STATS.csv`。

---

## 1. 实验背景

我们在 M1 真板上做的是 **同构 SNN 双副本空分并行（Data Parallel, DP）** 验证：

- 两个结构相同、输入不同的 N-CARS SNN 任务同时驻留；
- 每个任务使用 58 个核；
- 两个任务分别放在 slot 0（top）和 slot 3（bottom）；
- 数据通路使用 DMA2 / DMA3；
- 输入为 N-CARS 数据集，100 个 data tick + 5 个 drain tick；
- 测试在 no-trace 模式下进行（关闭 Cluster/Node 侧 trace，测量纯运行性能）。

最终关心的指标是：**在同一个物理板卡上让两个任务并行推理时，相比“两个任务串行依次执行”，吞吐和延迟能提升多少。**

---

## 2. Baseline 是什么

### 2.1 对比基准：串行单任务（Serial Singles）

我们首先测量两个任务**串行**执行的性能，作为对比基准：

- `single_top`：只跑 top 任务，处理完整输入流；
- `single_bottom`：只跑 bottom 任务，处理完整输入流。

串行基准的“单次请求延迟”定义为：

```text
serial_pair_ms = single_top.request_latency.mean_ms + single_bottom.request_latency.mean_ms
```

串行基准的“聚合吞吐”定义为：

```text
serial_throughput = (single_top.task_requests + single_bottom.task_requests) * 1000
                    / (single_top.elapsed_ms + single_bottom.elapsed_ms)
```

也就是说，我们假设“没有空分并行时的替代方案”是：两个任务先后各自跑完整个输入流。

### 2.2 优化前 Baseline：chunk_ticks=1 的空分并行

在尚未做任何窗口优化之前，空分并行的实现是 **每个逻辑 tick 单独一次 SPK**：

- 每次请求只包含 1 个 tick；
- 两个任务通过 `rust_task_infer_many` 在同一轮内同步提交；
- 每轮之间都有完整的控制面、同步、使能等开销。

我们把这种 `chunk_ticks=1` 的空分并行作为**优化前 baseline**。

### 2.3 Baseline 的正确性

Baseline 正确性通过以下方式保证：

- 所有模式下都对每个任务逐 tick 比较输出 raster：
  - `raster_sha256` 一致；
  - `counts` 与 `expected_counts` 一致；
  - `prediction` 与 `expected_predictions` 一致；
- 只有所有检查 `all_exact=true` 才判定该次测试为 PASS；
- 每个测试结束后必须释放全部资源（`0 task / 0 core`）。

因此 Baseline 是**可复现、可校验**的正确测量基准。

### 2.4 Baseline 性能

在 M1 N-CARS 58-core 双副本配置下，`chunk_ticks=1` 的空分并行相对串行单任务的加速比约为：

```text
1.65x ~ 1.75x
```

理想情况下，两个完全独立的任务并行应当是 2x。Baseline 只有约 1.65x~1.75x，说明并行时存在明显的开销，主要来自：

- 每 tick 一次的控制面/同步往返；
- 任务部署与使能开销；
- 单次传输太小，无法摊薄固定开销。

---

## 3. 我们优化了哪一部分

优化点不是把 2 个任务改成“真正的并行”——它们本来就在并行。我们优化的是 **并行推理的“粒度”和“传输边界”**：

1. **窗口合并（TickDomain Bulk）**：把多个逻辑 tick 合并成一个虚拟时间窗口 `chunk_ticks`，一次 SPK 处理多个 tick，从而摊薄每 tick 的固定开销。
2. **DMA 物理传输拆分**：窗口过大时，单次 DMA 会触发硬件 TX timeout，因此把大的虚拟窗口拆成多个 2-tick 的物理 DMA 子传输，既保留窗口合并的收益，又规避硬件传输边界。
3. **同步状态正确性**：每个物理子传输都独立执行 `BeforeSpike -> DMA -> AfterSpike`，保证 AXI 同步状态正确。
4. **输出合并正确性**：多个物理子传输的输出按 DMA port 合并，并在 NodeReply 编码时才统一追加流终止符，避免“终止符后有数据”的协议错误。

---

## 4. 优化方法详解

### 4.1 Runner 层：引入窗口参数

涉及文件：

```text
runners/run_ncars_dp_trace_matrix.py
runners/probe_ncars_data_parallel.py
```

改动内容：

- 新增命令行参数 `--chunk-ticks`，表示虚拟 TickDomain 窗口；
- 强制窗口必须是 2 的幂（`1, 2, 4, 8, 16, ...`）；
- 自动在 Node 环境变量中设置：

```python
"DARWIN_NODE_RS_SYNC_SPLIT_TICKS": "2"
```

即：大窗口在 Node 侧按 2 tick 一个物理传输来拆分。

### 4.2 Node Runtime 层：窗口拆分

涉及文件：

```text
darwin-node-rs/src/runtime.rs
```

关键函数：

| 函数 | 作用 |
|---|---|
| `transfers_from_spike_window()` | 按 tick 切片构造**单任务**的物理 DMA 传输 |
| `transfers_from_synchronized_spike_window()` | 按 tick 切片构造**同步双任务**的物理 DMA 传输 |
| `run_spike()` | 单任务路径：逐 slice 执行 `BeforeSpike -> DMA -> AfterSpike` |
| `execute_synchronized_spike()` | 同步双任务路径：逐 slice 执行同样的同步序列 |
| `merge_dma_outputs_by_port()` | 按 DMA port 合并多个物理子传输的输出 |

以 `chunk_ticks=4` 为例，执行流程为：

```text
chunk_ticks=4 的逻辑窗口
        |
        v
slice1: ticks 0-1  -> BeforeSpike -> DMA(2 ticks) -> AfterSpike
slice2: ticks 2-3  -> BeforeSpike -> DMA(2 ticks) -> AfterSpike
        |
        v
按 port 合并输出 -> NodeReply
```

### 4.3 关键正确性修复

在开发过程中我们踩到并修复了两个关键问题：

1. **AXI 同步状态**：如果只在整窗口前做一次 `BeforeSpike`、之后才做 `AfterSpike`，那么第二个物理子传输会在错误的同步状态下启动，导致：

   ```text
   DMA TX on port 2 timed out
   ```

   修复方法：**每个物理子传输都必须独立执行 `BeforeSpike` / `AfterSpike`**。

2. **输出流终止符重复**：如果合并输出时提前写入 `NODE_REPLY_PORT_END`，NodeReply 编码时又会追加一个终止符，导致：

   ```text
   DMA port 2 has data after stream terminator
   ```

   修复方法：`merge_dma_outputs_by_port` 只做**按 port 的原始 flits 拼接**，终止符统一由 NodeReply 编码阶段追加。

---

## 5. 测试结果

### 5.1 测试配置

```text
硬件      : M1 真板
模型      : N-CARS（top slot 0，bottom slot 3）
每副本核数: 58
DMA 通道  : DMA2 / DMA3
数据      : 100 data ticks + 5 drain ticks
窗口      : 4 / 8 / 16
拆分粒度  : 2 tick（DARWIN_NODE_RS_SYNC_SPLIT_TICKS=2）
重复次数  : 5 次（repeats=5）
trace     : no_trace
```

### 5.2 统计结果

完整数据见 `docs/M1_WINDOW_MERGE_R5_STATS.csv`。以下是关键指标汇总（均为 5 次测试的统计）。

#### 吞吐加速比（Throughput Speedup over Serial Singles）

| 窗口 | 模式 | mean | variance | min | max |
|---|---:|---:|---:|---:|
| 4 | dp_uncached | 1.828 | 0.0006 | 1.809 | 1.868 |
| 4 | dp_cached | 1.813 | 0.0060 | 1.703 | 1.915 |
| 8 | dp_uncached | 1.870 | 0.0030 | 1.783 | 1.925 |
| 8 | dp_cached | 1.911 | 0.0022 | 1.871 | 1.986 |
| 16 | dp_uncached | 1.920 | 0.0004 | 1.894 | 1.936 |
| 16 | dp_cached | 1.907 | 0.0007 | 1.861 | 1.927 |

#### 请求延迟加速比（Request Latency Speedup over Serial Singles）

| 窗口 | 模式 | mean | variance | min | max |
|---|---:|---:|---:|---:|---:|
| 4 | dp_uncached | 1.858 | 0.0021 | 1.820 | 1.927 |
| 4 | dp_cached | 1.840 | 0.0103 | 1.706 | 1.978 |
| 8 | dp_uncached | 1.881 | 0.0031 | 1.795 | 1.942 |
| 8 | dp_cached | 1.918 | 0.0018 | 1.879 | 1.985 |
| 16 | dp_uncached | 1.932 | 0.0002 | 1.914 | 1.949 |
| 16 | dp_cached | 1.921 | 0.0003 | 1.889 | 1.933 |

### 5.3 图表

![M1 Window Merge 5-run Statistics](./m1_window_merge_r5_stats.png)

图表展示了：

- 横轴：窗口大小（chunk 4 / 8 / 16）；
- 纵轴：相对串行单任务的加速比；
- 每个窗口分别画 `dp_uncached` 与 `dp_cached` 两条柱；
- 柱上的误差条为 5 次测试的 min~max 范围；
- 灰色虚线为理想 2x，橙色虚线为优化前 baseline 约 1.65x。

### 5.4 结果分析

1. **相对 baseline 提升明显**：从 `chunk_ticks=1` 的约 1.65x~1.75x，提升到 4/8/16 窗口的约 1.81x~1.92x。
2. **窗口越大，通常越接近 2x**：窗口 16 的 uncached 平均约 1.92x，是三个窗口中最高的。
3. **稳定性好**：所有窗口的方差都很小，尤其是窗口 16（方差约 0.0004），说明拆分方案稳定。
4. **uncached 与 cached 差异不大**：
   - 窗口 8 时 cached 略高；
   - 窗口 4/16 时两者几乎持平甚至 uncached 略高；
   - 说明在当前“任务已常驻、已经 warm”的配置下，控制面缓存带来的额外收益有限，主要收益来自窗口合并本身。

---

## 6. 局限与改进空间

### 6.1 当前局限

- 拆分粒度固定为 2 tick（`DARWIN_NODE_RS_SYNC_SPLIT_TICKS=2`），尚未自动搜索最优拆分粒度；
- 窗口 4 时 cached 的方差相对较大（0.0060），存在一定波动；
- 未拆分的大窗口（例如 4 tick 一次性 DMA）仍会触发硬件 TX timeout，说明存在硬件传输边界；
- 当前只验证了 no-trace 模式，带 trace 模式下的开销尚未系统评估。

### 6.2 可能的改进方向

1. **自动选择拆分粒度**：尝试 `split_ticks=1/2/4/8`，找到不同窗口下吞吐与稳定性的最优组合。
2. **更大窗口**：继续验证 32/64 等更大的 2 的幂窗口，看是否进一步接近 2x。
3. **控制面缓存**：uncached/cached 差异很小，说明 keep-enabled 缓存收益有限，可进一步分析是否还有可省的控制命令。
4. **调度/流水**：如果允许不同任务的窗口错峰或流水，可能进一步隐藏控制面延迟。
5. **多板/多副本扩展**：当前是双副本，可扩展到更多副本，验证窗口合并收益是否随副本数变化。

---

## 7. 结论

- Baseline（`chunk_ticks=1` 空分并行）约为 **1.65x~1.75x**，是正确的、可复现的测量基准；
- 通过 **TickDomain 窗口合并 + 2-tick 物理 DMA 拆分**，真板 5 次测试稳定达到约 **1.81x~1.92x**；
- 窗口 16 uncached 平均约 **1.92x**，已非常接近理想 2x；
- 该优化方法正确、稳定，并且仍有进一步改进空间。
