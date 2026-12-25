/**
 * The Run Data Center (features 30–33, 55 and 60, checklist C): what a run left, all of it in one
 * place. The dictionary of every field of every kind of data a run leaves; the run's protocol trace
 * stepped through window by window and, for one node, slot by slot; a reconstruction checked against
 * measured data; the snapshots of a session and where its data comes from; why a metric moved; and
 * the run's readings as small curves.
 *
 * The page opens on a run — the one its address names, or the newest the user may see — and on the
 * session its address names for snapshots. Everything is read as a person reaches for it, from the
 * gateway's own routes, and every number says where it comes from and how far it may be trusted.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { useSearchParams } from "react-router-dom"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { DescriptionList, LabeledField, Panel, SelectBox } from "../../ui/kit"
import type { DescriptionItem } from "../../ui/kit"
import { fetchPlaybackFrames, fetchPlaybackMeta, fetchTwinRunManifest } from "../api/twinClient"
import type { PlaybackFrameJson, PlaybackMetaJson, TwinSnapshotJson } from "../api/types"
import { SubNavAnchors } from "../shared/SubNavAnchors"
import { ToastStack } from "../shared/ToastStack"
import { ConfidenceBadge, confidenceLevelOf } from "../shared/ConfidenceBadge"
import { CorrelationPanel } from "./CorrelationPanel"
import { DataSourceTable } from "./DataSourceTable"
import { fetchAssets, fetchDataDictionary, fetchRuns } from "./datacenterApi"
import type { AssetSummaryJson, DataDictionaryJson, DataRunManifestJson, RunSummaryJson } from "./datacenterApi"
import { FieldDictionary } from "./FieldDictionary"
import { ReconstructionValidation } from "./ReconstructionValidation"
import { SnapshotsPanel } from "./SnapshotsPanel"
import type { SnapshotState } from "./SnapshotsPanel"
import { SparklinePanel } from "./SparklinePanel"
import { WindowTraceStepper } from "./WindowTraceStepper"

/** How many of the user's runs are offered, and how many of a run's first windows are read for the curves. */
const RUNS_OFFERED = 50
const WINDOWS_READ_FOR_CURVES = 50

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

/** The sections of the page, in the order a person reads them. */
const ANCHORS = [
  { id: "dc-dictionary", label: "字段字典" },
  { id: "dc-window", label: "窗口回溯" },
  { id: "dc-reconstruction", label: "重构验证" },
  { id: "dc-snapshots", label: "快照" },
  { id: "dc-provenance", label: "数据来源" },
  { id: "dc-correlation", label: "关联分析" },
  { id: "dc-sparklines", label: "实时读数" },
] as const

/** The Run Data Center: what a run left, in one place. */
export function DatacenterPage(): ReactElement {
  const client = useGatewayClient()
  const [searchParams] = useSearchParams()
  const sessionId = searchParams.get("session_id") ?? ""

  const [runs, setRuns] = useState<readonly RunSummaryJson[] | null>(null)
  const [runsFailure, setRunsFailure] = useState<Failure>(null)
  const [chosenRunId, setChosenRunId] = useState(searchParams.get("run_id") ?? "")
  const [dictionary, setDictionary] = useState<DataDictionaryJson | null>(null)
  const [dictionaryFailure, setDictionaryFailure] = useState<Failure>(null)
  const [dictionaryAttempt, setDictionaryAttempt] = useState(0)
  const [assets, setAssets] = useState<readonly AssetSummaryJson[] | null>(null)

  const [manifest, setManifest] = useState<DataRunManifestJson | null>(null)
  const [manifestFailure, setManifestFailure] = useState<Failure>(null)
  const [meta, setMeta] = useState<PlaybackMetaJson | null>(null)
  const [metaFailure, setMetaFailure] = useState<Failure>(null)
  const [frames, setFrames] = useState<readonly PlaybackFrameJson[]>([])
  const [windowIndex, setWindowIndex] = useState(0)
  const [nodeId, setNodeId] = useState("")

  const runId = chosenRunId !== "" ? chosenRunId : (runs?.[0]?.run_id ?? "")
  const windowS = (meta?.window_ms ?? 100) / 1000

  useEffect(() => {
    let current = true
    fetchRuns(client, RUNS_OFFERED).then(
      (answer) => {
        if (current) {
          setRuns(answer)
          setRunsFailure(null)
        }
      },
      (error: unknown) => {
        if (current) {
          setRunsFailure(error)
        }
      },
    )
    fetchAssets(client).then(
      (answer) => {
        if (current) {
          setAssets(answer)
        }
      },
      () => {
        // An asset that cannot be listed is shown as none that can be seen; the table says so per row.
        if (current) {
          setAssets([])
        }
      },
    )
    return () => {
      current = false
    }
  }, [client])

  useEffect(() => {
    let current = true
    setDictionaryFailure(null)
    fetchDataDictionary(client).then(
      (answer) => {
        if (current) {
          setDictionary(answer)
        }
      },
      (error: unknown) => {
        if (current) {
          setDictionaryFailure(error)
          setDictionary(null)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, dictionaryAttempt])

  // A run's shape, its manifest and the first windows of its playback: read when the run is chosen.
  useEffect(() => {
    if (runId === "") {
      return
    }
    let current = true
    setManifest(null)
    setMeta(null)
    setFrames([])
    setManifestFailure(null)
    setMetaFailure(null)
    setWindowIndex(0)
    fetchTwinRunManifest(client, runId).then(
      (answer) => {
        if (current) {
          setManifest(answer as DataRunManifestJson)
        }
      },
      (error: unknown) => {
        if (current) {
          setManifestFailure(error)
        }
      },
    )
    fetchPlaybackMeta(client, runId).then(
      (answer) => {
        if (current) {
          setMeta(answer)
        }
      },
      (error: unknown) => {
        if (current) {
          setMetaFailure(error)
        }
      },
    )
    fetchPlaybackFrames(client, runId, { fromIdx: 0, limit: WINDOWS_READ_FOR_CURVES }).then(
      (page) => {
        if (current) {
          setFrames(page.frames)
        }
      },
      () => {
        // The curves need the windows; a page that cannot be read leaves the curves to say so.
        if (current) {
          setFrames([])
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, runId])

  const level = confidenceLevelOf(manifest?.confidence_level ?? "") ?? "model_assumption"
  const identity: DescriptionItem[] = [
    { label: "运行", content: runId === "" ? "—" : <span className="font-mono text-sm">{runId}</span> },
    { label: "场景", content: manifest?.scenario_id ?? "—" },
    { label: "统计窗口", content: meta === null ? "—" : `${meta.window_ms} ms · 共 ${meta.frame_count} 窗` },
    {
      label: "数据来源与适用范围",
      content: manifest === null ? "—" : <ConfidenceBadge level={level} engineBackend={manifest.engine_backend} explain />,
    },
  ]

  const snapshotState: SnapshotState = { run_id: runId === "" ? null : runId, window_index: windowIndex, terminal_id: nodeId === "" ? null : nodeId }
  /** Puts the page back where a snapshot was taken: the window it was saved at — or the one its moment lies in — and the node that was chosen. */
  const restore = (snapshot: TwinSnapshotJson): void => {
    const saved = snapshot.state as Partial<SnapshotState>
    setWindowIndex(typeof saved.window_index === "number" ? Math.max(0, saved.window_index) : Math.floor(snapshot.sim_time_s / windowS))
    setNodeId(typeof saved.terminal_id === "string" ? saved.terminal_id : "")
  }

  return (
    <div className="flex min-w-0 flex-col gap-6">
      <Panel label="运行" description="数据中心围绕一次运行展开；要管理快照，地址里还要给出会话。">
        {runsFailure !== null && <ErrorNotice error={runsFailure} headline="无法读取运行列表：" />}
        {runs === null && runsFailure === null && <LoadingNotice label="正在读取运行列表…" />}
        <div className="grid gap-x-6 gap-y-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,3fr)]">
          <LabeledField label="运行" hint="要查看哪一次运行留下的数据。">
            <SelectBox value={runId} onChange={(event) => setChosenRunId(event.target.value)}>
              {(runs ?? []).length === 0 && <option value="">没有运行</option>}
              {(runs ?? []).map((run) => (
                <option key={run.run_id} value={run.run_id}>
                  {`${run.run_id} · ${run.scenario_id}`}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
          <div className="min-w-0">
            <DescriptionList items={identity} />
          </div>
        </div>
        {manifestFailure !== null && <ErrorNotice error={manifestFailure} headline="无法读取这次运行的清单：" />}
        {metaFailure !== null && <ErrorNotice error={metaFailure} headline="无法读取这次运行的回放：" />}
      </Panel>

      <SubNavAnchors anchors={ANCHORS.map(({ id, label }) => ({ id, label }))} />

      <div id="dc-dictionary" className="scroll-mt-24">
        <FieldDictionary dictionary={dictionary} failure={dictionaryFailure} onReload={() => setDictionaryAttempt((tries) => tries + 1)} />
      </div>
      <div id="dc-window" className="scroll-mt-24">
        <WindowTraceStepper runId={runId} meta={meta} manifest={manifest} windowIndex={windowIndex} onWindowIndex={setWindowIndex} nodeId={nodeId} onNodeId={setNodeId} />
      </div>
      <div id="dc-reconstruction" className="scroll-mt-24">
        <ReconstructionValidation />
      </div>
      <div id="dc-snapshots" className="scroll-mt-24">
        <SnapshotsPanel sessionId={sessionId} state={snapshotState} simTimeS={windowIndex * windowS} onRestore={restore} />
      </div>
      <div id="dc-provenance" className="scroll-mt-24">
        <DataSourceTable manifest={manifest} assets={assets} />
      </div>
      <div id="dc-correlation" className="scroll-mt-24">
        <CorrelationPanel runId={runId} meta={meta} />
      </div>
      <div id="dc-sparklines" className="scroll-mt-24">
        <SparklinePanel frames={frames} level={level} />
      </div>
      <ToastStack />
    </div>
  )
}
