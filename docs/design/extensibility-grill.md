# 扩展性深度评审与领域建模问答（合并总稿：Round 1–3）

> **评审主题**：当前设计能否满足“引擎 + 配置化 Py 插件”的核心链路？整体扩展性如何？  
> **参考基线**：[GLOSSARY.md](../../GLOSSARY.md) ｜ [需求工程与领域建模文档](./wireless-sim-platform-requirements-and-modeling.md) ｜ [ADR 0001–0007](../adr/)  
> **当前进度**：Round 1（Q1–Q5）✅ 已锁定 ｜ Round 2（Q6–Q10）✅ 已锁定 ｜ Round 3（Q11–Q13）✅ 已锁定（已确认收口）  
> **术语与决策同步**：已同步更新 [GLOSSARY.md](../../GLOSSARY.md)、[需求工程与领域建模文档](./wireless-sim-platform-requirements-and-modeling.md) 与 [ADR-0007](../adr/0007-stage-dag-and-single-writer-control-arbitration.md) / [ADR-0008](../adr/0008-three-tier-python-extensibility-and-capability-manifest.md) / [ADR-0009](../adr/0009-tick-batched-control-and-dual-host-gpu-compute.md)。

---

## 一、背景诊断（为什么开展本轮评审）

当前设计的物理保真与复现闭环（双图分离、三选一信道权威、$\Delta\text{PSD}$ 数学防呆、同步冻结时钟、包血缘）非常扎实，但对照“**引擎 + 配置化 Py 插件**”的核心链路，原设计存在 **5 处结构性扩展卡点**：

1. **术语与扩展面断层**：“配置化 Py 插件”原未在 `GLOSSARY.md` 定义，实际混含了配置化引擎原语、编译期物化 Py 插件与运行期低频控制插件；自定义业务流、天线方向图/衰落公式、反应式干扰机、动态故障注入落入“Python 写不了、C++ 被冻结”的夹缝。
2. **引擎 ↔ Python 缺少能力自描述契约**：`protocol_stack: str`、`antenna_model_ref: str` 是无 Schema 约束的裸字符串；C++ 底座暴露的原语、可观测字段和可写旋钮没有版本化清单。
3. **控制编排被写死且缺作用域（Scope）**：`ControlStage` 在 ADR-0007 中写死为 4 个固定枚举，`BuildPlan.field_owners: dict[str, str]` 无作用域模型，无法支持多子网独立控频、红蓝对抗、分布式多智能体及新控制域。
4. **单点同步 IPC 打穿规模红线**：默认强制 `SUBPROCESS_IPC` 且逐节点单次回调，在 64～256+ 节点帧级控制下会引发百万级同步 IPC 往返。
5. **`ScenarioSpec` 配置主干漏项**：缺少业务流、干扰源、故障、信道/环境配置，且缺少支持同一插件多实例化的 `PluginBinding` 结构。

---

## 二、双机异构硬件与算力分工评估（已结合真实配置更新）

### 1. 你的两台核心硬件资产画像

| 维度 | 节点 A：NVIDIA DGX Spark | 节点 B：100+ 核计算服务器 |
|---|---|---|
| **CPU 架构与核心** | GB10 Grace **20 核 ARM64（aarch64）**（10× X925 + 10× A725） | **100+ 核 x86_64（amd64）** |
| **GPU 与显存** | Blackwell（SM120+，第 4 代 RT Core），**128 GB 统一内存**（LPDDR5x，273 GB/s，NVLink-C2C 零拷贝） | **RTX 5090 32 GB**（Blackwell SM120，第 4 代 RT Core，GDDR7 **~1.79 TB/s 高带宽**） |
| **最强定位** | **智能想定工作站 + 本地大模型（70B 级）+ 研发调试 + 超大内存预处理** | **高吞吐仿真主力机：100 路 CPU 并发扫参 + RTX 5090 高速物化（Sionna-RT）与批量 AI 控制推理** |

### 2. 黄金协同分工与避坑要点

- **绝佳互补（两台同属 Blackwell SM120+ / CUDA 12.8+ 软件栈！）**：
  - **DGX Spark（128 GB 统一内存）做“想定与智能控制面”**：本地流畅运行 70B 级开源大模型（vLLM / NIM / Ollama），承接“自然语言 → `ScenarioSpec` / `ScenarioPreset` 生成、模板检索、校验错误解释、试验报告总结”；同时用 20 核本地跑小规模研发单测与 Golden Cases 调试；遇到单张 32 GB 显存放不下的超大张量预处理，也能在 128 GB 统一内存中从容完成。
  - **100+ 核 x64 + RTX 5090 32 GB 做“仿真与 GPU 执行主力”**：
    1. **100+ 核 CPU**：并发跑数十至百路固化 ns-3 Runner（蒙特卡洛重复、参数扫描），把 `ExperimentSpec` 压到分钟级；
    2. **RTX 5090（GDDR7 带宽是 DGX Spark 的 6 倍+）**：全速跑 **Tier 2 编译期物化**（Sionna-RT 射线追踪、CuPy 信道/干扰矩阵预计算、PER 标定）与 **Tier 3 运行期批量 AI 控制推理**（通过有限槽位的共享 GPU 推理 Worker 池，防止 100 路 Runner 拉起 100 个 CUDA 上下文打爆 32 GB 显存）。
- **必须守住的 3 条工程护栏**：
  1. **不魔改 ns-3 内核上 GPU**：ns-3 主循环吃 CPU 单核与百核并行，GPU 专注 Tier 2 物化 + Tier 3 批量推理；
  2. **软件栈隔离**：Blackwell (`sm_120+`) 需 **CUDA 12.8+、Mitsuba ≥ 3.9、Dr.Jit ≥ 1.4**（Dr.Jit 已放弃 TensorFlow，走 PyTorch 路线），与轻量 ns-3 环境分容器/venv 隔离；
  3. **多架构与复现分级**：构建双架构 ns-3 镜像（`linux/arm64` + `linux/amd64`）；同机同镜像为一级确定性复现，Spark（ARM64）与 5090 服务器（AMD64）跨架构对比标定为二级复现，含 GPU 推理场景用 `ACTION_LOG_REPLAY` 保一级复现。

---

## 三、Round 1 决策记录（Q1–Q5，✅ 已全部锁定）

### ✅ Q1 - “配置化 Py 插件”的扩展分层边界
- **方案 A（已选）**：三层扩展面——① 配置化引擎原语（`Engine Primitive`）；② 编译期物化 Py 插件（`Materialized Plugin`，在 `BuildPlan` 编译时将自定义天线/传播/PER/业务/干扰/故障物化为标准表/事件流交给 C++ 原速执行）；③ 运行期低频控制 Py 插件（`Control Policy Plugin`）。
- **你的回答**：`A`

### ✅ Q2 - 固化 C++ 底座的内部插件化与能力自描述契约
- **方案 A（已选）**：C++ 底座内部保留模块化 `ModelFactory` 注册机制，且预编译引擎镜像构建时自动导出版本化 `EngineCapabilityManifest`（声明原语 Schema、可观测字段、可写 `Control Knob` 与值域），Python 编译器据此强校验。
- **你的回答**：`A`

### ✅ Q3 - 控制插件的阶段 DAG 开放性与写入作用域（Scope）模型
- **方案 A（已选）**：将 `ControlStage` 从固定 4 枚举改为带默认主干的可扩展 DAG（支持 `before/after` 插入自定义阶段，编译期判环）；将单写入者从全局 `field` 升级为 `(ControlScope, field)` 展开交集检测（支持多子网、红蓝对抗、分布式多智能体）。
- **你的回答**：`A`

### ✅ Q4 - 运行期 Python 插件的通信批处理与隔离策略
- **方案 A（已选）**：引擎与控制插件采用同刻同阶段批量聚合协议（Tick-Batched）；隔离按运行环境声明（轻量纯 Py 默认 `in_process`，重依赖 AI / 崩溃隔离用 `subprocess_ipc` 并允许同环境复用 Worker）。
- **你的回答**：`A，目前我们也可以使用GPU对仿真进行加速，我们的服务器也有100+core cpu`

### ✅ Q5 - `ScenarioSpec` 的配置化装配哲学
- **方案 A（已选）**：无线核心领域（`environment/channel`、`node_profiles/nodes`、`logical_links`、`traffic_flows`、`jammers`、`faults`、`data_bindings`）作为强类型一等公民区块，内部模型槽位统一 `{type, version, params}`；显式新增 `plugin_bindings` 支持同一插件多实例绑定。
- **你的回答**：`A`

- **Round 1 补充**：`我是想基于nv的dgx spark平台进行部署开发，你可以评估下方案`

---

## 四、Round 2 决策记录（Q6–Q10，✅ 已全部锁定）

### ✅ Q6 - 编译期物化插件的标准中间表（Canonical IR）与声明式组合包（Preset）
- **方案 A（已选）**：C++ 底座收敛为 4 类版本化标准物化中间表（`Materialized IR`：`AntennaGainGrid`、`ChannelTraceTensor`、`PerLookupTable`、`DiscreteEventStream`），同时把声明式组合包（`ScenarioPreset`）纳入一等复用单元。
- **你的回答**：`A`

### ✅ Q7 - 运行期控制插件的触发护栏与跨插件黑板（Control Blackboard）
- **方案 A（已选）**：触发器限定低频白名单（`periodic`、`frame_boundary`、`windowed_event + min_cooldown_ms`，编译期禁止原始逐包触发）；引入作用域化、单写入者、落盘可回放的 `ControlBlackboard` 承载跨阶段插件自定义数据传递。
- **你的回答**：`A`

### ✅ Q8 - 有状态控制插件的执行模式与 GPU/AI 回放语义
- **方案 A（已选）**：显式区分 `execution_mode: centralized | per_target`（`per_target` 由平台托管每目标独立状态与独立子 RNG 流，但以批量接口 `on_tick_batch` 送入支持 GPU 向量化推理）；复现支持 `LIVE_REEXEC` 与 `ACTION_LOG_REPLAY` 双轨。
- **你的回答**：`A`

### ✅ Q9 - 运行期控制旋钮（Knob）的物理生效边界与双图增量联动
- **方案 A（已选）**：`EngineCapabilityManifest` 为每个可写 `Control Knob` 强制声明 `apply_boundary`（`next_tx_boundary` / `next_frame_boundary` / `immediate_with_chunk_split`）与 `dirty_graphs`（`logical_graph` / `interference_graph` / `none`），变更加生效时引擎自动触发受影响节点的增量图重算。
- **你的回答**：`A`

### ✅ Q10 - 异构算力部署与 GPU 调度架构
- **方案 A（已选）**：GPU 专注 Tier 2 物化与 Tier 3 批量 AI 推理，CPU 专注 ns-3 离散事件多进程并发；多架构镜像（`arm64` + `amd64`）；多路并发仿真通过有限槽位的共享 GPU 推理 Worker 池复用 GPU，避免多进程 CUDA OOM。
- **你的回答**：`A`

- **Round 2 补充**：`100+cores的服务器是x64的也有一个GPU rtx5090 32G` / `dgx可以做想定` / `还有把问答文档合并成一个`

---

## 五、Round 3 收口记录（Q11–Q13，✅ 已全部锁定）

> **说明**：全部 13 项决议（Q1–Q13）已确认收口，并沉淀至主设计文档与 ADR 0007–0009。

---

### ❓ Q11 - DGX Spark（想定/LLM 节点）↔ x64 100+ 核 + RTX 5090（仿真主力机）的轻量跨机协同模式

[ADR-0003](../adr/0003-lightweight-local-first-control-plane.md) 确立了首期不引入 PostgreSQL / MinIO / Kubernetes 等重型设施。现在明确了**双机角色分工**（DGX Spark 跑本地大模型做想定与开发调试，x64 100+ 核 + RTX 5090 跑大规模扫参与 GPU 物化/推理），两台机器之间如何轻量流转想定、资产与结果？

**可选方案**：
- **A（单主存储 + 轻量远程作业网关）**：
  1. **x64 100+ 核 + RTX 5090 服务器**持有唯一的权威 `SQLite + 本地受控目录（内容寻址资产/Parquet/RunManifest）`，并运行一个轻量单进程作业服务（FastAPI / SSH CLI 入口，零 K8s/PG/MinIO 运维负担）；
  2. **DGX Spark** 运行想定编辑器与本地 LLM Agent，通过受控工具接口拉取主力机的 `EngineCapabilityManifest` 与 `ScenarioPreset` 库，在 Spark 上完成“自然语言 → `ScenarioSpec` 生成 → 本地校验/小规模单测”，确认后将 `ScenarioSpec` / `ExperimentSpec` 提交给 x64+5090 主力机执行，并拉回结构化指标与 `RunManifest` 给本地大模型做分析对比；
  3. 原始外场数据与重型 Sionna-RT 产物按 `sha256` 存储在主力机（必要时支持按摘要按需同步），避免两台机器反复手工拷贝大文件。
- **B（双机完全独立 + 手工 Git/rsync 同步）**：Spark 写完 YAML 手工推送/同步到 x64 服务器执行，再手动拷回 Parquet 报告（容易导致资产摘要不一致、LLM Agent 无法闭环读取试验结果）。
- **C（首期直接上 PostgreSQL + MinIO + 分布式任务队列）**：双机对等接入中心存储（运维较重，需推翻 ADR-0003 首期轻量原则）。

**问题**：我们是否采用 **方案 A（x64+5090 持有轻量单主存储与作业入口，DGX Spark 通过受控接口提交想定并读取结果）** 来支撑首期双机协同？

➡️ **推荐答案**：**采用方案 A**。既完整保住了 ADR-0003“零重型基础设施运维”的首期节奏，又让 DGX Spark 上的本地大模型 Agent 能真正形成“生成想定 → 校验 → 远程提交百核+5090 执行 → 读取指标对比复现”的端到端闭环。

**你的回答**：A
> 

---

### ❓ Q12 - `ScenarioPreset` 合并语义与“Python 插件 ↔ 引擎升级”的向后兼容解耦

引入 `ScenarioPreset`（Q6）和 `EngineCapabilityManifest`（Q2）后，有两个长期扩展性高频雷区必须定死规则：
- **雷区 1（YAML 深合并陷阱）**：若 `ScenarioSpec` 组合了 `Preset_A` 和 `Preset_B` 并做了局部覆盖，普通 YAML 列表深合并会出现“是追加还是替换”的二义性，极易静默残留不想要的干扰源或插件绑定；
- **雷区 2（引擎小版本升级拖垮全量插件）**：如果每个 Python 插件清单都像原报告那样写死 `ns3_baseline: "platform-engine-1.0.0"`，那么每次 C++ 底座新增一个不破坏兼容性的新协议或新旋钮，所有存量 Python 插件都得改版本号重新登记。

**可选方案**：
- **A（ID 键控显式覆盖 + 基于能力声明的 SemVer 解耦）**：
  1. `ScenarioPreset` 组合与覆盖**只允许按稳定 ID 键控合并**（如按 `profile_id`、`instance_id`、`flow_id` 替换或显式 `remove: [id]`），禁止无 ID 列表的隐式拼接；并且 `BuildPlan` 始终把展开、合并后的**完整规范化 `ScenarioSpec`** 计算 `scenario_canonical_digest` 归档（消除继承链路漂移）；
  2. Python 插件清单改为声明 **`engine_capability_api`（SemVer 范围，如 `^1.0`）+ 精确依赖能力列表**（如 `requires_observables`、`requires_knobs`、`requires_primitives`），不再硬绑定单个 `ns3_baseline_id`；只要新引擎导出的 `EngineCapabilityManifest` 满足其声明的能力子集与 Schema 兼容，存量 Python 插件零修改直接可用，缺能力或破坏性变更则在编译期 fail-fast 报错。
- **B（标准 YAML 顺序深合并 + 插件清单严格锁死单一 `ns3_baseline_id`）**：实现最直接，但每次底座扩充新原语都会引发存量插件批量兼容摩擦，且 Preset 列表合并容易静默出错。

**问题**：我们是否采用 **方案 A（ID 键控显式合并 + 展开后规范摘要 + 基于能力子集的 SemVer 解耦）**？

➡️ **推荐答案**：**采用方案 A**。这是“引擎可以不断加原语、Python 插件生态不用跟着反复重改”的关键松耦合契约，同时也杜绝了 Preset 组合时的隐蔽配置残留。

**你的回答**：A
> 

---

### ❓ Q13 - `Materialized Plugin`（含 RTX 5090 Sionna-RT 物化）的纯函数约束与内容寻址缓存

设想一个高频试验场景：`ExperimentSpec` 在同一组 64 节点运动轨迹和同一套 **RTX 5090 Sionna-RT 射线追踪信道** 上，扫描 50 组 MAC/控制插件超参 × 10 个随机种子 = **500 次仿真运行**。

如果不约束 `Materialized Plugin` 的确定性与缓存键，500 次运行就会重复跑 500 次昂贵的 Sionna-RT 射线追踪；反之，若物化插件偷偷读了系统时间或未声明的外部文件，缓存就会命中错误资产。

**可选方案**：
- **A（纯确定性函数契约 + 内容寻址物化缓存 `Materialization Cache`）**：
  1. 规定所有 `Materialized Plugin` 必须是**无副作用纯确定性函数**（严禁读系统时间/全局未定种子/未声明外部文件）；
  2. 编译 `BuildPlan` 时计算物化输入缓存键：`cache_key = sha256(plugin_id, plugin_version, dependencies_lock_hash, canonical_params, upstream_asset_digests, materialization_seed, hardware_profile_tag)`；
  3. 若本地/主力机内容寻址缓存已命中该 `cache_key` 且产物 `sha256` 校验通过，直接复用已物化的 `Materialized IR`（0 秒重算），并在 `BuildPlan` 与 `RunManifest` 中完整记录其来源与摘要（同时支持 `--no-cache` 强制重算）。
- **B（每次仿真运行都重新执行一遍所有 `Materialized Plugin`，不做跨运行缓存）**：实现略简单，但在批量扫参时会导致 RTX 5090 / CPU 预计算被无意义重复消耗数十至数百倍。

**问题**：我们是否采用 **方案 A（`Materialized Plugin` 纯函数契约 + 内容寻址物化缓存）**？

➡️ **推荐答案**：**采用方案 A**。对 100+ 核批量扫参 + RTX 5090 Sionna-RT 组合来说，这是把“几小时重复算信道”压到“算一次、复用 500 次”的必选项，而且天然符合不可变资产与可复现原则。

**你的回答**：A
> 

---

## 六、最终收口确认（可选）

> （若 Q11–Q13 填完后你没有其他想补充的扩展场景，回复“确认收口”即可，我会把全部 13 项决议正式沉淀进需求建模主文档并新增/修订对应 ADR。）

确认
