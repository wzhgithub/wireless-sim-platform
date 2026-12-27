/**
 * The console's pages and their routes.
 *
 * A page is added here by one entry — the navigation and the routes both follow
 * the list. A page the user goes to from the navigation has `inNavigation`; the
 * page of one record (one job, one run, one experiment) has not, because it is
 * reached by following a link to that record and has nothing to show without
 * one. `adminOnly` keeps a page out of an ordinary user's navigation and shows
 * a plain notice instead of its content if it is opened anyway.
 *
 * The Digital Twin is one workspace (ADR-0014), and the console opens on it. The
 * addresses of the nine pages it gathered are kept: each opens the workspace on
 * the part that page held, and none of them is listed in the navigation.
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
import { TwinWorkspace } from "../twin/workspace/TwinWorkspace"
import { WORKSPACE_PART_PATH } from "../twin/workspace/workspaceRoutes"
import { WORKSPACE_PART_TITLE } from "../twin/workspace/workspaceRoutes"
import type { WorkspacePart } from "../twin/workspace/workspaceRoutes"
import {
  CONSTELLATION_VIEW_PATH,
  ConstellationPage,
} from "../twin/constellation/ConstellationPage"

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

/** The parts of the Digital Twin's workspace the registry mounts an address for, its opening view first. */
const WORKSPACE_PARTS: readonly WorkspacePart[] = [
  "overview",
  "workbench",
  "playback",
  "high-speed",
  "algorithms",
  "pipeline",
  "datacenter",
  "realtime",
  "demos",
]

/** One address of the twin workspace: the part of it that opens, and whether the navigation lists it. */
function workspacePage(part: WorkspacePart): ConsolePage {
  return {
    path: WORKSPACE_PART_PATH[part],
    title: WORKSPACE_PART_TITLE[part],
    adminOnly: false,
    // The opening view is the way to the twin from the navigation; the other addresses are reached
    // by links written before the workspace existed, and by bookmarks.
    inNavigation: part === "overview",
    element: <TwinWorkspace />,
  }
}

export const CONSOLE_PAGES: readonly ConsolePage[] = [
  // The Digital Twin's workspace: the first page, which the console opens on.
  workspacePage("overview"),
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
  // The addresses of the nine pages the workspace gathered: each opens the workspace on the part
  // that page held, and none is listed in the navigation.
  ...WORKSPACE_PARTS.filter((part) => part !== "overview").map(workspacePage),
  // The Constellation View stands at an address of its own and is in no navigation: it is reached
  // by that address, and the Twin Workspace takes it in at the merge of the satellite line.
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
