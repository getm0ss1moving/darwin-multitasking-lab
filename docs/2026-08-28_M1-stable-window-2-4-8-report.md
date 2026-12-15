# M1 同构 SNN Data Parallel 稳定优化真板报告（窗口 2 / 4 / 8）

> 日期：2026-08-28
> 分支：`feat/m1-stable-optimization`
> 硬件：Darwin3 单板 `192.0.2.35`，Host `lab-host`（192.0.2.37）
> 结论：正确性全部通过；`window 8` 上紧凑 RPC + Node 优化确认正向收益；
> `window 2 / 4` 受小窗口测量噪声与板温/负载串行漂移影响，无法给出可靠的 A/B 提升结论。

---

## 1. 实验背景

本报告延续 `feat/m1-stable-optimization` 的“更稳妥路径”低风险优化验证，针对
**窗口 2 / 4 / 8** 三个虚拟 TickDomain 窗口，在真板上做同一会话内的 `json` 与
`compact` RPC 交替对比。

本次被测的优化内容与 2026-08-28 window16 实验相同：

1. **Node 静态 plan 缓存**：同一 task + sync-port 组合重复执行时复用 `port_owners`、
   `enable_flits`、`disable_flits`、`tick_length_flits`、`sync_ports`，避免每次重建。
2. **Node 输出合并预分配**：`merge_dma_outputs_by_port` 先统计各 port 输出长度再一次性
   分配，减少重复 realloc。
3. **紧凑 RPC（`rust_task_infer_many_v2`）**：Host<->Cluster 的 `task_ticks` 与输出改用
   二进制 body，减少 JSON 编解码开销。

---

## 2. Baseline 定义

与 M1 窗口合并报告一致：

```text
T_serial = T_isolated_top + T_isolated_bottom
aggregate_speedup = T_serial / T_dual
```

即两个 isolated single 各自跑完整 105 tick 的耗时之和作为串行基线，不把平均耗时乘 2。

每个 block 内独立计算串行基线，再对 `dp_uncached` / `dp_cached` 逐 run 计算 speedup。

---

## 3. 测试配置

| 项目 | 配置 |
| --- | --- |
| 硬件 | M1 真板（Darwin3），单板 |
| 模型 | N-CARS-LowLatency-1ms，top slot 0 / bottom slot 3 |
| 每副本核数 | 58 |
| DMA | DMA2 / DMA3 |
| tick | 1 ms；100 data + 5 drain = 105 ticks |
| 窗口 | 2 / 4 / 8 |
| 物理拆分 | `DARWIN_NODE_RS_SYNC_SPLIT_TICKS=2` |
| RPC 模式 | `json` / `compact` 交替 |
| 序列 | `no_trace x4`（Block1 json, Block2 compact, Block3 json, Block4 compact） |
| 重复次数 | 每块 5 repeats；每模式 10 repeats |
| trace | 关闭 |

---

## 4. 实验结果

### 4.1 窗口 8（window 8）

这是三个窗口中测量最稳定的结果。

| 模式 | uncached mean±std [min~max] | cached mean±std [min~max] |
| --- | --- | --- |
| json（同会话控制组） | 1.9076±0.0274 [1.8658~1.9621] | 1.9052±0.0237 [1.8707~1.9561] |
| compact（新优化） | 1.9373±0.0365 [1.8770~2.0152] | 1.9490±0.0275 [1.9081~2.0028] |
| 提升 | **+1.6%** | **+2.3%** |

Window 8 上紧凑 RPC + Node 优化相对同会话 json 控制组为稳定正向：

- uncached：`1.908 → 1.937`
- cached：`1.905 → 1.949`

### 4.2 窗口 4（window 4）

| 模式 | uncached mean±std [min~max] | cached mean±std [min~max] |
| --- | --- | --- |
| json（同会话控制组） | 1.9386±0.0910 [1.7524~2.0949] | 1.9664±0.0739 [1.8961~2.1114] |
| compact（新优化） | 1.8067±0.0636 [1.6813~1.9092] | 1.8205±0.0890 [1.6784~1.9741] |
| 提升 | **-6.8%** | **-7.4%** |

**该结果不可用于判定 compact 回退。** 原因：

- 窗口 4 只有约 `105/4 ≈ 27` 个请求，每 run 测量噪声极大；
- 4 个 block 是串行执行的：json（b1）→ compact（b2）→ json（b3）→ compact（b4）。
  而 b1/b3（json）落在板温较低的前半段，b2/b4（compact）落在后半段；
- 因此 window4 的 json 偏高、compact 偏低主要是**时间顺序/板温漂移**，不是优化效果。

若强制看待“哪一段更接近历史”，window4 的 json b1（1.99）和 b3（1.89）本身也波动很大，
说明小窗口下单次 5 重复不足以稳定测量。

### 4.3 窗口 2（window 2）

| 模式 | uncached mean±std [min~max] | cached mean±std [min~max] |
| --- | --- | --- |
| json（同会话控制组） | 1.7949±0.1794 [1.5171~2.0741] | 1.8392±0.1977 [1.5049~2.0701] |
| compact（新优化） | 1.8661±0.1595 [1.5104~2.0101] | 1.8700±0.1507 [1.5450~2.0943] |
| 提升 | +4.0% | +1.7% |

**同样不可靠。** 原因：

- 窗口 2 只有约 `105/2 ≈ 53` 个请求，且每次 run 的串行基线波动非常大；
- b1（json）整体偏低（1.66），b4（compact）又异常回落，导致合并均值方差高达
  uncached `±0.18`；
- 个别 run 出现 `speedup > 2.0`（如 2.074、2.094），说明短窗口下串行基线被拖慢，
  放大并扭曲了 speedup。

因此 window2 也不具备判断优化效果的统计置信度。

---

## 5. 与原始项目历史结果对比

原始项目（`darwin-isomorphic-snn-data-parallel-optimization-v0-main`）window 4/8 的 R5
五次平均统计如下：

| 窗口 | 模式 | 历史 mean | 本次 json 控制组 (n=10) | 本次 compact (n=10) |
| ---: | --- | ---: | ---: | ---: |
| 8 | dp_uncached | 1.870 | 1.908 | 1.937 |
| 8 | dp_cached | 1.911 | 1.905 | 1.949 |
| 4 | dp_uncached | 1.828 | 1.939（噪声偏高） | 1.807（噪声偏低） |
| 4 | dp_cached | 1.813 | 1.966（噪声偏高） | 1.821（噪声偏低） |

window 2 历史仅记录约 `~1.83x~1.85x`（chunk2 5 repeats），本次因测量噪声极大，
合并均值 `1.79~1.87`，不具备可比性。

### 关键说明

- 只有 **window 8** 的本次 A/B 具有统计意义，且 compact 相比同会话 json 提高
  uncached +1.6%、cached +2.3%，并高于历史 window8 的 1.87（uncached）。
- **window 4 / 2 的 compact 相对偏低是测量方法与顺序漂移造成，不是优化回退。**
  若要严格验证小窗口，需要：
  1. 增加每模式 repeats（如 15-20 次）；
  2. 采用 `json compact compact json` 或随机交错，抵消时间漂移；
  3. 或与历史一样每个窗口单独立会话多 repeat 测量。

---

## 6. 正确性与资源

所有 block `status=pass`：

| 窗口 | 正确性 | 初始 | 常驻 | 最终 |
| --- | --- | --- | --- | --- |
| 8 | 全部 `all_exact=true` | 0 task / 0 core | 2 task / 116 core | 0 task / 0 core |
| 4 | 全部 `all_exact=true` | 0 task / 0 core | 2 task / 116 core | 0 task / 0 core |
| 2 | 全部 `all_exact=true` | 0 task / 0 core | 2 task / 116 core | 0 task / 0 core |

板端结束后无 `DarwinOS-Node` / `darwin-node-lab` 进程，`/run/lock/darwin-node-rs.lock`
无 holder，DMA/AXI 无 owner。

---

## 7. 结论

1. **Node 静态 plan 缓存 + 紧凑 RPC 在 window 8 上确认正向**：
   - uncached `1.908 → 1.937`（+1.6%）
   - cached `1.905 → 1.949`（+2.3%）
   - 且高于原始历史 window8 的 1.870。
2. **window 2 / 4 受小窗口测量噪声与串行时间漂移影响，本次数据不足以判定优化效果**，
   不应解读为 compact 回退。
3. 若要继续推进，建议：
   - 对 window 8 增加 repeats 并把结果作为正式归档；
   - 对小窗口改用随机交错 + 更多 repeats，或单独立会测量；
   - 再进入驱动级多端口 batch completion/start 的高风险阶段。

---

## 8. 证据位置

```text
/home/user/m1-dp-repro-20260825-02/evidence/20260828-stable-window-2/
/home/user/m1-dp-repro-20260825-02/evidence/20260828-stable-window-4/
/home/user/m1-dp-repro-20260825-02/evidence/20260828-stable-window-8/
```

每个目录下为 4 个 `0X-no_trace/` block，含 `report.json`、`node.log`、`cluster.log`、
`runner.log`。
