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
- 将 `wsim/gpu_pool/` 升级为统一 `ComputeBackend`（统一使用 **PyTorch CUDA** 生态，无 CUDA 显式回退 NumPy；不混装 CuPy/Taichi 双生态，除 Sionna RT 自带 Dr.Jit）。
- 核心热路径张量批处理化：
  1. `N×N` `Interference Coupling` 路径损耗、频带重叠与 `I/N` 剪枝内核；
  2. 流式分块轨道 / 星地几何 / 多波束增益计算（结果即算即落盘 Parquet，消除 200 终端卫星场景数十 GB 内存驻留）；
  3. 向量化 / GPU 并行内置 `Coverage Field` 射线-AABB 求交；
  4. 修复 `Sionna RT` 移动终端追踪 `O(T²)` 退化（按采样帧分批/增量缓存）。
- 提供一键自检基准命令（`wsim gpu-bench`），用于在真实 NVIDIA CUDA 服务器验证加速比与显存占用。

### M2 · Agent 原生能力层（`wsim/mcp/`）
- 在现有 `GatewayService` 之上封装标准 MCP Server（`stdio` + Streamable HTTP）。
- 核心工具面：
  - *发现与算力*：`host_capabilities`、`list_primitives`、`list_venues`、`list_constellations`、`list_plugins`
  - *场所与场景*：`import_venue`、`assemble_scene`、`edit_scene`、`validate_scene`、`inspect_scene`
  - *仿真与试验*：`compute_coverage`、`submit_simulation`、`submit_experiment`、`wait_for_job`、`job_status`
  - *孪生与分析*：`calibrate_field`、`compare_runs`、`recommend_stations`、`playback_query`、`realtime_status`、`open_in_viewport`
- 全程复用 `User` 鉴权、用户数据隔离、`SiteBoundaryConfig`（403 锁定）与 `Data Origin` 标注。

### M3 · 现实场景原子能力补强（注册为 MCP 工具）
- `GeoJSON / OSM XML → TwinVenue` 离线导入器（纯标准库 + WGS84→ENU 切平面投影 + 默认材质衰减）。
- 模板化 `TwinVenue → ScenarioSpec / TwinSceneBundle` 装配器（自动布站、分配业务与切换策略）。
- 地面多 `GATEWAY` 对等回传切换路由（解除必须人工挂单核心 `RELAY` 的限制）。
- 卫星波束指向地面与馈电天线跟踪目标（解决此前固定天底指向导致的低送达率问题）。
- 实测走测 CSV 通用列映射绑定（辅助 Agent 快速完成 `Binding Map` 与 `BiasRegression` 留出误差校准）。

## 4. 必须兜底的关键工程细节（防遗漏清单）

1. **CUDA 浮点确定性与复现口径**：关闭 TF32、启用确定性算法，关键判决保留 FP64 或显式容差；`RunManifest` 记录 `compute_backend` / `gpu_model` / `cuda_version` / 确定性开关；缓存键隔离 CUDA 与 NumPy 产物。
2. **多作业 GPU 显存仲裁**：多个 `Sionna RT`、张量仿真与推理池并发时必须通过统一槽位与显存预算配额排队，防止 OOM。
3. **本机无 CUDA 开发机与生产服务器双验证**：Mac 端跑 NumPy / PyTorch-CPU 契约与逻辑测试；CUDA 实测加速比与镜像构建（`deploy/Dockerfile`、`deploy/Dockerfile.ns3-lena`）在 Linux NVIDIA 服务器通过 `wsim gpu-bench` 闭环验收。
4. **MCP 上下文预算与异步容错**：长耗时仿真全部异步返回 `job_id` + 轮询/等待；回放与 KPI 查询只返回摘要、Top-K 异常和下钻指针（禁止一次性吐出数十 MB JSON 撑爆 Agent 上下文）；校验/编译失败返回结构化 `error_code` + 可执行修参建议；附内置 MCP Prompts / `docs/guide/agent-workflows.md` 指导 Agent 典型流程。
5. **现实坐标与几何边界**：明确 GeoJSON `(lon, lat)` 顺序、海拔/楼高基准（相对地面 vs 绝对海拔）及当前平地假设，写入 `VenueCoordinateSystem.origin_note` 保证 `Data Origin` 可追溯。
