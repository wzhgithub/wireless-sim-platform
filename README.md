# wireless-sim-platform

Python-first 无线通信仿真平台设计仓库（基于模块化固化 ns-3 底座 + 三层配置化 Python 插件 + 离线实测/物化资产 + 双机异构 CPU/GPU 协同）。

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
- 参考输入：[docs/reference/基于ns-3的无线通信智能仿真平台总体技术报告.docx](./docs/reference/基于ns-3的无线通信智能仿真平台总体技术报告.docx)
