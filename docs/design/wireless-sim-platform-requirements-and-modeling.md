# 基于 ns-3 的 Python-first 无线通信仿真平台 — 需求工程与领域建模文档

> **文档状态**：需求基线（18 项）与扩展性深度评审（13 项，Q1–Q13）已全部闭环，可直接作为首期（Phase 1）架构与工程实现基线  
> **参考输入**：[基于ns-3的无线通信智能仿真平台总体技术报告.docx](../reference/基于ns-3的无线通信智能仿真平台总体技术报告.docx) ｜ [扩展性深度评审记录](./extensibility-grill.md) ｜ [外观重构、GPU 一键部署与卫星通信评审记录](./redesign-deploy-ntn-grill.md)  
> **配套文档**：[GLOSSARY.md](../../GLOSSARY.md) ｜ [ADR 索引](../adr/)（ADR 0001–0016；其中 0010 至 0016 的索引见 2.5 节）

---

## 1. 需求审核结论与逻辑漏洞闭环清单

本方案基于“引擎＋配置化 Python 插件、唯一逐包判决链、版本可复现”的核心原则，融合 **Python-first 扩展生态 + 真实采集数据 + 异构节点 ≥ 64（活跃链路 ≈ 2N）+ 双机异构算力（DGX Spark + 100+ 核 x64 & RTX 5090）**，对评审中识别出的 **11 个关键矛盾与扩展性卡点** 完成闭环：

| # | 发现的矛盾 / 扩展性卡点 | 风险与失效后果 | 闭环决议 | 对应 ADR |
|---|---|---|---|---|
| 1 | **“ns-3 完全 Py 化” vs “逐包热路径禁跨语言”** | 若用 `cppyy` 在逐包 PHY/MAC 虚函数中回调 Python，在 ≥64 节点下会出现 GIL 争用、跨语言封送雪崩、`Ptr<>` 悬垂指针 segfault 与异常传播崩溃。 | 采用 **Python-first 外壳 + 固化 C++ 数据驱动底座**：对外 SDK/插件/编排/分析 100% Python，逐包判决与频谱叠加留在预编译 C++ 底座，日常不写不编译 C++。 | [ADR-0001](../adr/0001-python-first-shell-with-frozen-cpp-hot-path.md) |
| 2 | **“活跃链路 ≈ 2N” vs “物理层同频干扰不可绕过”** | 若直接按 `2N` 条逻辑链路剪枝 PHY 干扰，非邻居同频发射节点与独立干扰源会“隐身”，导致 SINR 失真。 | **双图分离**：逻辑通信图按 `~2N` 稀疏维护（接入/路由/中继），物理干扰图独立按“频段重叠 + 接收功率阈值（如 `I/N`）”动态剪枝。 | [ADR-0004](../adr/0004-dual-graph-logical-links-vs-interference-coupling.md) |
| 3 | **实测数据与物理模型重复叠加（双重计损/双重干扰）** | 同一链路同时挂载实测 SNR/损耗序列与合成传播损耗/干扰模型，会造成物理量静默失真。 | 强制每条链路/射频接口绑定三选一 **信道权威模式**（`PHYSICAL_MODEL` / `MEASURED_LOSS_TRACE` / `MEASURED_SINR_TRACE`），启动前语义校验拦截冲突。 | [ADR-0006](../adr/0006-channel-authority-modes-and-delta-psd.md) |
| 4 | **纯标量 `SINR(t)` 叠加增量干扰 `ΔPSD` 的数学不成立** | `1/SINR_new = 1/SINR_old + ΔI/S` 缺少参考信号功率 `S(t)`，纯比值序列数学上无法计算增量干扰。 | 修订 `MEASURED_SINR_TRACE`：仅当实测资产同时提供 `S(t)` 与 `N+I`（或完整 PSD）时允许叠加 `ΔPSD`；纯标量 `SINR(t)` 严禁任何附加干扰注入。 | [ADR-0006](../adr/0006-channel-authority-modes-and-delta-psd.md) |
| 5 | **实测数据缺失、异频采样与越界静默外推** | 轨迹 10Hz / SNR 100Hz / PSD 1Hz、缺口丢点、PER 查表越界若被静默插值或截断，会产出不可信结论。 | 强制在 `ScenarioSpec` 显式声明时间对齐、重采样、缺口和越界策略；缺口与越界默认 **fail-fast**；放行兜底必记录审计并降级标注验证等级。 | [ADR-0002](../adr/0002-offline-versioned-collected-data-assets.md) |
| 6 | **“配置化 Py 插件”扩展夹缝与 C++ 格式碎片化** | 自定义天线方向图、路径损耗/衰落、PER 曲线、业务流、干扰波形、故障规则掉进“Python 写不了、C++ 被冻结”的夹缝；若随意自定格式又会拖垮 C++ 读取器。 | 确立 **三层扩展面**（配置化引擎原语 + 编译期物化 Py 插件 + 运行期低频控制插件）+ 收敛 **4 类标准物化中间表（`Materialized IR`）** + 一等 `ScenarioPreset`（ID 键控显式合并）+ 纯函数内容寻址物化缓存。 | [ADR-0008](../adr/0008-three-tier-python-extensibility-and-capability-manifest.md) |
| 7 | **引擎 ↔ Python 缺乏自描述能力契约与版本解耦** | 裸字符串配置无法校验；引擎小版本扩充新原语若硬锁单一 `ns3_baseline_id` 会拖垮存量插件；运行期改频/功控缺少生效边界与双图同步契约。 | C++ 底座内部保留 `ModelFactory` 注册表并导出 **`EngineCapabilityManifest`**；插件按 SemVer 能力子集声明依赖；每个可写 `Control Knob` 强制声明 `apply_boundary` 与 `dirty_graphs` 增量联动。 | [ADR-0008](../adr/0008-three-tier-python-extensibility-and-capability-manifest.md) |
| 8 | **控制阶段硬编码、缺作用域（Scope）与跨插件传参断层** | 写死 4 阶段拦住功控/AMC/反应式干扰/波束控制；全局单写入者误杀多子网/红蓝对抗/分布式多智能体；原始逐包触发打穿低频红线；上游 Python 感知结果无法传给下游抗干扰插件。 | 升级为 **开放阶段 DAG（默认主干 + `before/after`）** + 编译期 **`(ControlScope, field)` 展开交集单写入者** + **低频触发器白名单** + 作用域化单写入者 **`ControlBlackboard`**（全量落盘可回放）。 | [ADR-0007](../adr/0007-stage-dag-and-single-writer-control-arbitration.md) |
| 9 | **单点同步 IPC 与有状态多智能体性能瓶颈** | 256 节点 × 帧级回调若逐点强制子进程 IPC 会引发百万级往返；逐对象串行调用无法利用 GPU 批量推理；CUDA 归约带来微小确定性漂移。 | 采用 **Tick-Batched（同刻同阶段批量聚合）** + **按环境分级隔离** + 显式 `centralized / per_target` 批量状态与 RNG 托管 + **`LIVE_REEXEC` / `ACTION_LOG_REPLAY` 双轨复现**。 | [ADR-0005](../adr/0005-synchronous-control-plugin-contract.md) / [ADR-0009](../adr/0009-tick-batched-control-and-dual-host-gpu-compute.md) |
| 10 | **`ScenarioSpec` 配置主干漏项** | 原模型缺少业务流、干扰源、故障、信道环境以及支持插件多实例化的 `PluginBinding`。 | 将无线通用域确立为 `ScenarioSpec` 强类型一等公民区块，统一 `{type, version, params}` 模型槽位，并新增显式 `plugin_bindings` 多实例绑定。 | [ADR-0008](../adr/0008-three-tier-python-extensibility-and-capability-manifest.md) |
| 11 | **异构算力错配与双机协作重量失衡** | 强把 ns-3 主循环改上 GPU 投入产出比极差；百路 CPU Runner 各起 CUDA 进程会打爆 RTX 5090 32 GB 显存；上 K8s/PG/MinIO 又违背首期轻量原则。 | **双机分工**：DGX Spark（20 核 ARM64 + Blackwell 128 GB 统一内存）做本地大模型想定与研发调试；100+ 核 x64 + RTX 5090 32 GB 做权威单主存储、百核 ns-3 扫参、Sionna-RT 物化与**共享 GPU 推理 Worker 池**；双机通过轻量远程作业网关协同。 | [ADR-0003](../adr/0003-lightweight-local-first-control-plane.md) / [ADR-0009](../adr/0009-tick-batched-control-and-dual-host-gpu-compute.md) |

---

## 2. 系统边界、已确认决策与验收口径

### 2.1 首期目标与非目标

**目标（In Scope）**
- 支撑 **≥ 64 异构节点**（常规基准 **64～256 节点**，预留 1000+ 节点稀疏扩展）、活跃逻辑链路 ≈ **`2N`**。
- 开发者仅使用 **Python** 即可完成三层扩展：**配置化组合引擎原语**、**编译期物化自定义模型**（天线方向图、传播/射线追踪、PER 曲线、业务流、干扰/故障时间线、想定组合包）、**运行期低频控制策略**（集中式或分布式多智能体），以及实测数据适配与后处理指标分析。
- 离线版本化导入 4 类真实采集数据：**轨迹/姿态、链路 SNR/衰落序列、干扰 PSD/时频瀑布、PER/BLER 标定表**，并与 4 类标准 `Materialized IR` 统一由 C++ 底座消费。
- 轻量单机/双机本地优先闭环：**100+ 核 x64 + RTX 5090 32 GB** 主力机承载唯一权威 SQLite + 内容寻址本地受控目录 + Parquet + `RunManifest` + 轻量作业网关；**NVIDIA DGX Spark（20 核 ARM64 + Blackwell 128 GB 统一内存）**承载本地 70B 级大模型想定生成、校验调试与超大内存预处理；固化 ns-3 底座提供双架构容器（`linux/arm64` + `linux/amd64`）。
- 入口优先级：**Python SDK + CLI + 受控大模型工具接口优先**，轻量只读 Web 报告/拓扑回放可选。
  - 更新（2026-12-22）：Web 入口的范围已扩展为可提交仿真、管理用户的网页控制台，不再是只读报告，见 [ADR-0010](../adr/0010-authenticated-web-console-on-the-job-gateway.md)；Python SDK、CLI 与受控工具接口的优先级不变。
  - 更新（2026-12-26）：双机分工不变，DGX Spark 负责编写想定和开发调试，x86_64 服务器负责运行仿真。有三处已经改变：平台的镜像只为 x86_64 构建；服务器上通过一条命令在 Kubernetes 上完成部署；第二个引擎作为独立的服务运行。见 2.5 节。

**非目标（Out of Scope for Phase 1）**
- 不支持在 Python 中覆写逐包 PHY/CRC 数学公式或从零编写全新高频 C++ MAC 状态机（需通过内部 `ModelFactory` 走版本化引擎基线升级）。
- 不将 ns-3 离散事件主核重写/移植到 CUDA/GPU。
- 不支持原始 IQ 基带波形直接实时入引擎（须经 GNU Radio / Sionna 离线物化为特征表）。
- 不建设硬件在环在线实时数据流、企业级多租户基础设施（PG/MinIO/MLflow/K8s）、第三方签名插件市场与 Agent 自主改码发布。

### 2.2 已锁定需求决策总表（基础 18 项 + 扩展性 Q1–Q13）

| 维度 | 决策要点 |
|---|---|
| 架构与语言 | Python-first 外壳 + 内部 `ModelFactory` 模块化的固化 C++ 数据驱动底座（双架构 `arm64/amd64` 镜像） |
| 三层 Python 扩展 | ① 配置化 `Engine Primitive`；② 纯函数 `Materialized Plugin` → 4 类 `Materialized IR` + 内容寻址缓存；③ 低频 `Control Policy Plugin` |
| 引擎能力与解耦 | 引擎构建自动导出版本化 `EngineCapabilityManifest`（原语 Schema、Observables、`Control Knob` 的 `apply_boundary` 与 `dirty_graphs`）；插件按 SemVer 能力子集解耦升级 |
| 规模与双图 | 默认 **≥ 64**（基准 64–256，预留 1000+），**异构节点**，活跃逻辑链路 **≈ 2N**；逻辑通信图与物理干扰图（频段重叠 + `I/N` 剪枝）分离 |
| 异构节点与配置 | `NodeProfile` 组合多 `RadioInterface`；`ScenarioSpec` 一等公民覆盖环境/节点/链路/业务/干扰/故障/数据/`plugin_bindings`；`ScenarioPreset` 仅允许 ID 键控显式覆盖，展开后规范摘要入库 |
| 数据资产与信道权威 | 离线不可变 Parquet/Arrow/HDF5 + `sha256` + `BindingMap`；三选一互斥 `ChannelAuthorityMode`；`ΔPSD` 强校验 `S(t)`；缺口与越界默认 fail-fast |
| 控制编排与黑板 | 同步冻结时钟 + `Δt` + 超时兜底 + 确定性 RNG；开放阶段 DAG（默认主干 + `before/after`）+ `(ControlScope, field)` 展开单写入者 + 低频触发白名单 + 作用域化 `ControlBlackboard` |
| 批量控制与隔离 | Tick-Batched 同刻同阶段批量聚合；显式 `centralized / per_target` 批量状态与子 RNG 托管；按运行环境声明隔离（轻量默认 `in_process`，重依赖 AI/崩溃隔离走 `subprocess_ipc`） |
| 异构硬件与双机协同 | DGX Spark（ARM64/128 GB）跑本地 LLM 想定与研发；100+ 核 x64 + RTX 5090（32 GB）持有权威 SQLite/目录与轻量作业网关，承担百核 ns-3 扫参 + 5090 Sionna-RT 物化 + 有限槽位共享 GPU 推理 Worker 池 |
| 复现分级与双轨回放 | 同架构同镜像为一级确定性复现，Spark（ARM64）↔ 服务器（AMD64）为二级语义复现；控制策略支持 `LIVE_REEXEC` 与 `ACTION_LOG_REPLAY` 双轨（GPU 推理靠动作回放保一级复现） |

### 2.3 首期 MVP 验收矩阵（Golden Cases）

| 编号 | 验收场景 | 必须通过的断言 / 证据 |
|---|---|---|
| **GC-1** | **≥64 异构节点 + `~2N` 链路 + 双接口中继** | 至少 2 类角色与 1 个双接口中继节点；跨跳转发满足 `flow_packet_id` 不变、`hop_id` 递增、`transmission_id` 重分配；无重复端到端计数。 |
| **GC-2** | **双图同频干扰灵敏度对照** | 引入非逻辑邻居同频发射节点/干扰源，验证干扰经由 PHY 进入 SINR 判决；调低剪枝阈值后 SINR/PER 差异落在容差内。 |
| **GC-3** | **信道权威模式与脏数据拦截** | 跑通 `PHYSICAL_MODEL`、`MEASURED_LOSS_TRACE`、`MEASURED_SINR_TRACE`；验证“纯标量 SINR + 附加干扰”“实测损耗 + 重复合成衰落”“数据缺口/PER 越界”均在启动前被语义校验拦截。 |
| **GC-4** | **作用域化控制插件、黑板与旋钮联动** | 运行至少 2 个跨阶段插件（如 `sensing` 写 `ControlBlackboard` → `spectrum_control` 写 `radio.center_freq`），验证 `Δt`、Knob `apply_boundary` 与 `dirty_graphs` 干扰图增量重算生效；验证重叠作用域写同字段/同黑板主题以及原始逐包触发器在编译期报错，而子网 A/B 与红蓝干扰机等不重叠作用域可共存。 |
| **GC-5** | **`RunManifest` 一键确定性复现** | 相同配置、插件摘要、数据/物化 IR 摘要、种子与容器镜像在同架构下重复运行，汇总指标与逐包/决策轨迹满足一级确定性复现。 |
| **GC-6** | **三层配置化扩展、物化缓存与能力解耦** | 不修改 C++ 代码，仅通过 `ScenarioPreset`（ID 键控覆盖）+ Python `MaterializedPlugin`（输出标准 IR）接入自定义天线/业务/干扰时间线；验证批量扫参二次命中 `Materialization Cache`（0 秒重算）；验证引擎小版本新增无关原语时存量插件零修改通过 `EngineCapabilityManifest` 校验。 |
| **GC-7** | **双机协同、共享 GPU 推理池与双轨复现** | 从 DGX Spark 提交 `ScenarioSpec`/`ExperimentSpec` 至 x64 100+ 核 + RTX 5090 主力机执行，多路并发 Runner 通过共享 GPU 推理 Worker 池跑 `per_target` 批量控制无 OOM，并验证 `ACTION_LOG_REPLAY` 在跳过 GPU 推理时达成一级逐比特复现。 |

### 2.4 数据来源与结果可信度等级

每次运行报告必须自动附带 `confidence_level`（按最弱一环取下界）：
1. `MEASURED_REPLAY` — 全量关键输入来自已校验实测回放且无缺口兜底；
2. `HYBRID_CALIBRATED` — 实测数据与经过标定的物理模型/Sionna-RT/PER 表混合；
3. `MODEL_ASSUMPTION` — 纯物理模型或未实测标定参数假设下的相对比较；
4. `EXTRAPOLATED_OR_FALLBACK` — 显式启用了 `clamp` 越界外推、`hold_last` 或 `fallback_model`。

### 2.5 后续评审的决定索引（ADR-0010 至 ADR-0016）

本基线定稿之后，项目又做过三次评审。它们的决定记录在下面几份文档里。这些决定按“只增不改”的方式扩展本基线。与本基线原有表述不一致的地方，以较新的记录为准。

| 范围 | 决定 | 记录 |
|---|---|---|
| 网页控制台 | 控制台由远程作业网关提供，用户登录后使用，只走加密连接 | [ADR-0010](../adr/0010-authenticated-web-console-on-the-job-gateway.md) |
| 仿真引擎 | 只保留 Python 参考引擎，不编译任何东西。后来由 ADR-0013 修订为两个引擎 | [ADR-0011](../adr/0011-one-simulation-engine-the-python-reference-engine.md) |
| 数字孪生与双引擎 | 平台增加数字孪生。容器化的 ns-3 + 5G-LENA 引擎作为第二个引擎后端，接在同一个接口上 | [ADR-0013](../adr/0013-digital-twin-architecture-dual-engine-and-realtime-idl.md) |
| 网页控制台的外观 | 以三个参考页面为准。全站采用课题四的视觉语言，数字孪生合并为一个孪生工作区。它取代了 ADR-0012 | [ADR-0014](../adr/0014-the-web-consoles-look-follows-the-three-reference-pages.md) |
| 卫星通信仿真 | 在 Python 引擎里仿真非地面网络，覆盖低轨、中轨和同步轨道，直到无线接口的定时关系 | [ADR-0015](../adr/0015-satellite-communication-is-simulated-in-the-python-engine.md) |
| 一键部署 | 在运行 Kubernetes 的 x86_64 + NVIDIA GPU 服务器上，用一条命令完成带 GPU 的部署，包括安装、升级、备份和自检 | [ADR-0016](../adr/0016-the-platform-is-installed-by-one-command-on-kubernetes-with-a-gpu.md) |

与本基线原有表述不一致的地方有三处：

- **镜像只为 x86_64 构建**。本基线写的是双架构（arm64 和 amd64）镜像。现在 DGX Spark 只作为编写想定的机器，不运行平台的镜像。
- **第二个引擎的运行方式**。ADR-0013 原来规定每次运行启动一个独立的引擎容器。现在引擎作为独立的服务运行，与网关分开。
- **卫星链路的定时关系由 Python 引擎实现**。本基线把 3GPP 协议栈的保真度交给容器化的引擎。卫星链路是例外。

ADR-0012 已被 ADR-0014 取代，所以没有单列。

两次评审的问答记录如下，其中有已核实的事实、每一题的回答和实施的顺序：

- [扩展性深度评审问答记录](./extensibility-grill.md)（Q1–Q13）
- [外观重构、GPU 一键部署与卫星通信评审问答](./redesign-deploy-ntn-grill.md)（Q1–Q51）

---

## 3. 领域代码建模（指导工程，非工程实现）

> 以下 Python 类型契约表达**领域模型、边界与不变量**，不含具体 C++ 粘合、IPC 序列化或数据库表 DDL 实现。

### 3.1 引擎能力自描述契约（`EngineCapabilityManifest`）

```python
from dataclasses import dataclass, field
from enum import Enum
from typing import Literal, Optional, Protocol

class ApplyBoundary(str, Enum):
    NEXT_TX_BOUNDARY = "next_tx_boundary"               # 不撕裂在途通信包
    NEXT_FRAME_BOUNDARY = "next_frame_boundary"         # 帧边界原子切换（如 TDMA 时隙表）
    IMMEDIATE_WITH_CHUNK_SPLIT = "immediate_with_chunk_split"  # 仅干扰突跳/故障，触发包内 Chunk 切分

class DirtyGraphKind(str, Enum):
    NONE = "none"
    LOGICAL_GRAPH = "logical_graph"
    INTERFERENCE_GRAPH = "interference_graph"

@dataclass(frozen=True)
class PrimitiveSchema:
    primitive_id: str                   # e.g., "mac.tdma.v1", "prop.sionna_trace.v1"
    category: Literal["mac", "phy", "channel", "antenna", "mobility", "traffic", "jammer", "fault"]
    version: str
    params_json_schema: dict[str, object]

@dataclass(frozen=True)
class ControlKnobSpec:
    knob_id: str                        # e.g., "radio.center_freq_hz", "tdma.slot_table"
    value_json_schema: dict[str, object]
    target_level: Literal["node", "interface", "subnet", "global"]
    apply_boundary: ApplyBoundary
    dirty_graphs: tuple[DirtyGraphKind, ...]

@dataclass(frozen=True)
class EngineCapabilityManifest:
    """由固化 C++ 底座在镜像构建时自动导出，作为全部配置的唯一校验真相源。"""
    engine_capability_api: str          # SemVer, e.g., "1.1.0"
    ns3_baseline_id: str
    cpu_arch: Literal["linux/arm64", "linux/amd64"]
    supported_ir_versions: dict[str, str]
    primitives: tuple[PrimitiveSchema, ...]
    observables: dict[str, dict[str, object]]  # observable_id -> JSON Schema
    knobs: tuple[ControlKnobSpec, ...]
```

### 3.2 异构节点、双图、信道权威与一等公民配置模型

```python
class ChannelAuthorityMode(str, Enum):
    PHYSICAL_MODEL = "physical_model"
    MEASURED_LOSS_TRACE = "measured_loss_trace"
    MEASURED_SINR_TRACE = "measured_sinr_trace"

class NodeRole(str, Enum):
    TERMINAL = "terminal"
    RELAY = "relay"
    GATEWAY = "gateway"
    PASSIVE_MONITOR = "passive_monitor"
    JAMMER = "jammer"                   # 仅发频谱干扰，无接收 MAC

@dataclass(frozen=True)
class ModelSpecRef:
    """统一模型槽位：可指向 C++ EnginePrimitive 或编译期 MaterializedPlugin。"""
    type: str                           # e.g., "mac.tdma.v1" 或 "py.antenna.phased_custom"
    version: str
    params: dict[str, object] = field(default_factory=dict)

@dataclass(frozen=True)
class RadioInterfaceSpec:
    interface_id: str
    band_center_hz: float
    bandwidth_hz: float
    tx_power_dbm: float
    antenna: ModelSpecRef
    protocol_stack: ModelSpecRef
    per_table_ref: Optional[str]        # CollectedDataAsset ID 或 Materialized IR 引用
    channel_mode: ChannelAuthorityMode
    # 不变量：同一 interface_id 禁止挂载多个 MAC；JAMMER 禁止配置接收 MAC。

@dataclass(frozen=True)
class NodeProfile:
    profile_id: str
    role: NodeRole
    mobility: ModelSpecRef
    interfaces: tuple[RadioInterfaceSpec, ...]
    # 不变量：GATEWAY/RELAY 跨子网桥接时必须拥有 >= 2 个接口

@dataclass(frozen=True)
class HeterogeneousNodeSpec:
    node_id: str
    profile_id: str
    subnet_ids: tuple[str, ...]
    metadata: dict[str, str] = field(default_factory=dict)

@dataclass(frozen=True)
class LogicalLinkSpec:
    """逻辑通信图边（规模典型为 ~2N），不限制物理层同频干扰。"""
    link_id: str
    src_node_id: str
    src_interface_id: str
    dst_node_id: str
    dst_interface_id: str
    link_role: Literal["access", "relay", "backup", "backbone"]

@dataclass(frozen=True)
class InterferencePruningPolicy:
    """物理干扰图独立剪枝规则。"""
    require_band_overlap: bool = True
    min_rx_interference_dbm: Optional[float] = None
    min_i_over_n_db: float = -10.0      # 默认保留 I/N >= -10 dB 的干扰源
    max_distance_m: Optional[float] = None

@dataclass(frozen=True)
class EnvironmentSpec:
    propagation: ModelSpecRef
    noise_figure_db: float
    ambient_psd_dbm_hz: float

@dataclass(frozen=True)
class TrafficFlowSpec:
    flow_id: str
    src_node_id: str
    dst_node_id: str
    model: ModelSpecRef                 # 原语或 MaterializedPlugin（生成离散事件流）
    start_s: float
    stop_s: float

@dataclass(frozen=True)
class JammerSpec:
    jammer_id: str
    node_id: str
    interface_id: str
    waveform: ModelSpecRef              # 连续/脉冲/扫频原语或物化事件流

@dataclass(frozen=True)
class FaultSpec:
    fault_id: str
    target_scope: "ControlScope"
    rule: ModelSpecRef                  # 节点失效/链路中断原语或物化事件流
```

### 3.3 真实采集数据资产、4 类标准物化 IR 与内容寻址缓存

```python
class DataAssetKind(str, Enum):
    TRAJECTORY_ATTITUDE = "trajectory_attitude"
    LINK_LOSS_OR_SNR = "link_loss_or_snr"
    INTERFERENCE_PSD = "interference_psd"
    PER_BLER_TABLE = "per_bler_table"

class MaterializedIrKind(str, Enum):
    """C++ 底座唯一识别的 4 类版本化标准物化中间表（Arrow/Parquet/HDF5）。"""
    ANTENNA_GAIN_GRID = "antenna_gain_grid"           # (az, el, freq) -> dBi
    CHANNEL_TRACE_TENSOR = "channel_trace_tensor"     # (t, src, dst, freq_bin) -> loss/SINR/PSD
    PER_LOOKUP_TABLE = "per_lookup_table"             # (mcs, pkt_len, eff_sinr) -> per
    DISCRETE_EVENT_STREAM = "discrete_event_stream"   # (t, target, kind, payload)

class ResampleRule(str, Enum):
    STEP_HOLD = "step_hold"
    LINEAR = "linear"
    NEAREST = "nearest"

class GapPolicy(str, Enum):
    FAIL_FAST = "fail_fast"
    HOLD_LAST = "hold_last"
    MARK_UNAVAILABLE = "mark_unavailable"
    FALLBACK_MODEL = "fallback_model"

class OutOfRangePolicy(str, Enum):
    FAIL_FAST = "fail_fast"
    CLAMP_UNSCALED = "clamp_unscaled"   # 启用后自动降级为 EXTRAPOLATED_OR_FALLBACK

@dataclass(frozen=True)
class DataAlignmentPolicy:
    epoch_offset_s: float
    resample: ResampleRule
    gap_policy: GapPolicy = GapPolicy.FAIL_FAST
    out_of_range_policy: OutOfRangePolicy = OutOfRangePolicy.FAIL_FAST

@dataclass(frozen=True)
class BindingMap:
    """显式将外场原始标识映射到场景 ID 与仿真零点。"""
    raw_to_node_id: dict[str, str]
    raw_to_interface_id: dict[str, str] = field(default_factory=dict)
    raw_time_origin_iso: str = ""

@dataclass(frozen=True)
class CollectedDataAsset:
    asset_id: str
    version: str
    kind: DataAssetKind
    uri: str                            # 本地/主力机受控目录 Parquet/HDF5/CSV（不入 Git）
    sha256: str
    schema_version: str
    unit_map: dict[str, str]
    has_reference_signal_power_s: bool = False
    has_noise_plus_interference: bool = False
    has_full_psd: bool = False
    source_note: str = ""

@dataclass(frozen=True)
class MaterializationCacheKey:
    """纯函数物化插件的内容寻址缓存键（支持 Sionna-RT 等高开销 GPU 资产跨扫参复用）。"""
    plugin_id: str
    plugin_version: str
    dependencies_lock_hash: str
    canonical_params_sha256: str
    upstream_asset_digests: tuple[str, ...]
    materialization_seed: int
    hardware_profile_tag: str           # e.g., "cuda12.8-sm120-rtx5090" / "cpu-arm64"

@dataclass(frozen=True)
class MaterializedIrArtifact:
    ir_id: str
    kind: MaterializedIrKind
    ir_schema_version: str
    cache_key_sha256: str
    artifact_sha256: str
    uri: str
    cache_hit: bool
```

### 3.4 核心数据对象、组合包、作用域与包血缘

```python
class ConfidenceLevel(str, Enum):
    MEASURED_REPLAY = "measured_replay"
    HYBRID_CALIBRATED = "hybrid_calibrated"
    MODEL_ASSUMPTION = "model_assumption"
    EXTRAPOLATED_OR_FALLBACK = "extrapolated_or_fallback"

class ReplayMode(str, Enum):
    LIVE_REEXEC = "live_reexec"
    ACTION_LOG_REPLAY = "action_log_replay"  # 跳过 AI/GPU 推理，按记录日志实现一级确定性复现

@dataclass(frozen=True)
class ControlScope:
    """编译期可静态展开到精确目标集合的作用域描述。"""
    node_ids: tuple[str, ...] = ()
    interface_refs: tuple[tuple[str, str], ...] = ()  # (node_id, interface_id)
    subnet_ids: tuple[str, ...] = ()
    roles: tuple[NodeRole, ...] = ()
    all_nodes: bool = False

@dataclass(frozen=True)
class TriggerPolicy:
    """低频触发器白名单（编译期禁止原始逐包事件触发）。"""
    kind: Literal["periodic", "frame_boundary", "windowed_event"]
    interval_ms: Optional[float] = None
    event_kind: Optional[str] = None
    min_cooldown_ms: Optional[float] = None           # windowed_event 必填且 > 0

@dataclass(frozen=True)
class PluginBinding:
    """支持同一 Python 插件按不同配置、作用域与触发器多实例化。"""
    instance_id: str
    plugin_id: str
    plugin_version: str
    scope: ControlScope
    trigger: Optional[TriggerPolicy] = None           # CONTROL_POLICY 必填
    params: dict[str, object] = field(default_factory=dict)

@dataclass(frozen=True)
class ScenarioPreset:
    """声明式组合包：仅允许按稳定 ID 键控合并/覆盖或显式 remove，禁止列表隐式拼接。"""
    preset_id: str
    version: str
    node_profiles: dict[str, NodeProfile] = field(default_factory=dict)
    plugin_bindings: dict[str, PluginBinding] = field(default_factory=dict)
    default_analyzers: dict[str, PluginBinding] = field(default_factory=dict)
    remove_ids: dict[str, tuple[str, ...]] = field(default_factory=dict)

@dataclass(frozen=True)
class ScenarioSpec:
    scenario_id: str
    version: str
    duration_s: float
    preset_refs: tuple[tuple[str, str], ...]          # (preset_id, version)
    environment: EnvironmentSpec
    node_profiles: dict[str, NodeProfile]             # 按 profile_id 键控
    nodes: dict[str, HeterogeneousNodeSpec]           # 按 node_id 键控（默认 >= 64）
    logical_links: dict[str, LogicalLinkSpec]         # 按 link_id 键控（典型 ≈ 2N）
    traffic_flows: dict[str, TrafficFlowSpec]         # 按 flow_id 键控
    jammers: dict[str, JammerSpec]                    # 按 jammer_id 键控
    faults: dict[str, FaultSpec]                      # 按 fault_id 键控
    interference_pruning: InterferencePruningPolicy
    data_bindings: tuple[tuple[str, BindingMap, DataAlignmentPolicy], ...]
    plugin_bindings: dict[str, PluginBinding]         # 按 instance_id 键控
    output_level: Literal["summary", "sampled_trace", "diagnostic_full"]
    base_seed: int

@dataclass(frozen=True)
class ExperimentSpec:
    experiment_id: str
    scenario_ref: str
    sweep_params: dict[str, list[object]]
    seed_list: tuple[int, ...]
    max_cpu_workers: int                              # e.g., x64 主力机可配 64~100
    gpu_worker_slots: int = 1                         # 共享 GPU 推理 Worker 槽位上限，防 CUDA OOM
    target_host: Literal["local", "compute_gateway"] = "local"
    baseline_run_id: Optional[str] = None

@dataclass(frozen=True)
class BuildPlan:
    """由展开后的规范 ScenarioSpec + EngineCapabilityManifest 编译出的确定性装配蓝图。"""
    build_plan_digest: str
    scenario_canonical_digest: str                    # Preset 展开合并后的完整规范摘要
    engine_capability_api: str
    creation_order: tuple[str, ...]
    resolved_plugins: tuple["LockedPlugin", ...]
    resolved_assets: tuple[CollectedDataAsset, ...]
    materialized_irs: tuple[MaterializedIrArtifact, ...]
    control_dag: tuple[tuple[str, tuple[str, ...]], ...]  # (stage_name, (instance_id, ...))
    scoped_knob_owners: dict[tuple[str, str], str]        # (resolved_target_id, knob_id) -> instance_id
    scoped_blackboard_owners: dict[tuple[str, str], str]  # (resolved_target_id, topic) -> instance_id
    confidence_level: ConfidenceLevel

@dataclass(frozen=True)
class RunManifest:
    run_id: str
    scenario_id: str
    experiment_id: Optional[str]
    parent_run_id: Optional[str]
    engine_image_digest: str
    ns3_baseline_id: str
    engine_capability_api: str
    sdk_version: str
    cpu_arch: Literal["linux/arm64", "linux/amd64"]
    gpu_model: Optional[str]
    cuda_version: Optional[str]
    replay_mode: ReplayMode
    scenario_canonical_digest: str
    build_plan_digest: str
    locked_plugins: tuple["LockedPlugin", ...]
    asset_digests: dict[str, str]
    materialized_ir_digests: dict[str, str]
    rng_allocation_rule: str
    base_seed: int
    control_replay_log_uri: Optional[str]             # 含 ControlAction + ControlBlackboard 完整 I/O
    pruning_threshold_snapshot: InterferencePruningPolicy
    termination_reason: str
    confidence_level: ConfidenceLevel
    artifact_checksums: dict[str, str]

@dataclass(frozen=True)
class PacketLineage:
    """跨多接口中继与重传不重复计数的唯一血缘键。"""
    flow_id: str
    flow_packet_id: str                 # 业务端到端恒定不变
    hop_id: int                         # 每次中继转发 +1
    transmission_id: str                # 每次链路发射重新分配
    attempt_id: int                     # 同一 transmission 内重传序号
```

### 3.5 Python 插件契约、开放阶段 DAG 与批量控制接口

```python
class PluginKind(str, Enum):
    DATA_ADAPTER = "data_adapter"
    MATERIALIZED_MODEL = "materialized_model"         # Tier 2 编译期纯函数物化插件
    SCENARIO_GENERATOR = "scenario_generator"
    CONTROL_POLICY = "control_policy"                 # Tier 3 运行期低频批量控制插件
    ANALYZER = "analyzer"

class ExecutionIsolation(str, Enum):
    IN_PROCESS = "in_process"                         # 轻量纯 Python 默认（零 IPC 延迟）
    SUBPROCESS_IPC = "subprocess_ipc"                 # 重依赖 AI (PyTorch/CUDA) 或崩溃隔离
    SHARED_GPU_POOL = "shared_gpu_pool"               # 多 Runner 复用的有限槽位 GPU 推理池

class ControlExecutionMode(str, Enum):
    CENTRALIZED = "centralized"                       # 单实例统管整个 ControlScope
    PER_TARGET = "per_target"                         # 平台托管每目标独立状态+子RNG，按批次送入推理

@dataclass(frozen=True)
class StagePlacement:
    """开放阶段定位：推荐默认主干 sensing → spectrum_control → resource_schedule → routing。"""
    stage_name: str
    after: tuple[str, ...] = ()
    before: tuple[str, ...] = ()

@dataclass(frozen=True)
class PluginManifest:
    plugin_id: str
    version: str
    kind: PluginKind
    isolation: ExecutionIsolation
    entrypoint: str                                   # Python module:object
    sdk_api: str
    engine_capability_api: str                        # SemVer 范围（如 "^1.0"），解耦引擎小版本升级
    config_schema_path: str
    dependencies_lock_hash: str
    requires_primitives: tuple[str, ...] = ()
    requires_observables: tuple[str, ...] = ()
    requires_knobs: tuple[str, ...] = ()
    # 仅 MATERIALIZED_MODEL 填写：
    produces_ir_kind: Optional[MaterializedIrKind] = None
    requires_gpu: bool = False
    # 仅 CONTROL_POLICY 填写：
    execution_mode: Optional[ControlExecutionMode] = None
    stage: Optional[StagePlacement] = None
    writes_knobs: tuple[str, ...] = ()
    reads_blackboard_topics: tuple[str, ...] = ()
    writes_blackboard_topics: tuple[str, ...] = ()
    decision_delay_s: float = 0.0
    timeout_ms: int = 500

class DataAdapterPlugin(Protocol):
    def convert(self, raw_uri: str, binding: BindingMap, policy: DataAlignmentPolicy) -> CollectedDataAsset: ...

class MaterializedPlugin(Protocol):
    """纯确定性函数：禁止读系统时钟/未定种子/未声明外部文件，支持内容寻址缓存。"""
    def materialize(
        self,
        params: dict[str, object],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: "DeterministicRng",
        out_dir: str,
    ) -> MaterializedIrArtifact: ...

class ScenarioGeneratorPlugin(Protocol):
    def generate(self, params: dict[str, object], rng: "DeterministicRng") -> ScenarioSpec: ...

class ControlPolicyPlugin(Protocol):
    """Tick-Batched 统一批量接口：同虚拟时刻同阶段一次聚合调用，兼顾纯 Py 与 GPU 向量化推理。"""
    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, "ReadOnlySimView"],
        target_states: dict[str, object],             # centralized 仅 1 键；per_target 按 target_id 隔离
        blackboard_in: "ReadOnlyBlackboard",
        target_rngs: dict[str, "DeterministicRng"],
        params: dict[str, object],
    ) -> tuple[dict[str, "ControlAction"], dict[str, object], dict[str, object]]:
        """返回: (actions_by_target, updated_states_by_target, blackboard_writes)"""
        ...

    def fallback_batch(
        self,
        sim_time_s: float,
        target_ids: tuple[str, ...],
        reason: str,
    ) -> dict[str, "ControlAction"]: ...

class AnalyzerPlugin(Protocol):
    def analyze(self, run_manifest: RunManifest, parquet_dir: str) -> dict[str, object]: ...
```

### 3.6 启动前两级校验规则（核心不变量）

1. **Schema 校验**：类型、单位（Hz / dBm / s / m）、必填项、枚举、数组长度、值域；所有 `ModelSpecRef.params` 与 `PluginBinding.params` 对照 `EngineCapabilityManifest` 及插件自身 JSON Schema 强校验。
2. **语义校验（`BuildPlan` 编译拦截）**：
   - **组合包合并校验**：`ScenarioPreset` 仅允许按稳定 ID 键控覆盖或显式 `remove_ids`，展开后生成完整规范 `ScenarioSpec` 并计算 `scenario_canonical_digest`；
   - **能力子集与 SemVer 解耦校验**：核对全部插件的 `engine_capability_api` SemVer 范围及其 `requires_primitives / requires_observables / requires_knobs` 均存在于当前引擎导出的 `EngineCapabilityManifest` 中；
   - **信道权威与 `ΔPSD` 校验**：
     - `MEASURED_SINR_TRACE` + 同频外部干扰注入：资产必须满足 `has_reference_signal_power_s == True` 且 `(has_noise_plus_interference or has_full_psd)`，否则拒跑；
     - `MEASURED_LOSS_TRACE`：禁止同时启用同一链路合成传播/衰落模型；
   - **节点与拓扑结构校验**：同 `RadioInterface` 禁混装冲突 MAC；`JAMMER` 禁挂接收 MAC；跨子网 `RELAY/GATEWAY` 至少 2 接口；`logical_links`、`traffic_flows`、`jammers`、`faults` 端点全部存在；
   - **低频触发护栏校验**：`CONTROL_POLICY` 的 `TriggerPolicy` 必须命中白名单（`periodic` / `frame_boundary` / `windowed_event` 且 `min_cooldown_ms > 0`），拦截任何原始逐包触发；
   - **开放阶段 DAG 与作用域单写入者校验**：对所有绑定的 `StagePlacement` 拓扑排序判环；把每个 `PluginBinding.scope` 静态展开到精确目标集，检查 `(resolved_target_id, knob_id)` 与 `(resolved_target_id, blackboard_topic)` 无交叉重复写入；检查每个 `reads_blackboard_topics` 均由上游阶段提供；
   - **资产与物化缓存校验**：校验全部实测资产 `sha256` 与 `GapPolicy/OutOfRangePolicy`；计算每个 `MaterializedPlugin` 的 `MaterializationCacheKey`，命中则校验 IR `sha256` 直接复用，未命中则执行物化并入库；
   - **置信度自动降级**：启用 `CLAMP_UNSCALED` / `HOLD_LAST` / `FALLBACK_MODEL` 时自动将 `confidence_level` 降级为 `EXTRAPOLATED_OR_FALLBACK`。

### 3.7 统一失败原因码（禁止把协议失败与 PHY 失败混计）

| 分类 | 原因码 | 归属层 |
|---|---|---|
| 拓扑 / 接入 / 路由 | `UNREGISTERED`、`NO_ROUTE`、`NO_SLOT`、`HALF_DUPLEX_BLOCKED`、`LINK_OUTAGE`、`NODE_FAILED` | 逻辑通信图 / MAC |
| 物理层逐包判决 | `HEADER_SYNC_FAILED`、`LOW_SINR`、`CRC_FAILED`、`JAMMING_DOMINANT` | 唯一逐包判决链（PHY） |
| 资产 / 控制兜底 | `DATA_GAP_UNAVAILABLE`、`CONTROL_TIMEOUT_FALLBACK` | 数据资产 / 控制策略 |

---

## 4. 架构视图与交互图（Mermaid）

### 4.1 双机异构算力与三层扩展模块依赖图

```mermaid
flowchart TB
    subgraph Spark["节点 A：NVIDIA DGX Spark (20核 ARM64 + Blackwell 128GB 统一内存)"]
        LLM["本地 70B 大模型 Agent (想定生成 / 校验解释 / 对比分析)"]
        CLI["Python SDK / CLI / Preset 编辑器"]
        LocalDbg["本地小规模调试 Runner (linux/arm64 镜像)"]
    end

    subgraph Server["节点 B：计算主力机 (100+核 x86_64 + RTX 5090 32GB)"]
        GW["轻量远程作业网关 (FastAPI / SSH CLI)"]
        Compiler["场景编译器 (Preset ID合并 + EngineCapabilityManifest 校验)"]
        Cache["内容寻址物化缓存 + SQLite 权威元数据 + Parquet / RunManifest"]
        MatGPU["Tier 2 物化执行器 (RTX 5090 Sionna-RT / CuPy / 纯 Py 插件)"]
        Sched["百核批量调度器 (ExperimentSpec)"]
        GPUPool["共享 GPU 推理 Worker 池 (有限 gpu_worker_slots)"]

        subgraph Runners["ns-3 独立 Runner 进程池 (linux/amd64 镜像，CPU 百核并发)"]
            Hook["Tick-Batched 控制桥接 + ControlBlackboard + 动作回放"]
            InProc["轻量纯 Py 控制插件 (in_process)"]
            subgraph Engine["固化 C++ 底座 (内部 ModelFactory + 导出 CapabilityManifest)"]
                IRReader["4 类标准 Materialized IR 读取器"]
                Topo["稀疏逻辑图 (~2N) + 移动/姿态/天线"]
                MAC["协议骨架 (TDMA/CSMA/多接口桥接)"]
                PHY["独立物理干扰图 + 唯一逐包判决链 + Knob 增量联动"]
                Trace["统一 Trace / 失败原因码 / Parquet 写出"]
            end
        end
    end

    LLM --> CLI
    CLI --> LocalDbg
    CLI <--> GW
    GW --> Compiler
    Compiler <--> Cache
    Compiler --> MatGPU
    MatGPU --> Cache
    GW --> Sched
    Sched --> Runners
    Cache --> IRReader
    IRReader --> Engine
    Engine <--> Hook
    Hook <--> InProc
    Hook <--> GPUPool
    Engine --> Trace
    Trace --> Cache
```

### 4.2 场景编译、物化缓存、批量控制与复现归档主时序图

```mermaid
sequenceDiagram
    actor User as 用户 / DGX Spark LLM Agent
    participant Comp as 场景编译器 (主力机)
    participant Cap as EngineCapabilityManifest
    participant Mat as MaterializedPlugin + 缓存 (5090)
    participant Runner as Python Runner (CPU 池)
    participant NS3 as C++ ns-3 固化底座
    participant Ctrl as ControlPolicyPlugin / 共享 GPU 池
    participant Store as 权威 SQLite / Parquet / RunManifest

    User->>Comp: 提交 ScenarioSpec / ExperimentSpec (引用 ScenarioPreset)
    Comp->>Cap: 拉取目标引擎能力清单与 Schema
    Comp->>Comp: Preset ID键控展开 + SemVer能力校验 + DAG判环 + 作用域单写入者校验
    Comp->>Mat: 按 MaterializationCacheKey 查询 4 类标准 IR
    alt 缓存命中
        Mat-->>Comp: 校验 sha256 直接复用 (0s 重算)
    else 缓存未命中
        Mat->>Mat: RTX 5090 (Sionna-RT/CuPy) 或 CPU 执行纯函数物化
        Mat-->>Store: 落盘不可变 Materialized IR + sha256
    end
    Comp-->>Store: 保存 BuildPlan + 展开后规范摘要 + 置信等级
    Comp->>Runner: 按 CPU 并发槽位拉起独立 Runner 进程
    Runner->>NS3: 挂载 4 类标准 IR 并装配异构节点与双图

    loop 仿真虚拟时间推进
        NS3->>NS3: 高频 C++ 热路径 (传播/干扰叠加/SINR/EESM/PER/CRC)
        opt 命中低频白名单触发器 (periodic / frame_boundary / windowed_event)
            NS3->>Runner: 冻结虚拟时钟，按 (sim_time_s, stage) 聚合全部目标视图
            Runner->>Ctrl: 一次 Tick-Batched 请求 (含隔离状态 + ControlBlackboard + 子 RNG)
            alt 正常返回
                Ctrl-->>Runner: 批量返回 ControlAction + 新状态 + 黑板写入
            else 超时或异常
                Runner->>Ctrl: 调用 fallback_batch 并记录审计事件
            end
            Runner->>Store: 记录决策与黑板 I/O (支持 ACTION_LOG_REPLAY)
            Runner->>NS3: 经 Δt 延迟在 Knob 声明的 apply_boundary 提交，自动重算 dirty_graphs
        end
    end

    NS3-->>Runner: 输出 Parquet 指标/事件/包轨迹与终止原因
    Runner-->>Store: 归档 RunManifest (含架构/GPU/IR 摘要/双轨回放元数据)
    Store-->>User: 返回结构化指标与 RunManifest 供对比分析
```

### 4.3 双图分离、标准 IR 输入与唯一逐包判决链

```mermaid
flowchart TD
    IR["4 类标准 Materialized IR 与实测资产 (AntennaGainGrid / ChannelTraceTensor / PerLookupTable / DiscreteEventStream)"] --> A
    Knob["运行期 Control Knob 生效 (自动触发 dirty_graphs 增量重算)"] --> B
    Knob --> C
    A["节点移动 / 姿态 / 天线扫描"] --> B["逻辑通信图 (~2N 稀疏活跃链路)"]
    A --> C["物理干扰图 (频段重叠 + I/N >= 阈值剪枝)"]
    B --> D["MAC / 接入 / 中继决定是否尝试发送"]
    D --> E{"信道权威模式？"}
    E -->|PHYSICAL_MODEL| F["传播损耗 + 天线增益 + 衰落 + 噪声 + 干扰源 PSD"]
    E -->|MEASURED_LOSS_TRACE| G["实测/物化总损耗 + 噪声 + 独立干扰源 PSD"]
    E -->|MEASURED_SINR_TRACE| H{"含 S(t) 与 N+I/PSD？"}
    H -->|是| I["实测 SINR + 增量 ΔPSD (数学严格叠加)"]
    H -->|否| J["纯实测 SINR (严禁叠加额外干扰)"]
    C --> F
    C --> G
    C --> I
    F --> K["包内时频 Chunk 划分 → 分段 SINR → 有效 SINR / EESM"]
    G --> K
    I --> K
    J --> K
    K --> L["按 MCS / 包长查 PER 表 (越界默认报错)"]
    L --> M["CRC / 逐包判决 + 统一失败原因码 + 随机流记录"]
```

### 4.4 多接口中继节点包血缘演进时序图

```mermaid
sequenceDiagram
    participant N1 as 源节点 (TDMA)
    participant R as 异构中继节点 (双接口: TDMA + CSMA)
    participant N2 as 目的节点 (CSMA)
    participant M as 统一指标记录器

    N1->>R: 发射 Attempt 1 (flow_packet_id=P1, hop=0, tx=T1, attempt=1)
    Note over R: 接口 A (TDMA) 收包，经唯一判决链成功
    R->>M: 记录 hop=0, tx=T1, result=OK
    Note over R: 桥接到接口 B (CSMA) 转发
    R->>N2: 发射 Attempt 1 失败 (flow_packet_id=P1, hop=1, tx=T2, attempt=1)
    N2->>M: 记录 hop=1, tx=T2, attempt=1, reason=LOW_SINR
    R->>N2: 重传 Attempt 2 成功 (flow_packet_id=P1, hop=1, tx=T2, attempt=2)
    N2->>M: 记录 hop=1, tx=T2, attempt=2, result=OK
    Note over M: 端到端统计按 flow_packet_id=P1 去重 (计 1 包送达)
```

### 4.5 Runner 生命周期状态机

```mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> VALIDATING: 加载 ScenarioSpec / CapabilityManifest / BuildPlan
    VALIDATING --> VALIDATION_FAILED: Schema/能力子集/触发器/单写入者/数据失败
    VALIDATING --> BUILDING_SCENARIO: 校验通过且 IR 物化/缓存就绪
    BUILDING_SCENARIO --> BUILD_FAILED: 装配异常
    BUILDING_SCENARIO --> READY: 双图与 4 类 IR 读取器初始化完成
    READY --> RUNNING: 启动虚拟时间主循环
    RUNNING --> FINALIZING: 正常结束 / 达到时长
    RUNNING --> TIMEOUT: 超时终止
    RUNNING --> CANCELLED: 外部取消
    RUNNING --> RUN_FAILED: 底座或插件不可恢复异常
    FINALIZING --> SUCCEEDED: Parquet + RunManifest 归档完成
    FINALIZING --> ARTIFACT_FAILED: 产物校验失败
    VALIDATION_FAILED --> [*]
    BUILD_FAILED --> [*]
    TIMEOUT --> [*]
    CANCELLED --> [*]
    RUN_FAILED --> [*]
    ARTIFACT_FAILED --> [*]
    SUCCEEDED --> [*]
```

---

## 5. 推荐工程目录蓝图与实施切片

### 5.1 仓库目录蓝图（面向 Phase 1）

```text
wireless-sim-platform/
├─ GLOSSARY.md                     # 领域词汇表（已同步 Q1–Q13）
├─ docs/
│  ├─ adr/                         # 架构决策记录 0001–0009（已建立）
│  ├─ design/                      # 本文档与合并评审问答记录
│  └─ reference/                   # 原始总体技术报告
├─ schemas/                        # JSON Schema：ScenarioSpec / Preset / CapabilityManifest / IR / Plugin / RunManifest
├─ engine/                         # 预编译 ns-3 双架构镜像 (arm64/amd64)、内部 ModelFactory 注册表、4 类 IR 读取器与 CapabilityManifest 导出器
├─ wsim/
│  ├─ compiler/                    # Preset ID键控展开、能力子集校验、DAG/作用域仲裁、BuildPlan 编译
│  ├─ materializer/                # Tier 2 纯函数物化执行器、内容寻址缓存、Sionna-RT / CuPy 适配器
│  ├─ runtime/                     # Runner、Tick-Batched 控制桥接、ControlBlackboard、动作回放器
│  ├─ gpu_pool/                    # 有限槽位共享 GPU 推理 Worker 池 (RTX 5090 / DGX Spark)
│  ├─ gateway/                     # 轻量作业网关与受控工具接口 (DGX Spark LLM ↔ x64+5090 主力机)
│  └─ store/                       # SQLite 元数据、内容寻址资产与 RunManifest 归档
├─ presets_examples/               # 官方声明式 ScenarioPreset 组合包示例
├─ plugins_examples/               # 5 类官方参考 Python 插件（含 Sionna-RT 物化与 MARL 批量控制示例）
├─ tests/
│  └─ golden/                      # GC-1 ~ GC-7 脱敏小体积 Golden 数据与回归用例
└─ data/                           # 本地/主力机受控实测与缓存目录（.gitignore 排除，不入 Git）
```

### 5.2 Phase 1 最小推进顺序

1. **底座、双架构镜像与能力清单冻结**：固化 `schemas/` 与双架构预编译 `ns3` Docker 镜像（`linux/arm64` 适配 DGX Spark + `linux/amd64` 适配 100+ 核服务器），实现内部 `ModelFactory`、`EngineCapabilityManifest` 自动导出与 4 类 `Materialized IR` 读取器，跑通纯 `PHYSICAL_MODEL` 双节点链路。
2. **双图与异构节点**：实现 `NodeProfile` / `RadioInterface`、一等公民 `ScenarioSpec` / `ScenarioPreset`（ID 键控合并）、稀疏逻辑图（`~2N`）与独立物理干扰剪枝图，完成 **GC-1、GC-2**（≥ 64 节点基准）。
3. **数据资产、物化缓存与防呆校验**：实现 `DataAdapterPlugin`、`MaterializedPlugin`（含 RTX 5090 Sionna-RT/CuPy 隔离环境示例）与内容寻址 `Materialization Cache`、三选一信道权威校验，完成 **GC-3、GC-6**。
4. **批量控制桥接、黑板与双轨复现**：实现 Tick-Batched 控制桥接、开放阶段 DAG、作用域化单写入者、`ControlBlackboard`、Knob `apply_boundary`/`dirty_graphs` 增量联动与 `LIVE_REEXEC`/`ACTION_LOG_REPLAY` 双轨复现，完成 **GC-4、GC-5**。
5. **双机协同与共享 GPU 推理池**：在 x64 100+ 核 + RTX 5090 主力机部署轻量作业网关与有限槽位共享 GPU 推理 Worker 池，在 DGX Spark 接入本地 70B 模型受控工具接口完成远程提交与对比分析闭环，完成 **GC-7**。
6. **Phase 2/3 预留接口**：存储层抽象支持由单机 SQLite/本地目录平滑升级为 PostgreSQL/MinIO；调度层预留 K8s/Slurm；插件注册表预留签名审核与多租户治理。
