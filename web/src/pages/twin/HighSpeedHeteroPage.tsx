/**
 * The High-Speed Heterogeneous Network Simulation (feature 71): the page that holds the corridor's
 * workbench, beside the Digital Twin as its peer and on the same engines, plugins, gateway routes
 * and realtime channel. It opens as a subpage of the twin: full screen, with the way back to the
 * workbench it was opened from, and printable as a report.
 */

import type { ReactElement } from "react"
import { HighSpeedWorkbench } from "../../twin/highspeed/HighSpeedWorkbench"
import { SubpageShell } from "../../twin/highspeed/SubpageShell"
import { ToastStack } from "../../twin/shared/ToastStack"
import { TwinPageProviders } from "../../twin/shared/TwinPageProviders"
import { TerminologySwitcher } from "../../twin/terminology/TerminologySwitcher"
import "./subpages.css"

/** The High-Speed Heterogeneous Network workbench, as a page of the console. */
export function HighSpeedHeteroPage(): ReactElement {
  return (
    <TwinPageProviders>
      <SubpageShell
        title="高速异构网络仿真"
        description="二十座基站与一千个异构终端的六十秒：在走廊里看列车、汽车、无人机与行人终端，用 Python 引擎或容器化 ns-3 + 5G-LENA 引擎运行，并把两次运行并排比较。"
        extra={<TerminologySwitcher className="w-56" />}
      >
        <HighSpeedWorkbench />
      </SubpageShell>
      <ToastStack />
    </TwinPageProviders>
  )
}
