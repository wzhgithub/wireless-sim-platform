/**
 * The factory's five sixty-second demonstration experiments, and the carousel that runs through them
 * (features 48 and 71): AGV patrol, field reconstruction, multi-video backhaul, robot coordination
 * and base-station coordination. Each is a scene the platform ships for the factory hall, with its
 * own traffic and its own script of timed actions.
 *
 * A person may add one disturbance to a copy of a demonstration before running it — a base station
 * taken off the air for a while — and run the scene on either engine. Nothing is simulated here:
 * the page shows the script it will send, the run is a real job the gateway makes of that scene,
 * and its playback is the page the console already has.
 *
 * The carousel moves from one demonstration to the next on a clock while it is playing, and keeps
 * no clock when it is paused or when the page goes away.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { Link } from "react-router-dom"
import { useGatewayClient } from "../../session/SessionContext"
import { jobPagePath, jobRunId } from "../../pages/jobs/jobsApi"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Button, CheckField, DataTable, DescriptionList, LabeledField, Panel, RadioChoice, SelectBox, SuccessNotice } from "../../ui/kit"
import type { DescriptionItem } from "../../ui/kit"
import { fetchEngineBackends } from "../api/twinClient"
import type { EngineBackendListResponseJson, TwinSceneBundleResponseJson, TwinSceneBundleSummaryJson } from "../api/types"
import { TWIN_PLAYBACK_PATH } from "../architecture/twinRoutes"
import { StatusPill } from "../shared/StatusPill"
import { formatMeasure } from "../datacenter/format"
import { nodesOfBundle } from "./nodeMix"
import { fetchScenes, fetchScene, openSession, readJob, runSession } from "./highspeedApi"
import { factoryDemosOf, stationsOf, timelineRowsOf, withStationOutage } from "./factoryDemos"
import type { StationOutage } from "./factoryDemos"

/** How long the carousel stays on each demonstration. */
const CAROUSEL_INTERVAL_MS = 8000

/** How often a job that is still going is read again. */
const JOB_POLL_MS = 2000

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

/** One demonstration as the library holds it: its listing and its scene. */
export interface Demo {
  readonly summary: TwinSceneBundleSummaryJson
  readonly scene: TwinSceneBundleResponseJson
}

/** The clock of the carousel: it advances while it plays, and keeps no timer while it does not. */
export function useCarousel(count: number): {
  readonly index: number
  readonly goTo: (index: number) => void
  readonly playing: boolean
  readonly setPlaying: (playing: boolean) => void
} {
  const [index, setIndex] = useState(0)
  const [playing, setPlaying] = useState(true)
  useEffect(() => {
    if (!playing || count < 2) {
      return
    }
    const timer = window.setInterval(() => setIndex((current) => (current + 1) % count), CAROUSEL_INTERVAL_MS)
    return () => window.clearInterval(timer)
  }, [playing, count])
  // The place shown is always one of the places there are: nothing has been read yet, or the list
  // has grown or shrunk since the place was taken.
  const shown = count > 0 && Number.isInteger(index) && index >= 0 ? index % count : 0
  const goTo = (next: number): void => {
    // With fewer than two places there is nowhere to move to, and a number that is not a whole
    // one is no place at all: neither is kept, so the first place is shown once there is one.
    if (count < 2 || !Number.isInteger(next)) {
      return
    }
    setIndex(((next % count) + count) % count)
  }
  return { index: shown, goTo, playing, setPlaying }
}

/** A slider with its value written beside it: the browser's own range control. */
function RangeField({ id, min, max, step, value, word, onChange }: {
  /** The label's own id for the control, which a label names its control by. */
  readonly id?: string
  readonly min: number
  readonly max: number
  readonly step: number
  readonly value: string
  readonly word: string
  readonly onChange: (value: string) => void
}): ReactElement {
  return (
    <span className="flex items-center gap-3">
      <input id={id} type="range" min={min} max={max} step={step} value={value} className="w-full min-w-0 cursor-pointer accent-control" onChange={(event) => onChange(event.target.value)} />
      <output className="w-16 shrink-0 text-right text-sm leading-5 tabular-nums text-foreground">{word}</output>
    </span>
  )
}

/** The disturbance's controls: which station, when, and for how long. */
interface DisturbanceDraft {
  readonly stationId: string
  readonly atS: string
  readonly durationS: string
}

/** The library of the factory's demonstrations, with its carousel. */
export function DemoLibrary({ unheaded = false }: { readonly unheaded?: boolean }): ReactElement {
  const client = useGatewayClient()
  const [demos, setDemos] = useState<readonly Demo[] | null>(null)
  const [failure, setFailure] = useState<Failure>(null)
  const [engines, setEngines] = useState<EngineBackendListResponseJson | null>(null)
  const [outages, setOutages] = useState<Readonly<Record<string, StationOutage | undefined>>>({})
  const [engine, setEngine] = useState<"python_ref" | "ns3_5g_lena">("python_ref")
  const [submitting, setSubmitting] = useState(false)
  const [submitFailure, setSubmitFailure] = useState<Failure>(null)
  const [job, setJob] = useState<{ readonly job_id: string; readonly status: string; readonly error_code: string | null } | null>(null)
  const [jobFailure, setJobFailure] = useState<Failure>(null)
  const [runId, setRunId] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const carousel = useCarousel(demos?.length ?? 0)
  // The carousel moves between the demonstrations, and only once there are two to move between.
  const canStep = demos !== null && demos.length >= 2
  const demo = demos === null ? undefined : demos[carousel.index]

  // The five scenes of the factory hall, each read whole once: a demonstration's story and duration are in its scene.
  // The reading is one chain with one way of failing, so that a scene the gateway refuses is told of
  // like a listing it refuses, and no refusal is left for the browser to report.
  useEffect(() => {
    let current = true
    setFailure(null)
    fetchScenes(client)
      .then((listing) => {
        const summaries = factoryDemosOf(listing.bundles)
        return Promise.all(summaries.map((summary) => fetchScene(client, summary.bundle_id))).then((scenes) => ({
          summaries,
          scenes: scenes as readonly TwinSceneBundleResponseJson[],
        }))
      })
      .then(
        ({ summaries, scenes }) => {
          if (!current) {
            return
          }
          setDemos(summaries.map((summary, index) => ({ summary, scene: scenes[index] as TwinSceneBundleResponseJson })))
          setFailure(null)
        },
        (error: unknown) => {
          if (current) {
            setFailure(error)
          }
        },
      )
    fetchEngineBackends(client).then(
      (answer) => {
        if (current) {
          setEngines(answer)
        }
      },
      () => undefined,
    )
    return () => {
      current = false
    }
  }, [client, attempt])

  // The job is read until it ends, and the run it names is then offered for playback.
  const jobId = job?.job_id ?? null
  useEffect(() => {
    if (jobId === null) {
      return
    }
    let current = true
    const timer = window.setInterval(() => void read(), JOB_POLL_MS)
    const read = (): void => {
      readJob(client, jobId).then(
        (answer) => {
          if (!current) {
            return
          }
          setJob({ job_id: answer.job_id, status: answer.status, error_code: answer.error_code })
          if (jobRunId(answer) !== null) {
            setRunId(jobRunId(answer))
          }
          if (answer.status !== "pending" && answer.status !== "running") {
            window.clearInterval(timer)
          }
        },
        (error: unknown) => {
          if (current) {
            setJobFailure(error)
          }
        },
      )
    }
    void read()
    return () => {
      current = false
      window.clearInterval(timer)
    }
  }, [client, jobId])

  const stations = demo === undefined ? [] : stationsOf(demo.scene.bundle)
  const outage = demo === undefined ? undefined : outages[demo.summary.bundle_id]
  const [draft, setDraft] = useState<DisturbanceDraft>({ stationId: "", atS: "20", durationS: "10" })
  const duration = demo === undefined ? 60 : demo.scene.bundle.scenario.duration_s
  const stationId = draft.stationId === "" ? (stations[0] ?? "") : draft.stationId
  const scene = demo === undefined ? null : outage === undefined ? demo.scene.bundle : withStationOutage(demo.scene.bundle, outage)

  const addDisturbance = (): void => {
    if (demo === undefined || stationId === "") {
      return
    }
    const atS = Math.min(Math.max(Number(draft.atS), 0), duration)
    setOutages((current) => ({
      ...current,
      [demo.summary.bundle_id]: { stationId, atS: Number.isFinite(atS) ? atS : 0, durationS: Math.max(Number(draft.durationS), 0) },
    }))
  }

  const run = (): void => {
    if (scene === null || submitting) {
      return
    }
    setSubmitting(true)
    setSubmitFailure(null)
    setJob(null)
    setRunId(null)
    openSession(client, { bundle: scene, engineBackend: engine, windowMs: 100 })
      .then((session) => runSession(client, session.session_id))
      .then(
        (queued) => {
          setSubmitting(false)
          setJob({ job_id: queued.job_id, status: queued.status, error_code: queued.error_code })
        },
        (error: unknown) => {
          setSubmitting(false)
          setSubmitFailure(error)
        },
      )
  }

  return (
    <div className="flex min-w-0 flex-col gap-6">
      <Panel
        label="演示实验库"
        unheaded={unheaded}
        description={unheaded ? undefined : "厂房的五组六十秒演示实验：AGV 巡检、无线场重构、多路视频回传、协同控制与基站调控。自动轮播依次演示每一组。"}
        extra={
          <>
            <CheckField label="自动轮播" checked={carousel.playing} onChange={carousel.setPlaying} />
            <Button variant="ghost" size="sm" disabled={!canStep} onClick={() => carousel.goTo(carousel.index - 1)}>
              上一个
            </Button>
            <Button variant="ghost" size="sm" disabled={!canStep} onClick={() => carousel.goTo(carousel.index + 1)}>
              下一个
            </Button>
          </>
        }
      >
        {failure !== null && <ErrorNotice error={failure} headline="无法读取演示实验库：" onRetry={() => setAttempt((tries) => tries + 1)} />}
        {demos === null && failure === null && <LoadingNotice label="正在读取演示实验库…" />}
        {demos !== null && (
          <ul aria-label="演示实验" className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
            {demos.map((entry, index) => (
              <li key={entry.summary.bundle_id}>
                <button
                  type="button"
                  aria-label={`选择「${entry.scene.bundle.name}」`}
                  aria-current={index === carousel.index ? "true" : undefined}
                  className={`flex w-full cursor-pointer flex-col gap-1 rounded-lg border px-3 py-2.5 text-left transition-colors ${
                    index === carousel.index ? "border-ring/50 bg-link-soft" : "border-border bg-card hover:bg-accent"
                  }`}
                  onClick={() => carousel.goTo(index)}
                >
                  <span className="text-sm leading-5 font-medium text-foreground">
                    {index + 1}. {entry.scene.bundle.name}
                  </span>
                  <span className="text-xs leading-5 text-muted-foreground">{formatMeasure(entry.scene.bundle.scenario.duration_s)} s</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </Panel>

      {demo !== undefined && (
        <Panel
          label="当前演示"
          description="这一组实验的场景、它的脚本，以及可以加入的扰动；运行后是一次真实的作业。"
          extra={job !== null ? <StatusPill status={job.status} /> : undefined}
        >
          <h3 className="text-sm leading-5 font-semibold text-foreground">
            {demo.scene.bundle.name}
            <span className="ml-2 text-xs font-normal text-muted-foreground">
              第 {carousel.index + 1} / {demos?.length ?? 0} 组
            </span>
          </h3>
          <p className="text-sm leading-6 text-muted-foreground">{demo.scene.bundle.description}</p>
          <DescriptionList
            items={[
              { label: "时长", content: `${formatMeasure(demo.scene.bundle.scenario.duration_s)} s` },
              { label: "节点", content: String(nodesOfBundle(demo.scene.bundle).length) },
              { label: "业务流", content: String(Object.keys((demo.scene.bundle.scenario as Record<string, unknown>)["traffic_flows"] ?? {}).length) },
              ...(outage === undefined ? [] : [{ label: "扰动", content: `${outage.stationId} 在 ${formatMeasure(outage.atS)} s 关闭 ${formatMeasure(outage.durationS)} s` }]),
            ] satisfies DescriptionItem[]}
          />
          <div className="flex flex-col gap-2">
            <h4 className="text-sm font-medium text-foreground">实验脚本</h4>
            <DataTable caption="演示时间轴" bare tableClassName="text-xs" columns={["时刻", "动作", "对象", "说明", "来源"]}>
              {timelineRowsOf(scene ?? demo.scene.bundle).map((row) => (
                <tr key={row.actionId}>
                  <td className="cell-number">{formatMeasure(row.atS)} s</td>
                  <td>{row.word}</td>
                  <td className="font-mono">{row.targetId}</td>
                  <td className="text-muted-foreground">{row.detail === "" ? "—" : row.detail}</td>
                  <td>{row.disturbance ? "扰动（本次加入）" : "预置"}</td>
                </tr>
              ))}
            </DataTable>
          </div>

          <fieldset className="flex flex-col gap-3">
            <legend className="mb-1 text-sm font-medium text-foreground">加入扰动</legend>
            <p className="text-xs leading-5 text-muted-foreground">把一座基站在所选时刻关闭一段时间，再加进这组实验的脚本副本；预置的脚本保持不变。</p>
            <div className="grid gap-x-6 gap-y-4 md:grid-cols-3">
              <LabeledField label="扰动基站" hint="要临时关闭的基站。">
                <SelectBox value={stationId} onChange={(event) => setDraft((current) => ({ ...current, stationId: event.target.value }))}>
                  {stations.map((id) => (
                    <option key={id} value={id}>
                      {id}
                    </option>
                  ))}
                </SelectBox>
              </LabeledField>
              <LabeledField label="扰动发生时刻" hint="基站被关闭的仿真时刻（秒）。">
                <RangeField min={0} max={duration} step={0.5} value={draft.atS} word={`${formatMeasure(Number(draft.atS))} s`} onChange={(atS) => setDraft((current) => ({ ...current, atS }))} />
              </LabeledField>
              <LabeledField label="扰动持续时长" hint="基站保持关闭的时长（秒）。">
                <RangeField min={1} max={30} step={1} value={draft.durationS} word={`${formatMeasure(Number(draft.durationS))} s`} onChange={(durationS) => setDraft((current) => ({ ...current, durationS }))} />
              </LabeledField>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" size="sm" disabled={stationId === ""} onClick={addDisturbance}>
                加入扰动
              </Button>
              <Button variant="ghost" size="sm" disabled={outage === undefined} onClick={() => setOutages((current) => ({ ...current, [demo.summary.bundle_id]: undefined }))}>
                清除扰动
              </Button>
            </div>
          </fieldset>

          <RadioChoice
            legend="仿真引擎"
            name="demo-engine"
            value={engine}
            onChange={setEngine}
            options={[
              { value: "python_ref", label: "Python 引擎（默认，无需编译）", description: "平台自带的仿真引擎。" },
              { value: "ns3_5g_lena", label: "ns-3 + 5G-LENA 引擎（容器化）", description: "需要主机上装有容器镜像；不能运行时网关会拒绝，不会回退到 Python 引擎。" },
            ]}
          />
          {engines !== null && engines.backends.find((status) => status.backend === engine)?.available === false && (
            <p role="status" className="text-sm leading-6 text-muted-foreground">
              此主机现在不能运行 ns-3 + 5G-LENA 引擎（{engines.backends.find((status) => status.backend === engine)?.reason ?? "原因未知"}）。
            </p>
          )}
          {submitFailure !== null && <ErrorNotice error={submitFailure} headline="无法运行这个演示：" />}
          {jobFailure !== null && <ErrorNotice error={jobFailure} headline="无法读取这次演示的作业：" />}
          {job !== null && (
            <SuccessNotice>
              已提交演示作业 {job.job_id}
              {job.status === "succeeded" && runId !== null ? (
                <>
                  ，它的运行已归档。
                  <Link className="ml-2 text-link underline-offset-4 hover:underline" to={`${TWIN_PLAYBACK_PATH}?run_id=${encodeURIComponent(runId)}`}>
                    回放这次演示
                  </Link>
                </>
              ) : job.status === "pending" || job.status === "running" ? (
                "，正在走平台的六个阶段。"
              ) : (
                `，以「${job.status}」结束${job.error_code === null ? "" : `（${job.error_code}）`}，没有产生运行。`
              )}
              <Link className="ml-2 text-link underline-offset-4 hover:underline" to={jobPagePath(job.job_id)}>
                查看作业
              </Link>
            </SuccessNotice>
          )}
          <div>
            <Button loading={submitting} onClick={run}>
              运行这个演示
            </Button>
          </div>
        </Panel>
      )}
    </div>
  )
}
