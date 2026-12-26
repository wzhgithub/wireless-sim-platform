/**
 * The console's pages and their routes.
 *
 * A page is added here by one entry — the navigation and the routes both follow
 * the list. A page the user goes to from the navigation has `inNavigation`; the
 * page of one record (one job, one run, one experiment) has not, because it is
 * reached by following a link to that record and has nothing to show without
 * one. `adminOnly` keeps a page out of an ordinary user's navigation and shows
 * a plain notice instead of its content if it is opened anyway.
 */

import type { ReactElement } from "react"
import { HostPage } from "./host/HostPage"
import { AuditPage } from "./audit/AuditPage"
import { UsersPage } from "./users/UsersPage"
import { AccessTokensPage } from "./users/AccessTokensPage"
import { JobsPage } from "./jobs/JobsPage"
import { JobDetailPage } from "./jobs/JobDetailPage"
import { RunPage } from "./jobs/RunPage"
import { ScenarioPage } from "./scenarios/ScenarioPage"
import { ExperimentsPage } from "./experiments/ExperimentsPage"
import { ExperimentDetailPage } from "./experiments/ExperimentDetailPage"
import { MeasuredDataPage } from "./measured-data/MeasuredDataPage"
import { HighSpeedHeteroPage } from "./twin/HighSpeedHeteroPage"
import { TwinOverviewPage } from "./twin/TwinOverviewPage"
import { TwinPlaybackPage } from "./twin/TwinPlaybackPage"
import {
  TwinAlgorithmsPage,
  TwinDataCenterPage,
  TwinDemosPage,
  TwinPipelinePage,
  TwinRealtimePage,
} from "./twin/TwinSubpages"
import { TwinWorkbenchPage } from "./twin/TwinWorkbenchPage"
import { CONSTELLATION_VIEW_PATH, ConstellationPage } from "../twin/constellation/ConstellationPage"
import {
  TWIN_ALGORITHMS_PATH,
  TWIN_DATACENTER_PATH,
  TWIN_HIGH_SPEED_PATH,
  TWIN_OVERVIEW_PATH,
  TWIN_PIPELINE_PATH,
  TWIN_PLAYBACK_PATH,
  TWIN_REALTIME_PATH,
  TWIN_WORKBENCH_PATH,
} from "../twin/architecture/twinRoutes"

/** The library of the factory's demonstrations: the one twin route `twinRoutes` does not name. */
const TWIN_DEMOS_PATH = "/twin/demos"

export interface ConsolePage {
  /** The route path under the console; also the address the navigation links to. */
  readonly path: string
  /** The page's name as the user sees it. */
  readonly title: string
  /** Only an administrator may open the page. */
  readonly adminOnly: boolean
  /** Whether the navigation bar lists the page; a detail page is reached by a link instead. */
  readonly inNavigation: boolean
  /** What the route renders; a placeholder until the page's stage replaces it. */
  readonly element: ReactElement
}

export const CONSOLE_PAGES: readonly ConsolePage[] = [
  { path: "/scenarios", title: "场景", adminOnly: false, inNavigation: true, element: <ScenarioPage /> },
  {
    path: "/experiments",
    title: "试验",
    adminOnly: false,
    inNavigation: true,
    element: <ExperimentsPage />,
  },
  {
    path: "/experiments/:experimentId",
    title: "试验详情",
    adminOnly: false,
    inNavigation: false,
    element: <ExperimentDetailPage />,
  },
  { path: "/jobs", title: "作业", adminOnly: false, inNavigation: true, element: <JobsPage /> },
  {
    path: "/jobs/:jobId",
    title: "作业详情",
    adminOnly: false,
    inNavigation: false,
    element: <JobDetailPage />,
  },
  {
    path: "/runs/:runId",
    title: "运行详情",
    adminOnly: false,
    inNavigation: false,
    element: <RunPage />,
  },
  {
    path: "/measured-data",
    title: "实测数据",
    adminOnly: false,
    inNavigation: true,
    element: <MeasuredDataPage />,
  },
  { path: "/host", title: "计算主机", adminOnly: false, inNavigation: true, element: <HostPage /> },
  { path: "/audit", title: "审计记录", adminOnly: true, inNavigation: true, element: <AuditPage /> },
  { path: "/users", title: "用户", adminOnly: true, inNavigation: true, element: <UsersPage /> },
  {
    path: "/access-tokens",
    title: "访问令牌",
    adminOnly: false,
    inNavigation: true,
    element: <AccessTokensPage />,
  },
  // The Digital Twin and the High-Speed Heterogeneous Network Simulation beside it: the
  // overview is the door to the rest, and every other twin page is a page of the console in
  // its own right. Their routes are the twin's own constants, so a link a twin page makes and
  // the route it lands on are spelled in one place.
  {
    path: TWIN_OVERVIEW_PATH,
    title: "数字孪生",
    adminOnly: false,
    inNavigation: true,
    element: <TwinOverviewPage />,
  },
  {
    path: TWIN_WORKBENCH_PATH,
    title: "孪生工作台",
    adminOnly: false,
    inNavigation: true,
    element: <TwinWorkbenchPage />,
  },
  {
    path: TWIN_PLAYBACK_PATH,
    title: "运行回放",
    adminOnly: false,
    inNavigation: true,
    element: <TwinPlaybackPage />,
  },
  {
    path: TWIN_HIGH_SPEED_PATH,
    title: "高速异构仿真",
    adminOnly: false,
    inNavigation: true,
    element: <HighSpeedHeteroPage />,
  },
  {
    path: TWIN_ALGORITHMS_PATH,
    title: "算法引擎对比",
    adminOnly: false,
    inNavigation: true,
    element: <TwinAlgorithmsPage />,
  },
  {
    path: TWIN_PIPELINE_PATH,
    title: "作业链路编排",
    adminOnly: false,
    inNavigation: true,
    element: <TwinPipelinePage />,
  },
  {
    path: TWIN_DATACENTER_PATH,
    title: "运行数据中心",
    adminOnly: false,
    inNavigation: true,
    element: <TwinDataCenterPage />,
  },
  {
    path: TWIN_REALTIME_PATH,
    title: "实时数据接入",
    adminOnly: false,
    inNavigation: true,
    element: <TwinRealtimePage />,
  },
  {
    path: TWIN_DEMOS_PATH,
    title: "演示实验库",
    adminOnly: false,
    inNavigation: true,
    element: <TwinDemosPage />,
  },
  // The Constellation View is a component of its own until the lines are merged, and stands at
  // a route no section of the twin claims: the layout that lists the twin's pages is rebuilt in
  // the appearance line. It is in no navigation for the same reason — it is reached by its
  // address — and the Twin Workspace takes it in at the merge.
  {
    path: CONSTELLATION_VIEW_PATH,
    title: "星座视图",
    adminOnly: false,
    inNavigation: false,
    element: <ConstellationPage />,
  },
]

/** Where the console opens: its first page. */
export const CONSOLE_HOME_PATH = CONSOLE_PAGES[0]?.path ?? "/"
