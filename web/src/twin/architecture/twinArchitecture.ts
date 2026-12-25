/**
 * The Digital Twin's architecture as the overview page shows it (features 1, 2 and 4): the five
 * parts of a Digital Twin, the eleven layers a person perceives and which part holds each, the
 * five layers the platform is built in, and the two concerns that run through all of them.
 *
 * Every part and every layer is complete, and each says what it is in the platform and where in
 * the console a person follows it. The sentences name things in the vocabulary in use, so they
 * are given as functions of `t`, the terminology's way with a canonical term.
 */

import type { EngineBackendKind } from "../api/types"
import type { Word } from "../terminology/TerminologyProvider"
import {
  TWIN_ALGORITHMS_PATH,
  TWIN_DATACENTER_PATH,
  TWIN_HIGH_SPEED_PATH,
  TWIN_PIPELINE_PATH,
  TWIN_PLAYBACK_PATH,
  TWIN_REALTIME_PATH,
  TWIN_WORKBENCH_PATH,
} from "./twinRoutes"

// -- the five parts -----------------------------------------------------------------

export type ArchitecturePartId = "physical-entity" | "virtual-entity" | "twin-data" | "twin-services" | "connections"

/** A way from the architecture into the page that carries a part of it. */
export interface ArchitectureLink {
  readonly path: string
  readonly label: string
}

/** The eleven layers a person perceives in a Digital Twin, in the order of the design's table. */
export interface PerceivedLayer {
  readonly index: number
  readonly name: string
}

export const PERCEIVED_LAYERS: readonly PerceivedLayer[] = [
  { index: 1, name: "场所" },
  { index: 2, name: "现场与边界" },
  { index: 3, name: "通信对象与移动" },
  { index: 4, name: "无线场" },
  { index: 5, name: "镜像指标" },
  { index: 6, name: "时间" },
  { index: 7, name: "干预" },
  { index: 8, name: "决策与对照" },
  { index: 9, name: "记忆与来源" },
  { index: 10, name: "校验与编排" },
  { index: 11, name: "可信度与边界" },
]

export interface ArchitecturePart {
  readonly id: ArchitecturePartId
  readonly name: string
  readonly englishName: string
  /** What the part is responsible for. */
  readonly definition: string
  /** The perceived layers the part holds; the connections hold them all. */
  readonly layers: readonly number[]
  /** What the part is in the platform. */
  readonly landsOn: readonly ((t: Word) => string)[]
  /** The pages that carry the part. */
  readonly links: readonly ArchitectureLink[]
}

const ALL_LAYERS: readonly number[] = PERCEIVED_LAYERS.map((layer) => layer.index)

export const ARCHITECTURE_PARTS: readonly [ArchitecturePart, ...ArchitecturePart[]] = [
  {
    id: "physical-entity",
    name: "物理实体",
    englishName: "Physical Entity",
    definition: "现实中存在的场所、无线设备与现场边界。",
    layers: [2],
    landsOn: [
      (t) => `${t("Live Site")}：实验室的 2 路现场设备，以及把它们与平台隔开的不可操作边界。`,
      () => "真实外场的基站、终端、机器狗与高速异构节点。",
      () => "现场的基线可以一键恢复：现场只被读取，从不被修改。",
    ],
    links: [
      { path: TWIN_REALTIME_PATH, label: "查看现场实时数据" },
      { path: TWIN_WORKBENCH_PATH, label: "打开孪生工作台" },
    ],
  },
  {
    id: "virtual-entity",
    name: "虚拟实体",
    englishName: "Virtual Entity",
    definition: "物理实体在计算机中的几何、拓扑与行为数字副本。",
    layers: [1, 3, 4],
    landsOn: [
      (t) => `独立版本化的 ${t("Twin Venue")}：场所文档、外观模型、遮挡物、布景与航点。`,
      (t) => `${t("Terminal Node")}与${t("Base Station")}的异构节点画像，以及它们之间的${t("Logical Link")}。`,
      () => "3D 几何遮挡与 Sionna RT 覆盖场。",
      (t) => `${t("Simulation Engine")}的两个实现：Python 引擎与容器化的 ns-3 + 5G-LENA。`,
    ],
    links: [
      { path: TWIN_WORKBENCH_PATH, label: "在 3D / 2D 视图中查看场所" },
      { path: TWIN_PLAYBACK_PATH, label: "回放一次运行" },
      { path: TWIN_HIGH_SPEED_PATH, label: "打开高速异构仿真" },
    ],
  },
  {
    id: "twin-data",
    name: "孪生数据",
    englishName: "Twin Data",
    definition: "驱动孪生并留存谱系的全部版本化静态与流式数据。",
    layers: [5, 9, 11],
    landsOn: [
      (t) => `${t("Collected Data Asset")}与历史归档曲线。`,
      (t) => `${t("Run")}的清单、逐包记录、事件记录与 100 ms 统计窗口帧。`,
      () => "实时事件流、视图快照，以及随每一个数字传递的置信级别。",
    ],
    links: [
      { path: TWIN_DATACENTER_PATH, label: "打开运行数据中心" },
      { path: TWIN_PLAYBACK_PATH, label: "按窗口查看一次运行" },
    ],
  },
  {
    id: "twin-services",
    name: "孪生服务",
    englishName: "Twin Services",
    definition: "面向分析、推演与运维决策的业务能力集合。",
    layers: [6, 7, 8, 10],
    landsOn: [
      () => "100 ms 统计窗口的分级时间轴回放。",
      () => "改动的即时估算，与引擎随后算出的精确结果自动替换。",
      () => "与基准的差值对照、基站组合推荐和关联分析。",
      () => "算法引擎对比、实测偏置回归与重构验证。",
      () => "作业链路的编排、并发扩缩与暂停恢复，以及多格式导出。",
    ],
    links: [
      { path: TWIN_PLAYBACK_PATH, label: "时间轴回放" },
      { path: TWIN_WORKBENCH_PATH, label: "在工作台中干预与估算" },
      { path: TWIN_ALGORITHMS_PATH, label: "对比算法引擎" },
      { path: TWIN_PIPELINE_PATH, label: "查看作业链路" },
    ],
  },
  {
    id: "connections",
    name: "双向连接",
    englishName: "Connections",
    definition: "打通物理、虚拟、数据与服务的标准化接口通道。",
    layers: ALL_LAYERS,
    landsOn: [
      () => "实测数据的离线导入，与把它们对齐到场景节点的绑定映射。",
      () => "统一实时数据接入 IDL v1：HTTP 批量推送、WebSocket 流与网关定时拉取。",
      () => "同一个引擎接口下的两个引擎，及其构建计划与轨迹文件的通道。",
      () => "网页控制台的 HTTP 与 WebSocket 交互，以及只读现场的防护门禁。",
    ],
    links: [
      { path: TWIN_REALTIME_PATH, label: "实时数据接入" },
      { path: TWIN_PIPELINE_PATH, label: "作业链路与接口调用记录" },
      { path: TWIN_HIGH_SPEED_PATH, label: "双引擎同屏对比" },
    ],
  },
]

/** The parts that hold a perceived layer, in the order the parts are listed. */
export function partsHoldingLayer(layer: number): readonly ArchitecturePart[] {
  return ARCHITECTURE_PARTS.filter((part) => part.layers.includes(layer))
}

/** The part an id names, or the first when the id names none. */
export function architecturePartOf(id: string): ArchitecturePart {
  return ARCHITECTURE_PARTS.find((part) => part.id === id) ?? ARCHITECTURE_PARTS[0]
}

// -- the five layers of the platform, and the two threads through them ------------------

export interface PlatformLayer {
  readonly id: "L1" | "L2" | "L3" | "L4" | "L5"
  readonly name: string
  /** Where the layer's code lives. */
  readonly home: string
  readonly modules: readonly string[]
  /** The page that shows the layer at work. */
  readonly links: readonly ArchitectureLink[]
}

export const PLATFORM_LAYERS: readonly PlatformLayer[] = [
  {
    id: "L5",
    name: "交互应用层",
    home: "web/src/",
    modules: [
      "数字孪生总览与架构页",
      "3D Three.js / 2D 底图工作台",
      "高速异构仿真工作台",
      "时间轴、动作导演与实时估算替换",
      "算法对比页、作业链路编排页、运行数据中心页",
      "叫法别名切换与打印、导出组件",
    ],
    links: [
      { path: TWIN_WORKBENCH_PATH, label: "孪生工作台" },
      { path: TWIN_ALGORITHMS_PATH, label: "算法对比页" },
    ],
  },
  {
    id: "L4",
    name: "孪生服务层",
    home: "wsim/twin/ · wsim/gateway/ · plugins_examples/twin_*.py",
    modules: [
      "窗口聚合与分级回放服务",
      "实时估算器与连续改动覆盖调度",
      "覆盖场、差值与实测偏置回归服务",
      "基站组合推荐与关联分析服务",
      "算法对比插件注册表",
      "作业并发扩缩、暂停恢复与链路追踪",
      "场景库、快照与导出服务",
    ],
    links: [
      { path: TWIN_PIPELINE_PATH, label: "作业链路编排" },
      { path: TWIN_DATACENTER_PATH, label: "运行数据中心" },
    ],
  },
  {
    id: "L3",
    name: "模型与仿真层",
    home: "wsim/engine_ref/ · wsim/engine_lena/ · plugins_examples/",
    modules: [
      "增强型 Python 引擎：邻区测量、A3 切换、PRB 调度、路线移动、多普勒与断点续算",
      "容器化 ns-3 + 5G-LENA 后端适配器",
      "3D 几何遮挡物化插件与可选的 Sionna RT 物化适配器",
      "VI-RT、MC-FM、RA-CTC 基准插件",
    ],
    links: [{ path: TWIN_HIGH_SPEED_PATH, label: "双引擎同屏对比" }],
  },
  {
    id: "L2",
    name: "数据层",
    home: "wsim/contracts/ · wsim/store/ · schemas/",
    modules: [
      "资产、预设、插件、物化缓存、构建计划、运行清单、Parquet 轨迹与 SQLite",
      "孪生场所库与外观模型存储",
      "归档曲线资产与窗口帧缓存",
      "快照表、实时事件缓冲与归档",
      "术语别名配置",
    ],
    links: [{ path: TWIN_DATACENTER_PATH, label: "运行数据中心" }],
  },
  {
    id: "L1",
    name: "现场接入层",
    home: "wsim/adapters/ · wsim/realtime/",
    modules: [
      "四类离线实测数据导入与绑定映射对齐",
      "统一实时事件接入：HTTP 批量推送、WebSocket 流与定时拉取",
      "实时绑定路由，与过期、超前、非法事件的校验隔离",
    ],
    links: [{ path: TWIN_REALTIME_PATH, label: "实时数据接入" }],
  },
]

export interface CrossCuttingThread {
  readonly id: "confidence-and-provenance" | "site-and-terminology"
  readonly name: string
  readonly concerns: readonly string[]
  readonly link: ArchitectureLink
}

/** The two concerns that run through every layer of the platform. */
export const CROSS_CUTTING_THREADS: readonly CrossCuttingThread[] = [
  {
    id: "confidence-and-provenance",
    name: "贯穿一：可信度与来源",
    concerns: ["ConfidenceLevel", "RunManifest", "Artifact SHA-256", "AuditRecord"],
    link: { path: TWIN_DATACENTER_PATH, label: "查看数据来源与适用范围" },
  },
  {
    id: "site-and-terminology",
    name: "贯穿二：现场与边界",
    concerns: ["SiteBoundaryConfig", "只读现场设备保护", "术语别名表 Terminology"],
    link: { path: TWIN_WORKBENCH_PATH, label: "查看现场边界" },
  },
]

// -- the two engine backends -----------------------------------------------------------

export const ENGINE_NAME: Readonly<Record<EngineBackendKind, string>> = {
  python_ref: "Python 引擎",
  ns3_5g_lena: "ns-3 + 5G-LENA 引擎",
}

const ENGINE_DESCRIPTION: Readonly<Record<EngineBackendKind, string>> = {
  python_ref: "平台默认的仿真引擎：纯 Python，无需编译，打开即可运行。",
  ns3_5g_lena: "容器化的 ns-3 + 5G-LENA：完整的 3GPP 5G NR 协议栈，作为高精度的对照引擎。",
}

/** An engine backend's name; a backend the console has not heard of is named as the gateway names it. */
export function engineName(backend: string): string {
  return Object.hasOwn(ENGINE_NAME, backend) ? ENGINE_NAME[backend as EngineBackendKind] : backend
}

/** What an engine backend is, in a sentence; a backend the console has not heard of has none. */
export function engineDescription(backend: string): string {
  return backend in ENGINE_DESCRIPTION ? ENGINE_DESCRIPTION[backend as EngineBackendKind] : ""
}

/** Why a backend cannot be run, in a sentence; the gateway's own word when the console has none for it. */
export function engineReasonWord(reason: string | null): string {
  const words: Readonly<Record<string, string>> = {
    docker_image_not_found: "主机上没有这个引擎的容器镜像",
  }
  if (reason === null) {
    return ""
  }
  return words[reason] ?? "这个引擎在当前主机上无法运行"
}
