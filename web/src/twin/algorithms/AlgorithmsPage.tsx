/**
 * The comparison of the algorithm engines (feature 53, checklist A): every algorithm the platform
 * has registered — VI-RT, MC-FM and RA-CTC as the platform ships them, and any a research group
 * registers later — each with a tab, a control for each of its parameters, the four steps of its
 * pipeline as they ran, its numbers, its curves, and a table of all of them on one input.
 *
 * Nothing here names an algorithm. The page asks `GET /api/v1/twin/algorithms` and draws what it
 * answers: a tab for each, a control for each parameter of its schema, and a row in the comparison
 * for each. An algorithm registered while the platform runs is offered without the console changing.
 *
 * Every number says where it comes from, as the platform says it: whether the algorithm is the
 * reference implementation of a demonstration script, whether its result was set beside an archived
 * curve, whether its channel was read from a run the containerized `ns-3 + 5G-LENA` engine made —
 * and whether each number was measured on this host, modelled by the script, or archived. The
 * model is set beside the channel of a run of that engine only when such a run is there to read:
 * the page never stands the Python engine's result in for one.
 */

import { useCallback, useEffect, useMemo, useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient, useSession } from "../../session/SessionContext"
import { confidenceLevelLabel } from "../../results/runData"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Badge, Button, CheckField, DataTable, EmptyState, Input, LabeledField, Panel, SelectBox, Spinner, StatusTag, SuccessNotice, TextArea } from "../../ui/kit"
import type { Tone } from "../../ui/kit"
import { confidenceBoundary, confidenceLevelOf } from "../shared/ConfidenceBadge"
import type {
  AlgorithmBenchmarkResultJson,
  AlgorithmMetricJson,
  AlgorithmSummaryJson,
} from "../api/types"
import { assetDatasetName, fetchAssets, fetchRunBackend, fetchRuns } from "../datacenter/datacenterApi"
import type { AssetSummaryJson, RunSummaryJson } from "../datacenter/datacenterApi"
import { formatMeasure, formatWithUnit } from "../datacenter/format"
import { CurveChart } from "./CurvesChart"
import type { CurveLine } from "./CurvesChart"
import { benchmarkInputOf } from "./benchmarkInput"
import { compareAlgorithms, fetchAlgorithms, registerAlgorithm, runAlgorithm } from "./algorithmsApi"
import type { AlgorithmManifestJson } from "./algorithmsApi"
import { defaultValuesOf, paramControlsOf } from "./paramSchema"
import type { ParamControl } from "./paramSchema"
import { ParamControls } from "./ParamControls"
import { originLabel, provenanceBoundary, provenanceLabel } from "./provenance"

/** How many numbers lead the result of one algorithm. */
const HEADLINE_NUMBERS = 4

/** How many of the newest runs are read to find one the containerized engine made. */
const RUNS_READ_FOR_ENGINE = 12

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

type Results = Readonly<Record<string, AlgorithmBenchmarkResultJson>>

/** The numbers a result leads with: the first four the algorithm names, else the first four it reports. */
export function headlineMetricsOf(result: AlgorithmBenchmarkResultJson, metricNames: readonly string[]): readonly (readonly [string, AlgorithmMetricJson])[] {
  const named = metricNames.filter((name) => result.metrics[name] !== undefined)
  const order = named.length > 0 ? named : Object.keys(result.metrics)
  return order.flatMap((name) => {
    const metric = result.metrics[name]
    return metric === undefined ? [] : [[name, metric] as const]
  }).slice(0, HEADLINE_NUMBERS)
}

/** One measure of a result and the lines its chart draws. */
export interface ResultCurve {
  /** The chart's name: the curve's own label, else the name the algorithm keeps it under. */
  readonly name: string
  readonly unit: string
  readonly lines: readonly CurveLine[]
}

/** The word the line of a result is known by: where its data comes from, as the result says. */
export const CHANNEL_OF_RUN = "ns-3 + 5G-LENA 运行的信道"
const CHANNEL_OF_MODEL = "模型信道"

/** The curves of a result, each with the model's own line set over it where the result read a run. */
export function resultCurvesOf(result: AlgorithmBenchmarkResultJson, model: AlgorithmBenchmarkResultJson | null): readonly ResultCurve[] {
  const readARun = result.provenance === "ns3_5g_lena" && model !== null
  return Object.entries(result.curves).map(([key, curve]) => ({
    name: curve.label === "" ? key : curve.label,
    unit: curve.unit,
    lines: [
      { label: result.provenance === "ns3_5g_lena" ? CHANNEL_OF_RUN : curve.label, values: curve.values, origin: curve.origin },
      ...(readARun && model.curves[key] !== undefined
        ? [{ label: CHANNEL_OF_MODEL, values: model.curves[key]?.values ?? [], origin: model.curves[key]?.origin ?? "modelled", overlay: true }]
        : []),
    ],
  }))
}

/** The status word of a pipeline step, and the tone it is shown in. */
function stepWord(status: AlgorithmBenchmarkResultJson["pipeline"][number]["status"]): readonly [string, Tone] {
  if (status === "succeeded") {
    return ["已完成", "success"]
  }
  return status === "failed" ? ["失败", "error"] : ["已跳过", "neutral"]
}

/** A digest as it is named on the page: its first digits, with the rest standing behind an ellipsis. */
const shortDigest = (digest: string | null): string => (digest === null ? "—" : `${digest.slice(0, 8)}…`)

/** One step of an algorithm's pipeline, as the plugin reported it. */
function PipelineStep({ step }: { readonly step: AlgorithmBenchmarkResultJson["pipeline"][number] }): ReactElement {
  const [word, tone] = stepWord(step.status)
  return (
    <li className="flex min-w-0 flex-col gap-1 rounded-lg border border-border bg-card p-3">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="text-xs leading-5 tabular-nums text-muted-foreground">第 {step.index + 1} 步</span>
        <span className="min-w-0 flex-1 text-sm leading-5 font-medium text-foreground">{step.label}</span>
        <StatusTag tone={tone}>{word}</StatusTag>
      </div>
      <p className="text-xs leading-5 text-muted-foreground">
        {step.status === "skipped" ? "没有这一步要读的数据，它没有执行" : `耗时 ${formatMeasure(step.elapsed_ms)} ms`}
        {" · "}
        输入 {shortDigest(step.input_sha256)} · 输出 {shortDigest(step.output_sha256)}
      </p>
    </li>
  )
}

/** One number of a result, as the page leads with it. */
function MetricCard({ name, metric }: { readonly name: string; readonly metric: AlgorithmMetricJson }): ReactElement {
  return (
    <li className="flex min-w-0 flex-col gap-1 rounded-xl border border-border bg-card p-4 shadow-card">
      <p className="truncate text-xs font-medium text-muted-foreground">{name}</p>
      <p className="text-2xl leading-7 font-semibold tracking-tight whitespace-nowrap tabular-nums text-foreground">
        {formatWithUnit(metric.value, metric.unit)}
      </p>
      <Badge className="w-fit">{originLabel(metric.origin)}</Badge>
    </li>
  )
}

/** Where a result comes from, in the platform's own words, with how far it may be trusted. */
function ResultProvenance({ result }: { readonly result: AlgorithmBenchmarkResultJson }): ReactElement {
  const level = confidenceLevelOf(result.confidence_level)
  return (
    <div role="note" aria-label="算法结果来源" className="flex flex-col gap-1.5 text-sm leading-6">
      <div className="flex flex-wrap items-center gap-2">
        <StatusTag tone="neutral">{provenanceLabel(result.provenance)}</StatusTag>
        <span className="text-muted-foreground">{provenanceBoundary(result.provenance)}</span>
      </div>
      <p className="text-muted-foreground">
        置信级别 {level === null ? result.confidence_level : confidenceLevelLabel(level)}
        {level !== null && `：${confidenceBoundary(level)}`}
      </p>
    </div>
  )
}

/** The form an Administrator registers an algorithm from: its manifest, and where its class is found. */
export function RegisterAlgorithmForm({ onRegistered }: { readonly onRegistered: () => void }): ReactElement {
  const client = useGatewayClient()
  const [pluginId, setPluginId] = useState("")
  const [version, setVersion] = useState("")
  const [entrypoint, setEntrypoint] = useState("")
  const [schemaText, setSchemaText] = useState('{"type": "object", "additionalProperties": false, "properties": {}}')
  const [lockHash, setLockHash] = useState("")
  const [failure, setFailure] = useState<Failure>(null)
  const [registering, setRegistering] = useState(false)

  const schema = useMemo((): { readonly ok: true; readonly value: Record<string, unknown> } | { readonly ok: false } => {
    try {
      const parsed: unknown = JSON.parse(schemaText)
      return typeof parsed === "object" && parsed !== null && !Array.isArray(parsed) ? { ok: true, value: parsed as Record<string, unknown> } : { ok: false }
    } catch {
      return { ok: false }
    }
  }, [schemaText])
  const lockIsValid = /^[0-9a-f]{64}$/.test(lockHash)
  const ready = pluginId.trim() !== "" && version.trim() !== "" && entrypoint.trim().includes(":") && schema.ok && lockIsValid && !registering

  const submit = (): void => {
    if (!schema.ok) {
      return
    }
    setRegistering(true)
    setFailure(null)
    const manifest: AlgorithmManifestJson = {
      plugin_id: pluginId.trim(),
      version: version.trim(),
      kind: "algorithm_benchmark",
      entrypoint: entrypoint.trim(),
      config_schema: schema.value,
      dependencies_lock_hash: lockHash,
    }
    registerAlgorithm(client, { manifest, entrypoint: entrypoint.trim() }).then(
      () => {
        setRegistering(false)
        onRegistered()
      },
      (error: unknown) => {
        setRegistering(false)
        setFailure(error)
      },
    )
  }

  return (
    <form
      className="grid gap-x-6 gap-y-4 lg:grid-cols-2"
      onSubmit={(event) => {
        event.preventDefault()
        submit()
      }}
    >
      <LabeledField label="插件 ID" hint="清单里的 plugin_id，也是这个算法在页面上的标识。">
        <Input value={pluginId} required onChange={(event) => setPluginId(event.target.value)} />
      </LabeledField>
      <LabeledField label="版本" hint="清单里的版本号，如 0.3.0。">
        <Input value={version} required onChange={(event) => setVersion(event.target.value)} />
      </LabeledField>
      <LabeledField label="入口（module:Class）" hint="算法类的位置，写成 module:Class；清单的 entrypoint 没有写时用它。">
        <Input value={entrypoint} required onChange={(event) => setEntrypoint(event.target.value)} />
      </LabeledField>
      <LabeledField label="依赖锁摘要" hint="依赖锁文件的 SHA-256，64 位十六进制。">
        <Input value={lockHash} status={lockHash === "" || lockIsValid ? undefined : "error"} required onChange={(event) => setLockHash(event.target.value)} />
      </LabeledField>
      <LabeledField
        label="参数 Schema（JSON）"
        hint="参数的 JSON Schema：页面对它的每个属性画一个控件，网关拒绝它没有命名的参数。"
        className="lg:col-span-2"
      >
        <TextArea
          lines={5}
          value={schemaText}
          aria-invalid={schema.ok ? undefined : true}
          className={schema.ok ? undefined : "border-destructive ring-destructive/20"}
          onChange={(event) => setSchemaText(event.target.value)}
        />
      </LabeledField>
      <div className="flex flex-col gap-3 lg:col-span-2">
        {failure !== null && <ErrorNotice error={failure} headline="网关拒绝了这次注册：" />}
        <div className="flex justify-end">
          <Button type="submit" disabled={!ready} loading={registering}>
            注册
          </Button>
        </div>
      </div>
    </form>
  )
}

/** The comparison of the algorithm engines, as a page of the Digital Twin. */
export function AlgorithmsPage(): ReactElement {
  const client = useGatewayClient()
  const { user, resolving } = useSession()
  // Until the gateway has said who is signed in, nothing is said about who may register.
  const roleKnown = !resolving
  const isAdmin = user?.is_admin === true

  const [attempt, setAttempt] = useState(0)
  const [algorithms, setAlgorithms] = useState<readonly AlgorithmSummaryJson[] | null>(null)
  const [listFailure, setListFailure] = useState<Failure>(null)
  const [assets, setAssets] = useState<readonly AssetSummaryJson[] | null>(null)
  const [assetsFailure, setAssetsFailure] = useState<Failure>(null)
  const [chosenId, setChosenId] = useState<string | null>(null)
  const [values, setValues] = useState<Readonly<Record<string, Readonly<Record<string, unknown>>>>>({})

  const [datasetName, setDatasetName] = useState("")
  const [withEngineRun, setWithEngineRun] = useState(false)
  const [engineRuns, setEngineRuns] = useState<readonly RunSummaryJson[] | null>(null)
  const [runsRead, setRunsRead] = useState(0)
  const [engineRunId, setEngineRunId] = useState("")
  // The refusal of the runs listing, for as long as the runs have not been read.
  const [runsFailure, setRunsFailure] = useState<Failure>(null)
  const [runsAttempt, setRunsAttempt] = useState(0)

  const [results, setResults] = useState<Results>({})
  const [models, setModels] = useState<Results>({})
  const [running, setRunning] = useState(false)
  const [runFailure, setRunFailure] = useState<Failure>(null)
  const [comparison, setComparison] = useState<readonly AlgorithmBenchmarkResultJson[] | null>(null)
  const [comparing, setComparing] = useState(false)
  const [compareFailure, setCompareFailure] = useState<Failure>(null)
  const [registered, setRegistered] = useState<string | null>(null)

  const reload = useCallback((): void => setAttempt((tries) => tries + 1), [])

  useEffect(() => {
    let current = true
    setListFailure(null)
    fetchAlgorithms(client).then(
      (answer) => {
        if (current) {
          setAlgorithms(answer.algorithms)
        }
      },
      (error: unknown) => {
        if (current) {
          setListFailure(error)
          setAlgorithms(null)
        }
      },
    )
    fetchAssets(client).then(
      (answer) => {
        if (current) {
          setAssets(answer)
          setAssetsFailure(null)
        }
      },
      (error: unknown) => {
        if (current) {
          setAssetsFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, attempt])

  // A run of the containerized engine is found among the newest runs by reading each one's manifest:
  // the listing alone does not say which engine made a run.
  useEffect(() => {
    if (!withEngineRun || engineRuns !== null) {
      return
    }
    let current = true
    setRunsFailure(null)
    // One chain with one way of being refused: a listing the gateway will not give is told of
    // here, and never left for the browser to report.
    fetchRuns(client, RUNS_READ_FOR_ENGINE)
      .then((runs) =>
        Promise.all(runs.map((run) => fetchRunBackend(client, run.run_id))).then((backends) => ({
          read: runs.length,
          found: runs.filter((_run, index) => backends[index] === "ns3_5g_lena"),
        })),
      )
      .then(
        ({ read, found }) => {
          if (!current) {
            return
          }
          setRunsRead(read)
          setEngineRuns(found)
          setEngineRunId(found[0]?.run_id ?? "")
        },
        (error: unknown) => {
          if (current) {
            setRunsFailure(error)
          }
        },
      )
    return () => {
      current = false
    }
  }, [client, withEngineRun, engineRuns, runsAttempt])

  const controlsOf = useMemo(
    () => Object.fromEntries((algorithms ?? []).map((algorithm) => [algorithm.algorithm_id, paramControlsOf(algorithm.param_schema)])),
    [algorithms],
  )
  const active = algorithms?.find((algorithm) => algorithm.algorithm_id === chosenId) ?? algorithms?.[0] ?? null
  const activeId = active?.algorithm_id ?? null
  const activeControls: readonly ParamControl[] = activeId === null ? [] : (controlsOf[activeId] ?? [])
  const activeValues = activeId === null ? {} : (values[activeId] ?? defaultValuesOf(activeControls))
  const activeResult = activeId === null ? undefined : results[activeId]
  const activeModel = activeId === null ? undefined : models[activeId]

  const archiveCurves = useMemo(() => (assets ?? []).filter((asset) => asset.kind === "archive_curve"), [assets])
  const dataset = archiveCurves.find((asset) => assetDatasetName(asset) === datasetName) ?? null
  const source = { dataset, runId: withEngineRun ? engineRunId || null : null }

  const setValue = (name: string, value: unknown): void => {
    if (activeId === null) {
      return
    }
    setValues((current) => ({
      ...current,
      [activeId]: { ...defaultValuesOf(activeControls), ...current[activeId], [name]: value },
    }))
  }

  const run = (): void => {
    if (activeId === null || running) {
      return
    }
    const params = activeValues
    setRunning(true)
    setRunFailure(null)
    const compareWithEngine = withEngineRun && engineRunId !== ""
    const onModel = runAlgorithm(client, { algorithm_id: activeId, input: benchmarkInputOf({ dataset, runId: null }), params })
    const onEngine = compareWithEngine
      ? runAlgorithm(client, { algorithm_id: activeId, input: benchmarkInputOf({ dataset, runId: engineRunId }), params })
      : null
    onModel.then(
      (modelled) => {
        const settled = (answer: AlgorithmBenchmarkResultJson): void => {
          setResults((current) => ({ ...current, [activeId]: answer }))
          setModels((current) => {
            const others = Object.fromEntries(Object.entries(current).filter(([key]) => key !== activeId))
            return compareWithEngine ? { ...others, [activeId]: modelled } : others
          })
          setRunning(false)
        }
        if (onEngine === null) {
          settled(modelled)
          return
        }
        onEngine.then(settled, (error: unknown) => {
          setRunFailure(error)
          setRunning(false)
        })
      },
      (error: unknown) => {
        setRunFailure(error)
        setRunning(false)
      },
    )
  }

  const compare = (): void => {
    if (algorithms === null || algorithms.length === 0 || comparing) {
      return
    }
    setComparing(true)
    setCompareFailure(null)
    compareAlgorithms(client, {
      algorithm_ids: algorithms.map((algorithm) => algorithm.algorithm_id),
      input: benchmarkInputOf(source),
      // The algorithms share no parameter: each is run with its own defaults.
      params: {},
    }).then(
      (answer) => {
        setComparison(answer.results)
        setComparing(false)
      },
      (error: unknown) => {
        setCompareFailure(error)
        setComparing(false)
      },
    )
  }

  const canRun = activeId !== null && !running && !(withEngineRun && (engineRuns === null || engineRunId === ""))

  return (
    <div className="flex min-w-0 flex-col gap-6">
      {listFailure !== null && <ErrorNotice error={listFailure} headline="无法读取算法列表：" onRetry={reload} />}
      {algorithms === null && listFailure === null && <LoadingNotice label="正在读取平台已注册的算法…" />}
      {algorithms !== null && algorithms.length === 0 && (
        <EmptyState title="平台还没有登记任何算法。" hint="注册一个算法基准插件后，它会出现在这里。" />
      )}
      {algorithms !== null && algorithms.length > 0 && active !== null && (
        <>
          <Panel label="算法" description="平台登记的每一个算法都在这里；新注册的算法无需改动控制台就会出现在其中。" flush>
            <div role="tablist" aria-label="算法" className="flex flex-wrap gap-1 px-3 pt-3">
              {algorithms.map((algorithm, index) => {
                const selected = algorithm.algorithm_id === activeId
                return (
                  <button
                    key={algorithm.algorithm_id}
                    type="button"
                    role="tab"
                    id={`algorithm-tab-${index}`}
                    aria-selected={selected}
                    aria-controls="algorithm-panel"
                    className={`cursor-pointer rounded-md px-3 py-1.5 text-sm leading-5 transition-colors ${
                      selected ? "bg-link-soft font-medium text-link" : "text-muted-foreground hover:bg-accent hover:text-accent-foreground"
                    }`}
                    onClick={() => {
                      setChosenId(algorithm.algorithm_id)
                      setRunFailure(null)
                    }}
                  >
                    {algorithm.name}
                  </button>
                )
              })}
            </div>
            <p className="px-5 pt-2 pb-4 text-xs leading-5 text-muted-foreground">
              插件 <span className="font-mono">{active.plugin_id}</span> · 版本 {active.plugin_version}
            </p>
          </Panel>

          <div id="algorithm-panel" role="tabpanel" aria-labelledby={`algorithm-tab-${algorithms.indexOf(active)}`} className="flex min-w-0 flex-col gap-6">
            {registered !== null && <SuccessNotice>已注册 {registered}。它已在算法列表中，无需改动控制台。</SuccessNotice>}
            <Panel
              label="参数与运行"
              description="每个控件对应算法自己声明的一个参数；运行后由网关的算法注册表执行，并报告每一步的真实耗时。"
              extra={
                <>
                  <Button loading={running} disabled={!canRun} onClick={run}>
                    运行
                  </Button>
                </>
              }
            >
              {assetsFailure !== null && <ErrorNotice error={assetsFailure} headline="无法读取归档曲线资产：" />}
              {activeControls.length === 0 ? (
                <p className="text-sm leading-6 text-muted-foreground">这个算法没有可调的参数。</p>
              ) : (
                <ParamControls controls={activeControls} values={activeValues} onChange={setValue} disabled={running} />
              )}
              <div className="grid gap-x-6 gap-y-4 lg:grid-cols-2">
                <LabeledField label="归档曲线数据集" hint="一条历史 ns-3 或实测的归档曲线；算法把它与自己的输出对照。">
                  <SelectBox value={datasetName} disabled={running} onChange={(event) => setDatasetName(event.target.value)}>
                    <option value="">不对照归档曲线</option>
                    {archiveCurves.map((asset) => (
                      <option key={assetDatasetName(asset)} value={assetDatasetName(asset)}>
                        {assetDatasetName(asset)}
                      </option>
                    ))}
                  </SelectBox>
                </LabeledField>
                <div className="flex flex-col gap-2">
                  <CheckField label="对照 ns-3 + 5G-LENA 运行" checked={withEngineRun} disabled={running} onChange={setWithEngineRun} />
                  {withEngineRun &&
                    (engineRuns === null ? (
                      runsFailure !== null ? (
                        <ErrorNotice error={runsFailure} headline="无法读取运行列表：" onRetry={() => setRunsAttempt((tries) => tries + 1)} />
                      ) : (
                        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
                          <Spinner />
                          正在读取最近的运行，找出由 ns-3 + 5G-LENA 引擎作出的…
                        </p>
                      )
                    ) : engineRuns.length === 0 ? (
                      <p role="status" className="text-sm leading-6 text-muted-foreground">
                        最近的 {runsRead} 次运行中没有由 ns-3 + 5G-LENA 引擎作出的运行，所以不作这项对照；它也不会用 Python
                        引擎的结果代替。
                      </p>
                    ) : (
                      <LabeledField label="5G-LENA 运行" hint={`在最近的 ${runsRead} 次运行里找到 ${engineRuns.length} 次由该引擎作出的运行。`}>
                        <SelectBox value={engineRunId} disabled={running} onChange={(event) => setEngineRunId(event.target.value)}>
                          {engineRuns.map((run) => (
                            <option key={run.run_id} value={run.run_id}>
                              {`${run.run_id} · ${run.scenario_id}`}
                            </option>
                          ))}
                        </SelectBox>
                      </LabeledField>
                    ))}
                </div>
              </div>
              {runFailure !== null && <ErrorNotice error={runFailure} headline="无法运行这个算法：" />}
            </Panel>

            {activeResult !== undefined && (
              <>
                <section aria-label="结果来源" className="flex flex-col gap-3">
                  <ResultProvenance result={activeResult} />
                  {withEngineRun && activeResult.provenance !== "ns3_5g_lena" && (
                    <p className="text-sm leading-6 text-muted-foreground">
                      这个算法不读取运行的数据：指定一次 ns-3 + 5G-LENA 运行没有改变它的结果，来源仍如上所述。
                    </p>
                  )}
                </section>
                <section aria-label="核心指标" className="flex flex-col gap-2">
                  <ul className="grid grid-cols-2 gap-3 md:grid-cols-4">
                    {headlineMetricsOf(activeResult, active.metric_names).map(([name, metric]) => (
                      <MetricCard key={name} name={name} metric={metric} />
                    ))}
                  </ul>
                  <p className="text-xs leading-5 text-muted-foreground">算法给出的前四个指标；每张卡片下方写明这个数是本机测得还是脚本估算。</p>
                </section>
                <Panel label="执行流水线" description="算法自己的四个步骤，按执行顺序：每一步的名称、耗时与输入输出摘要都是插件报告的。">
                  <ol className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
                    {activeResult.pipeline.map((step) => (
                      <PipelineStep key={step.step_id} step={step} />
                    ))}
                  </ol>
                  <p className="text-xs leading-5 text-muted-foreground">算法总耗时 {formatMeasure(activeResult.elapsed_ms)} ms，在本机测得。</p>
                </Panel>
                <Panel label="曲线" description="每个量各画一张图，量表相同才叠放在同一张上；图例写明每条线的数据来自哪里。">
                  <div className="grid min-w-0 gap-6 xl:grid-cols-2">
                    {resultCurvesOf(activeResult, activeModel ?? null).map((curve) => (
                      <CurveChart key={curve.name} name={curve.name} unit={curve.unit} lines={curve.lines} />
                    ))}
                  </div>
                </Panel>
              </>
            )}
            {activeResult === undefined && !running && (
              <EmptyState title={`尚未运行 ${active.name}。`} hint="调整参数后点击“运行”；结果会显示四个步骤的真实耗时、核心指标与曲线。" />
            )}
            {running && <LoadingNotice label="正在运行这个算法…" />}

            <Panel
              label="算法对比"
              description="通过网关的对比接口，把每个算法在同一输入上的结果并排放置。各算法的参数互不相同，所以都用自己的默认值。"
              flush={false}
              extra={
                <Button variant="outline" loading={comparing} disabled={running} onClick={compare}>
                  对比全部算法
                </Button>
              }
            >
              {compareFailure !== null && <ErrorNotice error={compareFailure} headline="无法对比这些算法：" />}
              {comparison === null && compareFailure === null && !comparing ? (
                <p className="text-sm leading-6 text-muted-foreground">点击“对比全部算法”后，这里列出每个算法的各项指标及其来源。</p>
              ) : (
                comparison !== null && <ComparisonTable results={comparison} names={algorithms} />
              )}
            </Panel>
          </div>

          {roleKnown &&
            (isAdmin ? (
            <Panel
              label="注册自定义算法插件"
              description="注册一个新的算法基准插件：注册会把代码载入网关的进程，所以只有管理员可以这样做。注册后它会立即出现在算法列表中。"
            >
              <RegisterAlgorithmForm
                onRegistered={() => {
                  setRegistered("新的算法插件")
                  reload()
                }}
              />
            </Panel>
          ) : (
            <p className="text-sm leading-6 text-muted-foreground">注册自定义算法插件仅管理员可用：注册会把代码载入网关的进程。</p>
            ))}
        </>
      )}
    </div>
  )
}

/** Every algorithm's result on one input: a row for each, a column for each quantity. */
function ComparisonTable({ results, names }: { readonly results: readonly AlgorithmBenchmarkResultJson[]; readonly names: readonly AlgorithmSummaryJson[] }): ReactElement {
  const quantities = [...new Set(results.flatMap((result) => Object.keys(result.metrics)))]
  const nameOf = (algorithmId: string): string => names.find((algorithm) => algorithm.algorithm_id === algorithmId)?.name ?? algorithmId
  return (
    <DataTable
      caption="算法对比表"
      columns={[{ label: "算法", className: "min-w-48" }, ...quantities.map((quantity) => ({ label: quantity, className: "cell-number min-w-28" }))]}
      tableClassName="text-xs"
    >
      {results.map((result) => (
        <tr key={result.algorithm_id}>
          <td>
            <p className="text-sm leading-5 text-foreground">{nameOf(result.algorithm_id)}</p>
            <p className="mt-1 text-xs leading-5 text-muted-foreground">
              {provenanceLabel(result.provenance)} · {result.algorithm_version}
            </p>
          </td>
          {quantities.map((quantity) => {
            const metric = result.metrics[quantity]
            return (
              <td key={quantity} className="cell-number" title={metric === undefined ? undefined : originLabel(metric.origin)}>
                {metric === undefined ? "—" : formatWithUnit(metric.value, metric.unit)}
              </td>
            )
          })}
        </tr>
      ))}
    </DataTable>
  )
}
