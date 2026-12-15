# M1 N-CARS 同构 SNN 双任务空分并行优化 —— 代码级考古报告

> 目标：为校招面试答辩提供「代码级实现细节 + 为什么这么做」。每条结论带证据（文件名 + 行号 / 代码原文）。
> 资料源：`/tmp/dw/`（transcript 还原）。凡 transcript 里被截断、无法唯一确定的，明确标注「资料未覆盖」。

---

## 0. 证据约定（先读这段，行号才有意义）

**资料结构**

| 类型 | 内容 |
|---|---|
| `files/*.rs` / `files/*.py` | transcript 中还原出的「项目文件原文」片段（每个文件只保留了它独有的独有片段，不是完整文件） |
| `full_Release__session-3b99986b-….md` | 主会话（1.9 MB，M1 窗口合并 + 拆分主战场，含大量 `sed -n`/`grep -n` 工具输出） |
| `full_Release__session-5cfbc059-….md` | M1 stable optimization 会话（compact RPC + 静态 plan 缓存 + 最终 code review） |
| `full_Release__session-96be583d-….md` | 驱动 ABI / 交叉编译 / json-vs-compact 综合跑批 |
| `full_Release-darwin-spatial-multitasking-lab__session-fd914cef-….md` | persistent-rx-completion / 集成测试补齐 |
| `full_Release-darwin-spatial-multitasking-lab__session-61d2aee0-….md` | RX 完成模式三态（sequential / persistent-workers / single-helper） |

**行号口径（重要）**

transcript 里的行号来自当时远端仓 `runtime.rs` / `linux_dma.rs` 的 grep 结果，代码在会话中持续演进（文件从 3462 行 → 3608 行 → 3648 行 → 3502 行），所以**同一函数在不同 revision 行号不同**。本报告在每个代码块后标注它属于哪个 revision 的哪次工具输出。

已实测的行号锚点（可直接对面试官说「我 grep 出来的」）：

```text
# runtime.rs（远端 /home/user/m1-dp-repro-20260825-02/darwin-node-rs/src/runtime.rs）
2020 / 2028 / 2056   fn execute_synchronized_spike
2052 / 2027 / 2330   let split_ticks = std::env::var("DARWIN_NODE_RS_SYNC_SPLIT_TICKS")
2119 / 2388          merge_dma_outputs_by_port(...)
2316 / 2321 / 2330   fn run_spike
2368                 transfers_from_spike_window(body, slice_start, slice_len)
2476 / 2483          fn transact_common
2561 / 2568          fn transact_map
2577 / 2584          fn transact
2637                 fn synchronize_ports
2881 / 2927 / 2957   fn transfers_from_spike
2969 / 2928 / 3034   fn transfers_from_spike_window
3034                 fn transfers_from_synchronized_spike_window
3065 / 3072 / 3154   fn merge_dma_outputs_by_port
3086                 fn transfers_from_synchronized_spikes

# linux_dma.rs
36/37/38            DMA_IOCTL_FINISH_TRANSFER 0x40046161 / START 0x40046162 / TRANSFER 0x80046163
29/31/32/33         DMA_BUFFER_BYTES 4MiB / DMA_STATUS_OFFSET / DMA_LENGTH_OFFSET / DMA_RX_CHUNK_BYTES 8192
525-528             DevicePaths::darwin_defaults()（port 0..3）
660 / 728 / 731     fn transact_coordinated_split
827 / 836 / 837     start_transfer("start coordinated DMA TX") / finish_transfer / check_status
1174                return self.transact_coordinated_split(...)
1763/1775           transfers_fit_one_tx_chunk / should_use_coordinated_split
2160 / 2194 / 2225  arm_receive_chunk / receive_until_marker_split_phase / finish_receive_chunk_split_phase
2478                assert!(detail.contains("DMA TX on port 2 timed out"));
```

---

## 1. `chunk_ticks`（虚拟 TickDomain 窗口）在 runner 侧如何生效

### 1.1 参数与合法性（强制 2 的幂的唯一执行点）

```python
# runners/probe_ncars_data_parallel.py:126-129
    if args.tick_len_ms <= 0 or args.cores_per_instance <= 0 or args.repeats <= 0 or args.chunk_ticks <= 0:
        parser.error("tick length, chunk size, core count, and repeats must be positive")
    if args.chunk_ticks & (args.chunk_ticks - 1) != 0:
        parser.error("chunk-ticks must be a power of two (virtual TickDomain bulk window)")
```

证据：`session-3b99986b` 第 4568–4569 行的 grep 输出（`probe_ncars_data_parallel.py:126 / 128 / 129`）；同文件 129 行字符串原文见 `files/..._probe_ncars_data_parallel.py`（该 extract 只剩这 4 行）。

对应 runner 侧：

```python
# runners/run_ncars_dp_trace_matrix.py
    parser.add_argument("--chunk-ticks", type=int, default=1)          # :104 附近
    ...
    if args.repeats <= 0 or args.startup_timeout <= 0 or args.chunk_ticks <= 0:
        parser.error("repeats, chunk-ticks, and startup-timeout must be positive")  # :105
```

证据：`files/_tmp_run_ncars_dp_trace_matrix.py`（原文）+ `session-3b99986b` 第 3448 行 read 输出（`105  if args.repeats <= 0 ...`）。

### 1.2 for 循环切片逻辑（核心 10 行）

```python
# runners/probe_ncars_data_parallel.py:149-183（run_mode）
def run_mode(
    mode: str,
    clients: dict[str, Any],
    dp: DataParallelInferenceClient,
    streams: dict[str, list[list[int]]],
    data_tick_count: int,
    output_maps: dict[str, dict[int, int]],
    chunk_ticks: int = 1,                    # :154
) -> dict[str, Any]:
    accumulated = {"top": [], "bottom": []}
    samples: list[dict[str, Any]] = []
    started_ns = time.perf_counter_ns()
    stream_len = len(streams["top"])
    for chunk_start in range(0, stream_len, chunk_ticks):        # :160
        chunk_end = min(chunk_start + chunk_ticks, stream_len)   # :161
        top_chunk = streams["top"][chunk_start:chunk_end]
        bottom_chunk = streams["bottom"][chunk_start:chunk_end]
        is_drain = chunk_start >= data_tick_count
        if mode.startswith("single_"):
            name = mode.removeprefix("single_")
            output, timing = single_request(
                clients[name], TASK_IDS[name], streams[name][chunk_start:chunk_end]
            )                                                    # :168
            outputs = {name: output}
        elif mode.startswith("dp_"):
            raw_outputs, timing = dp.infer(
                [TASK_IDS["top"], TASK_IDS["bottom"]],           # :173
                [top_chunk, bottom_chunk],
                control_cache=mode == "dp_cached",
            )
            outputs = dict(zip(("top", "bottom"), raw_outputs, strict=True))

        for name, output in outputs.items():
            summary = summarize_output(output, output_maps[name])
            accumulated[name].extend(summary["output_raster"])   # 按 chunk 累积
        samples.append({
            "tick_index": chunk_start,
            "tick_count": chunk_end - chunk_start,
            "is_drain": is_drain,
            "top_input_events": sum(map(len, top_chunk)),
            "bottom_input_events": sum(map(len, bottom_chunk)),
            **timing,
        })
    elapsed_ms = (time.perf_counter_ns() - started_ns) / 1e6
```

证据：`files/_tmp_probe_ncars_data_parallel.py`（全文 72 行原文）；行号 `154 / 160 / 161 / 168 / 173` 见 `session-3b99986b` 第 4568–4569、4897 行工具输出。

**要点（面试可直接讲）**

1. **一次 `rust_task_infer_many` 带 `chunk_ticks` 个 tick**（每任务各带 `chunk_ticks` 个 tick，两任务 tick 数必须相同，Node 侧 `plan_synchronized_spike` 会校验）。
2. `chunk_end` 用 `min(...)` 兜住尾巴：105 tick、窗口 16 → 7 个 chunk（最后一个只有 9 tick）。
3. `is_drain = chunk_start >= data_tick_count`：drain tick 只打时间步、不喂数据，但仍必须进窗口，否则 tick 计数错位。
4. **输出按 chunk 累积**：`accumulated[name].extend(summary["output_raster"])`，最后

```python
    classes = len(set(output_maps["top"].values()))
    tasks = {name: raster_summary(ticks, classes) for name, ticks in accumulated.items() if ticks}
    useful_tasks = 1 if mode.startswith("single_") else 2
    return {
        "mode": mode, "elapsed_ms": elapsed_ms, "samples": samples,
        "request_latency": latency_summary([float(s["request_ms"]) for s in samples]),
        "wire_requests": len(samples),
        "task_requests": len(samples) * useful_tasks,
        "aggregate_task_throughput_per_s": len(samples) * useful_tasks * 1000.0 / elapsed_ms,
        "tasks": tasks,
    }
```

   ——即**窗口只改变「多少次请求」，不改变「输出 raster 的形状」**：105 个 tick 的 raster 恒为 105 行，因此正确性可以逐 tick 精确比对（这份数据也是 6.3 里 `all_exact` 的输入）。

### 1.3 为什么强制 2 的幂

- **代码层唯一强制点**就是上面那条 `chunk_ticks & (chunk_ticks - 1) != 0` 的 parser 检查，报错原文 `"chunk-ticks must be a power of two (virtual TickDomain bulk window)"`。
- **文档层的理由**：`chunk_ticks` 是「虚拟 TickDomain 时间批处理窗口」，口径固定为 `1, 2, 4, 8, 16, ...`；`3、5` 这类窗口不是有效配置，由 runner 拒绝、不进入正式结果（`docs/M1_WINDOW_MERGE_RESULT.md`「窗口口径」一节，`session-3b99986b` 第 3469 行文档原文）。
- 与物理拆分的关系：物理拆分粒度固定 2 tick，窗口为 2 的幂时 `chunk_ticks % split_ticks == 0`，切片永远整除、不会出现奇数尾巴；且 TickDomain 体系本身就是 1:1/1:2/1:4 的 2^k 时间解耦组合（`darwin-virt` 文档：`TickDomain 1:1/1:2/1:4 组合下不同时间步任务共跑且结果 bit-exact`，`session-3b99986b` 第 32 行 AGENTS/README 原文）。

> **资料未覆盖**：硬件/驱动层面「为什么不是 3 tick」的更深原因（如 spike 引擎内部时间步预算、DMA descriptor 环对齐）在 transcript 中没有独立证据，只能确定为「工程约定 + parser 强制 + 实测 3/5 会 timeout」。

---

## 2. `run_spike()` 单任务路径的拆分逻辑

### 2.1 伪代码

```text
run_spike(task, body, reuse_enabled, lease, outputs):
    spike_ports = 收集 body 里所有 tick.units 的 dma_port（去重升序）
    split_ticks = env DARWIN_NODE_RS_SYNC_SPLIT_TICKS（默认 2，最小 1）
    use_split   = split_ticks > 0 && body.ticks.len() > split_ticks

    apply_tick_length(task.tick_length_flits)      # 全局 tick 长度（每端口）
    align_time_parity(task.time_parity)            # 1ms tick 的奇偶相位
    if !reuse_enabled: Enable(enable_flits)        # 握手使能

    if use_split:
        slice_start = 0
        while slice_start < len(ticks):
            slice_len = min(split_ticks, len(ticks) - slice_start)
            BeforeSpike(spike_ports)               # ← 每个物理子传输前都做
            transact(Spike{ticks: slice_len}, transfers_from_spike_window(body, slice_start, slice_len))
            AfterSpike(spike_ports)                # ← 每个物理子传输后都做
            slice_start += slice_len
        merge_dma_outputs_by_port(outputs)          # ← 多段输出按 port 合并
    else:
        BeforeSpike(spike_ports)
        transact(Spike{ticks: len(ticks)}, transfers_from_spike(body))
        AfterSpike(spike_ports)

    if lease: keep_enabled（不再 Disable） else Disable(disable_flits)
    parity_delta = len(ticks) & 1
    更新全局 current_time_parity / task.time_parity / scheduled_tick_count += len(ticks)
```

### 2.2 关键真实代码

**(a) 读 `DARWIN_NODE_RS_SYNC_SPLIT_TICKS` + 端口集合**

```rust
// runtime.rs:2321-2334（本机 lab revision 3648 行）
    fn run_spike(
        &mut self,
        task: &TaskState,
        body: &crate::protocol::SpikeBody,
        reuse_enabled: bool,
        lease: Option<EnabledTaskLease>,
        outputs: &mut Vec<DmaOutput>,
    ) -> Result<(), RuntimeError> {
        let spike_ports = body
            .ticks
            .iter()
            .flat_map(|tick| tick.units.iter().map(|unit| unit.dma_port))
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect::<Vec<_>>();
        let split_ticks = std::env::var("DARWIN_NODE_RS_SYNC_SPLIT_TICKS")
            .ok()
            .and_then(|value| value.parse::<usize>().ok())
            .unwrap_or(2)
            .max(1);
        let use_split = split_ticks > 0 && body.ticks.len() > split_ticks;
```

证据：`session-3b99986b` 第 3973 行（turn 31 step 28 工具输出，带行号）；`session-5cfbc059` 第 1270 行同段落。

> 演进细节：后续把 env 读取收敛成字段（`session-5cfbc059` 第 116 行 diff）：

```rust
+const SYNC_SPLIT_TICKS_ENV: &str = "DARWIN_NODE_RS_SYNC_SPLIT_TICKS";
+const DEFAULT_SYNC_SPLIT_TICKS: usize = 2;
...
+    /// Overrides the physical DMA slice size while preserving the logical tick
+    /// count. Production Nodes snapshot the environment once at startup; this
+    /// setter also makes integration tests independent of process-global env.
+    pub fn set_synchronized_spike_split_ticks(&mut self, split_ticks: usize) {
+        self.sync_split_ticks = split_ticks.max(1);
+    }
```

**理由可讲：env 每 tick 读一次 syscall + 字符串 parse 是白开销，而且集成测试改 env 会污染全局；改成启动快照 + 可注入 setter。**

**(b) 逐 slice 构造 transfers（单任务）**

```rust
// runtime.rs:2969（本机 revision）/ :2928（另一 revision）
fn transfers_from_spike_window(
    body: &crate::protocol::SpikeBody,
    start: usize,
    count: usize,
) -> Vec<DmaTransfer> {
    let ports = body.ticks[start..start + count]
        .iter()
        .flat_map(|tick| tick.units.iter().map(|unit| unit.dma_port))
        .collect::<BTreeSet<_>>();
    ports
        .into_iter()
        .map(|port| {
            let mut flits = vec![DMA_TRANSACTION_START];
            for tick_body in &body.ticks[start..start + count] {
                flits.push(DMA_SWITCH_TIME_STEP);
                for unit in tick_body.units.iter().filter(|unit| unit.dma_port == port) {
                    flits.extend_from_slice(&unit.flits);
                }
            }
            flits.push(DMA_TRANSACTION_END);
            DmaTransfer { port, flits: flits.into() }
        })
        .collect()
}
```

证据：`session-3b99986b` 第 3759 行（turn 31 step 18 的 insert 原文）。对照未切片的 `transfers_from_spike`（`runtime.rs:2927`，同会话第 3766 行 read 输出），差异只有 `body.ticks` → `&body.ticks[start..start+count]`，**其余完全一致**。

**(c) 逐 slice 的 BeforeSpike → DMA → AfterSpike + merge（最终版）**

```rust
// runtime.rs:2352-2410（最终形态，由两次 patch 合成）
        if use_split {
            let mut slice_start = 0;
            while slice_start < body.ticks.len() {
                let slice_len = split_ticks.min(body.ticks.len() - slice_start);
                if let Err(error) = self.synchronize_ports(ChipSyncPhase::BeforeSpike, &spike_ports)
                {
                    let _ = self.transact_map(DmaPhase::Disable, &task.disable_flits, outputs);
                    self.enabled_task_lease = None;
                    return Err(error);
                }
                let slice_transfers = transfers_from_spike_window(body, slice_start, slice_len);
                let slice_result = self.transact(
                    DmaPhase::Spike { ticks: slice_len },
                    slice_transfers,
                    outputs,
                );
                let post_slice_sync =
                    self.synchronize_ports(ChipSyncPhase::AfterSpike, &spike_ports);
                if let Err(error) = slice_result {
                    let _ = self.transact_map(DmaPhase::Disable, &task.disable_flits, outputs);
                    self.enabled_task_lease = None;
                    return Err(error);
                }
                if let Err(error) = post_slice_sync {
                    let _ = self.transact_map(DmaPhase::Disable, &task.disable_flits, outputs);
                    self.enabled_task_lease = None;
                    return Err(error);
                }
                slice_start += slice_len;
            }
            merge_dma_outputs_by_port(outputs);
        } else {
            if let Err(error) = self.synchronize_ports(ChipSyncPhase::BeforeSpike, &spike_ports) {
                let _ = self.transact_map(DmaPhase::Disable, &task.disable_flits, outputs);
                self.enabled_task_lease = None;
                return Err(error);
            }
            let spike_transfers = transfers_from_spike(body);
            let spike_result = self.transact(
                DmaPhase::Spike { ticks: body.ticks.len() },
                spike_transfers,
                outputs,
            );
            let post_sync_result = self.synchronize_ports(ChipSyncPhase::AfterSpike, &spike_ports);
            ...
        }
```

证据（三次 patch，按时间顺序）：
1. `session-3b99986b` 第 3966 行：把原来「一次 transact」换成 `if use_split { while … } else { 原逻辑 }`，末尾 `merge_dma_outputs_by_port(outputs);`（此刻 BeforeSpike 还在循环外）。
2. 第 4290 行（turn 31 step 81）：**把 BeforeSpike 从循环外搬进循环内**（`old_str` 里循环外有 `synchronize_ports(BeforeSpike)`，`new_str` 里删掉、改为循环内首行）。
3. 第 4296 行（step 82）：给 `else`（不拆分）分支补回 `BeforeSpike`。

**这就是文档里那条「关键正确性修复 #1」的代码现场**（详见第 7 节）。

**(d) 尾部：lease / parity / 记账**

```rust
// runtime.rs（run_spike 尾）
        if let Some(lease) = lease {
            self.enabled_task_lease = Some(lease);
            self.trace_keep_enabled(if reuse_enabled { "reuse" } else { "acquire" });
        } else {
            self.transact_map(DmaPhase::Disable, &task.disable_flits, outputs)?;
        }

        let parity_delta = (body.ticks.len() as u32) & 1;
        self.current_time_parity = (self.current_time_parity + parity_delta) & 1;
        if let Some(stored_task) = self.tasks.get_mut(&task.task_id) {
            stored_task.time_parity = (stored_task.time_parity + parity_delta) & 1;
            stored_task.scheduled_tick_count =
                stored_task.scheduled_tick_count.wrapping_add(body.ticks.len() as u32);
        }
        Ok(())
```

证据：`session-3b99986b` 第 3955 行尾 + 第 3748 行（turn 31 step 17 工具输出）。

**注意：`parity_delta` 用的是 `body.ticks.len()`（逻辑 tick 数），不是 `slice_len`。** 这是「物理拆 2 tick 不改变逻辑时间」的落点——拆几段都一样只推进一次全局时间。

---

## 3. `execute_synchronized_spike()` 双任务同步路径 + `plan_synchronized_spike()`

### 3.1 两函数的分工

| 函数 | 职责 |
|---|---|
| `plan_synchronized_spike()` | 纯规划：校验两条 SPK、算 tick_count、算 `port_owners`/`sync_ports`/`tick_length_flits`/`enable_flits`/`disable_flits`，**不再预构造 transfers** |
| `build_synchronized_spike_static()` | 静态部分（只依赖 task + sync_ports）单独成计划并缓存 |
| `execute_synchronized_spike()` | 按 `sync_split_ticks` 切片执行，逐 slice BeforeSpike→DMA→AfterSpike，最后 merge |

`SpikeBatchPlan` 的字段演进（`files/_tmp_runtime_changes.py` step 1 原文）：删掉 `tasks: Vec<TaskState>` 与 `transfers: Vec<DmaTransfer>`，换成 `task_snapshots: Vec<TaskExecutionSnapshot>`；后又在 `session-5cfbc059` 第 116 行把 `transfers` 字段彻底删除。

### 3.2 `plan_synchronized_spike`（规划与校验）

```rust
// runtime.rs:3-127（files/ 提取的原文片段，函数中后段）
        let expected_sync_ports = sync_ports.iter().copied().collect::<BTreeSet<_>>();
        if expected_sync_ports.len() < 2 || expected_sync_ports.iter().any(|port| *port >= 4) {
            return Err(format!(
                "experimental synchronized SPK requires two or more distinct DMA ports in 0..3, found {sync_ports:?}"
            ));
        }
        ...
        for (index, message) in messages.iter().enumerate() {
            if message.header.board_node_id != expected_board_node { ... }
            let task_id = message.task_id()...;
            if !task_ids.insert(task_id) {
                return Err(format!(
                    "experimental synchronized SPK requires distinct tasks; task {task_id} is duplicated"));
            }
            let task = self.tasks.get(&task_id)...;
            let Payload::Spike(body) = payload else { return Err(...) };
            if body.ticks.is_empty() { ... }
            // tick 数 / tick_length / time_parity 三个 must-match
            match expected_tick_count  { Some(e) if e != body.ticks.len() => Err(...), None => set, _=>{} }
            match expected_tick_length { Some(e) if e != task.tick_length => Err(...), None => set, _=>{} }
            match expected_time_parity { Some(e) if e != task.time_parity => Err(...), None => set, _=>{} }

            let body_ports = body.ticks.iter()
                .flat_map(|tick| tick.units.iter().map(|unit| unit.dma_port))
                .collect::<BTreeSet<_>>();
            if body_ports.is_empty() { return Err(format!("SPK request {index} has no DMA input port")); }
            active_spike_ports.extend(body_ports.iter().copied());
            requests.push(BatchRequest { request_id: message.request_id(), task_id, cmd_type: CmdType::Spk });
            task_snapshots.push(TaskExecutionSnapshot {
                task_id, time_parity: task.time_parity,
                tick_length: task.tick_length, scheduled_tick_count: task.scheduled_tick_count,
            });
            task_id_list.push(task_id);
            bodies.push(body);
        }

        if active_spike_ports != expected_sync_ports {
            return Err(format!(
                "SPK input ports {active_spike_ports:?} do not match configured tick synchronization group {expected_sync_ports:?}"
            ));
        }

        let tick_count = expected_tick_count.expect("two non-empty SPK requests set a tick count");
        let static_plan = match self.synchronized_spike_static.take() {
            Some(cached) if cached.matches(&task_id_list, &expected_sync_vec) => cached,
            Some(_) => self.build_synchronized_spike_static(&task_id_list, &expected_sync_vec)?,
            None    => self.build_synchronized_spike_static(&task_id_list, &expected_sync_vec)?,
        };
        self.synchronized_spike_static = Some(static_plan.clone());
        Ok(SpikeBatchPlan {
            requests, task_snapshots, bodies, tick_count,
            port_owners: static_plan.port_owners,
            tick_length_flits: static_plan.tick_length_flits,
            enable_flits: static_plan.enable_flits,
            disable_flits: static_plan.disable_flits,
            sync_ports: expected_sync_vec,
        })
    }
```

同时在 body 侧还有一层 port 独占校验（`files/_tmp_runtime_changes.py` step 4 的 `body_port_owners`）：

```rust
        let mut body_port_owners = BTreeMap::new();
        for (index, body) in bodies.iter().enumerate() {
            for port in body.ticks.iter().flat_map(|t| t.units.iter().map(|u| u.dma_port)) {
                if let Some(owner) = body_port_owners.insert(port, index) {
                    return Err(format!("DMA port {port} is shared by SPK requests {owner} and {index}"));
                }
                if let Some(owner) = static_plan.port_owners.get(&port) {
                    if *owner != index {
                        return Err(format!(
                            "DMA port {port} belongs to task {} but is used by request {index}",
                            task_id_list[*owner]));
                    }
                }
            }
        }
```

补丁顺序修正：`files/_tmp_fix_order.py` 把「ports 组校验」挪到 static plan 构建之后（原因 transcript 未记录，属重构性调整）。

### 3.3 `build_synchronized_spike_static` + plan 缓存

```rust
// runtime.rs:129-172（files/ 提取原文）
    fn build_synchronized_spike_static(
        &self, task_ids: &[u32], sync_ports: &[u32],
    ) -> Result<SynchronizedSpikeStaticPlan, String> {
        let mut port_owners = BTreeMap::new();
        let mut tick_length_flits = BTreeMap::new();
        let mut enable_flits = BTreeMap::new();
        let mut disable_flits = BTreeMap::new();
        for (index, task_id) in task_ids.iter().enumerate() {
            let task = self.tasks.get(task_id).ok_or_else(|| format!("SPK static plan references undeployed task {task_id}"))?;
            let body_ports = task.enable_flits.keys()
                .chain(task.disable_flits.keys())
                .chain(task.tick_length_flits.keys())
                .copied().collect::<BTreeSet<_>>();
            for port in body_ports {
                if let Some(owner) = port_owners.insert(port, index) {
                    return Err(format!("DMA port {port} is shared by SPK requests {owner} and {index}"));
                }
            }
            tick_length_flits.extend(task.tick_length_flits.iter().map(|(p, v)| (*p, *v)));
            merge_flit_maps(&mut enable_flits, &task.enable_flits);
            merge_flit_maps(&mut disable_flits, &task.disable_flits);
        }
        Ok(SynchronizedSpikeStaticPlan { task_ids: task_ids.to_vec(), sync_ports: sync_ports.to_vec(),
            port_owners, tick_length_flits, enable_flits, disable_flits })
    }
```

缓存的等价性判定（`files/_tmp_runtime_changes.py`）：

```rust
impl SynchronizedSpikeStaticPlan {
    fn key(task_ids: &[u32], sync_ports: &[u32]) -> (Vec<u32>, Vec<u32>) {
        let mut task_ids = task_ids.to_vec();  task_ids.sort_unstable();  task_ids.dedup();
        let mut sync_ports = sync_ports.to_vec(); sync_ports.sort_unstable(); sync_ports.dedup();
        (task_ids, sync_ports)
    }
    fn matches(&self, task_ids: &[u32], sync_ports: &[u32]) -> bool {
        Self::key(task_ids, sync_ports) == Self::key(&self.task_ids, &self.sync_ports)
    }
}
```

**为什么能缓存**：`port_owners / tick_length_flits / enable_flits / disable_flits` 只依赖「已 deploy 的 task 配置 + sync_ports」，与本次 tick 数据无关；同一 task 组合连续推理时每次重建 BTreeMap 纯属浪费。**为什么 key 要排序去重**：请求顺序不应影响计划（`[1,2]` 和 `[2,1]` 是同一个计划），但 `port_owners` 里 index 会因顺序变化——所以缓存命中只保证「静态 flits 表等价」，body 侧仍按 `index` 重新校验 owner 一致性（见 3.2 的 `static_plan.port_owners.get(&port)` 比对）。这是「缓存正确性」的关键设计点，值得主动讲。

### 3.4 `execute_synchronized_spike`（双任务同步拆分）

```rust
// runtime.rs:2020-2125（最终形态；BeforeSpike 已在循环内）
    fn execute_synchronized_spike(
        &mut self,
        plan: SpikeBatchPlan,
        reuse_enabled: bool,
        lease: Option<EnabledTaskLease>,
        mut outputs: Vec<DmaOutput>,
    ) -> Result<Vec<ExecutionReport>, RuntimeError> {
        self.ensure_hardware_ready()?;
        self.set_batch_trace_context();
        if let Err(error) = self.apply_tick_length(&plan.tick_length_flits, &mut outputs) { ... 清 lease ... }
        if let Err(error) = self.align_time_parity(plan.task_snapshots[0].time_parity) { ... }

        if !reuse_enabled {
            if let Err(error) = self.transact_map(DmaPhase::Enable, &plan.enable_flits, &mut outputs) { ... }
        }
        let split_ticks = std::env::var("DARWIN_NODE_RS_SYNC_SPLIT_TICKS")
            .ok().and_then(|v| v.parse::<usize>().ok()).unwrap_or(2).max(1);
        let use_split = split_ticks > 0 && plan.tick_count > split_ticks;

        if !use_split {
            self.synchronize_ports(ChipSyncPhase::BeforeSpike, &plan.sync_ports)?;  // 带错误清理
            let spike_result = self.transact(DmaPhase::Spike { ticks: plan.tick_count },
                                             transfers_from_synchronized_spikes(&plan.bodies), &mut outputs);
            let post_sync_result = self.synchronize_ports(ChipSyncPhase::AfterSpike, &plan.sync_ports);
            ...
        } else {
            let mut slice_start = 0;
            while slice_start < plan.tick_count {
                let slice_len = split_ticks.min(plan.tick_count - slice_start);
                if let Err(error) = self.synchronize_ports(ChipSyncPhase::BeforeSpike, &plan.sync_ports) { ... }
                let slice_transfers =
                    transfers_from_synchronized_spike_window(&plan.bodies, slice_start, slice_len);
                let slice_result = self.transact(
                    DmaPhase::Spike { ticks: slice_len }, slice_transfers, &mut outputs);
                let post_slice_sync = self.synchronize_ports(ChipSyncPhase::AfterSpike, &plan.sync_ports);
                ... 两段错误处理，都要 Disable + 清 lease ...
                slice_start += slice_len;
            }
            merge_dma_outputs_by_port(&mut outputs);
        }
        if let Some(lease) = lease { self.enabled_task_lease = Some(lease); self.trace_keep_enabled(...); }
        else { self.transact_map(DmaPhase::Disable, &plan.disable_flits, &mut outputs)?; }

        let partitioned = self.partition_batch_outputs(
            outputs, &plan.port_owners, plan.requests.len(), "experimental synchronized SPK")?;
        ...
    }
```

证据链：
- `files/_tmp_m1_runtime.rs`（`/tmp/m1_runtime.rs` 72 行原文，含 hoisted-BeforeSpike 的中间版本）
- `session-5cfbc059` 第 760 行（`runtime.rs` 1915–1961，BeforeSpike **在循环内** + `merge_dma_outputs_by_port(&mut outputs);` + `partition_batch_outputs(..., "experimental synchronized SPK")`）
- `session-3b99986b` 第 4302 行（step 83：把 hoisted BeforeSpike 改成循环内，`new_str` 原文）
- `session-3b99986b` 第 3534 行（turn 30 step 5，函数头 + reuse/lease 分支）

### 3.5 双任务的 flits 构造（按 port 交织）

```rust
// runtime.rs:3034（`files` 与 session-3b99986b 第 3569 行 insert 原文）
fn transfers_from_synchronized_spike_window(
    bodies: &[SpikeBody],
    start: usize,
    count: usize,
) -> Vec<DmaTransfer> {
    let ports = bodies
        .iter()
        .flat_map(|body| {
            body.ticks[start..start + count]
                .iter()
                .flat_map(|tick| tick.units.iter().map(|unit| unit.dma_port))
        })
        .collect::<BTreeSet<_>>();
    ports.into_iter().map(|port| {
        let mut flits = vec![DMA_TRANSACTION_START];
        for tick_index in start..start + count {
            flits.push(DMA_SWITCH_TIME_STEP);
            for body in bodies {
                for unit in body.ticks[tick_index].units.iter().filter(|unit| unit.dma_port == port) {
                    flits.extend_from_slice(&unit.flits);
                }
            }
        }
        flits.push(DMA_TRANSACTION_END);
        DmaTransfer { port, flits: flits.into() }
    }).collect()
}
```

**为什么可以对两个 body 做双层循环**：`plan_synchronized_spike` 已保证两个 body 的 DMA port **两两不相交**（`body_port_owners`），所以某 port 只会有一个 body 贡献 unit；双层循环是「协议上安全、语义上通用」的写法，不依赖顺序假设。

### 3.6 `port_owners` / `sync_ports` / enable-disable 规划怎么用

```rust
// runtime.rs:2122-2135 附近（partition_batch_outputs）
    fn partition_batch_outputs(
        &mut self,
        outputs: Vec<DmaOutput>,
        port_owners: &BTreeMap<u32, usize>,
        request_count: usize,
        operation: &str,
    ) -> Result<Vec<Vec<DmaOutput>>, RuntimeError> {
        let mut partitioned = vec![Vec::new(); request_count];
        for output in outputs {
            let Some(owner) = port_owners.get(&output.port).copied() else {
                let error = DmaError::Protocol(format!(
                    "{operation} returned unowned DMA port {}", output.port));
                self.mark_recovery(format!("{operation} output demultiplex"), &error);
                return Err(error.into());
            };
            partitioned[owner].push(output);
        }
        Ok(partitioned)
    }
```

证据：`session-3b99986b` 第 2128 行（`partition_batch_outputs` 全文）。

语义：**一块板、两条 SPK、一次 DMA round → 一份 `Vec<DmaOutput>` → 用 `port_owners` 反向 demux 回两个 `ExecutionReport`**。`port_owners` 同时是「安全阀」：出现未登记 port 直接判协议错误并进入 recovery（不静默丢数据）。

`sync_ports` 来自 `DARWIN_NODE_RS_EXPERIMENTAL_SPIKE_SYNC_PORTS=2,3`（见 8.3 的 node 环境），并且与 `active_spike_ports` 严格相等校验；`enable_flits/disable_flits` 是两任务的 port→flits 表 merge（`merge_flit_maps`），即「一次 Enable 覆盖两组端口」。

---

## 4. `merge_dma_outputs_by_port()` 的实现语义

### 4.1 三个版本的演进（这条技术债就是面试素材）

**v1（有 bug）：自己补终止符**

```rust
fn merge_dma_outputs_by_port(outputs: &mut Vec<DmaOutput>) {
    let mut merged = BTreeMap::<u32, Vec<u32>>::new();
    for output in outputs.drain(..) {
        let entry = merged.entry(output.port).or_default();
        if !entry.is_empty() && entry.last() == Some(&NODE_REPLY_PORT_END) {
            entry.pop();
        }
        entry.extend(output.flits);
    }
    for entry in merged.values_mut() {
        if entry.last() != Some(&NODE_REPLY_PORT_END) {
            entry.push(NODE_REPLY_PORT_END);
        }
    }
    *outputs = merged.into_iter().map(|(port, flits)| DmaOutput { port, flits }).collect();
}
```

证据：`session-3b99986b` 第 3569 行 insert 原文。

**后果**：NodeReply 编码阶段（`reply.rs:108/114`：`flits.push(NODE_REPLY_PORT_END)`）会再补一次，于是下游看到「终止符之后还有数据」：

```text
RuntimeError: task_output_inference failed for task 1, spike 2:
{'error_info': 'DMA port 2 has data after stream terminator', 'status': 1}
```

证据：`session-3b99986b` 第 4141 行（report.json 原文；`04141.txt` 第 33、36 行）。

**v2（修掉终止符，但每次 extend 可能 realloc）**

```rust
fn merge_dma_outputs_by_port(outputs: &mut Vec<DmaOutput>) {
    let mut merged = BTreeMap::<u32, Vec<u32>>::new();
    for output in outputs.drain(..) {
        merged.entry(output.port).or_default().extend_from_slice(&output.flits);
    }
    *outputs = merged.into_iter().map(|(port, flits)| DmaOutput { port, flits }).collect();
}
```

证据：`files/_tmp_fix_merge.py` 的 `old`；`session-5cfbc059` 第 1617 行。

**v3（最终，两阶段预分配）**

```rust
fn merge_dma_outputs_by_port(outputs: &mut Vec<DmaOutput>) {
    let mut lengths = BTreeMap::<u32, usize>::new();
    for output in outputs.iter() {
        *lengths.entry(output.port).or_default() += output.flits.len();
    }
    let mut merged = lengths
        .into_iter()
        .map(|(port, capacity)| (port, Vec::with_capacity(capacity)))
        .collect::<BTreeMap<_, _>>();
    for output in outputs.drain(..) {
        merged.get_mut(&output.port)
            .expect("length map contains every output port")
            .extend_from_slice(&output.flits);
    }
    *outputs = merged.into_iter().map(|(port, flits)| DmaOutput { port, flits }).collect();
}
```

证据：`files/_tmp_fix_merge.py` 的 `new`；执行结果 `old True / written` + `cargo test` 全绿（`session-5cfbc059` 第 1624 行）。该优化在报告中被列为「Node 输出合并预分配」正式优化项（`session-5cfbc059` 第 2112 行 §1 列表第 2 条）。

### 4.2 为什么必须按 port 合并

1. **协议单位是 (port, flits)**：`DmaOutput { port, flits }`，一个 port 一条 flit 流；NodeReply 把每个 output 编码成一个 unit（`reply.rs:114` push 终止符 ⇒ 每个 unit 尾必须是自己那条流的结尾）。
2. **物理拆分后同一 port 有多段**：窗口 8 + split 2 → 4 段，每段都是独立的 `DmaOutput{port:2,…}`。不合并就会产生 4 个 unit，下游按 unit 解出来的 tick 数就错了。
3. **BTreeMap 保证 port 升序**：输出顺序稳定、可比对（避免 HashMap 顺序导致 trace/raster 抖动）。

### 4.3 为什么不能提前写 `NODE_REPLY_PORT_END`

`0xffff_ffff` 是**流终止符**（`reply.rs:10 pub const NODE_REPLY_PORT_END: u32 = 0xffff_ffff;`，`reply.rs:108/114` 每个 unit 结尾 push 一次），由**编码层唯一负责**。merge 只做「原始 flits 搬运」，一旦 merge 里也 push，编码层再 push 就形成「终止符 + 数据 + 终止符」，解码侧直接抛 `DMA port 2 has data after stream terminator`。

一句话总结（可直接背）：**分层职责——传输层（merge）只管按 port 拼接原始 flits，协议层（reply encode）独占终止符；谁都能写终止符，谁都不能保证只写一次。**

### 4.4 两阶段预分配怎么做的

- 第一趟：`outputs.iter()` 只读，累加每个 port 的总 flits 数 → `lengths: BTreeMap<u32, usize>`；
- 第二趟：`Vec::with_capacity(capacity)` 按总量一次性开缓冲区，然后 `drain(..)` 搬数据；
- 最后重建成新的 `Vec<DmaOutput>`，`port` 升序。

收益：窗口 8/16 时单 port 输出 flits 量级大（几百~几千 u32），v2 的 `extend_from_slice` 会触发多次几何扩容+memcpy；预分配把扩容次数从 O(log n) 降到 0。

---

## 5. `linux_dma.rs`：`transact_coordinated_split` 与多端口协调

### 5.1 常量与设备（ABI 底层）

```rust
// linux_dma.rs:29-38（header 原文，session-5cfbc059 第 206 行）
pub const DMA_BUFFER_BYTES: usize = 4 * 1024 * 1024;
pub const DMA_MAPPING_BYTES: usize = 0x400400;
pub const DMA_STATUS_OFFSET: usize = DMA_BUFFER_BYTES;
pub const DMA_LENGTH_OFFSET: usize = DMA_BUFFER_BYTES + 4;
pub const DMA_RX_CHUNK_BYTES: usize = 8192;
pub const DMA_FLIT_END_MARKER: u32 = u32::MAX;
pub const DMA_TENSOR_END_MARKER: u32 = 0xbb00_0001;
pub const DMA_IOCTL_FINISH_TRANSFER: c_ulong = 0x4004_6161;
pub const DMA_IOCTL_START_TRANSFER: c_ulong = 0x4004_6162;
pub const DMA_IOCTL_TRANSFER: c_ulong = 0x8004_6163;
pub const AXI_REGS_PATH: &str = "/dev/axi-regs";
pub const AXI_REGS_ADDR_TICK: u64 = 1;
pub const AXI_REGS_ADDR_INTER_NODE_SYNC: u64 = 16;
pub const AXI_REGS_ADDR_DMA_TRANSMIT_MODE: u64 = 47;
pub const FOUR_CHANNEL_GLOBAL_SYNC: u32 = 0x0000_8421;
pub const ALL_PRIMARY_CHANNELS_GLOBAL_SYNC: u32 = 0x0000_ffff;
```

```rust
// linux_dma.rs:523-528 —— 4 个物理通道、0..3 的端口号
    pub fn darwin_defaults() -> Vec<Self> {
        vec![
            Self::new(0, "/dev/dma_proxy_rx",  "/dev/dma_proxy_tx"),
            Self::new(1, "/dev/dma_proxy_rx1", "/dev/dma_proxy_tx1"),
            Self::new(2, "/dev/dma_proxy_rx3", "/dev/dma_proxy_tx3"),
            Self::new(3, "/dev/dma_proxy_rx4", "/dev/dma_proxy_tx4"),
        ]
    }
```

板端实测设备节点（`session-3b99986b` 第 95 行 `ls -l` 输出）：`/dev/dma_proxy_rx{,1,3,4}` + `/dev/dma_proxy_tx{,1,3,4}` + `/dev/axi-regs`，8 个字符设备 + AXI regs 齐备。

**DMA2/DMA3 = port 2 / port 3**（top slot0 → port2、bottom slot3 → port3，与 `EXPERIMENTAL_SPIKE_SYNC_PORTS=2,3` 对应）。

### 5.2 ioctl 调用序列（单端口原语）

```rust
// linux_dma.rs:2379-2400 附近（session-61d2aee0 第 299 行原文）
fn transfer(fd: c_int, operation: &'static str) -> Result<(), DmaError> {
    ioctl_zero(fd, DMA_IOCTL_TRANSFER, operation)
}
fn start_transfer(fd: c_int, operation: &'static str) -> Result<(), DmaError> {
    ioctl_zero(fd, DMA_IOCTL_START_TRANSFER, operation)
}
fn finish_transfer(fd: c_int, operation: &'static str) -> Result<(), DmaError> {
    ioctl_zero(fd, DMA_IOCTL_FINISH_TRANSFER, operation)
}
fn ioctl_zero(fd: c_int, request: c_ulong, operation: &'static str) -> Result<(), DmaError> {
    let result = unsafe { ioctl(fd, request, 0 as c_int) };
    if result < 0 { return Err(last_os_error(operation)); }
    Ok(())
}
```

**TX 一次传输的实际序列**（由 `send_all` ≈ 以下三步构成，函数体在 dump 中未展开）：

```text
write_length(tx_addr, bytes)          # 写 DMA_LENGTH_OFFSET
  → 逐 chunk 写 flits（每 chunk ≤ DMA_BUFFER_BYTES = 4 MiB）
  → transfer(tx_fd, "...")            # DMA_IOCTL_TRANSFER 0x80046163 启动搬数
  → check_status(port, tx_addr, Tx)   # 读 DMA_STATUS_OFFSET
```

`check_status`（原文，见 5.4）就是**读 status 寄存器判 TX/RX 结果**的地方，`linux_dma.rs:2055 check_status(port, address, TransferDirection::Tx)?;`（`session-61d2aee0` 第 202 行 grep）。

### 5.3 `transact_coordinated_split`：多端口协调

**入口条件**（不是所有 phase 都走协同拆分）：

```rust
// linux_dma.rs:1763-1789（session-3b99986b 第 3497 行原文）
fn transfers_fit_one_tx_chunk(transfers: &[DmaTransfer], frame: bool) -> bool {
    transfers.iter().all(|transfer| {
        let framing_words = usize::from(frame).saturating_mul(2);
        transfer.flits.len().checked_add(framing_words)
            .and_then(|words| words.checked_mul(4))
            .is_some_and(|bytes| bytes > 0 && bytes <= DMA_BUFFER_BYTES)
    })
}
fn should_use_coordinated_split(
    mode: MultiPortDmaMode, rx_strategy: RxStrategy, wait_for_reply: bool,
    phase: &DmaPhase, transfers: &[DmaTransfer], frame: bool,
) -> bool {
    mode == MultiPortDmaMode::CoordinatedSplit
        && rx_strategy == RxStrategy::SplitPhase
        && wait_for_reply
        && !transfers.is_empty()
        && phase_supports_coordinated_split(phase)
        && transfers_fit_one_tx_chunk(transfers, frame)
}
```

`phase_supports_coordinated_split` 白名单（`linux_dma.rs:1759`）：`DmaPhase::Enable | DmaPhase::Spike { .. } | DmaPhase::Disable`；`DmaPhase::Spike { ticks } => Some(*ticks)`（`:1025`）——**拆分只对 Spike 带 tick 语义，其它 phase 没有 tick 概念**。

模式来自 env：

```rust
const MULTI_PORT_DMA_MODE_ENV: &str = "DARWIN_NODE_RS_MULTI_PORT_DMA_MODE";
// parse: "coordinated-split" → CoordinatedSplit；"workers" | "scoped-workers" → ScopedWorkers
// 非法值报: "invalid {MULTI_PORT_DMA_MODE_ENV}={other:?}; expected coordinated-split or scoped-workers"
```

证据：`session-fd914cef` 第 353 行 / 第 161 行；`linux_dma.rs:174-213`（`session-fd914cef` 第 227 行 grep 的行号表）。

**函数骨架（原文，含 port 排序与状态机）**：

```rust
// linux_dma.rs:660(731) transact_coordinated_split
    fn transact_coordinated_split(
        &mut self,
        phase_name: &str,
        ticks: Option<usize>,
        transfers: &[DmaTransfer],
        frame: bool,
        end_marker: u32,
    ) -> Result<Vec<DmaOutput>, DmaError> {
        let participants = transfers.len();
        let finish_indices =
            coordinated_finish_indices(participants, self.coordinated_finish_order);
        let mut states = transfers.iter().map(|transfer| CoordinatedTransfer {
            port: transfer.port,
            input_flits: transfer.flits.len(),
            tx_flits: if frame { Cow::Owned(frame_transaction(&transfer.flits)) }
                      else     { Cow::Borrowed(transfer.flits.as_ref()) },
            started: Instant::now(),
            rx_started: None,
            breakdown_origin: None,
            breakdown: None,
            tx_started: None,
            tx_us: 0,
            output: Vec::new(),
            done: false,
        }).collect::<Vec<_>>();
        states.sort_by_key(|state| state.port);
        ...
```

证据：`session-fd914cef` 第 221 行（turn 2 step 10 原文，截断于 `states.sort_by_key` 之后）。

**TX 阶段（端口逐个 arm→start→判 status）**，行号锚点：

```text
linux_dma.rs:790   arm_receive_chunk(...)                   # 先 arm RX
linux_dma.rs:827   start_transfer(channel.tx_fd, "start coordinated DMA TX")
linux_dma.rs:836   finish_transfer(channel.tx_fd, "finish coordinated DMA TX")
linux_dma.rs:837   check_status(port, address, TransferDirection::Tx)?
```

证据：`session-61d2aee0` 第 202 行 grep 输出（这 4 行是当时 `linux_dma.rs` 的真实行号）。> **资料未覆盖**：`linux_dma.rs:800–845` 的 TX 循环逐行原文在 transcript 中被 2000 字符截断截掉，只能由这 4 个行号锚点 + 函数语义还原；不要对面试官声称「逐行原文在此」。

**RX 阶段三态（这是优化重点，有完整原文）**：

```rust
// linux_dma.rs:853-1020 附近（files/..._linux_dma.rs 提取原文）
        if self.coordinated_rx_completion == CoordinatedRxCompletion::SingleHelper
            && states.len() == 2
        {
            // Main thread performs the first FINISH itself; one persistent
            // helper concurrently performs the second FINISH.  This avoids the
            // two-worker channel round-trips of the all-workers mode while
            // still overlapping the short second RX tail with the long first RX.
            let main_index = finish_indices[0];
            let helper_index = finish_indices[1];
            let (helper_port, helper_job) = { ... RxCompletionJob { fd: channel.rx_fd, address: ..., end_marker, breakdown_origin, breakdown: state.breakdown.take() } ... };
            let workers = self.persistent_rx_workers.as_ref().ok_or_else(|| {
                DmaError::Protocol("single-helper RX completion is enabled without initialized workers".to_string())
            })?;
            workers.submit(helper_port, helper_job)?;
            let main_receive = receive_until_marker_split_phase(
                state.port, channel.rx_fd, channel.rx_map.as_ptr() as usize,
                end_marker, state.breakdown_origin, state.breakdown.take());
            let helper_receive = workers.collect(helper_port);
            ...
            states[main_index].done = true;
            states[helper_index].done = true;
        } else if self.coordinated_rx_completion == CoordinatedRxCompletion::PersistentWorkers
            && states.len() > 1
        {
            let jobs = states.iter_mut().map(|state| { ... }).collect::<Result<Vec<_>, DmaError>>()?;
            let mut completed = self.persistent_rx_workers.as_ref()
                .ok_or_else(|| DmaError::Protocol(
                    "persistent RX completion is enabled without initialized workers".to_string()))?
                .complete(jobs)?;
            for state in &mut states {
                let receive = completed.remove(&state.port).ok_or_else(|| DmaError::Protocol(
                    format!("persistent RX worker returned no result for port {}", state.port)))?;
                state.output = receive.flits;
                state.breakdown = receive.breakdown;
                state.done = true;
            }
        } else {
            while states.iter().any(|state| !state.done) {
                for &index in &finish_indices {
                    let state = &mut states[index];
                    if state.done { continue; }
                    state.done = finish_receive_chunk_split_phase(
                        state.port, channel.rx_fd, channel.rx_map.as_ptr() as usize,
                        end_marker, state.breakdown_origin, &mut state.breakdown, &mut state.output)?;
                }
                for state in states.iter_mut().filter(|state| !state.done) {
                    arm_receive_chunk(channel.rx_fd, channel.rx_map.as_ptr() as usize,
                                      state.breakdown_origin, &mut state.breakdown)?;
                }
            }
        }
```

证据：`files/..._linux_dma.rs`（140 行原文，正是这段）；同一段 diff 见 `session-5cfbc059` 第 110 行（`+` 行）。

**为什么有这三种模式（面试可以讲动机）**

| 模式 | 语义 | 动机 |
|---|---|---|
| `sequential`（默认） | 主线程按 `finish_order`（ascending/descending）轮询每个 port 的 FINISH，谁没好就继续 arm | 零线程、零调度开销；但两次 FINISH 串行，尾部无法重叠 |
| `persistent-workers` | 每 port 一个常驻 worker，主线程一次性 `complete(jobs)` 收全部 | 彻底并行；代价是每轮 mpsc 往返（N 次 submit + N 次 collect） |
| `single-helper` | 主线程自己 FINISH 第一个 port，**只把第二个 port 交给 1 个 helper** | 注释原文写明：省掉 all-workers 的两次 channel 往返，同时让「短的第二个 RX 尾巴」与「长的第一个 RX」重叠 |

**注意**：`single-helper` 是候选方案，实测被判定为**劣于 reference 不采纳**——`session-fd914cef` 第 82 行测试直接断言 `assertFalse(result["accept_parallel_completion_optimization"])`，并且报告里 `20260827-ncars-persistent-rx-completion` 的 candidate `aggregate_speedup=1.8806` vs reference `1.9198`。这段是「敢做 A/B、敢否掉自己优化」的最佳面试证据。

`Drop` 收尾（防止 worker 持有已 unmap 的 RX 描述符）：

```rust
impl Drop for LinuxDma {
    fn drop(&mut self) {
        // Workers hold raw RX descriptors supplied by the active transaction.
        // Stop them before Channel drops unmap buffers and close those descriptors.
        self.persistent_rx_workers.take();
    }
}
```

证据：`session-5cfbc059` 第 110 行 diff 尾。

### 5.4 超时与错误处理

```rust
// check_status（session-61d2aee0 第 299 行原文）
fn check_status(port: u32, address: usize, direction: TransferDirection) -> Result<(), DmaError> {
    let status = unsafe { std::ptr::read_volatile((address + DMA_STATUS_OFFSET) as *const u32) };
    match status {
        0 | 1 => Ok(()),
        2 => Err(match direction {
            TransferDirection::Tx => DmaError::TxTimeout { port },
            TransferDirection::Rx => DmaError::RxTimeout { port },
        }),
        3 => Err(DmaError::Io {
            operation: match direction { Tx => "DMA TX", Rx => "DMA RX" },
            ...
```

**status 码语义**：`0/1 = 未启动/完成(OK)`、`2 = 超时`、`3 = 错误`。这与驱动 ABI 设计文档里的定义完全一致（`docs/2026-08-29_driver-batch-strategy.md`：`uint32_t status[4]; /* 0 pending, 1 done, 2 timeout, 3 error */`）。

RX 侧还有独立的 end-marker 校验（超时的一种软形式）：

```rust
    Err(DmaError::Protocol(format!(
        "port {port} did not return DMA end marker 0x{end_marker:08x}")))
```

错误向上映射（`RuntimeError::error_code()`，`session-5cfbc059` 第 586 行）：

```rust
            Self::Dma(DmaError::Timeout { .. } | DmaError::TxTimeout { .. } | DmaError::RxTimeout { .. })
                => ErrorCode::Timeout,
            Self::Dma(DmaError::Safety(_)) => ErrorCode::PermissionDenied,
            Self::Dma(_) => ErrorCode::StepError,
```

> **资料未覆盖**：`ErrorCode` 的数值枚举（所以「error code 7」对应哪个变体无法从 dump 唯一确定）。可确定的是：DMA 类错误不会落到 `InvalidArgument`，且板端回报 `status: 1`（失败）。

---

## 6. 正确性校验链

### 6.1 `summarize_output()` 返回什么（原文）

```python
# runners/probe_ncars_data_parallel.py 的公共工具（session-3b99986b 第 5038 行 / session-5cfbc059 第 574 行）
def summarize_output(
    output: dict[str, Any], output_class_map: dict[int, int] | None = None
) -> dict[str, Any]:
    wire_output_ticks = [[int(v) for v in tick] for tick in output["output_ticks"]]
    raw_output_ticks = [sorted(tick) for tick in wire_output_ticks]      # ← 每 tick 内部排序
    if output_class_map is None:
        output_ticks = raw_output_ticks
    else:
        output_ticks = []                                                 # ← 编译 ID → 类别 ID
        for tick in raw_output_ticks:
            try:
                output_ticks.append(sorted(output_class_map[v] for v in tick))
            except KeyError as error:
                raise AssertionError(f"unknown compiled output ID {int(error.args[0])}") from error
    read_values = [int(v) for v in output["read_values"]]
    max_output_id = (max(output_class_map.values()) if output_class_map
                     else max((v for tick in output_ticks for v in tick), default=-1))
    output_counts = [0] * (max_output_id + 1)
    for tick in output_ticks:
        for value in tick:
            output_counts[value] += 1
    prediction = first_argmax(read_values) if read_values else first_argmax(output_counts)
    return {
        "semantic_sha256": semantic_sha256(raw_output_ticks, read_values),
        "class_semantic_sha256": semantic_sha256(output_ticks, read_values),
        "wire_order_sha256": semantic_sha256(wire_output_ticks, read_values),
        "raw_output_raster": raw_output_ticks,
        "output_raster": output_ticks,
        "output_ticks": len(output_ticks),
        "output_events": sum(map(len, output_ticks)),
        "output_counts": output_counts,
        "read_values": read_values,
        "prediction": prediction,
        "spike_reply_bytes": int(output["spike_reply_bytes"]),
        "read_reply_bytes": int(output["read_reply_bytes"]),
        "read_records": output["read_records"],
    }
```

**三个 sha 的差别（面试常问）**：
- `wire_order_sha256`：保留线上原始顺序（最严格，能抓出「同 tick 内事件顺序变了」）；
- `semantic_sha256`：每 tick 内排序后再哈希（抓「集合等价但不允许乱序」的场景）；
- `class_semantic_sha256`：映射到类别 ID 后排序哈希（跨编译/重排后仍然可比）。

### 6.2 `raster_summary()` —— 全流对比

```python
# 公共工具（session-3b99986b 第 5044 行）
def raster_summary(ticks: list[list[int]], classes: int) -> dict[str, Any]:
    counts = [0] * classes
    for tick in ticks:
        for class_id in tick:
            counts[class_id] += 1
    wire = json.dumps(ticks, separators=(",", ":")).encode("ascii")
    return {
        "ticks": len(ticks),
        "events": sum(map(len, ticks)),
        "counts": counts,
        "prediction": max(range(classes), key=counts.__getitem__),
        "raster_sha256": hashlib.sha256(wire).hexdigest(),
    }
```

这就是 probe 输出里 `tasks.top/bottom` 的形状：`raster_sha256` + `counts` + `prediction` + `ticks/events`。

### 6.3 逐 tick 怎么比、`all_exact` 怎么来

比较是**逐 tick、逐字段**的：

| 检查项 | 来源 | 判据 |
|---|---|---|
| `raster_sha256` | `raster_summary()` 全 105 tick 拼串 sha256 | 与 oracle/golden 完全一致 |
| `counts` vs `expected_counts` | `output_counts`（分类计数向量） | 逐元素相等（`require_exact_output_counts=True`，见 `matches_reference`） |
| `prediction` | `first_argmax(read_values or counts)` | 与 `expected_prediction` 相等 |
| `read_values` | DMA read 回读值 | 与 `expected_read_values` 相等 |

因为 `run_mode` 是「**按 chunk 请求、按 tick 累积**」，所以 chunk=1/2/4/8/16 得到的 `accumulated[name]` 形状完全相同（都是 105 行），可以直接与 chunk=1 的 baseline 逐 tick 对拍——**这也是「窗口合并不改变语义」的证明方式**。

`all_exact` 是**汇总侧**在逐 run 检查全部通过后置 true（报告 schema：`"dp_uncached": {"all_exact": true, "checks": 10}`，`checks` = 该模式的检查次数）。

证据：`session-96be583d` 第 595 行 report.json 原文（`correctness` / `oracle_raster_sha256` / `initial|resident|final_resources`）；`docs/M1_WINDOW_MERGE_DETAILED_REPORT_ZH.md` §2.3 的判定条文（`session-3b99986b` 第 4780 行）。

> **资料未覆盖**：`all_exact` 的计算代码不在本次 dump（位于 `tools/analyze_m1_parallel_completion.py`，该文件只出现文件名与 10352 字节大小，见 `session-96be583d` 第 535 行 `ls -la`）。

### 6.4 资源归零

每个 block 记录三段资源：

```json
"initial_resources":   {"task_ids": [],      "used_cores": 0},
"resident_resources":  {"task_ids": [1, 2],  "used_cores": 116},
"final_resources":     {"task_ids": [],      "used_cores": 0}
```

证据：`session-96be583d` 第 595 行；`session-5cfbc059` 第 1919 行（4 个 block 连续 pass 的紧凑打印）。

**116 = 58 × 2**：每个副本占 58 core，两个副本共驻 116 core；结束必须回到 0。测试断言：

```python
self.assertEqual(result["resources"]["final"]["task_ids"], [])
self.assertEqual(result["resources"]["final"]["used_cores"], 0)
```

证据：`session-61d2aee0` 第 82 行（`tests/test_archived_results.py` 新增用例）。

板端额外校验（`docs/2026-08-28_M1-stable-window-2-4-8-report.md` §6）：结束后无 `DarwinOS-Node` / `darwin-node-lab` 进程、`/run/lock/darwin-node-rs.lock` 无 holder、DMA/AXI 无 owner。锁的仲裁也在 runner 里做了真实实现：

```python
def remote_lock_holders(host: str) -> list[int]:
    """Return board PIDs holding the Rust Node exclusive lock.

    The lock file is the real arbitration point.  pgrep by binary name is not
    sufficient because other Rust Node builds use names such as
    ``hyy-three-app-m1-node-*`` and still hold /run/lock/darwin-node-rs.lock.
    """
    result = subprocess.run(ssh_command(host, "fuser", "/run/lock/darwin-node-rs.lock"), ...)
```

证据：`files/..._run_ncars_dp_trace_matrix.py`（17-36 行原文）。

### 6.5 task 隔离怎么验证（不同输入流 / task state / label）

1. **不同输入流**：`frames[top_slot]` 与 `frames[bottom_slot]` 必须是两个**不同**的 N-CARS 样本（`distinct_input: true`，report 的 `parameters` 字段；`session-3b99986b` 第 3339/3375 行），并且 `len(frames[top]) == len(frames[bottom])` 断言（`probe:281`）。probe 里还有 `assert task_id == TASK_IDS[name]`（`:346`）防止串任务。
2. **task state 隔离**：`task_snapshots` 里带每个 task 自己的 `time_parity / tick_length / scheduled_tick_count`；plan 阶段要求两条 SPK 的这三项**全部相等**才允许合并（不相等直接报 `SPK tick counts differ` / `tick lengths differ` / `time parity differs`），执行完再**逐 task** 更新 parity 与 `scheduled_tick_count`——即「物理同一 round，状态各自推进」。
3. **port 级硬隔离**：`port_owners` 双向校验（plan 静态表 + body 实际端口），任何 port 被两个 task 同时使用直接拒绝：`"DMA port {port} is shared by SPK requests {owner} and {index}"`。
4. **label / 输出归属**：`partition_batch_outputs` 用 `port_owners` 把每个 `DmaOutput` 送回 owner 的 `ExecutionReport`；未登记 port 触发 recovery（`"experimental synchronized SPK returned unowned DMA port {}"`）。
5. **label 本身**：分类标签由 `output_maps[name]`（编译 ID → 类别 ID）分别映射，top/bottom 各自一套；mapping 缺失即 `AssertionError("unknown compiled output ID …")`。

---

## 7. DMA 硬件 TX timeout：真实错误与触发条件

### 7.1 三层错误字符串（从底层到板端）

| 层 | 字符串原文 | 证据 |
|---|---|---|
| Rust `DmaError` Display | `"DMA TX on port {port} timed out"` | `dma.rs:86`（`session-3b99986b` 第 4165 行原文） |
| 同级 | `"DMA port {port} timed out"` / `"DMA RX on port {port} timed out"` | `dma.rs:85/87` |
| proxy status 触发 | `status == 2` → `TxTimeout{port}` / `RxTimeout{port}`；`status == 3` → `DmaError::Io` | `check_status` 原文（5.4） |
| 单测断言 | `assert!(detail.contains("DMA TX on port 2 timed out"));` | `linux_dma.rs:2478` |
| 板端/Cluster 面 | `{'error_info': 'Node returned error code 7 for Spk', 'status': 1}` | report.json（`session-3b99986b` 第 4243 行） |

`DmaError` 完整枚举（`dma.rs:64-101` 原文）：

```rust
pub enum DmaError {
    MissingPort(u32),
    InvalidLength { port: u32, bytes: usize },
    Io { operation: &'static str, detail: String },
    Timeout { port: u32 },
    TxTimeout { port: u32 },
    RxTimeout { port: u32 },
    Protocol(String),
    Safety(String),
}
impl fmt::Display for DmaError { ...
            Self::Timeout { port }   => write!(f, "DMA port {port} timed out"),
            Self::TxTimeout { port } => write!(f, "DMA TX on port {port} timed out"),
            Self::RxTimeout { port } => write!(f, "DMA RX on port {port} timed out"),
            Self::Protocol(detail)   => write!(f, "DMA protocol error: {detail}"),
            Self::Safety(detail)     => write!(f, "DMA safety check failed: {detail}"),
```

### 7.2 触发条件（实测矩阵）

| chunk_ticks | 是否拆分（split） | 结果 | 证据 |
|---:|---|---|---|
| 1 | — | PASS（baseline，1.65x~1.75x） | README §1 |
| 2 | —（`len == split` → `use_split=false`） | PASS，约 1.83x~1.85x | `docs/M1_WINDOW_MERGE_RESULT.md` 表首行 |
| 3 | 未拆分（当时无此代码） | **DMA TX timeout** | `docs/M1_WINDOW_MERGE_RESULT.md`：「`chunk_ticks=3/4/5` 在当前 N-CARS 58-core 模型上触发 DMA TX timeout」 |
| 4 | 未拆分 | **失败**：`error code 7 for Spk`, `status: 1`；资源残留 `2 task / 116 core` | `session-3b99986b` 第 4243 行完整 traceback + report |
| 5 | 未拆分 | **失败**：`task_output_inference failed for task 1, spike 3: … error code 7 …` | `session-3b99986b` 第 3339 行 |
| 4 / 8 / 16 | `SYNC_SPLIT_TICKS=2` | **全部 PASS**，`all_exact=true`，`0 task / 0 core` | `docs/M1_WINDOW_MERGE_RESULT.md` 表 + 证据目录 `…-chunk4-split-runtime3` / `-chunk8-split-runtime` / `-chunk16-split-runtime` |
| 8 | split=2 + compact RPC | PASS，window8 uncached 1.937 | `docs/2026-08-28_M1-stable-window-2-4-8-report.md` |

**判据**：`transfers_fit_one_tx_chunk()` 只检查 4 MiB 容量，窗口 4/8/16 的 flits 远小于 4 MiB 却仍然 timeout ⇒ **瓶颈不在 buffer 大小，而在「单次 DMA 事务里塞的 tick 数 / 硬件 spike 引擎的时间步预算」**。这是本项目最重要的硬件边界结论。

### 7.3 为什么「未拆分窗口」会 timeout，而「拆 2 tick」不会

- 未拆分：`run_spike` 把 N 个 tick 的 `DMA_SWITCH_TIME_STEP` 全塞进 **一个** transaction（一对 START/END），硬件端把 N 个时间步当作一次连续突发；N>2 时引擎来不及在事务内消费，status 置 2 → `TxTimeout`。
- 拆分后：每个 slice 独立 `DMA_TRANSACTION_START … ticks … DMA_TRANSACTION_END`，且**每个 slice 前后都有 `BeforeSpike/AfterSpike` 的 AXI 同步**，硬件每次只看到一个 2-tick 的短事务。

文档原话（可直接引用）：「大 `chunk_ticks` 不再一次性写入 DMA，而是按 `DARWIN_NODE_RS_SYNC_SPLIT_TICKS`（默认 2）拆成多个物理 SPK 子传输」（`docs/M1_WINDOW_MERGE_RESULT.md`「拆分实现要点」）。

### 7.4 修复路径上的第二个坑：AXI 同步状态

第一版把 `BeforeSpike` 放在循环外（一次窗口一次同步），结果第二个 slice 在「错误同步状态」下启动 → 同样报 `DMA TX on port 2 timed out`。修复 = 把 `BeforeSpike` 搬进循环（见 2.2 的三次 patch）。文档原文：

```text
1. **AXI 同步状态**：如果只在整窗口前做一次 `BeforeSpike`、之后才做 `AfterSpike`，
   那么第二个物理子传输会在错误的同步状态下启动，导致：
   DMA TX on port 2 timed out
   修复方法：**每个物理子传输都必须独立执行 `BeforeSpike` / `AfterSpike`**。
```

（`docs/M1_WINDOW_MERGE_DETAILED_REPORT_ZH.md` §4.3）

---

## 8. 编译 / 部署链

### 8.1 交叉编译目标与工具链（README §5 原文）

```bash
# 1. 在 lab-host 上构建 Node（armv7，focal sysroot）
cd darwin-node-rs
export PATH="/home/user/.cargo/bin:$PATH"
export CARGO_TARGET_DIR=/home/user/m1-dp-repro-20260825-02/target-node-bullseye2
export CARGO_TARGET_ARMV7_UNKNOWN_LINUX_GNUEABIHF_LINKER=/home/user/arm-cross-debs/extracted/usr/bin/arm-linux-gnueabihf-gcc-15
export RUSTFLAGS="-C link-arg=-B/home/user/arm-focal-sysroot/usr/arm-linux-gnueabihf/lib -C link-arg=--sysroot=/home/user/arm-focal-sysroot"
cargo build --release --target armv7-unknown-linux-gnueabihf --features linux-dma,zmq --locked

# 2. 构建 Cluster
cd ../darwin-cluster-rs
cargo build --release --features zmq --locked
```

等效写法（实际跑过的命令）：

```bash
CARGO_TARGET_DIR=/home/user/m1-dp-repro-20260825-02/target-node-bullseye2 \
cargo build --release --target armv7-unknown-linux-gnueabihf --features linux-dma,zmq --locked
```

证据：`session-96be583d` 第 654、672 行（工具调用原文）。

`.cargo/config`：

```toml
[target.armv7-unknown-linux-gnueabihf]
linker = "scripts/arm-linker.sh"
```

证据：`session-96be583d` 第 631 行（「--- cargo config ---」段）。

`scripts/arm-linker.sh` 的演进（让它可注入编译器/系统根，便于 focal / bullseye 两套 sysroot 切换）：

```diff
 repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
 toolchain="$repo/.toolchain/arm-focal"
+compiler=${DARWIN_ARM_CC:-$toolchain/usr/bin/arm-linux-gnueabihf-gcc-15}
+sysroot=${DARWIN_ARM_SYSROOT:-$toolchain}

-exec "$toolchain/usr/bin/arm-linux-gnueabihf-gcc-15" \
-    --sysroot="$toolchain" "$@"
+exec "$compiler" --sysroot="$sysroot" "$@"
```

证据：`session-96be583d` 第 631 行 diff 原文。工具链实体：`.toolchain/arm-focal -> /home/user/arm-cross-debs/extracted`（symlink），里面有 `arm-linux-gnueabihf-gcc-15`（2.28 MB，2026-03-23）。

**focal sysroot 的由来**（Focal = Ubuntu 20.04，glibc 2.31）：

```bash
printf '%s\n' 'exec /home/user/arm-cross-debs/extracted/usr/bin/arm-linux-gnueabihf-gcc-15 \
  -B/home/user/arm-focal-sysroot/usr/arm-linux-gnueabihf/lib \
  -Wl,--sysroot=/home/user/arm-focal-sysroot "$@"'
```

证据：`session-3b99986b` 第 2790 行。目录证据：`/home/user/arm-focal-sysroot`（Apr 12 2020）、`/home/user/arm-cross-debs/extracted`、`target-node-focal*`（`session-3b99986b` 第 3129 行）。

### 8.2 glibc 约束：板端 2.32，二进制最高只能到 2.30

| 事实 | 证据 |
|---|---|
| 板端 runtime glibc = **2.32** | 板端 `ldd` 输出：`GNU C Library (GNU libc) stable release version 2.32.`（`session-3b99986b` 第 2659 行） |
| 合格二进制最高依赖 **GLIBC_2.30** | `readelf --version-info` 输出序列 `2.9 … 2.28 2.29 2.30`（`session-3b99986b` 第 3724 行；`session-5cfbc059` 第 1817 行） |
| 另一轮更保守的门禁要求 **2.29** | 「本次二进制最高依赖 `GLIBC_2.29`。若看到 `GLIBC_2.33/2.34/2.39`，说明错误地链接到了 Host 当前 glibc，不能上传运行。」（`session-96be583d` 第 607 行） |
| 反面证据（链错 host glibc） | `/tmp/darwin-node-rs-dp-trace-ab-550145: /lib/libc.so.6: version 'GLIBC_2.33' not found (required by …)` + `2.34` + `2.39`（`session-3b99986b` 第 3706 行） |

**为什么强调 2.30 < 2.32**：二进制可以跑在更新的板端 glibc 上（向后兼容），不能反过来。所以编译必须用 **focal(2.31) 或更老** 的 sysroot，绝不能落到 host 的 2.39。

门禁命令：

```bash
arm-linux-gnueabihf-readelf --version-info \
  "$M1_ROOT/darwin-node-rs/target-bullseye-arm/armv7-unknown-linux-gnueabihf/release/darwin-node-lab" \
  | grep -o 'GLIBC_[0-9.]*' | sort -Vu | tail
```

### 8.3 feature flags 与二进制放置

- feature：**`--features linux-dma,zmq --locked`**（Node）；Cluster 只需 `--features zmq --locked`。证据：`session-96be583d` 第 654/672 行、README §5。
- 漏编 feature 的自检：`"若 --help 没有 serve，说明漏编了 --features linux-dma,zmq；此时不要启动硬件测试。"`（`session-96be583d` 第 607 行）。
- 产物路径（两种约定都用过）：
  - `$M1_ROOT/target-node-bullseye2/armv7-unknown-linux-gnueabihf/release/darwin-node-lab`（runner `--node-binary` 用的就是这个）
  - `$M1_ROOT/darwin-node-rs/target/armv7-unknown-linux-gnueabihf/release/darwin-node-lab`（同一 SHA，`session-3b99986b` 第 3724 行两个路径 sha 相同：`dae30579…`）
  - Cluster：`$M1_ROOT/darwin-cluster-rs/target/release/darwin-cluster-lab`（host x86 上原生跑）
- 上传 + 板端 ABI 门禁：

```bash
scp -q "$M1_ROOT/.../darwin-node-lab"  root@192.0.2.35:/tmp/darwin-node-m1-<rev>-bullseye
ssh root@192.0.2.35 'chmod 755 /tmp/darwin-node-m1-… && sha256sum /tmp/darwin-node-m1-… && /tmp/darwin-node-m1-… --help | grep serve'
```

### 8.4 `git_head` 校验（以及 null 的含义）

```python
def git_head(repo: Path) -> str | None:
    result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, text=True,
                            capture_output=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else None
```

证据：`files/_tmp_fix_git_head.py`（原文）。原来是 `check=True`，**在「二进制是从别处拷来的、目录不是 git repo」时会直接抛异常把整轮测试打断**，所以改成返回 `None`。

报告里的实证：

```json
"cluster": { "git_head": "7f4c0e860f42d969ac0c0189f915f438171e9ec7", "sha256": "cd8f9e1d…" },
"node":    { "git_head": null, "sha256": "76541912…" }
```

证据：`session-96be583d` 第 595 行。**Node 侧 `null` 是符合预期的**（armv7 产物不在 git 工作树里，靠 `sha256` 做身份绑定）。所以「git_head 校验」在本项目里是 `sha256 + 可选 git_head` 的双轨，不是硬依赖。

本机分支/HEAD（用于代码考古定位）：`feat/ncars-window-merge` / `93d67b56974248e4aca3f7b2f44132b9599f41c8`（`session-3b99986b` 第 4569 行）。

### 8.5 Node 运行时环境变量（一次 Enable / 一次同步的开关全在这）

```python
# runners/run_ncars_dp_trace_matrix.py:241-249（git diff 原文）
        "DARWIN_NODE_RS_PARALLEL_BATCH_WAIT_US": "0",
        "DARWIN_NODE_RS_EXPERIMENTAL_SPIKE_SYNC_PORTS": "2,3",
        "DARWIN_NODE_RS_EXPERIMENTAL_KEEP_ENABLED": "1",
+       "DARWIN_NODE_RS_SYNC_SPLIT_TICKS": "2",
        "DARWIN_NODE_RS_QUIET_SUCCESS": "1",
```

证据：`session-3b99986b` 第 4399 行（`git diff` 原文，行号 `247`）。其它相关 env：`DARWIN_NODE_RS_MULTI_PORT_DMA_MODE`、`DARWIN_NODE_RS_COORDINATED_RX_COMPLETION`、`DARWIN_NODE_RS_COORDINATED_FINISH_ORDER`（见 5.3/5.5）。

板端启动实况（`node.log` 原文）：

```text
rust-node ready: listen=tcp://192.0.2.35:9217 data=tcp://192.0.2.37:49389 manage=tcp://192.0.2.37:49390
dma=linux-dma dma_ports=4 max_parallel_batch=2 batch_wait_us=0 deploy_cache_bytes=0
experimental_spike_sync_ports=Some([2, 3]) experimental_keep_enabled=true success_log=false
```

证据：`session-fd914cef` 第 109 行。**这行日志就是「4 端口 / 双 task 并行 / keep-enabled」的运行时证据。**

---

## 9. 紧凑 RPC（`rust_task_infer_many_v2` / `compact_rpc.rs`）

### 9.1 改了什么

原路径：`rust_task_infer_many`，body 是 **JSON**：

```python
body = json.dumps(task_ticks, separators=(",", ":")).encode("ascii")
header = {"api_name": "rust_task_infer_many",
          "args": {"task_ids": task_ids, "control_cache": control_cache},
          ... "bytes_info": {"total_len": len(body), ...}, "bytes_lens": [len(body)]}
wire = struct.pack("<Q", len(header_bytes)) + header_bytes + body
```

证据：`session-3b99986b` 第 4454 行（`DataParallelInferenceClient.infer` 原文）。

新路径 `rust_task_infer_many_v2`：**保留 JSON envelope，只把 body 换成紧凑二进制**（文件头注释原文）：

```rust
//! Compact binary RPC body codec for `rust_task_infer_many_v2`.
//!
//! This is a Rust-Cluster-only private path. It keeps the JSON envelope but
//! replaces the JSON body with a small endian-neutral binary layout, reducing
//! Host<->Cluster JSON encode/decode and string allocation on the measured path.
pub const COMPACT_RPC_VERSION: u8 = 1;
```

编码格式（`files/..._compact_rpc.rs` 原文）：

```rust
pub fn encode_task_ticks(task_ticks: &[Vec<Vec<u64>>]) -> Vec<u8> {
    let mut out = Vec::new();
    out.push(COMPACT_RPC_VERSION);            // 1 byte 版本
    push_u32(&mut out, task_ticks.len() as u32);
    for ticks in task_ticks {
        push_u32(&mut out, ticks.len() as u32);   // tick_count
        for tick in ticks {
            push_u32(&mut out, tick.len() as u32); // event_count
            for id in tick { out.extend_from_slice(&id.to_le_bytes()); }  // u64 LE
        }
    }
    out
}
```

输出侧 `encode_outputs` 同构：`spk_id(u32) / request_id(u64) / spike_reply_bytes / read_reply_bytes / output_ticks(嵌套 len+u64) / read_values / read_records(7×u32+u64) / prediction(tag 0|1 + u32)`。

解码侧做了三道防御（面试可讲「自己写二进制协议要防什么」）：

```rust
    if version != COMPACT_RPC_VERSION { return Err(invalid_data(format!("compact RPC version {version} is not supported"))); }
    if task_count > crate::task_service::MAX_TASK_CREATE_BATCH { return Err(invalid_data(format!("compact RPC task count {task_count} exceeds limit"))); }
    let mut ticks = Vec::with_capacity(tick_count.min(1_000_000));       // 上限钳制，防 OOM
    let mut tick  = Vec::with_capacity(event_count.min(64 * 1024));
    if !cursor.is_empty() { return Err(invalid_data("compact RPC request has trailing bytes")); }  // 拒绝尾随字节
```

```rust
    fn u32(&mut self) -> Result<u32> {
        let end = self.offset.checked_add(4).ok_or_else(|| invalid_data("compact RPC offset overflow"))?;
        let bytes = self.bytes.get(self.offset..end).ok_or_else(|| invalid_data("compact RPC u32 is truncated"))?;
        self.offset = end;
        Ok(u32::from_le_bytes(bytes.try_into().expect("length checked")))
    }
```

runner 侧开关（同会话 A/B 交替）：

```python
    parser.add_argument("--rpc-modes", nargs="+", choices=("json", "compact"), default=None)
    if args.rpc_modes is None:
        args.rpc_modes = [args.rpc_mode]                       # :133-134
    rpc_mode = args.rpc_modes[(block_index - 1) % len(args.rpc_modes)]   # :491
```

```python
# probe
        if rpc_mode == "compact":   # :128
        outputs = _decode_outputs(reply_body) if rpc_mode == "compact" else json.loads(reply_body)  # :163
```

证据：`session-96be583d` 第 709 行（`grep -n "rpc-modes\|rpc_mode\|encode_task_ticks"` 输出）。

### 9.2 为什么能省开销

1. **编码/解码成本**：JSON 要把每个 tick 的每个 event 变成十进制字符串 + 分隔符；一条 8-tick 窗口、两任务的 body 有上千个 u64，JSON 侧 `json.dumps`（Host）+ `serde_json::from_str`（Cluster）都是逐 token 解析 + `String` 分配。二进制路径是 `to_le_bytes` / `from_le_bytes` 直搬，**零字符串分配**。
2. **体积**：每个 event ID 从「最多 20 字符 + 逗号」压到固定 8 字节；`task_ticks` 的嵌套 `[ [ [ ] ] ]` 括号/逗号全消失。
3. **不变的部分**：outer JSON envelope（api_name/args/bytes_info）保留不动 ⇒ 不需要改 RPC 框架、不需要双版本协商，只在私有路径上换 body 编解码——这就是注释里「Rust-Cluster-only private path」的含义，**风险被刻意限制在两端都自己控制的通道内**。
4. **端序中立**：统一小端 + 显式版本字节，Hot/Board 的 ARMv7 与 Host x86 都安全（避免 `#[repr(C)]` 结构体直传的 padding/端序坑）。

### 9.3 实测收益

同会话 A/B（`json` / `compact` 交替，每模式 10 repeats，chunk=8，no-trace）：

| 模式 | json 控制组 | compact | 提升 |
|---|---|---|---|
| dp_uncached | 1.9076 ± 0.0274 | **1.9373 ± 0.0365** | **+1.6%** |
| dp_cached | 1.9052 ± 0.0237 | **1.9490 ± 0.0275** | **+2.3%** |

证据：`docs/2026-08-28_M1-stable-window-2-4-8-report.md` §4.1（`session-5cfbc059` 第 2112 行原文）。

**负结果也要会讲**：window 4 的 compact 反而 -6.8%/-7.4%，window 2 为 +4.0%/+1.7%，报告判定**不可用**，原因是「4 个 block 串行执行 → b1/b3(json) 落在板温较低前半段、b2/b4(compact) 落在后半段」的顺序漂移 + 小窗口请求数太少（105/4≈27、105/2≈53）。改进建议写成三条：加 repeats 到 15–20、改成 `json compact compact json` 或随机交错、或每窗口独立会话。

> 这段是答辩加分项：**主动说明「我的优化只在统计置信度足够的窗口上被认可」**，比只报好数字更可信。

---

## 10. 面试官可能追问的代码/原理问题 + 标准回答要点（16 条）

**Q1. 为什么切 2 tick，而不是 1 或 4？**
- 1 tick = 放弃窗口合并收益（回到 1.65x~1.75x baseline，每 tick 都要一次 Enable/同步/Disable 往返）。
- 4 tick 是实测硬件边界之外的值：未拆分时 `chunk_ticks=3/4/5` 直接 `DMA TX on port 2 timed out`（status=2 → `DmaError::TxTimeout`），而单次传输只有几十 KB、远小于 4 MiB `DMA_BUFFER_BYTES`，所以不是容量问题，是硬件 spike 事务能消费的时间步数问题。
- 2 是**唯一同时满足「最大化窗口合并」与「不触发硬件 timeout」的粒度**，且 `chunk_ticks` 为 2 的幂时切片整除、没有奇数尾巴。
- 补充：`use_split = split_ticks > 0 && tick_count > split_ticks`，所以 chunk=2 时其实**不走拆分**（`2 > 2 == false`），保持原始单事务路径——零额外开销。

**Q2. 为什么每个 slice 都要 `BeforeSpike`/`AfterSpike`？**
- 这两个调用写 AXI 全局同步寄存器（`AXI_REGS_ADDR_TICK` / `AXI_REGS_ADDR_INTER_NODE_SYNC`，见 `linux_dma.rs:31-32` 与 `write_global_sync_state()`），告诉硬件「时间步要开始/结束了」。
- 第一版只在整窗口前后各做一次，第二个物理事务在「上一次事务已结束」的错误同步状态下启动 → 板端直接 `DMA TX on port 2 timed out`。改成每 slice 独立同步后 4/8/16 全部 PASS。
- 一句话：**同步状态机跟着物理事务走，不跟着逻辑窗口走。**

**Q3. 合并输出为什么按 port，而不是按请求/按 tick？**
- 协议单位就是 `(port, flits)`：`DmaOutput { port, flits }`，NodeReply 的 unit 也是 per-port，unit 尾写终止符。
- 一个 port 属于唯一一个 task（`port_owners` 硬校验），所以「按 port 合并」天然等于「按 task 归位」，再交给 `partition_batch_outputs` demux。
- 按 tick 合并是错的：flits 里已经用 `DMA_SWITCH_TIME_STEP` 编码了时间步边界，它不是数据而是**标记**，重新按 tick 切会把标记和载荷拆散。

**Q4. 为什么 merge 里不能写 `NODE_REPLY_PORT_END`？**
- 该常量（`0xffffffff`）是流终止符，编码层 `reply.rs:108/114` 每个 unit 结尾 push 一次，是**唯一写入点**。
- 提前写会造成「终止符 + 数据 + 终止符」，解码侧立刻报 `DMA port 2 has data after stream terminator`。
- 这是**分层职责**问题：传输层搬运原始 flits，协议层独占终止符。

**Q5. `DMA_SWITCH_TIME_STEP` 每个 tick 都发，即使该 tick 这个 port 没事件？**
- 是。`transfers_from_spike_window` 里 `flits.push(DMA_SWITCH_TIME_STEP)` 在 `filter(port)` **之外**，注释原文：`// One switch is emitted for every logical input tick, including ticks where this port has no events.`
- 因为时间步是**全局语义**：少发一个 switch，硬件时间轴就少一步，两个 task 的 tick 对齐就崩了。
- 有专门的单测守住：`spike_preserves_empty_middle_ticks_on_every_active_port`、`synchronized_spike_preserves_tick_markers_on_every_group_port`（`session-5cfbc059` 第 1624 行 `cargo test` 输出）。

**Q6. `chunk_ticks` 改了，正确性怎么保证没变？**
- 窗口只改「请求次数」，不改「输出形状」：`run_mode` 按 chunk 请求、按 tick `accumulated[name].extend(...)`，105 tick 恒为 105 行 raster，与 chunk=1 可直接逐 tick 对拍。
- 三重校验：`raster_sha256`（拼串哈希）、`counts` vs `expected_counts`（逐元素）、`prediction` vs `expected_prediction`；全过才 `all_exact=true`。
- 每个 block 还要 `initial 0/0 → resident 2 task/116 core → final 0/0`。

**Q7. 为什么不改驱动一次发大 DMA，而要在用户态拆？**
- 驱动改动属于高风险阶段：要新增多端口 ABI（`DMA_MULTI_IOCTL_ARM_START` / `WAIT`）、新 control 设备 `/dev/dma_proxy_multi`、group completion，且受「只用目标板 shipped driver 的 43 个导出符号 / 27 个 CRC / exact vermagic」门禁约束（`docs/2026-08-29_driver-batch-strategy.md`）。
- 用户态拆分**零驱动风险**、可回退（`DARWIN_NODE_RS_SYNC_SPLIT_TICKS` 关掉即回原路径）、当天就能真板验证。
- 驱动 batch 被列为后续阶段，并设计成默认关闭 + `ENOENT/ENOTTY/EOPNOTSUPP` 自动回退 sequential。

**Q8. `port_owners` 的作用？为什么还要 body 侧再查一遍？**
- 静态表来自 deploy 配置（enable/disable/tick_length 的端口），用来：① 防两 task 抢同一 port；② 把输出 demux 回各自 report；③ 输出出现未登记 port 时直接判 recovery。
- body 侧再查是因为 **SPK 请求可以带任意 `dma_port`**（客户端可构造），必须校验「实际用到的 port ⊆ 该 task 拥有的 port」，否则任务隔离被绕过。错误原文：`DMA port {port} belongs to task {} but is used by request {index}`。

**Q9. 静态 plan 缓存凭什么安全？**
- 缓存内容只依赖「已 deploy 的 task 配置 + sync_ports」，与 tick 数据无关；key 为 `(sorted task_ids, sorted sync_ports)`，用 `matches()` 判等价。
- 命中后仍保留 body 侧 `static_plan.port_owners` 一致性校验，等于「快路径 + 慢校验」，缓存不能成为越权通道。
- 另外 `synchronized_spike_static.take()` + 回写 `Some(clone)` 的写法避免 `&mut self` 与 `&self.tasks` 借用冲突（`plan_synchronized_spike` 因此从 `&self` 变 `&mut self`）。

**Q10. 输出合并的「两阶段预分配」到底省了什么？**
- v2 的 `extend_from_slice` 每段都可能触发 Vec 几何扩容（重新 malloc + memcpy 已有数据）；窗口 8 有 4 段/port、窗口 16 有 8 段/port。
- v3 先只读统计总长 → `Vec::with_capacity(total)` → 一段 memcpy 到位，扩容次数从 O(log n) 降到 0，且只多一次 O(段数) 的只读遍历。

**Q11. `check_status` 的 0/1/2/3 分别是什么？超时怎么报出来？**
- `0|1` 视为成功（未启动/已完成），`2` 超时（按方向映射 `TxTimeout`/`RxTimeout`），`3` 标记为 `DmaError::Io`。
- 超时字符串 `"DMA TX on port {port} timed out"`，向上变成 `RuntimeError::Dma(TxTimeout) → ErrorCode::Timeout`，板端/Cluster 面表现为 `{'error_info': 'Node returned error code 7 for Spk', 'status': 1}`。
- 另外 RX 还有 end-marker 兜底：`"port {port} did not return DMA end marker 0x{end_marker:08x}"`。

**Q12. `transact_coordinated_split` 为什么要求 `transfers_fit_one_tx_chunk`？**
- 拆分路径是「一次 arm 全部 port，再逐个 start/finish」，如果某个 port 的 flits 超过 4 MiB 就需要在单 port 内部再分段，状态机会变得复杂（要交错 chunk 与 port）。
- 所以入口直接限制「每个 port 一次装得下」，否则退回普通 `transact`。这是**用限制换确定性**的工程决策。

**Q13. 一次 `rust_task_infer_many` 到底在 Node 里走哪条路？**
- `execute_batch` 收到 2 条 SPK → `plan_synchronized_spike()` 成功 → `execute_synchronized_spike()`（一次 Enable、一次 tick_length、一次 parity align、按 slice 的 BeforeSpike/DMA/AfterSpike、一次 Disable 或 keep-enabled）。
- 规划失败（tick 数/长度/parity 不一致、port 重合、port 不在 0..3）→ **回退 `execute_sequential_batch(messages, reason)`**，并打印 `DEBUG synchronized SPK fallback: {reason}`（`files/_tmp_fix_runtime.py` 原文）。所以「实验路径」出错不会让功能不可用。

**Q14. 为什么 Host 侧要用 `rust_task_infer_many`（多任务一次 RPC），而不是两次单任务 RPC？**
- 单任务两次 = 两次 ZMQ 往返 + 两次 Node 调度，两个 task 的 tick 无法在硬件上落进同一个物理 round ⇒ 退化成串行（这正是 1.008x 那条「纯空间并行」基线）。
- 一次 many 才能让 Node 把两条 SPK 合成一个 `DmaPhase::Spike` round（`max_parallel_batch=2`），共享一次 enable/sync/disable，才能谈到 1.9x。

**Q15. 你的优化到底优化了什么？相对 2x 还差在哪里？**
- 优化的是**推理粒度与传输边界**：把每 tick 一次的控制面往返摊薄成每窗口一次（`chunk_ticks`），同时用 2-tick 物理拆分规避硬件事务上限。
- 相对串行单任务：baseline 1.65x~1.75x → 窗口 4/8/16 稳定 1.81x~1.92x，window16 uncached mean 1.92018（var 0.000352）。
- 差 2x 的部分来自：两次 RX FINISH 的串行尾巴（`sequential` 模式）、控制面命令、以及「RX 尾部无法完全重叠」——这正是 persistent-workers / single-helper / driver-batch 想继续吃掉的（其中 persistent-workers 实测 1.8806 < 1.9198，被否掉，说明尾巴不是靠多线程就能消）。

**Q16. 如果让你继续做，下一步做什么、怎么验证？**
- 优先级：① window 8/16 加 repeats 到 15–20 并把 compact RPC 结果正式归档；② 小窗口改用 `json compact compact json` 随机交错抵消板温漂移；③ 驱动级 `ARM_START_MANY`/`WAIT_MANY`（group completion）——**默认关闭 + 自动回退**，先在 window 8/16 做同会话 A/B。
- 验收硬指标：所有 raster/count/prediction exact、`0 → 116 → 0`、板端无 DMA/AXI owner、driver-batch 的 uncached/cached 均优于同会话 sequential。

---

## 附：一页速查（答辩前 3 分钟看这个）

```text
问题            答案一句话
为什么要窗口      每 tick 一次 SPK ⇒ 控制面/同步开销固定成本太高；合并后摊薄，1.65x→1.9x
为什么要拆        窗口>2 会被硬件 spike 事务拒（status=2 TxTimeout），拆 2 tick 即过
拆在哪一层        用户态 runtime.rs（run_spike / execute_synchronized_spike），驱动不动
切片函数          transfers_from_spike_window(body, start, count) / transfers_from_synchronized_spike_window(bodies, start, count)
每个 slice 做什么  BeforeSpike → transact(Spike{ticks: slice_len}) → AfterSpike
输出怎么合        merge_dma_outputs_by_port：按 port 拼 flits，禁止写终止符，两阶段预分配
双任务怎么不打架  port_owners 硬校验（port 两两不相交）+ partition_batch_outputs demux
正确性            raster_sha256 / counts vs expected_counts / prediction，all_exact=true，0→116→0
硬件证据          DMA TX on port 2 timed out；status: 2；板端 glibc 2.32 / 二进制 ≤2.30
省开销 RPC        rust_task_infer_many_v2 + compact_rpc.rs（二进制 body，JSON envelope 不变）→ +1.6%/+2.3%（window8）
```
