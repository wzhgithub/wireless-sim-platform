/**
 * The Digital Twin's overview: its architecture in two views, the places a person can open, and
 * the engines this host can run.
 *
 * The page leads with the five parts of a Digital Twin, every one of them explained and followed
 * into the console (features 1–4); a person changes to the five layers the platform is built in
 * to see where each responsibility lives. Below are the built-in venues and the high-speed
 * heterogeneous preset (feature 6) and the state of the two engine backends, both read from the
 * gateway. The whole page is labelled in the vocabulary the person has chosen (feature 5).
 */

import { useState } from "react"
import type { ReactElement } from "react"
import { PageHeader, Panel, RadioChoice } from "../../ui/kit"
import { EngineBackendCards } from "../../twin/architecture/EngineBackendCards"
import { FiveLayerImplementation } from "../../twin/architecture/FiveLayerImplementation"
import { FivePartArchitecture } from "../../twin/architecture/FivePartArchitecture"
import { VenueSelector } from "../../twin/architecture/VenueSelector"
import { TwinPageProviders } from "../../twin/shared/TwinPageProviders"
import { TerminologyImport } from "../../twin/terminology/TerminologySwitcher"
import { TerminologySwitcher } from "../../twin/terminology/TerminologySwitcher"

/** The two views of the architecture. */
type ArchitectureView = "parts" | "layers"

const VIEW_OPTIONS: readonly { readonly value: ArchitectureView; readonly label: string; readonly description: string }[] = [
  { value: "parts", label: "数字孪生五部分架构", description: "孪生由哪五个部分组成，各自负责什么，以及在哪里打开它。" },
  { value: "layers", label: "平台五层实现", description: "平台按哪五层建成，每层的代码在哪里，以及贯穿各层的两条线。" },
]

/** The Digital Twin's overview: its architecture, its places and its engines. */
export function TwinOverviewPage(): ReactElement {
  const [view, setView] = useState<ArchitectureView>("parts")
  return (
    <TwinPageProviders>
      <div className="flex min-w-0 flex-col gap-6">
        <PageHeader
          title="数字孪生"
          description="一个场所的数字孪生：现场只被读取，场所、运行与数据构成它的副本，服务在副本上分析、推演并给出建议。"
          extra={<TerminologySwitcher className="w-64" />}
        />
        <EngineBackendCards />
        <RadioChoice
          legend="架构视图"
          name="architecture-view"
          value={view}
          options={VIEW_OPTIONS}
          onChange={(next) => setView(next)}
        />
        {view === "parts" ? <FivePartArchitecture /> : <FiveLayerImplementation />}
        <VenueSelector />
        <Panel
          label="导入术语别名表"
          description="换一种叫法只改变显示的文字，不改变平台保存的任何内容。可以导入自己课题的术语别名表（JSON）。"
        >
          <TerminologyImport />
        </Panel>
      </div>
    </TwinPageProviders>
  )
}
