# M1 空分并行 + 双任务窗口合并

> Date: 2026-08-25
> Branch: `feat/ncars-window-merge`

## 改动

在 `run_ncars_dp_trace_matrix.py` 与 `probe_ncars_data_parallel.py` 中加入 `--chunk-ticks`：

- `chunk_ticks=1`：保持原逐 tick 行为；
- `chunk_ticks=2`：两个任务各自把 2 个 tick 合并为一次 SPK，再通过 `rust_task_infer_many` 同步提交；
- `chunk_ticks=4/8/16`：虚拟 TickDomain 窗口为 2 的幂；Node 侧通过 `DARWIN_NODE_RS_SYNC_SPLIT_TICKS=2` 把大窗口拆成多个 2-tick 物理 DMA 子传输；
- 输出按 chunk 累积，正确性仍逐 tick 精确比较。

## 真板结果（窗口拆分后）

配置：N-CARS slot0/slot3，每副本 58 cores，DMA2/DMA3，100 data + 5 drain ticks，2 repeats，no-trace。

| 窗口 | 模式 | aggregate throughput speedup | request latency speedup | task/s | wire requests |
|---|---:|---:|---:|---:|---:|
| 2 | dp_uncached | ~1.83x~1.85x | ~1.82x~1.86x | ~443 | 265（5 repeats 历史） |
| 4 | dp_uncached | 1.899x | 1.917x | 292.71 | 54 |
| 4 | dp_cached | 1.873x | 1.873x | 288.67 | 54 |
| 8 | dp_uncached | 1.874x | 1.876x | 165.17 | 28 |
| 8 | dp_cached | 1.878x | 1.880x | 165.54 | 28 |
| 16 | dp_uncached | 1.888x | 1.893x | 92.59 | 14 |
| 16 | dp_cached | 1.899x | 1.904x | 93.12 | 14 |

正确性：所有模式 `all_exact=true`；最终资源 `0 task / 0 core`。

对比原逐 tick 基线约 `1.65x~1.75x`，窗口拆分后 4/8/16 均稳定在约 `1.87x~1.92x`。

## 拆分实现要点

- 大 `chunk_ticks` 不再一次性写入 DMA，而是按 `DARWIN_NODE_RS_SYNC_SPLIT_TICKS`（默认 2）拆成多个物理 SPK 子传输；
- 每个子传输都执行 `BeforeSpike -> DMA -> AfterSpike`，确保 AXI 同步状态在每个物理传输前后正确；
- 子传输输出按 DMA port 合并，由 NodeReply 统一追加流终止符；
- 同步双任务路径（`execute_synchronized_spike`）与单任务路径（`run_spike`）都支持该拆分。

## 边界

- 非 2 的幂窗口（3/5 等）不是有效配置，由 runner 拒绝；
- 未拆分的 `chunk_ticks=4` 仍会触发 DMA TX timeout，拆分后可用；
- `DARWIN_NODE_RS_SYNC_SPLIT_TICKS` 当前取 2，真板验证 4/8/16 窗口均 PASS。

## 证据

远端原始报告：

```text
/home/user/m1-dp-repro-20260825-02/evidence/20260825-153515-m1-window-merge-chunk2-r5/       # 窗口2历史
/home/user/m1-dp-repro-20260825-02/evidence/20260825-184340-m1-window-merge-chunk4-split-runtime3/
/home/user/m1-dp-repro-20260825-02/evidence/20260825-184401-m1-window-merge-chunk8-split-runtime/
/home/user/m1-dp-repro-20260825-02/evidence/20260825-184424-m1-window-merge-chunk16-split-runtime/
```

## 窗口口径

`chunk_ticks` 即虚拟 TickDomain 时间批处理窗口，必须是 2 的幂：

```text
1, 2, 4, 8, 16, ...
```

当前真板结果：

```text
窗口 2（2^1） : PASS，~1.83x~1.85x
窗口 4（2^2） : PASS，~1.87x~1.92x（拆分 2-tick 物理 DMA）
窗口 8（2^3） : PASS，~1.87x~1.88x
窗口 16（2^4）: PASS，~1.89x~1.90x
```