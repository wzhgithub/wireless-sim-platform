# CUDA 算力底座、Agent 原生 MCP 与数字孪生演进路线

> **状态**：已确认方向（2026-12-28），按 `M1 → M2 → M3` 顺序推进  
> **替代说明**：已移除被取代的 `ADR-0001`、`ADR-0011`、`ADR-0012` 及历史评审问答稿（`extensibility-grill.md`、`redesign-deploy-ntn-grill.md`、`redesign-progress-2026-12-27.md`）。本文件为当前唯一演进主线。

## 1. 四层递进架构与交互面

```text
交互面：Agent 优先（标准 MCP Server: stdio + Streamable HTTP）
        Web 控制台保持现状，仅作可视化视口、回放与检视界面（首期不做对话侧栏）
  ↓
L4 数字孪生层   回放 / 覆盖场 / 实测校准与留出误差 / 实时接入 / Data Origin
  ↑
L3 场景能力层   GeoJSON/OSM 场所导入 / 模板装配 / 对等 GATEWAY 路由 / 卫星波束指向与天线跟踪
  ↑
L2 仿真加速层   批量干扰耦合矩阵 / 流式轨道波束内核 / 并行覆盖场求交 / Sionna RT / 5G-LENA
  ↑
L1 GPU 算力层   统一 ComputeBackend（仅 NVIDIA CUDA Linux 服务器；本地开发回退 NumPy）
```

## 2. 明确不做的范围（Out of Scope）

- 不做 `docs/reference/twin-console/` 参考 HTML 的像素级/材质级渲染对齐（该目录仅保留作为既有测试与滨江园区几何提取夹具）。
- 不维护 Apple MPS / Metal GPU 后端（目标算力机仅 **NVIDIA CUDA Linux 服务器**；开发机只跑 NumPy 回退与契约测试）。
- 首期不在 Web 控制台内嵌聊天窗口，也暂不堆叠新的手动场景搭建大表单。
- 不接入在线地图抓取（Overpass API），保持离线可复现。

## 3. 三个里程碑（`M1 → M2 → M3`）

### M1 · NVIDIA CUDA 算力底座 + 核心仿真加速

> **状态（2026-12-28）**：**代码已在 `feat/cuda-compute-foundation` 落地（Mac NumPy 回退侧已验证；真实 NVIDIA CUDA Linux 服务器待验收）**

- 将 `wsim/gpu_pool/` 升级为统一 `ComputeBackend`（统一使用 **PyTorch CUDA** 生态，无 CUDA 显式回退 NumPy；不混装 CuPy/Taichi 双生态，除 Sionna RT 自带 Dr.Jit）。
- 核心热路径张量批处理化：
  1. `N×N` `Interference Coupling` 路径损耗、频带重叠与 `I/N` 剪枝内核；
  2. 流式分块轨道 / 星地几何 / 多波束增益计算（结果即算即落盘 Parquet，消除 200 终端卫星场景数十 GB 内存驻留）；
  3. 向量化 / GPU 并行内置 `Coverage Field` 射线-AABB 求交；
  4. 修复 `Sionna RT` 移动终端追踪 `O(T²)` 退化（按采样帧分批/增量缓存）。
- 提供一键自检基准命令（`wsim gpu-bench`），用于在真实 NVIDIA CUDA 服务器验证加速比与显存占用。

**已落地模块**（`wsim/contracts/`、`schemas/`、`pyproject.toml`、`Makefile`、`wsim/gpu_pool/` 均未改动）：

- `wsim/compute/`：`resolve_backend()` 与 `ComputeBackend` 复用 `wsim/gpu_pool/device.py` 的设备探测，统一走 PyTorch CUDA 生态；无 CUDA 的主机显式解析为 NumPy 并给出 `fallback_reason`，`cache_tag` 按算力后端、库版本与 GPU 型号隔离缓存，显式要求 CUDA 而不可得时抛 `ENGINE_UNAVAILABLE` 而不静默回退。`GpuBudgetArbiter` 提供多作业共享的槽位与显存预算仲裁（FIFO，异常时保证归还）。
- `wsim/compute/kernels/coupling.py` → `wsim/engine_ref/channel.py`：成对几何与频带重叠接入 `ChannelAuthority.coupling_snapshot()`；`coupling_prune_mask` 是批量的 `I/N` / 接收功率下限 / 距离剪枝内核。
- `wsim/compute/kernels/orbit_visibility.py` → `wsim/engine_ref/satellites.py`：分块流式的卫星位置、星地可见性（仰角、斜距、视线）与星间视线内核，接入 `SatelliteGeometry`。
- `wsim/compute/kernels/ray_aabb.py` → `plugins_examples/geometry_propagation.py`（保守 AABB 宽相，只排除候选、不改变判决）与 `plugins_examples/sionna_rt_adapter.py`（按采样时间戳分批调用 `PathSolver`，场所物体只构建一次，复杂度 `O(T × L)`）。
- `wsim gpu-bench` CLI（`wsim/cli/gpu_bench.py`、`wsim/cli/main.py`）：三个内核的自检与基准，`--json` 输出算力后端、耗时、`speedup_vs_numpy`、`max_abs_error` 与 `peak_memory_bytes`。
- 跨切片集成测试 `tests/test_compute/test_m1_integration.py`：以上真实模块端到端相连（零替身），覆盖算力后端解析、含卫星的真实 `SimulationWorld` 耦合快照 / 视线 / 候选与剪枝内核逐对一致、场所射线追踪与 `Sionna RT` 缺席回退、6 线程共享一个 `GpuBudgetArbiter` 的并发无超用无泄漏、以及真实 `wsim gpu-bench` 子进程。

接入说明：`coupling_prune_mask` 目前由 `wsim gpu-bench` 调用，集成测试验证它与引擎 `InterferenceCouplingGraph` 的剪枝结果逐对一致；`GpuBudgetArbiter` 以 `acquire()` 上下文管理器供调用方显式使用，引擎、`Sionna RT` 与推理池接入统一仲裁留待后续。

**开发机实测**（2026-12-28，`uv run wsim gpu-bench --json` 默认规模的原样输出，略去两段说明文字 `fallback_reason` 与 `notes`；Intel Core i7-8750H / 16 GiB / macOS 15.8.5 / Python 3.12.12 / NumPy 2.5.5，未安装 PyTorch）：

```json
{
  "backend": "numpy",
  "device": "cpu",
  "cache_tag": "numpy:2.5.5:fp64:det",
  "numpy_version": "2.5.5",
  "gpu_model": null,
  "cuda_version": null,
  "torch_version": null,
  "deterministic_flags": {},
  "parity_ok": true,
  "workloads": {
    "nodes": 512,
    "satellites": 1024,
    "rays": 4096,
    "boxes": 256,
    "chunk_size": 1024,
    "ground": 16,
    "los_satellites": 256
  },
  "kernels": [
    {
      "name": "coupling",
      "elapsed_ms": 21.145290000276873,
      "numpy_elapsed_ms": 26.595430997986114,
      "speedup_vs_numpy": 1.257747280724827,
      "max_abs_error": 0.0,
      "mismatch_count": 0,
      "parity_ok": true,
      "peak_memory_bytes": 32246888
    },
    {
      "name": "orbit_visibility",
      "elapsed_ms": 12.443985000572866,
      "numpy_elapsed_ms": 10.912769997958094,
      "speedup_vs_numpy": 0.8769513943849754,
      "max_abs_error": 0.0,
      "mismatch_count": 0,
      "parity_ok": true,
      "peak_memory_bytes": 6167552
    },
    {
      "name": "ray_aabb",
      "elapsed_ms": 251.44200299837394,
      "numpy_elapsed_ms": 242.83482899772935,
      "speedup_vs_numpy": 0.9657687502564946,
      "max_abs_error": 0.0,
      "mismatch_count": 0,
      "parity_ok": true,
      "peak_memory_bytes": 48914384
    }
  ]
}
```

- 该开发机的算力后端是 NumPy，两次计时是同一份计算：`speedup_vs_numpy` 只是时钟噪声（在 1 附近），**不是加速比**；`parity_ok` 表示每个内核与自身第二次运行的结果一致。本文不给出任何 GPU 加速数字，加速比以 Linux NVIDIA CUDA 服务器的实测为准。
- 非 CUDA 后端上的 `peak_memory_bytes` 是 `tracemalloc` 峰值的增量（Python 的分配，含 NumPy 数组），不是显存占用。

**已知基线问题**：`tests/test_satellite/` 在未改动的基线 `f99e649` 上即有 6 个失败（`two-cell-handover` 摘要、3 个 `golden_cases` 文档摘要、1 个 `ntn_timing` 摘要、`test_orbits` 方位角 `360.0 vs 0.0`），与 M1 的改动无关，另行跟进修复。

**Linux NVIDIA CUDA 服务器验收清单**（在服务器上的仓库根目录执行；清单尚未执行，验收后把实测值回填到本节）：

1. **环境**：NVIDIA 驱动就绪，`uv sync --extra torch`（需要实跑 `Sionna RT` 时再加 `--extra sionna`）。在首次导入 PyTorch 之前导出 `CUBLAS_WORKSPACE_CONFIG=:4096:8`（PyTorch 的确定性 CUDA 模式可能要求该设置，否则运行期报错）：`export CUBLAS_WORKSPACE_CONFIG=:4096:8`。
2. **设备**：`nvidia-smi` 记录 GPU 型号、驱动版本与 CUDA 版本，应与下一步报告中的 `gpu_model`、`cuda_version` 一致。
3. **自检基准**：`uv run wsim gpu-bench --require-cuda --json`。退出码为 0，且报告满足 `backend == "cuda"`、`fallback_reason == null`、`cache_tag` 以 `cuda:torch=` 开头、`deterministic_flags` 中 `torch.use_deterministic_algorithms == true` 且两项 `allow_tf32 == false`、`parity_ok == true`（三个内核各自 `parity_ok == true` 且 `mismatch_count == 0`）。退出码 0 只表示报告已输出，`parity_ok` 必须从 JSON 中读取。记录每个内核的 `speedup_vs_numpy`（只有在 CUDA 后端上才是真实的加速比）与 `peak_memory_bytes`（CUDA 上为 `torch.cuda.max_memory_allocated()`）。
4. **PyTorch 一致性测试**：`uv run pytest -q tests/test_compute/`。在 Mac 上因未安装 PyTorch 而跳过的 8 个 PyTorch 一致性用例应当运行并通过；`tests/test_compute/test_m1_integration.py` 在 `backend == "cuda"` 下通过（其中 `--require-cuda` 拒绝用例因无可拒绝而跳过）。并发抗抖动：`uv run pytest -q --count=10 tests/test_compute/test_m1_integration.py`。
5. **`Sionna RT` 实跑**：`uv sync --extra sionna` 之后 `uv run pytest -q tests/test_engine_ref_twin/test_sionna_rt_installed.py`（未安装时跳过的用例此时运行）；确认真实追踪的文件元数据 `wsim.propagation_method == "sionna_rt"` 且不含 `wsim.sionna_rt_fallback_reason`。
6. **显存与分块**：基准运行期间用 `nvidia-smi --query-gpu=memory.used --format=csv -l 1` 观察显存，与报告中的 `peak_memory_bytes` 对照。以更大规模复跑（例如 `--satellites 4408 --nodes 200`；报告中 `ground` 至多为 16、`los_satellites` 至多为 256）并记录 `peak_memory_bytes`；改用另一个 `--chunk-size`（例如 1024 与 64）复跑，`max_abs_error` 与 `mismatch_count` 应保持不变。
7. **全量检查**：`make check`。

### M2 · Agent 原生能力层（`wsim/mcp/`）

> **状态（2026-12-29）**：**代码已在 `feat/agent-mcp-server` 落地（待合入 `main`）**

- 在现有 `GatewayService` 之上封装标准 MCP Server：JSON-RPC 2.0，协议版本 `2025-03-26`（兼容 `2024-11-05`），零新增第三方依赖。传输为 `stdio`（`wsim mcp serve --transport stdio`，按行分隔的 JSON-RPC，stdout 只写响应）与 Streamable HTTP（网关根路径 `/mcp`，只服务 `POST` 与 `DELETE`）。
- 核心工具面（M2 已落地 22 个 = 11 + 11；M3-T06 在其上增加 5 个，服务器现共列出 27 个）：
  - *发现与场景（11）*：`host_capabilities`、`list_primitives`、`list_venues`、`list_constellations`、`list_plugins`、`list_scenes`、`inspect_scene`、`save_venue`、`save_scene`、`validate_scene`、`edit_scene`
  - *仿真、覆盖与孪生分析（11）*：`compute_coverage`、`submit_simulation`、`submit_experiment`、`job_status`、`wait_for_job`、`calibrate_field`、`compare_runs`、`recommend_stations`、`playback_query`、`realtime_status`、`open_in_viewport`
- 内置 MCP Prompts（4 个）：`discover-and-plan`、`run-and-compare`、`calibrate-venue`、`diagnose-link-failure`；配套指南 `docs/guide/agent-workflows.md`。
- 全程复用 `User` 鉴权（访问令牌，或 Web 控制台会话加 `X-CSRF-Token`）、用户数据隔离（他人的作业、运行、场景与 `Twin Venue` 一律 `404`，不泄露归属）、`SiteBoundaryConfig`（改动 `Live Site` 返回 `403 SITE_BOUNDARY_LOCKED`）与 `Data Origin` 标注。HTTP 的 `Mcp-Session-Id` 严格归属于开启它的 `User`，`Administrator` 持他人的会话 ID 同样得到 `404`。

**已落地模块**（`pyproject.toml`、`wsim/contracts/`、`schemas/`、`Makefile` 均未改动）：

- `wsim/mcp/protocol.py`：JSON-RPC 2.0 解析与校验、协议版本协商、结构化错误信封 `{error_code, http_status, message, details, hint}`，以及上下文预算截断（默认 `65536` 字节；超限的回答被截断并标记 `truncated`，附可执行的下钻提示，绝不输出非法 JSON）。
- `wsim/mcp/registry.py`：`McpServer`、`McpContext`、`ToolSpec`、`PromptSpec` 与请求分发器。
- `wsim/mcp/tools_scene.py`、`wsim/mcp/tools_sim.py`：上述两组各 11 个工具，均为网关既有能力的薄适配层。
- `wsim/mcp/prompts.py`：4 个内置提示。
- `wsim/mcp/transport_stdio.py`、`wsim/mcp/transport_http.py`：两种传输；`wsim/gateway/app.py` 在网关应用上挂载 `/mcp`。
- `wsim/cli/mcp.py`：`wsim mcp serve` 命令（`--transport stdio|http`、`--token` 或 `$WSIM_GATEWAY_TOKEN`、`--max-response-bytes`）。
- 测试 `tests/test_mcp/`：协议、两组工具、提示与指南、两种传输，以及跨切片端到端集成测试 `test_m2_integration.py`（真实 `stdio` 子进程与真实 `/mcp`，零替身，覆盖跨用户 `404`、`Live Site` 的 `403` 与上下文预算截断）。

**已知边界**：

- M2 没有任何工具能开启 `Twin` 会话，也没有工具列出 `Experiment` 各变体的 `Run` ID。`edit_scene`、`recommend_stations` 以及带 `session_id` 的 `compute_coverage` 所需的会话，由 Web 控制台或网关的 HTTP 路由 `POST /api/v1/twin/sessions` 开启。
- `GET /mcp` 不提供独立的 SSE 流，固定返回 `405`（`Allow: POST, DELETE`）；`POST /mcp` 一律以 `application/json` 回答，通知则回 `202` 空响应体。
- 没有远程代理模式：`stdio` 只服务本机存储（`--store-root`），尚无 `--gateway-url` 把 `stdio` 转发到远程 HTTPS 网关。

### M3 · 现实场景原子能力补强（注册为 MCP 工具）

> **状态（2026-12-29）**：**七个切片（`M3-T01`–`M3-T07`）代码均已落地于 `feat/real-scene-capabilities`（待合入 `main`）**

- 现实场景能力（已落地 7 个切片 = 5 项原子能力 + MCP 暴露 + 端到端集成）：
  - *M3-T01 离线场所导入* `wsim/scene_builders/venue_import.py`：`GeoJSON / OSM XML → TwinVenue` 离线导入器（纯标准库 + WGS84→ENU 切平面投影 + 默认材质衰减）。只接收调用方传入的文档文本，不读主机文件、不联网；带 `<!DOCTYPE` / `<!ENTITY` 的 XML 在解析前即被拒绝。
  - *M3-T02 模板装配* `wsim/scene_builders/scene_assembler.py`：模板化 `TwinVenue → TwinSceneBundle` 装配器（`campus_grid` / `indoor_office` / `corridor_handover`），自动布站、分配业务并绑定切换策略，遵守 `SiteBoundaryConfig`。
  - *M3-T03 对等切换* `plugins_examples/handover_a3.py`：地面多 `GATEWAY` 经对等回传链路切换与转发（解除必须人工挂单核心 `RELAY` 的限制，`GATEWAY` 掉线时可故障切换）。
  - *M3-T04 波束指向与天线跟踪* `wsim/engine_ref/beams.py` / `ntn_link.py`：卫星波束指向地面目标（`NtnLinks.set_beam_target`）与馈电天线跟踪增益（`NtnLinks.feeder_tracking_gain_db`），解决此前固定天底指向导致的低送达率问题。两者均按需开启，不开启时波束仍按天底指向，读数与此前逐位一致。
  - *M3-T05 走测 CSV 映射* `wsim/adapters/csv_walk_mapper.py`：通用列映射绑定，把走测 CSV 变成 `measured_walk`（实时事件批）、`Binding Map` 与 `link_rows`，并带 `Data Origin` 标注（辅助 Agent 快速完成 `Binding Map` 与 `BiasRegression` 留出误差校准）。
  - *M3-T06 MCP 暴露* `wsim/mcp/tools_m3.py`：注册 `import_venue`、`assemble_scene`、`map_walk_csv`、`create_twin_session`、`experiment_detail` 五个工具，MCP 工具由 22 个增至 27 个，并补上 M2 留下的两处 Agent 闭环缺口（开启 `Twin` 会话、读取 `Experiment` 各变体的 `Run`）。
  - *M3-T07 端到端集成* `tests/test_m3/test_m3_integration.py`：零替身集成测试（14 个用例），经真实 `build_mcp_server()` → `McpServer.handle_message` 驱动完整 Agent 闭环：GeoJSON / OSM 导入 → 装配 → 会话 → 参考引擎真实运行 → 回放 → 走测 CSV 映射与 `RealtimeEventValidator` 校验 → `calibrate_field` 校准 → `recommend_stations`；`Live Site` 的 `403 SITE_BOUNDARY_LOCKED` 与跨用户 `404`；实验扫参与 `experiment_detail`；可转向波束的一次过境与地面天线跟踪；`tools/list` 恰好 27 个工具。
- `wsim/contracts/`、`schemas/`、`pyproject.toml`、`Makefile`、`wsim/gpu_pool/` 均未改动，未新增第三方依赖。

**已知边界**：

- 波束转向只作用于 `NtnLinks` 信道的读数（增益、损耗、是否服务）；`SatelliteGeometry` 的波束授权与 `Physical Resource Block` 分配、以及 `checkpoint_state.py` 的检查点仍按天底指向计算，波束目标也不写入检查点（从检查点恢复运行后需重新设置）。
- 装配器统一使用 `mac.tdma.v1`（帧长 10 ms、槽位取 `max(10, 节点数)`）：节点超过 14 个时，单槽空口时间短于一个 64 字节包的发送时长（0.704 ms）。
- `map_walk_csv` 的 `link_rows` 以规范节点 ID 命名，并携带 `rsrp_dbm`；而 `LinkLossOrSnrAdapter` 直接读取 `LINK_LOSS_OR_SNR` 资产时，需要的是经 `Binding Map` 翻译的原始 ID 与 `path_loss_db` / `sinr_db` 等标量度量，两者不能直接对接。
- 只含 `path_loss_db` 的走测 CSV 仍会生成 `rf_measurement` 事件，但实时事件 IDL 要求该类事件至少带 `rsrp_dbm` / `sinr_db` / `rx_power_dbm` 之一，`RealtimeEventValidator` 会拒绝这些事件。
- 目前没有 MCP 工具或网关路由把 `map_walk_csv` 的结果直接存入 `TwinVenue.precomputed_fields`：`calibrate_field` 只拟合 `Twin Venue` 已随版本存储的 `measured_walk`，`map_walk_csv → calibrate_field` 之间仍缺少承载步骤（M3-T07 的集成测试以手工写入存储的方式补上这一步）。

## 4. 必须兜底的关键工程细节（防遗漏清单）

1. **CUDA 浮点确定性与复现口径**：关闭 TF32、启用确定性算法，关键判决保留 FP64 或显式容差；`RunManifest` 记录 `compute_backend` / `gpu_model` / `cuda_version` / 确定性开关；缓存键隔离 CUDA 与 NumPy 产物。
2. **多作业 GPU 显存仲裁**：多个 `Sionna RT`、张量仿真与推理池并发时必须通过统一槽位与显存预算配额排队，防止 OOM。
3. **本机无 CUDA 开发机与生产服务器双验证**：Mac 端跑 NumPy / PyTorch-CPU 契约与逻辑测试；CUDA 实测加速比与镜像构建（`deploy/Dockerfile`、`deploy/Dockerfile.ns3-lena`）在 Linux NVIDIA 服务器通过 `wsim gpu-bench` 闭环验收。
4. **MCP 上下文预算与异步容错**：长耗时仿真全部异步返回 `job_id` + 轮询/等待；回放与 KPI 查询只返回摘要、Top-K 异常和下钻指针（禁止一次性吐出数十 MB JSON 撑爆 Agent 上下文）；校验/编译失败返回结构化 `error_code` + 可执行修参建议；附内置 MCP Prompts / `docs/guide/agent-workflows.md` 指导 Agent 典型流程。
5. **现实坐标与几何边界**：明确 GeoJSON `(lon, lat)` 顺序、海拔/楼高基准（相对地面 vs 绝对海拔）及当前平地假设，写入 `VenueCoordinateSystem.origin_note` 保证 `Data Origin` 可追溯。
