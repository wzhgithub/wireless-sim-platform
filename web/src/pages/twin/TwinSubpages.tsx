/**
 * The twin's subpages (features 53, 54, 55, 61 and 71): the comparison of the algorithm engines, the
 * orchestration of the real job pipeline, the Run Data Center, the live data of a Live Site, and the
 * library of the factory's demonstrations. Each is a whole page — opened full screen from the
 * workbench, with the way back that keeps the workbench's context, and printable as a report — and
 * is mounted by the console's registry at the route named for it in `twin/architecture/twinRoutes`.
 *
 * What each page shows is written in its own module under `web/src/twin/`; this file only gives each
 * the shell every subpage shares and the providers a twin page keeps.
 */

import type { ReactElement } from "react"
import { AlgorithmsPage } from "../../twin/algorithms/AlgorithmsPage"
import { PipelinePage } from "../../twin/pipeline/PipelinePage"
import { DatacenterPage } from "../../twin/datacenter/DatacenterPage"
import { RealtimePage } from "../../twin/realtime/RealtimeIngestPanel"
import { DemoLibrary } from "../../twin/highspeed/DemoLibrary"
import { SubpageShell } from "../../twin/highspeed/SubpageShell"
import { TwinPageProviders } from "../../twin/shared/TwinPageProviders"
import { TerminologySwitcher } from "../../twin/terminology/TerminologySwitcher"
import "./subpages.css"

export { SubpageShell } from "../../twin/highspeed/SubpageShell"

/** What every twin subpage is labelled with: the words of the vocabulary in use. */
const words = <TerminologySwitcher className="w-56" />

/** The comparison of the algorithm engines (feature 53). */
export function TwinAlgorithmsPage(): ReactElement {
  return (
    <TwinPageProviders>
      <SubpageShell
        title="算法引擎对比"
        description="把平台登记的每一个算法放到一起比较：VI-RT、MC-FM、RA-CTC，以及之后注册的任何算法，各按自己的参数运行，并与归档曲线和 ns-3 + 5G-LENA 运行对照。"
        extra={words}
      >
        <AlgorithmsPage />
      </SubpageShell>
    </TwinPageProviders>
  )
}

/** The orchestration of the real job pipeline (feature 54). */
export function TwinPipelinePage(): ReactElement {
  return (
    <TwinPageProviders>
      <SubpageShell
        title="作业链路编排"
        description="一次作业经过的六个真实阶段，各阶段的调用记录、耗时与脱敏载荷；管理员可调整并发、暂停或恢复队列，并提交单步诊断作业。"
        extra={words}
      >
        <PipelinePage />
      </SubpageShell>
    </TwinPageProviders>
  )
}

/** The Run Data Center (features 30–33, 55 and 60). */
export function TwinDataCenterPage(): ReactElement {
  return (
    <TwinPageProviders>
      <SubpageShell
        title="运行数据中心"
        description="一次运行留下的全部数据：字段字典、逐窗逐时隙的协议回溯、重构验证、快照与数据来源、关联分析和实时读数。"
        extra={words}
      >
        <DatacenterPage />
      </SubpageShell>
    </TwinPageProviders>
  )
}

/** The live data of a Live Site as it reaches the platform (feature 61). */
export function TwinRealtimePage(): ReactElement {
  return (
    <TwinPageProviders>
      <SubpageShell
        title="实时数据接入"
        description="配置数据流、预览并推送离线事件、订阅实时数据，并把它们绑定到场景里的终端；管理员可管理让网关定时拉取的拉取器。"
        extra={words}
      >
        <RealtimePage />
      </SubpageShell>
    </TwinPageProviders>
  )
}

/** The library of the factory's demonstrations (features 48 and 71). */
export function TwinDemosPage(): ReactElement {
  return (
    <TwinPageProviders>
      <SubpageShell title="演示实验库" description="厂房的五组六十秒演示实验，可加入扰动、在任一引擎上运行，并自动轮播。" extra={words}>
        <DemoLibrary />
      </SubpageShell>
    </TwinPageProviders>
  )
}
