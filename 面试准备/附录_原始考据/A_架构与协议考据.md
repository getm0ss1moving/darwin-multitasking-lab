# DarwinOS / Darwin3 单芯片开发板：系统架构与通信协议考据报告

> 用途：校招面试答辩（简历自述：Darwin III 芯片内核操作系统搭建与资源优化、DarwinOS Node/Cluster、DMA proxy、tick/phase、任务生命周期）
> 方法：只从 `/tmp/dw/` 已解压 transcript 中 `grep` / 定点 `read`，每条事实后标注 `[来源: 代号:行号]`。资料没有的，明确写「资料未覆盖」，不补脑。

## 代号表（引用前请先看这里）

| 代号 | 实际文件 |
|---|---|
| **T1** | `full_Release__session-3b99986b.md`（主会话，5071 行，1.9 MB） |
| **T2** | `full_Release__session-5cfbc059.md`（2297 行） |
| **T3** | `full_Release-darwin-spatial-multitasking-lab__session-fd914cef.md`（964 行） |
| **T4** | `full_Release__session-96be583d.md`（897 行，driver batch 阶段） |
| **T5** | `full_Release-darwin-spatial-multitasking-lab__session-61d2aee0.md`（346 行） |
| **F/** | `/tmp/dw/files/` 下从 transcript 还原出的项目文件原文（行号＝该文件自身行号） |

> ⚠️ **答辩第一坑（必须先纠正）**：资料里 **不存在「Darwin III 芯片」或「M1 芯片」这个型号**。
> 硬件是 **Darwin3 单芯片开发板（板名 IOMAX-MLK，Xilinx Zynq）**；`M0/M1/M2…` 是这套实验的**里程碑编号**（`experiments/m0_baseline/`、`runners/hil_m1_*.py`、知识库「空分执行 M0–M6」），`README.md` 标题 "Darwin **M1** N-CARS …" 里的 M1 是里程碑，不是芯片。[来源: T1:32][来源: T5:10][来源: T5:28]
> 简历若写「Darwin III 芯片」，建议口径统一为「**Darwin3 单芯片开发板（M1 里程碑：同构 SNN 空分并行）**」。

---

## 1. 硬件平台

### 1.1 芯片与板卡

| 事实 | 证据 |
|---|---|
| 加速器型号 **Darwin3**，`board_count = 1`、`board_id = 0`、板地址 `192.0.2.35` | [来源: T3:215]（hardware JSON：`"accelerator": "Darwin3", "board_count": 1, "board_id": 0, "board_address": "192.0.2.35"`） |
| 板卡形态：**单芯片开发板**（`board.type = 0`，`board.id = 0`；`board.type=1` 才是 64 芯片机箱），一个板内最多 4 个 node（`node.id ∈ 0..3`） | [来源: T1:95]（config.ini 原文注释） |
| 板名 **IOMAX-MLK**，`Xilinx Zynq PS+PL`，`2 核 ARM`、`1003MB` 内存、**无 swap** | [来源: T1:44]（HARNESS_PROMPT §3）、[来源: T1:77]（`hostname` 回显 `IOMAX-MLK`） |
| CPU：`2x ARMv7 Processor rev 0 on Xilinx Zynq` | [来源: T3:215]（`"board_cpu": "2x ARMv7 Processor rev 0 on Xilinx Zynq"`） |
| 板端内核：`Linux 5.10.0-xilinx-v2021.1 armv7l`（SMP PREEMPT，2021-06-04 构建） | [来源: T3:215]、[来源: T1:77] |

### 1.2 计算核数量与「可分配核」

| 事实 | 证据 |
|---|---|
| 整板 `cluster_core_num_total = 576`、`board_core_num_total = 576`、`cluster_neuron_num_total = 2,359,296` | [来源: T1:134]（Cluster `clst_hal(get_resource_type=8)` 返回 JSON） |
| `core_list` 是 **24 × 24** 的二维核状态矩阵（576 格） | [来源: T1:134]（BOARD JSON `core_list`）、[来源: T1:321]（`baseline core rows 24 cols 24` / `core state values [1, 7]`） |
| 核状态取值：`1` = 空闲可分配（575 格）、`7` = 1 格特殊（位于 `[0][0]`，与其余全 1 不同；Rust 侧把「保留核」纳入放置检查）、`2` = 已占用（统计 `used_cores` 时数 `state == 2`） | [来源: T1:134]（首行 `[7, 1, 1, …]`，全表 `{7:1, 1:575}`）、[来源: T1:224]（`h1_hil.py`：`"used_cores": sum(state == 2 …)`）、[来源: T1:1976]（`best-fit、同模型多实例、大小核与保留核检查`） |
| 实际实验中「可分配/被分配」的计算核：单副本 **58 cores**（N-CARS），双副本常驻 **116 cores**；97-core 模型双副本驻留 **174 / 194 cores** | [来源: T3:215]（`"compute_cores_per_replica": 58, "resident_compute_cores": 116`）、[来源: T3:28]（`每个副本 58 cores` / `双副本常驻 task 1 + task 2，共 116 cores`）、[来源: T1:2869]（`resident: task_ids [1,2], used_cores: 194`）、[来源: T3:103]（`[1,2]/174 -> [2]/97 -> []/0`） |
| 核分配语义：按**真实使用核集合**记账，可回收包围盒内部空洞；物理坐标 = 逻辑坐标 + 统一 `offset`；不支持任意 `VCore -> PCore` 映射/旋转/运行时迁移 | [来源: T1:2370]（README 表格 38–41 行） |

### 1.3 DMA 端口

| 事实 | 证据 |
|---|---|
| `dma.num = 4`，`dma.channel = 0x03020100`（每字节一个端口方向：WEST 0x00 / EAST 0x01 / NORTH 0x02 / SOUTH 0x03，0x04 = 不可用） | [来源: T1:95]（config.ini 原文 + 注释） |
| 设备节点共 **四组 RX/TX + 一个 AXI 寄存器**：`/dev/dma_proxy_rx{,1,3,4}`、`/dev/dma_proxy_tx{,1,3,4}`、`/dev/axi-regs`（共 9 个 char device） | [来源: T1:95]（`ls -l /dev/...`），[来源: T3:766]（`fuser` 巡检列表） |
| 端口号 → 设备的映射（注意跳号，没有 `rx2`）：port0=`rx/tx`、port1=`rx1/tx1`、port2=`rx3/tx3`、port3=`rx4/tx4`；内核模块名 `dma_proxy, dma_proxy1, dma_proxy3, dma_proxy4` | [来源: T3:293]（`linux_dma.rs:573-576`、`:614`） |
| 实验实际用 **DMA2 / DMA3**（上副本 DMA2、下副本 DMA3） | [来源: T3:28]、[来源: T3:215]（`"dma_ports": [2, 3]`） |

### 1.4 软件版本与 Host 机器

| 事实 | 证据 |
|---|---|
| 下位机官方二进制 `DarwinOS-Node` **v3.1.3-beta**，build `2026/02/05 15:01:22`，sha256 `d33d920b…0cf78c`，18.7 MB | [来源: T1:95] |
| 官方 Cluster 跑在 Host 的 Docker 容器 `new_darwinos_env`，镜像 `…/cluster:latest-darwinshell`，**DarwinOS-Cluster v3.1.0**；`darsh` v3.1.11 | [来源: T1:32]、[来源: T1:83] |
| 上位机 `lab-host`：Ubuntu `7.0.0-27-generic x86_64`，IP `192.0.2.3 / 192.0.2.37 / 192.0.2.1` | [来源: T1:44]（HARNESS_PROMPT:181） |
| 「内核版本」两处口径：板端 Linux `5.10.0-xilinx-v2021.1`；官方 Node 二进制版本 `v3.1.3-beta` | [来源: T1:95]、[来源: T1:44] |

### 1.5 `slot` 到底是什么（必须说清，否则会被追问穿）

| 事实 | 证据 |
|---|---|
| 资料里的 `slot` **不是硬件 slot，而是输入数据集 `.npz` 里 `frames` 数组的下标**：`--top-slot 0`、`--bottom-slot 3`，代码用 `frames[args.top_slot]`、校验 `max(slots) < len(frames)` 且两副本 `len(frames[...])` 必须相等 | [来源: T5:142]、[来源: T1:3219]、[来源: T1:4897]（`probe_ncars_data_parallel.py:278–299`） |
| 语义举例：`上副本输入 = N-CARS 数据集 slot 0, background, 645 events`；`下副本 = slot 3, car, 721 events` | [来源: T3:28] |
| **slot 的总数量：资料未覆盖**（只出现 0 与 3 两个取值，`frames` 长度由输入文件决定，未记录具体值） | [来源: T5:142]（仅给出 `len(frames)` 校验） |
| 与 `slot` 容易混淆的另一个概念是**放置 offset**：DVS 用 `(0,11)`、fanout 用 `(0,0)`；两个 97-core 成员「竖排为 13×22 联合模型」 | [来源: T3:103]、[来源: T1:1928] |

---

## 2. 软件分层：Host → Cluster → Node → DMA → 芯片

### 2.1 两条真实链路（官方 vs Rust 替代）

```
官方链路（生产）：
  用户 Python / sys_os_api SDK
    → darsh / 官方 Cluster（Host 容器 new_darwinos_env, DarwinOS-Cluster v3.1.0）
      → ssh node.sh
        → 官方 DarwinOS-Node（板端 ARM 进程）
          → dma_proxy 内核模块（/dev/dma_proxy_*、/dev/axi-regs）
            → FPGA → Darwin3
```
[来源: T1:47]（原文：`darsh/官方 Cluster(new_darwinos_env) → SSH node.sh → 官方 DarwinOS-Node → dma_proxy → FPGA → Darwin3`）

```
Rust 替代链路（本实验）：
  runners/*.py（Host 用户态 runner，pyzmq，REQ/REP，API 端口 55689）
    → darwin-cluster-lab（Host 进程，darwin-cluster-rs）
      → ZMQ  ↦ 9217（命令入，Node bind PULL）/ 49389（回复，Cluster PUSH connect）/ 49390（manage）
        → darwin-node-lab（板端 ARM 进程，darwin-node-rs）
          → 8 个 ioctl（START_TRANSFER / TRANSFER / FINISH_TRANSFER）
            → /dev/dma_proxy_{rx,tx}{,1,3,4} + /dev/axi-regs → Darwin3
```
[来源: T3:109]（node.log：`rust-node ready: listen=tcp://192.0.2.35:9217 data=tcp://192.0.2.37:49389 manage=tcp://192.0.2.37:49390 dma=linux-dma dma_ports=4 ...`）、[来源: T3:617]（`"ports": {"api": 55689, "manage": 49390, "node_service": 9217, "reply": 49389}`）、[来源: T5:136]（runner 侧 ZMQ 收发与 8 字节头长编码）

### 2.2 每层职责与进程边界

| 层 | 进程 / 位置 | 职责 | 证据 |
|---|---|---|---|
| **Host 用户态** | `runners/probe_ncars_data_parallel.py`、`run_ncars_dp_trace_matrix.py`（Host 或本机）；SDK 面为 `sys_os_api-3.0.1` / `wuyuan.runtime.RuntimeOS` | 加载 `inputs.npz` / registry、按模式发 `rust_task_infer_many`、逐 tick 比对 raster/count/prediction、统计吞吐与资源 | [来源: T2:248]、[来源: T5:136]、[来源: T3:743]（`They require Darwin SDK modules (sys_os_api, wuyuan.runtime)`） |
| **Cluster** | 官方：Host 容器 `new_darwinos_env`（DarwinOS-Cluster v3.1.0）；Rust：Host 进程 `darwin-cluster-lab` | DPK 解析与离线 materialization、exact-mask 核分配 + 多任务 registry、`task_create/input/output/release` 生命周期、TickDomain epoch barrier、WAL/版本目录/输出解码/统一 trace | [来源: T1:1976]（architecture 代码块 14–33 行）、[来源: T2:248] |
| **Node** | 官方：`/usr/local/darwinos/node/bin/DarwinOS-Node`（板端，独占 DMA fd）；Rust：`darwin-node-lab`（板端，armv7，独占 `/run/lock/darwin-node-rs.lock`） | `DrwMessage` 解析与任务状态机、四路 DMA、AXI tick/phase 同步、`Deploy/SPK/Read/Destroy`、Mock DMA/故障注入/JSONL trace | [来源: T1:1976]、[来源: T3:121]（`任何时候都不能让官方 DarwinOS-Node 和 Rust Node 同时持有 DMA fd`）、[来源: T3:653]（fd 列表含 `/run/lock/darwin-node-rs.lock`） |
| **DMA** | 内核态 `dma_proxy*/axi_regs` 模块 + 用户态 ioctl/mmap | 4 MiB 映射缓冲、status/length 字段、事务帧、blocking `FINISH_TRANSFER`、AXI 同步寄存器写 | [来源: T3:208]、[来源: T3:299]、[来源: T3:934] |
| **芯片** | Darwin3 | 按 tick 推进 SNN、spike 进/出、全局 tick/phase 状态 | [来源: T3:103]（`四路 DMA、事务帧、10 tick 聚合、AXI 前后同步`） |

### 2.3 端口一览（全部有出处）

| 端口 | 方向 / 角色 | 协议 | 证据 |
|---|---|---|---|
| **9217** | Cluster → Node，**命令入**；Node `bind` PULL（失败 1 s 重试）。对应 config.ini `eth.receiver.port = 9217`（`usb0`） | ZMQ PULL | [来源: T1:44]（`NODE_WIRE_SPEC.md:766`）、[来源: T1:95] |
| **49389** | Node → Cluster，**数据/回复出**（PUSH connect）；Rust 路径 | ZMQ PUSH | [来源: T3:109]、[来源: T3:617] |
| **49390** | Node → Cluster，**manage 平面**（心跳/状态） | ZMQ PUSH | [来源: T3:109]、[来源: T3:617] |
| **49227 / 49228** | 官方 config.ini `eth.submitter.data.port / manage.port`（Host `192.0.2.37`）；`NODE_WIRE_SPEC` 中 49227 = 回复出（PUSH，IMMEDIATE=1），49228 = 心跳出（每 3 s 一包，Type 6） | ZMQ PUSH | [来源: T1:95]、[来源: T1:44] |
| **55689** | **Rust Cluster 的 RuntimeOS 兼容 RPC API 端口**（runner `--api-port` 默认值） | ZMQ REQ/REP（8 B header_len + JSON header + body） | [来源: T3:67]、[来源: T3:617]、[来源: T5:136] |
| **48089** | **官方 Cluster 的 API 端口**（Host 端口映射 `48089 → container:8089`）；`sys_os_api.APIClient().set_master(target_port=48089)` | ZMQ RPC（SDK） | [来源: T1:104]、[来源: T1:133] |
| **9200** | Node daemon（`127.0.0.1:9200`） | — | [来源: T1:95] |
| **9218 / 9219** | Node 间（n2n）同步 / 数据端口，官方注释「固定，不能修改」 | — | [来源: T1:95] |
| 29200 / 28089 / 28088 | Host 上 recovered 容器 master / cluster 端口（仿真兼容层，不驱动真机 DMA） | — | [来源: T1:32]、[来源: T1:47] |

> 另注意：某次旁路实验里 Rust Node 用过 `49327/49328` 作为 data/manage 端口（可配置），说明 49389/49390 只是默认值。[来源: T1:2869]

---

## 3. 官方 DarwinOS Cluster/Node 与 Rust 替代实现的关系

### 3.1 三者定位

| 实现 | 定位 | 证据 |
|---|---|---|
| 官方 `DarwinOS-Node` v3.1.3-beta | 封闭二进制，板端唯一合法 DMA 持有者，`node.sh start/stop/status` 由官方 Cluster 经 SSH 拉起 | [来源: T1:95]、[来源: T3:121] |
| 官方 `DarwinOS-Cluster` v3.1.0 | Host 容器内的控制面，对外提供 `sys_os_api` RPC，需 `darsh load/start` 管理「环境」 | [来源: T1:32]、[来源: T1:230]（`darsh help`：`load/rm/menuconfig/start/stop/restart`、`package -o`） |
| `darwin-cluster-rs`（`darwin-cluster-lab`） | Host 侧 **Cluster 替代实现**：保留 `sys_os_api-3.0.1` / `wuyuan.runtime.RuntimeOS` 的 ZMQ RPC 调用面，直接由 `.dpk` 或解包配置生成完整 `DrwMessage` 生命周期与多模型 registry | [来源: T2:248] |
| `darwin-node-rs`（`darwin-node-lab`） | 板端 **Node 替代实现**：接收 `DrwMessage`，在 Node ARM 上做任务状态管理、四路 DMA、AXI tick 同步、spike 输入输出；Cluster 停机时 Host 可直接重放 wire 命令 | [来源: T3:103] |

### 3.2 为什么必须要有 Rust 替代实现（4 条真实动因，均有出处）

1. **不再依赖官方抓包**：新模型/新 placement 过去要先抓官方 wire 才能复现；Rust Cluster 能「直接从 `.dpk` 或解包后的编译配置按显式/自动 placement 生成完整 `DrwMessage` 生命周期」，受控 97-core 模型的完整 bundle「不再依赖官方抓包」。[来源: T2:248]、[来源: T3:103]
2. **官方路径不可改、不可插桩**：本工作要做的恰恰是改 Node 内部行为（SPK 窗口拆分、RX completion 策略、enable-lease 复用），这些只能在自己的二进制里改；官方 Node 只提供 wire 语义，改不了。[来源: T3:43]（split 实现要点）、[来源: T3:934]（single-helper / BeforeSpike 不可并行的分析都建立在可改 `linux_dma.rs` 之上）
3. **可观测性与可对账**：Rust 侧能提供官方没有的诊断面——私有状态命令读回 `epoch / 时间奇偶 / Deploy 分片 / 部署 SHA-256 / tick 配置`，与 Host WAL 做确定性对账；`wire-diff` 可自动比对 Official vs Rust 的 Node-facing wire；还有 Mock DMA / 故障注入 / JSONL trace 的单测能力。[来源: T3:103]、[来源: T2:248]（`wire-diff` 段）、[来源: T3:527]（测试名 `dma_proxy_ioctl_numbers_match_driver_abi` 等）
4. **可做实验性协议**：Rust-to-Rust 私有命令（`RustDeployBatch` 0x80000002 等）与显式 batch/流式/预解析缓存，把双 97-core 重复部署从 `2832.52 ms` 降到 `330.09 ms`（5 次均值，热缓存 8.58x）。[来源: T5:178]、[来源: T3:103]

### 3.3 边界（答辩别说满）

- Rust Node 自述「**当前是研究验证版，不是生产级 `DarwinOS-Node` 替代品**」；未完成：跨 Node Tensor、真实 Tensor App HIL、自动 manage 上报、**无损 active task 接管**、生产级 daemon。[来源: T3:103]
- 官方 Node 与 Rust Node **互斥**：同一时刻只允许一方持有 DMA fd，所以每次切换都是「独占开发板窗口」。[来源: T3:121]
- wire 对齐到什么程度：受控 97-core 模型官方抓包逐字节验证；`38 request / 8 spike reply` 与官方一致；Type 0–9 真机通过。[来源: T3:121]、[来源: T3:103]
- **关系总结**：Rust 是「wire 级兼容 + 内部可改」的平行实现，不是 fork 也不是包装层；两者共用同一份 `DrwMessage` 语义与同一套寄存器/ioctl ABI。[来源: T3:103]、[来源: T3:208]

---

## 4. 消息 / 命令类型

### 4.1 `DrwMessage` 与 Rust 侧 `CmdType`

Node 侧命令枚举（Debug 名即日志里的 `cmd=`）：
`Deploy, TickLength(SetTickLen), TimeParityAlign, Reset, Enable, Spike(Spk), Disable, Read, Write, Tensor` —— 这是 **DMA 阶段** `DmaPhase`；**wire 命令** 是 `CmdType`，其「需要回复」集合为：
`Spk | Read | Write | Deploy | Reset | TensorComputationGraphDeploy | Tensor | NodeReset | RustNodeStatus | RustDeployBatch | RustDeployStream | RustCachedDeploy | RustCommandBatch`。[来源: T1:4165]（`DmaPhase` / `ChipSyncPhase` 定义）、[来源: T1:4177]（`command_expects_reply`）

日志实证的命令名：`cmd=NodeReset / cmd=Deploy / cmd=SetTickLen / cmd=Spk / cmd=Read / cmd=Write / cmd=Destroy`。[来源: T1:2869]、[来源: T1:2611]

### 4.2 能查到编号的 Type

| Type | 含义 | 证据 / 判定依据 |
|---|---|---|
| **Type 3** | **Deploy**（任务部署，官方 Cluster 默认路径） | 「三条私有路径…官方 Node 不支持，Cluster 默认仍发送**官方 Type 3**」（上下文正是 Deploy wave）[来源: T5:178]；`CmdType::Deploy` 走 `Payload::Deploy` + 2 段 5.2 MB/2.5 MB DMA [来源: T1:2869] |
| **Type 5** | **`task_set_tick_len`（SetTickLen），TX-only，不产生 `NodeReply`** | 「`task_set_tick_len` 是 Node wire 的 **TX-only Type 5**，不产生 `NodeReply`」[来源: T1:110]；单测 `assert!(!phase_waits_for_reply(&DmaPhase::TickLength))` [来源: T3:335] |
| **Type 6** | **心跳（Heartbeat）**，Node→Cluster PUSH `49228`，200 ms 后每 3 s 一包 | `NODE_WIRE_SPEC.md:768`：`心跳出 … connect，200ms 后每 3s 一包 | Type 6 心跳` [来源: T1:44] |
| **Type 9** | **物理 reset（NodeReset）**：寄存器复位 → 重装 4 个驱动模块 → reopen 8 个设备 → 51-flit `SingleChipInit` → 44 B reply；结果 H3 级操作 | [来源: T3:121]（`Type 9 物理 reset | 44 B reply、四模块重装、八设备 reopen、51-flit 初始化均通过`；`Type 9 回复发生在寄存器复位、驱动重装、DMA reopen 和 SingleChipInit 全部成功之后`）、[来源: T1:20]（`H3（Type 9、驱动重载、host reboot、断电）`） |
| **Type 12 / 13** | **Tensor 路径**：Type 12 = Tensor 计算图部署（graph cache、mode-1 raw DMA、终止符 `0xbb000001`），Type 13 = Tensor reply | [来源: T3:103]（`Tensor Type 12/13 | graph cache、mode 1 raw DMA、0xbb000001、Type 13 reply`） |
| **Type 14** | **mode policy**（自动 manage 上报的前置） | [来源: T3:103]（`自动 manage 上报待 Type 14 mode policy`） |
| **Type 15 / 16** | **统计 wire**：逐 tick 输入统计；单测名 `successful_spike_reports_official_type_16_input_statistics` | [来源: T3:103]、[来源: T5:298] |
| Type 0 / 1 / 2 / 4 / 7 / 8 / 10 / 11 | **资料未覆盖**（全部 transcript 中未出现这些编号的语义说明；只能确认「Node 主路径为 Type 0–9」整体范围） | [来源: T1:1976]（`Node Type 0–9、Deploy/SPK/Read/Destroy`） |

### 4.3 Rust 私有命令（官方 Node 不认识）

| 编号 | 名称 | 语义 | 证据 |
|---|---|---|---|
| `0x80000002` | `RustDeployBatch` | body = v1 header + `u64 length + nested DrwMessage` × 2..8 个 child；成功回复把每个官方 `NodeReply` 按同法装回 envelope；仅同 board、至少两个 task ID 的 Deploy wave 生效 | [来源: T5:178] |
| `0x80000003` | `RustDeployStream` | 有界流式部署：`Begin → ordered Data chunks → Commit or Abort` | [来源: T5:178] |
| `0x80000004` | `RustCachedDeploy` | Node 侧预解析缓存：重复 Deploy body 换成 **272 B 引用**（仍完整执行 Node→Darwin 双 DMA） | [来源: T5:178]、[来源: T3:103] |
| `0x80000005` | `RustCommandBatch` / `ExplicitCommandBatch` | 显式命令批；旧 Node 会报 `unknown command type 2147483653` | [来源: T1:3105]（`2147483653 == 0x80000005，表示 Cluster 已发送 ExplicitCommandBatch`）、[来源: T3:263]（`CmdType::RustCommandBatch requires at least two child messages`） |
| `0x80000001`（RustNodeStatus） | 私有状态查询 | 功能有明确描述（读回 epoch/parity/digest/tick），但**编号未见明文**，属资料未覆盖 | [来源: T3:103]、[来源: T1:4177] |

---

## 5. tick / phase 机制

### 5.1 三个量

| 概念 | 定义 | 证据 |
|---|---|---|
| `tick_length` | 芯片时间步长（本工作负载 = **1 ms**），按端口写 **恰好一个 flit**；只在值变化时才写 | [来源: T3:28]（`每个 RPC 同步推进 1 个 1 ms tick`）、[来源: T1:2176]（`apply_tick_length`：只对 `current_tick_length` 变化的 port 生成 `vec![*value]`）、[来源: T5:298]（单测 `set_tick_length_requires_exactly_one_flit_per_port_and_overwrites`） |
| `tick_count` | 本次 SPK 携带的逻辑 tick 数 = `body.ticks.len()`，直接进 `DmaPhase::Spike { ticks }` | [来源: T1:2134]、[来源: T1:4165]（`Spike { ticks: usize }`） |
| `time_parity` | 全局时间奇偶位；**每次成功 SPK 后 `parity += tick_count & 1`（模 2）**，并同步到每个 task | [来源: T1:2134]（`let parity_delta = (body.ticks.len() as u32) & 1; self.current_time_parity = (self.current_time_parity + parity_delta) & 1;`）、[来源: T5:118]（批量路径同逻辑 + `scheduled_tick_count` 累加） |
| 逻辑时钟 | `fired_time = unix_time_ms()` 打到每个 `ExecutionReport`；`scheduled_tick_count` 累计已推 tick | [来源: T1:2170]（`input_spike_groups(task_id, fired_time, tick_length, scheduled_tick_count, body)`）、[来源: T5:118] |

> 关键不变式：**SPK 失败不推进时间**。批量路径在失败时 `release_enabled_task_lease(...)` 后直接 `return Err`，parity/`scheduled_tick_count` 都不提交。[来源: T5:118]、[来源: T5:298]（单测 `experimental_synchronized_spike_failure_fences_hardware_and_commits_no_time`）

### 5.2 BeforeSpike / AfterSpike 的寄存器语义

| 事实 | 证据 |
|---|---|
| `synchronize_ports` 写的是 **AXI「tick 状态」寄存器**（`AXI_REGS_ADDR_TICK = 1`）：`BeforeSpike → primary_channel_sync_mask(ports)`；`AfterSpike → FOUR_CHANNEL_GLOBAL_SYNC (0x0000_8421)` | [来源: T1:4267]（`let tick_state = match phase { BeforeSpike => primary_channel_sync_mask(ports)?, AfterSpike => FOUR_CHANNEL_GLOBAL_SYNC }`） |
| 相关寄存器常量：`AXI_REGS_ADDR_TICK=1`、`AXI_REGS_ADDR_INTER_NODE_SYNC=16`、`AXI_REGS_ADDR_DMA_TRANSMIT_MODE=47`；`FOUR_CHANNEL_GLOBAL_SYNC=0x8421`、`ALL_PRIMARY_CHANNELS_GLOBAL_SYNC=0xffff`、`SINGLE_NODE_INTER_NODE_SYNC=0x0010_0000` | [来源: T3:208]、[来源: T5:208] |
| 官方 Node 日志同构：`Force write sync-reg [AXI_REGS_ADDR_TICK] to: 0x8421`、`Force write sync-reg [AXI_REGS_ADDR_INTER_NODE_SYNC] to: 0x100000`、随后 `Update channel 0/1/2/3 to ifOdd:1` | [来源: T1:1510]、[来源: T1:1522] |
| 语义解读（有出处支撑）：`BeforeSpike` = 把「本次参与推进的 DMA 通道集合」写进同步寄存器（mask），让芯片知道这一轮由哪几条 ingress 供给 spike；`AfterSpike` = 把 4 通道全局同步 mask 写回，**恢复**共享同步状态；`INTER_NODE_SYNC = 0x100000` 在单节点配置下固定写同一值（官方 `RestGlobalSyncState` 两个变体等价，因为 `autoticklen` 关闭） | [来源: T1:4267]、[来源: T3:221]（`write_global_sync_state` + 注释 `sys_accelerate_autoticklen is disabled … both official RestGlobalSyncState variants write the same inter-node sync…`）、[来源: T5:34]（表格：`BeforeSpike 全局同步 111.336 us / 写共享 tick/phase 状态`；`AfterSpike 85.321 us / 恢复共享同步状态`） |
| `ChimSyncPhase` 只有两个值：`BeforeSpike` / `AfterSpike` | [来源: T1:4165] |

### 5.3 phase 推进顺序（单个 SPK 请求）

```
apply_tick_length(仅变化端口)         // DmaPhase::TickLength，无 reply
→ align_time_parity(task.time_parity) // DmaPhase::TimeParityAlign（有 reply，需 drain）
→ transact_map(DmaPhase::Enable)      // 使能 flit
→ synchronize(ChipSyncPhase::BeforeSpike)
→ transact(DmaPhase::Spike{ticks})    // 数据面事务帧
→ synchronize(ChipSyncPhase::AfterSpike)
→ 提交 time_parity / scheduled_tick_count
→ transact_map(DmaPhase::Disable)（或持有 enable lease 复用）
```
[来源: T1:2134]（`run_spike` 顺序原文）、[来源: T3:335]（各 phase 的 reply 语义：TickLength 无、TimeParityAlign/Deploy/Enable/Spike/Tensor 有）

失败路径也写清了：`Enable` 失败 → 立刻补一次 `Disable`；`BeforeSpike` 失败 → 补 `Disable`；均不提交时间。[来源: T1:2134]、[来源: T5:118]

大窗口拆分时顺序变成 **每个物理 slice 各走一遍**：`BeforeSpike → DMA(2 ticks) → AfterSpike`，最后 `merge_dma_outputs_by_port`。[来源: T5:19]、[来源: F/README.md:83-84,92]

### 5.4 为什么全局 tick 必须单 owner 串行（可直接背的三段论证）

1. **共享语义**：芯片的 tick/phase 是一份全局状态，「`BeforeSpike` / `AfterSpike` 全局同步：芯片 tick/phase 是共享语义，**不能并行写**，必须保持单 owner 串行」。[来源: T3:934]
2. **真板反证**：Rust Cluster README 写明「真板证明**多个 DMA ingress 分别注入 tick marker 会破坏全局时间语义**，不能仅凭 tick 数、时间相位和端口不相交就并行执行」；等价地，`多端口 SPK 并行会破坏全局时间语义，当前强制串行`。[来源: T2:248]、[来源: T1:1976]
3. **实现上只有一份 owner**：`Node 仍由一个 NodeRuntime 管理全局同步寄存器、时间奇偶和恢复 fence`；合并 SPK 时会强制校验 `tick_count` 相等（否则 `parallel SPK requires equal tick counts so one global time step is preserved`）、`tick_length` 相等（`equal task tick lengths to preserve one physical tick`），仍有单测 `spike_batch_preserves_global_time_by_serializing_hardware_execution`。[来源: T5:178]、[来源: T1:2235]、[来源: T5:298]

> 补充事实（答辩可加分）：后来放开的是「**有界物理 round 合并**」，5 条准入条件全满足才合一个 `DmaPhase::Spike` round，且 `全局 tick owner、enable/sync/disable 仍只执行一次`；任一不满足自动回退逐 task 串行。[来源: T1:2405]
> 并行准入条件（原文）：①两 task 均已 Deploy；②`tick_length` 相同；③`time_parity` 相同；④`tick_count` 相同；⑤所有 tick/enable/disable/DMA port 两两不相交。[来源: T1:2405]、[来源: T1:2417]

### 5.5 tick marker 在线上的样子

一个 tick 的数据面帧：`DMA_TRANSACTION_START(0xc0000001)` + `DMA_SWITCH_TIME_STEP(0xd8000000)` + flits… + `DMA_SWITCH_TIME_STEP` + `DMA_TRANSACTION_END(0xc0000000)`；空 tick 也要在每个 active port 上保留 marker。[来源: T3:245]（单测 `transfers_from_spike` 断言 + `spike_preserves_empty_middle_ticks_on_every_active_port`）

---

## 6. 任务生命周期与资源计数

### 6.1 状态机（Host/Cluster RPC → Node wire → 芯片）

| 阶段 | Host/Cluster 面 | Node wire | 说明 | 证据 |
|---|---|---|---|---|
| install | `darsh load` / app install / DPK→registry | — | app_id 绑定 DPK（sha256） | [来源: T1:230]、[来源: T1:152] |
| **deploy** | `task_create` / `task_create_many`(2..8) | Type 3 `Deploy` ×2 段（5,211,520 B + 2,529,632 B） | 生成 placement bundle；`DmaPhase::Deploy` 一轮完成，写 `deployment_digest` | [来源: T1:2869]、[来源: T2:248]、[来源: T1:2134] |
| **tick 配置** | `task_set_tick_len` | Type 5 `SetTickLen`（60 B，TX-only 无 reply） | 只能确认「完成即成功」，**不能**当同步 fence | [来源: T1:2869]、[来源: T1:110] |
| **enable** | （随 SPK 隐式） | `DmaPhase::Enable` flit | 失败会补一次 Disable 再返回错误 | [来源: T1:2134] |
| **SPK（推理 tick）** | `task_input_spike`（异步返回 16-bit `spk_id`） | Type `Spk` | 内部 `BeforeSpike → DMA → AfterSpike`，可拆 slice | [来源: T2:248]、[来源: T5:19] |
| **READ** | `task_output_spike`（阻塞消费） | Type `Read` | 输出按 port 解复用、回填 `ExecutionReport` | [来源: T2:248]、[来源: T1:1976] |
| **disable** | （SPK 尾部或 keep-enabled lease 跳过） | `DmaPhase::Disable` | `experimental_keep_enabled` 为真时复用同一次 enable | [来源: T1:2134]、[来源: T5:118]、[来源: T5:298]（`experimental_keep_enabled_reuses_single_task_until_destroy`） |
| **release / uninstall** | `task_release` → `Destroy`；最后 `uninstall_app` | Type `Destroy` | 每个 create 生命周期收尾都含 `Destroy`；uninstall 返回 `uninstall dpk successfully! status 0` | [来源: T2:248]、[来源: T1:2611]、[来源: T1:152] |
| 失败恢复 | — | — | Deploy/SPK round 失败 → 全部候选 task 不提交并进 **recovery fence**，`Type 9 reset` 前不继续 | [来源: T5:178]、[来源: T5:298]（`failed_node_reset_keeps_runtime_locked`、`failed_time_parity_alignment_requires_node_reset`） |

### 6.2 Node 侧真实命令序列（21 条命令的实证）

```
request=0 cmd=NodeReset  task=Some(0) bytes=32
request=1 cmd=Deploy     task=Some(1) bytes=5211520
request=2 cmd=Deploy     task=Some(1) bytes=2529632
request=3 cmd=SetTickLen task=Some(1) bytes=60
request=4 cmd=Deploy     task=Some(2) bytes=5211520
request=5 cmd=Deploy     task=Some(2) bytes=2529632
request=6 cmd=Spk …
```
[来源: T1:2869]；同一段结论行：`Node 共记录 21 条命令：一次 NodeReset，四次 create 各自仍包含 Deploy x2、SetTickLen、Write 和 Destroy`。[来源: T1:2611]

### 6.3 资源计数怎么变（三组实测）

| 场景 | 变化 | 证据 |
|---|---|---|
| N-CARS 双副本 58 cores（M1 窗口合并 / RX completion 实验） | `0 task / 0 core → 2 task / 116 core → 0 task / 0 core` | [来源: T5:58]、[来源: T3:34] |
| 双 97-core 模型（DVS + fanout） | `[1,2]/174 → [2]/97 → []/0`；另一跑法 `resident used_cores = 194` | [来源: T3:103]、[来源: T1:2869] |
| 官方 long-drift 每个 H2 窗口 | 起始与结束都必须是 `1 node / 0 task / 0 core`，核状态集合恒为 `{1, 7}` | [来源: T1:224]（LONG_DRIFT_PROTOCOL:119）、[来源: T1:1829] |

编排器里的硬编码断言：`EXPECTED_ZERO = {"node_count": 1, "task_ids": [], "used_cores": 0}`。[来源: T1:334]
每次正式测试结束还必须停机并核验 `/dev/dma_proxy_*`、`/dev/axi-regs` 无 owner。[来源: T3:215]（`No DarwinOS-Node or darwin-node-lab process and no /dev/dma_proxy0..3 or /dev/axi_regs owner`）

### 6.4 一个真实踩过的坑（面试可讲「为什么 tick 配置不能当 fence」）

`task_set_tick_len` 是 TX-only Type 5、**没有 `NodeReply`**。旧 runner 把它当同步 READY fence 等 60 s，结果 API 侧记 success 而资源表留着 `task14 / 2 cores`；修复是把 READY 判据改成三段式：`task_create 完成` + `resident 资源稳定` + `首个 SPK 事务成功`，并把固定 H2 写预算从 `4 + ceil(SPK)` 修正为 `3 + ceil(SPK)`。[来源: T1:110]

---

## 7. DMA proxy：设备、ioctl、status 与 timeout

### 7.1 设备与映射

| 事实 | 证据 |
|---|---|
| 每组端口两个 fd：`/dev/dma_proxy_rx*`（RX）+ `/dev/dma_proxy_tx*`（TX）；另有 `/dev/axi-regs`；共 9 个设备（官方 Node 常驻时 8 个 DMA fd + 1 个 AXI fd） | [来源: T1:95]、[来源: T3:641]（`ls -l /proc/562/fd` 实证） |
| 端口→设备映射（跳号）：0→`rx/tx`，1→`rx1/tx1`，2→`rx3/tx3`，3→`rx4/tx4` | [来源: T3:293] |
| 映射布局：`DMA_BUFFER_BYTES = 4 MiB`、`DMA_MAPPING_BYTES = 0x400400`、`DMA_STATUS_OFFSET = 4 MiB`、`DMA_LENGTH_OFFSET = 4 MiB + 4`、`DMA_RX_CHUNK_BYTES = 8192`、`MAX_RX_CHUNKS = 1_048_576` | [来源: T5:208]、[来源: T3:208] |
| 流终止符：flit 路径 `DMA_FLIT_END_MARKER = 0xFFFF_FFFF`；tensor 路径 `DMA_TENSOR_END_MARKER = 0xbb00_0001`；`DMA_FLIT_TRANSMIT_MODE = 0`、`DMA_TENSOR_TRANSMIT_MODE = 1`（写 `AXI_REGS_ADDR_DMA_TRANSMIT_MODE = 47`） | [来源: T3:208] |
| 事务帧常量：`DMA_TRANSACTION_START = 0xc0000001`、`DMA_TRANSACTION_END = 0xc0000000`、`DMA_SWITCH_TIME_STEP = 0xd8000000` | [来源: T1:4165] |

### 7.2 ioctl 语义

| ioctl | 编号 | 语义 | 证据 |
|---|---|---|---|
| `DMA_IOCTL_FINISH_TRANSFER` | `0x4004_6161` | **阻塞**等待/收尾一次传输（RX 侧是等数据；TX 侧是等完成） | [来源: T3:208]、[来源: T3:299]（`finish_transfer` → `ioctl_zero(fd, DMA_IOCTL_FINISH_TRANSFER, …)`） |
| `DMA_IOCTL_START_TRANSFER` | `0x4004_6162` | 只启动、不等待（多端口协调模式：先 arm 两个 RX，再 start 两个 TX，最后逐个 finish） | [来源: T3:208]、[来源: T3:299]、[来源: T5:202]（`start_transfer(channel.tx_fd, "start coordinated DMA TX")`） |
| `DMA_IOCTL_TRANSFER` | `0x8004_6163` | 一次阻塞式「发+收」组合（单端口简化路径） | [来源: T3:208]、[来源: T3:299] |
| ABI 自检 | — | 单测 `dma_proxy_ioctl_numbers_match_driver_abi` 固定这三个数，防止与驱动 ABI 漂移 | [来源: T3:527] |
| 参数一律传 0（`ioctl(fd, request, 0)`），错误用 `last_os_error` 归一成 `DmaError::Io` | — | 长度/地址走 mmap 内存而非 ioctl 参数 | [来源: T3:299]、[来源: T3:329] |

### 7.3 status 字段 → `DMA TX timed out`（status 2）

```rust
fn check_status(port, address, direction) -> Result<(), DmaError> {
    let status = unsafe { read_volatile((address + DMA_STATUS_OFFSET) as *const u32) };
    match status {
        0 | 1 => Ok(()),
        2 => Err(match direction { Tx => TxTimeout{port}, Rx => RxTimeout{port} }),
        3 => Err(DmaError::Io { operation: "DMA TX" | "DMA RX", … }),
        …
    }
}
```
[来源: T3:299]（`check_status` 原文）

| 事实 | 证据 |
|---|---|
| **status 2 = 硬件 timeout**，上层错误串即 `DMA TX on port X timed out`；日志实证 `request=15 cmd=Spk task=Some(1) failed error_code=7: DMA TX on port 2 timed out` | [来源: T3:299]、[来源: T1:3345]、[来源: T5:298]（单测 `rx_timeout_returns_code_7_after_cleanup_and_recovers_with_type9`） |
| **不是 Rust 侧轮询超时**：checkpoint 明确 `DMA hardware timeout: status 2 -> DMA TX on port X timed out; not a Rust polling timeout; large single-tick transfer triggers it` / `DMA timeout is hardware status 2, not software timeout` | [来源: T1:3857]、[来源: T1:3926] |
| **触发条件**：单次 DMA 过大。`chunk_ticks = 3/4/5` → `DMA TX on port 2 timed out`；只有 `chunk=2` 能过；未拆分的 `chunk_ticks=4` 必 timeout | [来源: T1:3885]、[来源: T3:142]、[来源: F/README.md:35] |
| **AXI 同步状态错误 → timeout**：`每个物理子传输都必须独立执行 BeforeSpike / AfterSpike，否则 AXI 同步状态错误会导致 DMA TX timeout` | [来源: F/README.md:92]、[来源: T5:19]、[来源: T3:37] |
| 另一个隐蔽原因：split 只实现在双任务同步路径、单任务 `run_spike` 未拆分时，`Spike { ticks: 4 }` 仍会 timeout | [来源: T1:3889]、[来源: T1:3904] |
| **固定修复策略**：`DARWIN_NODE_RS_SYNC_SPLIT_TICKS = 2`，把大窗口切成 2-tick 物理子传输，每个 slice 独立 `BeforeSpike → DMA → AfterSpike`，输出按 port 合并（且不能提前写 `NODE_REPLY_PORT_END`） | [来源: T5:19]、[来源: F/README.md:92-93] |
| 用户态**无法绕过** blocking `FINISH_TRANSFER`：要真正并行多端口完成，必须改 `dma_proxy*` 驱动，加「一次 syscall 等多端口完成」 | [来源: T3:934] |
| 驱动级 batch 方案（离线设计完成，未上板）：`DMA_MULTI_MAX_PORTS = 4`，`ARM_START_MANY` / `WAIT` 两个 ioctl；`struct dma_multi_wait.status[]` 语义 `0 pending, 1 done, 2 timeout, 3 error`；每组 channel 保留自身 completion + 一个 group completion，最后一个完成才 `complete(&group_done)` | [来源: F/…2026-08-29_driver-batch-strategy.md:37-56]（`kernel/dma_proxy_multi.h` 草案）、同文件 §1.4 |

---

## 8. 单次推理 round 的时间分解（数字全列）

### 8.1 `command_batch` 可加总边界（同工作负载 basic trace）

| 阶段 | 时间 | 占比 | 说明 | 证据 |
|---|---:|---:|---|---|
| `BeforeSpike` 全局同步 | **111.336 us** | 5.98% | 写共享 tick/phase 状态 | [来源: T5:34]；内层 `docs/2026-08-27_M1-parallel-completion-H3-report.md:91` [来源: T5:160] |
| 双 DMA round | **1,483.374 us** | 79.68% | 含 TX/RX、芯片执行、marker 后处理 | 同上 |
| `AfterSpike` 全局同步 | **85.321 us** | 4.58% | 恢复共享同步状态 | 同上 |
| 其余 runtime 串行工作 | **181.701 us** | ≈9.76% | plan/merge/reply 等 | [来源: T5:34]（行被 transcript 截断，数值完整） |
| **合计** | **1,861.732 us** | 100% | 与 trace `command_batch` 对齐 | [来源: T5:160]（`H3-report.md:97`） |

### 8.2 DMA round 内部再分解

| 项 | 数值 | 证据 |
|---|---:|---|
| 首次 RX `FINISH_TRANSFER`（DMA2 或 DMA3，取决于观察顺序） | **974.7 us**（summary 精确值 `974.7451129251701`） | [来源: T3:34]、[来源: T5:160]（`summary.json:8`） |
| 第二次 RX `FINISH_TRANSFER` | **27.1 us**（精确 `27.130733333333332`） | [来源: T3:34]、[来源: T5:160]（`summary.json:9`） |
| 其余 arm/start/TX/marker | **481.574 us** | [来源: T5:160]（`H3-report.md:100`） |
| 三者合计校验 | 974.7 + 27.1 + 481.574 = 1,483.374 us | [来源: T5:160] |
| 完成顺序对整 round 的影响 | 顺序差 **18.8 us**（属软件观察顺序，不是 DMA3 硬件更慢） | [来源: T5:166] |

### 8.3 Node/Cluster 侧软件开销

| 项 | 数值 | 证据 |
|---|---:|---|
| `service_batch`（Node 内 plan/merge/reply 串行 CPU） | **≈167 us**；比 `command_batch` 多 **167.078 us** | [来源: T3:934]（`docs/…single-helper-H3-report.md:48`）、[来源: T5:160]（`H3-report.md:104`） |
| reply send | **≈67 us** | [来源: T3:934] |
| Cluster/Host 解析、双输出处理与发送 | 约占总 2x 差距的 **31%** | [来源: T3:934] |
| scoped workers 双 round vs coordinated | **1,900.8 us vs 1,592.9 us**（候选多 `+307.9 us` 线程/调度开销） | [来源: T5:166] |
| 常驻 worker 的代价：可回收量只有第二个 finish 的 **20~30 us** 尾部 | 结论：负优化 | [来源: T3:934]、[来源: T3:34] |

### 8.4 端到端与吞吐

| 指标 | 数值 | 证据 |
|---|---:|---|
| 串行基线（top + bottom 独立跑满 105 tick） | **289.320613 ms/次**（候选期复测 288.578113 ms/次，漂移 -0.2566%） | [来源: T5:34]、[来源: T5:58] |
| 缓存模式双任务 | **151.727220 ms/次**（候选 152.764299） | [来源: T5:58] |
| 窗口 16 吞吐 | **92.59 task/s**（dp_cached 93.12） | [来源: T3:142] |
| 窗口 4 / 8 吞吐 | 165.17 / 165.54（w4≈54 task/s 量级见 CSV）、w8 同上表 | [来源: T3:142]、[来源: F/…M1_WINDOW_MERGE_R5_STATS.csv] |
| aggregate speedup（窗口 4/8/16） | **1.828 / 1.870 / 1.920x**（uncached），1.813 / 1.911 / 1.907（cached） | [来源: F/README.md:105-112]（§4.1 表） |
| 逐 tick 基线（chunk=1） | **1.65x ~ 1.75x** | [来源: F/README.md:26]、[来源: T5:334] |
| 常驻 setup | **5,411.401 ms**（双 97-core 驻留） | [来源: T1:2869] |
| 部署（冷 vs 热缓存） | **2,832.52 ms → 330.09 ms**（5 次均值，约 8.58x） | [来源: T3:103]、[来源: T5:178] |
| 官方 roundtrip 部署 | 约 **128.5 s**（故 RPC timeout 设 180 s） | [来源: T1:104] |
| TickDomain bulk vs 逐事件 | **28.118 ms vs 201.966 ms = 7.183x**（时间域批处理收益） | [来源: T1:1976]、[来源: T1:2370] |
| 纯空间双任务（公平 A/B） | **1.008x**（36.785 → 37.081 samples/s，置信区间跨 0） | [来源: T1:2400] |

> 统计口径警告（面试会被抓）：这两组数字来自**不同日期、不同二进制**，属「工作负载公平的组合候选比较」，不是单变量因果实验；不能把回退量精确分摊给某一行代码。[来源: T5:34]

---

## 9. 执行策略 H2 / H3

| 级别 | 定义（原文归纳） | 证据 |
|---|---|---|
| **H0** | 本地/远端只读、`/tmp` 上传、隔离 build/test、离线 materialize、Mock —— 自动执行 | [来源: T1:53] |
| **H1** | 上位机版本化 staging/备份、无 DMA 实验进程 —— 可回滚前提下自动执行 | [来源: T1:53] |
| **H2** | **auto with window budget**：部署 DPK、SPK/DMA 写、Node 停启、Cluster 重启、active binary 切换、app-scoped cleanup —— **按实验窗口一次授权**，窗口默认 **60 分钟或 64 次硬件写**（`MAX_H2_WRITES = 64`）；同一窗口内源码/runner 修复、哈希变化不重复询问 | [来源: T1:53]、[来源: T1:934]、[来源: T1:3851] |
| **H3** | **always exact approval**：`Type 9`、**driver reload**、**host reboot**、**power cycle** —— 逐次精确批准，且**不得由 H2 rollback 隐式升级触发** | [来源: T1:53]、[来源: T1:3851]（英文原句 `H2 auto with window budget (64 writes), H3 always exact approval (Type 9, driver reload, host reboot, power cycle)`） |
| 重试预算 | 未写硬件：同签名失败 1–2 次自动修复，第 3 次强制换方案，单阶段累计 8 次才回滚 stage；已写硬件：瞬态错误最多重试 2 次，严重签名立即停止新写入并最多 2 次 app/TickDomain cleanup | [来源: T1:53] |
| 为什么 Type 9 必须是 H3 | 它有 side effect（重装模块、reopen 设备、reset 芯片），`any such recovery remains H3` | [来源: T1:110]（`Type 9 side effect, so any such recovery remains H3`）、[来源: T3:121]（`Type 9 回复发生在寄存器复位、驱动重装、DMA reopen 和 SingleChipInit 全部成功之后`） |
| 实证用量 | 单次 M1 实验 `h3_starts_used: 1`；候选「第二次启动官方 Node 属新的 H3 操作，未被隐式执行」 | [来源: T3:215] |

---

## 10. 面试官可能追问的架构问题 + 标准回答要点（12 条）

**Q1：你说「Darwin III 芯片内核操作系统」，到底是几核、能分多少？**
Darwin3 单芯片开发板，Cluster 报告 `board_core_num_total = 576`，`core_list` 是 24×24 二维核状态矩阵；空载时 575 格为 1（空闲）、1 格为 7（保留），所以「可分配」约 575。实际工作负载：N-CARS 单副本 58 cores、双副本 116 cores；97-core 模型双副本驻留 174/194 cores。神经元总数 2,359,296。[来源: T1:134][来源: T1:321][来源: T3:215][来源: T1:2869]

**Q2：Cluster 和 Node 的边界在哪？为什么要分开？**
Cluster 在 Host（官方是容器 v3.1.0，Rust 是 `darwin-cluster-lab` 进程），负责 DPK 解析、核分配/placement、任务 lifecycle、TickDomain barrier、WAL 与 trace；Node 在板端 ARM（官方 `DarwinOS-Node` v3.1.3-beta，Rust 是 `darwin-node-lab`），独占 DMA fd，负责任务状态机 + 四路 DMA + AXI tick 同步。分开的根因是**硬件只能有一个 owner**：同一时刻只允许一方持有 `/dev/dma_proxy_*` 与 `/dev/axi-regs`。[来源: T1:1976][来源: T3:121]

**Q3：Host→Cluster→Node 各自用什么协议、哪些端口？**
Host→Cluster 是 ZMQ REQ/REP 的 RPC（官方 `sys_os_api` 走 48089，映射到容器 8089；Rust Cluster 用 55689），消息体 = 8 字节小端 header 长度 + JSON header + body。Cluster→Node 是 ZMQ PULL/PUSH 的 `DrwMessage`：命令入 9217（Node bind），数据/回复出 49389，manage 49390；官方 config.ini 里对应 49227/49228 + daemon 9200 + n2n 9218/9219。[来源: T5:136][来源: T1:95][来源: T3:109][来源: T3:617]

**Q4：为什么不直接用官方 Node，非得写 Rust 版？**
四条：① 官方 Cluster 生成新模型 wire 需要抓包，Rust 能从 `.dpk` 直接生成；② 要改的正是 Node 内部（SPK 窗口拆分、RX completion、enable 复用），官方二进制改不了；③ 需要可观测/可对账（私有状态命令读回 epoch/parity/deploy digest/tick 配置，wire-diff 逐字节比对，Mock DMA 单测）；④ 需要私有协议做部署优化（0x80000002/3/4，部署 2832.52→330.09 ms）。代价是它自认「研究验证版，不是生产级替代品」，且与官方 Node 互斥。[来源: T2:248][来源: T3:103][来源: T3:121][来源: T5:178]

**Q5：`Type 3 / 5 / 9` 分别是什么？为什么 `Type 5` 会坑人？**
Type 3 = Deploy（官方 Cluster 默认部署）；Type 5 = `task_set_tick_len`，**TX-only 没有 NodeReply**；Type 9 = 物理 reset（寄存器复位 → 重装 4 模块 → reopen 8 设备 → 51-flit SingleChipInit → 44 B reply）。坑在于把 Type 5 当同步 fence：等 60 s 后 API 记 success、资源表却留着 `task14 / 2 cores`；修法是把 READY 改成 `task_create + 资源稳定 + 首个 SPK 成功` 三段式，写预算从 `4+ceil(SPK)` 改 `3+ceil(SPK)`。[来源: T5:178][来源: T1:110][来源: T3:121]

**Q6：tick / phase 到底怎么推进，`time_parity` 是干嘛的？**
一次 SPK 的固定顺序：`apply_tick_length`（仅写变化端口，一端口恰好一个 flit）→ `align_time_parity` → `Enable` → `BeforeSpike` → `Spike{ticks}` → `AfterSpike` → 提交时间。成功后 `parity += tick_count & 1`（模 2）并把 `scheduled_tick_count` 累加；失败一律不提交时间。`parity` 是全局时间奇偶位，多任务交替推进时必须对齐，否则报 `SPK task time parity differs` 并需要 reset。[来源: T1:2134][来源: T5:118][来源: T1:2176][来源: T3:239][来源: T5:298]

**Q7：BeforeSpike / AfterSpike 写的是什么寄存器？**
都是 AXI 的「tick 状态」寄存器（`AXI_REGS_ADDR_TICK = 1`）：`BeforeSpike` 写本次参与推进的端口 mask（`primary_channel_sync_mask(ports)`），`AfterSpike` 写 `FOUR_CHANNEL_GLOBAL_SYNC = 0x8421` 恢复四通道全局同步；配套还写 `AXI_REGS_ADDR_INTER_NODE_SYNC(16) = 0x100000`（单节点固定值，因为 `autoticklen` 关闭）。官方 Node 日志同构：`Force write sync-reg [AXI_REGS_ADDR_TICK] to: 0x8421` → `Update channel 0..3 to ifOdd:1`。[来源: T1:4267][来源: T3:208][来源: T3:221][来源: T1:1510][来源: T1:1522]

**Q8：为什么全局 tick 必须单 owner 串行？你说「并行」又是什么？**
芯片 tick/phase 是**共享语义，不能并行写**；真板还证明了更强的结论——**多个 DMA ingress 各自注入 tick marker 会破坏全局时间语义**，所以不能只凭「tick 数相同、相位相同、端口不相交」就并行 SPK。放开的是有界的**物理 round 合并**：5 条准入条件（都已 Deploy / tick_length 同 / time_parity 同 / tick_count 同 / 端口两两不相交）全满足才合成一个 `DmaPhase::Spike` round，且 enable/sync/disable 仍只执行一次，否则回退串行。[来源: T3:934][来源: T2:248][来源: T1:2235][来源: T1:2405]

**Q9：`DMA TX on port X timed out` 你怎么定位的？**
不是软件超时，是**硬件 status = 2**：`check_status` 读 `address + DMA_STATUS_OFFSET`（4 MiB 偏移）的 u32，`0|1` 正常、`2` → `TxTimeout{port}`/`RxTimeout{port}`、`3` → IO 错误；上层表现为 `error_code=7: DMA TX on port 2 timed out`。触发条件是单次 DMA 过大（chunk 3/4/5 必挂）、以及**AXI 同步状态不对**（每个物理子传输没独立走 BeforeSpike/AfterSpike）。修法：`DARWIN_NODE_RS_SYNC_SPLIT_TICKS=2` 切 2-tick 物理子传输，每个 slice 独立同步，输出按 port 合并且不提前写流终止符。[来源: T3:299][来源: T1:3345][来源: F/README.md:92-93][来源: T5:19]

**Q10：为什么不能把两个端口的 FINISH_TRANSFER 放两个线程并行？**
因为硬件早就并行了：两个 DMA 在 TX start 后同时工作，第一次 `FINISH_TRANSFER` 阻塞 974.7 us，第二次只剩 27.1 us 尾部；可回收量只有 20–30 us，而常驻 worker 的 channel 唤醒/调度/收集开销更大（实测 1,900.8 vs 1,592.9 us，+307.9 us）。要真并行必须改驱动加「一次等多端口」的 batch completion（用户态绕不过 blocking FINISH）。[来源: T3:34][来源: T5:166][来源: T3:934]

**Q11：任务生命周期怎么收尾？会不会漏 core？**
`task_create`（Deploy×2 + SetTickLen + Write）→ SPK/READ 若干 → `task_release`（Destroy）→ 最后 `uninstall_app`；每个 H2 窗口必须从 `1 node / 0 task / 0 core` 开始并回到同一状态，核状态集合恒为 `{1,7}`。实测三组：`0/0 → 2 task/116 core → 0/0`、`[1,2]/174 → [2]/97 → []/0`、`resident 194 → 0`。[来源: T1:2611][来源: T1:152][来源: T5:58][来源: T3:103][来源: T1:1829]

**Q12：H2/H3 的边界为什么这么划？**
H2 是「可恢复的硬件写」——部署 DPK、SPK/DMA 写、Node 停启、Cluster 重启、二进制切换、app-scoped cleanup，按窗口一次授权，预算 60 min 或 64 次写；H3 是「有不可逆 side effect 的」——Type 9 reset、driver reload、host reboot、power cycle，必须逐次批准，且禁止由 H2 的 rollback 隐式升级。事故统计也支持这个切分：1M epoch 长跑中 Cluster 被外部杀、Node 变 zombie，恢复都走了 H3（Cluster restart + 板端 reboot），且没有产生 bit-exact divergence。[来源: T1:53][来源: T1:934][来源: T1:1829]

**Q13（追问「你那个 1.9x 是不是 2x」）：**
不是。窗口 4/8/16 稳定在 1.87–1.92x，逐 tick 基线只有 1.65–1.75x；而**纯空间并行的公平门只有 1.008x**（36.785 → 37.081 samples/s，置信区间跨 0），TickDomain bulk 的 5.946x / 7.183x 是**时间域批处理**收益，不能记在「空间并行」账上。剩余差距里 Cluster/Host 侧解析与双输出约 31%。[来源: F/README.md:105-112][来源: T1:2400][来源: T1:1976][来源: T3:934]

---

## 附：本报告的检索关键词命中索引（便于复核）

`tick owner / 全局 tick` → T1:1885, T1:1976, T1:2405, T3:934
`time_parity / 时间奇偶` → T1:2134, T1:2235, T5:118, T3:239
`tick_length` → T1:2176, T3:335, T3:28
`DrwMessage / Type 3/5/6/9/12/13/14/15/16` → T5:178, T1:110, T1:44, T3:121, T3:103
`0x80000002/3/4/5` → T5:178, T1:3105
`dma_proxy / ioctl / status 2` → T3:208, T3:299, T1:95, T1:3857, T1:3926
`AXI / BeforeSpike / AfterSpike` → T1:4267, T3:208, T3:221, F/README.md:92
`deploy / enable / SPK / READ / disable / release` → T2:248, T1:2611, T1:2869, T1:2134
`资源计数 0/0 → 2/116 → 0/0` → T5:58, T3:103, T1:1829
`974.7 / 27.1 / 1483.374 / 167 / 67` → T3:34, T5:34, T5:160, T3:934
`H2 / H3` → T1:53, T1:934, T1:3851

### 明确「资料未覆盖」清单
1. `DrwMessage` 的 Type 0/1/2/4/7/8/10/11 语义（只知 Node 主路径覆盖 Type 0–9）。
2. `RustNodeStatus` 的具体命令号（功能有描述，编号无明文）。
3. 输入数据集 `frames` 的 slot 总数（只用过 slot 0 与 slot 3）。
4. Darwin3 芯片单核的 PE/神经元容量换算关系、片上 SRAM 容量、功耗/主频。
5. 板端 `dma_proxy` 驱动源码（只有 ABI 常量、ioctl 编号与行为，无驱动实现；batch 改造仅有离线设计草案）。
