# Darwin III 单板多任务推理实验

在同一块类脑芯片上部署两个相同的脉冲神经网络，分别输入不同的事件流。这个项目研究怎样分配计算核、协调两路数据传输及时间步，并核对每个任务的输出。

**阅读入口**　[5–6 分钟项目介绍和 15 个追问](面试准备/华为面试/Darwin3_华为技术面.md) · [离线排练页](面试准备/华为面试/Darwin3_面试排练.html) · [实验报告](docs/M1_WINDOW_MERGE_DETAILED_REPORT_ZH.md) · [统计表](docs/M1_WINDOW_MERGE_R5_STATS.csv)

下载仓库后，在浏览器中打开 `面试准备/华为面试/Darwin3_面试排练.html`，可以计时、切换提纲、随机抽题。讲稿前 4 分 25 秒按简历展开，最后约 1 分钟讲怎样区分批处理收益与并行收益。早期笔记保留了探索过程，涉及验证范围和实验口径时以新版为准。

## 代码和实验版本

| 内容 | 可查看或运行的部分 |
|---|---|
| [Rust 运行时](runtime/README.md) | 公开的早期 Cluster 与 Node 实验版本，可做离线测试和模拟推理。普通多任务脉冲命令按全局时间步保序执行。 |
| [后期窗口优化](docs/M1_WINDOW_MERGE_DETAILED_REPORT_ZH.md) | N-CARS 真板实验报告、统计表、[实现摘录](面试准备/附录_原始考据/B_代码级考据.md)和[后续对照](docs/2026-08-28_M1-stable-window-2-4-8-report.md)。 |
| [绘图脚本](tools/plot_m1_window_merge_r5.py) | 从已有统计表生成图表，不访问板卡。 |

公开运行时来自 [darwin-virt-incomplete 的实验分支 2c4af56](https://github.com/getm0ss1moving/darwin-virt-incomplete/tree/2c4af56e658d934fe1c46ce5cda861cde70ad30a)。保留其 MIT 和 Apache-2.0 许可文件。此处将实验环境地址替换为文档示例地址，并同步更新测试中的地址编码。相关 Python 脚本改为从环境变量 `DARWIN_PASSWORD` 或显式参数读取凭据。普通多任务脉冲命令的测试按当前实现检查全局时钟导致的串行原因，仍核对实际轮数及各自步数。

**复现范围**　后期 N-CARS 优化分支的完整源码、模型包及真板逐轮原始日志未收录。不能直接用此处的早期运行时复现后期的 1.92 倍。较早的 97 核实验使用不同的模型和执行路径，详见[多任务报告](runtime/darwin-cluster-rs/docs/MULTITASK_PARALLELISM.md)。

## 后期双副本结果

每路占用 58 个核，使用不同输入，分别经 DMA 2 和 3 传输。每路共 105 步，包含 100 步输入与 5 步排空。上位机合并请求，板端按最多 2 步一段拆分，每段独立同步。下表为历史五次重复结果，未启用控制缓存和详细追踪。

| 每次提交最多步数 | 双任务处理耗时均值 | 相对同窗口串行吞吐均值 |
|---:|---:|---:|
| 4 | 200.16 ms | 1.828× |
| 8 | 167.92 ms | 1.870× |
| 16 | 150.70 ms | 1.920× |

同一窗口下，每次用两路独立运行耗时之和除以双任务运行耗时，再对五次比值求平均。固定双任务和工作量时，窗口从 4 调到 16 的平均耗时下降约 24.7%。测试核对逐步脉冲序列、类别计数和预测结果，未独立验证 READ 读回向量和中间状态隔离。

![五次测试的平均值和最大最小值](docs/m1_window_merge_r5_stats.png)

## 离线运行

在仓库根目录使用 Rust stable 与 Cargo。下列测试与模拟演示不要求连接芯片。

```sh
cd runtime
cargo test --workspace --locked
cargo run --locked -p darwin-node-rs -- mock-demo
```

在仓库根目录使用 Python 3 和 Matplotlib 重绘统计图。安装了 uv 时可直接运行以下命令。

```sh
uv run --no-project --with matplotlib python tools/plot_m1_window_merge_r5.py
```
