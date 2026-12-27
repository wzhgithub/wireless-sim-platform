# wireless-sim-platform

Python-first 无线通信仿真平台设计仓库（单一 Python 仿真引擎 + 三层配置化 Python 插件 + 离线实测/物化资产 + 双机异构 CPU/GPU 协同）。

## 运行

需要 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)。以下命令都在仓库根目录执行。

```sh
make sync        # 安装依赖（uv sync --all-groups）
make check       # 质量门禁：lint、类型检查、契约 schema 检查、全量测试

export WSIM_STORE_ROOT="$HOME/wsim-store"   # 仿真结果的存放目录，建议放在仓库之外
uv run wsim run scenarios_examples/plain_link.yaml                  # 运行一个示例场景
uv run wsim experiment scenarios_examples/plain_link_sweep.json     # 运行一组参数扫描
```

- `wsim` 的子命令：`validate`（只编译不运行）、`compile`（输出 BuildPlan）、`run`（运行一次）、`reproduce`（复现一次运行）、`experiment`（批量实验）、`ingest`（导入实测数据）、`gateway`（Remote Job Gateway）。各命令都支持 `--json`，参数见 `uv run wsim <子命令> --help`。
- 示例场景（含实测数据回放和预设包的用法）与结果读取方法：[scenarios_examples/README.md](./scenarios_examples/README.md)
- 双机模式：计算主机上运行 `uv run wsim gateway serve`（需要被其他机器访问时加 `--host 0.0.0.0`）。编写端用 `uv run wsim gateway submit` 提交作业；`validate`、`compile`、`reproduce`、`experiment` 加上 `--gateway-url <地址>` 也会把工作交给 Gateway。`run` 和 `ingest` 只在本机执行。
- 在服务器上部署：[deploy/README.md](./deploy/README.md)（Docker Compose 与 Kubernetes）

## 文档导航

- 领域词汇表：[GLOSSARY.md](./GLOSSARY.md)
- 需求工程与领域建模：[docs/design/wireless-sim-platform-requirements-and-modeling.md](./docs/design/wireless-sim-platform-requirements-and-modeling.md)
- 扩展性深度评审问答记录（Q1–Q13）：[docs/design/extensibility-grill.md](./docs/design/extensibility-grill.md)
- 架构决策记录（ADR）：
  - [0001 — Python-first 外壳 + 固化 C++ 热路径](./docs/adr/0001-python-first-shell-with-frozen-cpp-hot-path.md)
  - [0002 — 离线版本化真实采集数据资产](./docs/adr/0002-offline-versioned-collected-data-assets.md)
  - [0003 — 首期轻量本地优先控制面](./docs/adr/0003-lightweight-local-first-control-plane.md)
  - [0004 — 双图分离（稀疏逻辑链路 vs 物理干扰耦合）](./docs/adr/0004-dual-graph-logical-links-vs-interference-coupling.md)
  - [0005 — Python 控制策略插件同步虚拟时间契约](./docs/adr/0005-synchronous-control-plugin-contract.md)
  - [0006 — 互斥信道权威模式与 ΔPSD 防呆约束](./docs/adr/0006-channel-authority-modes-and-delta-psd.md)
  - [0007 — 可扩展控制阶段 DAG、作用域化单写入者与控制黑板](./docs/adr/0007-stage-dag-and-single-writer-control-arbitration.md)
  - [0008 — 三层 Python 扩展面、引擎能力清单与 4 类标准物化中间表](./docs/adr/0008-three-tier-python-extensibility-and-capability-manifest.md)
  - [0009 — 同刻批量控制执行与双机异构 CPU/GPU 协同算力拓扑](./docs/adr/0009-tick-batched-control-and-dual-host-gpu-compute.md)
  - [0010 — 由远程作业网关提供的、需要登录的网页控制台](./docs/adr/0010-authenticated-web-console-on-the-job-gateway.md)
  - [0011 — 只保留一个仿真引擎：Python 参考引擎](./docs/adr/0011-one-simulation-engine-the-python-reference-engine.md)
  - [0012 — 网页控制台的外观采用 shadcn/ui 的设计方式（已被 0014 取代）](./docs/adr/0012-the-web-consoles-look-follows-shadcn-ui.md)
  - [0013 — 双引擎后端上的数字孪生与统一实时事件格式](./docs/adr/0013-digital-twin-architecture-dual-engine-and-realtime-idl.md)
  - [0014 — 网页控制台的外观以三个参考页面为准](./docs/adr/0014-the-web-consoles-look-follows-the-three-reference-pages.md)
  - [0015 — 卫星通信在 Python 引擎里仿真](./docs/adr/0015-satellite-communication-is-simulated-in-the-python-engine.md)
  - [0016 — 在 Kubernetes 上用一条命令完成带 GPU 的部署](./docs/adr/0016-the-platform-is-installed-by-one-command-on-kubernetes-with-a-gpu.md)
- 外观重构、GPU 一键部署与卫星通信评审问答（Q1–Q51，已收口，含实施顺序）：[docs/design/redesign-deploy-ntn-grill.md](./docs/design/redesign-deploy-ntn-grill.md)
- 接入自己的控制策略模型（用模型计算的控制策略插件，在设备上批量推理）：[docs/guide/接入自己的模型.md](./docs/guide/接入自己的模型.md)
- 参考输入：[docs/reference/基于ns-3的无线通信智能仿真平台总体技术报告.docx](./docs/reference/基于ns-3的无线通信智能仿真平台总体技术报告.docx)
- 数字孪生控制台的参考页面（设计基线）：[docs/reference/twin-console/](./docs/reference/twin-console/README.md)
