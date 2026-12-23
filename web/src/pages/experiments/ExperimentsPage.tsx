/**
 * The 试验 page: the signed-in user's experiments, newest first, one row per
 * experiment with its status, its run counts, when it was created and finished,
 * and a link to the experiment's own page (its comparison table and line chart
 * live there). Older pages load behind the first one through the listing's
 * cursor, and the page asks the gateway again every couple of seconds while an
 * experiment is still running (design summary 8.4).
 *
 * Submitting an experiment has the design's two ways beside the list (design
 * summary 3.4): an experiment document, uploaded or edited as YAML/JSON text,
 * submitted as one experiment job; or a scenario provided as a document, with a
 * form of the sweep — each swept parameter's dotted path into the scenario and
 * its values, and the seeds — out of which the page builds the ExperimentSpec,
 * shows it as the document that will be submitted, has the gateway validate the
 * scenario first, and submits it. A refusal shows its reason; a success takes
 * the user to the experiment's page.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement } from "react"
import { Link, useNavigate } from "react-router-dom"
import { dump, load } from "js-yaml"
import { EmptyNotice, ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { formatUtcTime } from "../../results/metrics"
import { useGatewayClient } from "../../session/SessionContext"
import { readTextFile } from "../scenarios/controls"
import { parseScenarioDocument, toPlainObject } from "../scenarios/model"
import { experimentPagePath } from "../jobs/jobsApi"
import { useIntervalRefresh } from "../jobs/useIntervalRefresh"
import type { ExperimentSummaryJson } from "./experimentsApi"
import {
  buildExperimentSpec,
  experimentStatusLabel,
  fetchExperimentsPage,
  submitExperimentJob,
  validateScenario,
} from "./experimentsApi"
import "./experiments.css"

/** How many experiments one page of the listing holds. */
export const EXPERIMENTS_PAGE_SIZE = 50

/** How often the page asks again while an experiment is still running. */
export const EXPERIMENTS_REFRESH_INTERVAL_MS = 2000

/** Folds one fresh first page into the loaded list: updates in place, new rows on top. */
function mergeExperiments(fresh: ExperimentSummaryJson[], previous: ExperimentSummaryJson[]): ExperimentSummaryJson[] {
  const freshIds = new Set(fresh.map((experiment) => experiment.experiment_id))
  return [...fresh, ...previous.filter((experiment) => !freshIds.has(experiment.experiment_id))]
}

/** The 试验 page. */
export function ExperimentsPage(): ReactElement {
  const client = useGatewayClient()
  const [experiments, setExperiments] = useState<ExperimentSummaryJson[] | null>(null)
  const [hasMore, setHasMore] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState<unknown>(null)

  const load = useCallback(async (): Promise<void> => {
    try {
      const page = await fetchExperimentsPage(client, { limit: EXPERIMENTS_PAGE_SIZE })
      setExperiments(page)
      setHasMore(page.length >= EXPERIMENTS_PAGE_SIZE)
      setError(null)
    } catch (caught) {
      setError(caught)
    }
  }, [client])

  useEffect(() => {
    void load()
  }, [load])

  const refresh = useCallback(async (): Promise<void> => {
    try {
      const page = await fetchExperimentsPage(client, { limit: EXPERIMENTS_PAGE_SIZE })
      // A poll that fails (a dead network, say) leaves the list as it is; the
      // session notices an unreachable gateway for the whole console anyway.
      setExperiments((previous) => mergeExperiments(page, previous ?? []))
    } catch {
      // nothing to do: the next tick asks again
    }
  }, [client])

  const watching = experiments?.some((experiment) => experiment.status === "running") ?? false
  useIntervalRefresh(() => void refresh(), watching ? EXPERIMENTS_REFRESH_INTERVAL_MS : null)

  async function loadMore(): Promise<void> {
    const lastId = experiments === null ? null : (experiments[experiments.length - 1]?.experiment_id ?? null)
    if (lastId === null || loadingMore) {
      return
    }
    setLoadingMore(true)
    try {
      const page = await fetchExperimentsPage(client, { limit: EXPERIMENTS_PAGE_SIZE, before: lastId })
      setExperiments((previous) => [...(previous ?? []), ...page])
      setHasMore(page.length >= EXPERIMENTS_PAGE_SIZE)
    } catch (caught) {
      setError(caught)
    } finally {
      setLoadingMore(false)
    }
  }

  return (
    <section className="experiments-page">
      <h1>试验</h1>
      {error !== null && <ErrorNotice error={error} onRetry={() => void load()} />}
      {experiments === null && error === null && <LoadingNotice label="正在加载试验…" />}
      {experiments !== null && experiments.length === 0 && (
        <EmptyNotice title="还没有试验" hint="提交一个试验后，它会出现在这里。" />
      )}
      {experiments !== null && experiments.length > 0 && (
        <table className="data-table experiments-table">
          <caption>试验</caption>
          <thead>
            <tr>
              <th scope="col">编号</th>
              <th scope="col">状态</th>
              <th scope="col">运行数</th>
              <th scope="col">成功数</th>
              <th scope="col">创建时间</th>
              <th scope="col">结束时间</th>
              <th scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            {experiments.map((experiment) => (
              <ExperimentRow key={experiment.experiment_id} experiment={experiment} />
            ))}
          </tbody>
        </table>
      )}
      {hasMore && (
        <button type="button" onClick={() => void loadMore()} disabled={loadingMore}>
          {loadingMore ? "正在加载…" : "加载更多"}
        </button>
      )}

      <ExperimentDocumentCard />
      <ScenarioSweepCard />
    </section>
  )
}

/** One row of the listing: the experiment as the user scans it. */
function ExperimentRow({ experiment }: { experiment: ExperimentSummaryJson }): ReactElement {
  return (
    <tr>
      <td>{experiment.experiment_id}</td>
      <td>{experimentStatusLabel(experiment.status)}</td>
      <td>{experiment.run_count}</td>
      <td>{experiment.succeeded_run_count}</td>
      <td>{formatUtcTime(experiment.created_at)}</td>
      <td>{experiment.finished_at === null ? "—" : formatUtcTime(experiment.finished_at)}</td>
      <td>
        <Link to={experimentPagePath(experiment.experiment_id)} aria-label={`查看试验 ${experiment.experiment_id} 详情`}>
          详情
        </Link>
      </td>
    </tr>
  )
}

// -- way 1: an experiment document, uploaded or edited ---------------------------

/** Reads the document text the way a spec file is written: YAML covers JSON. */
function parseExperimentDocument(text: string): { ok: true; document: Record<string, unknown> } | { ok: false; error: string } {
  let parsed: unknown
  try {
    parsed = load(text)
  } catch (error) {
    return { ok: false, error: `无法解析试验文档：${error instanceof Error ? error.message : String(error)}` }
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return { ok: false, error: "试验文档的顶层必须是一个键值映射（mapping），而不是列表或标量。" }
  }
  return { ok: true, document: parsed as Record<string, unknown> }
}

/** The card that submits an uploaded or edited experiment document. */
function ExperimentDocumentCard(): ReactElement {
  const client = useGatewayClient()
  const navigate = useNavigate()
  const [documentText, setDocumentText] = useState("")
  const [parseError, setParseError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<unknown>(null)

  async function chooseFile(file: File): Promise<void> {
    try {
      const text = await readTextFile(file)
      setDocumentText(text)
      setParseError(null)
    } catch {
      setParseError("文件读不出来，请换一个文件试试。")
    }
  }

  async function submit(): Promise<void> {
    const parsed = parseExperimentDocument(documentText)
    if (!parsed.ok) {
      setParseError(parsed.error)
      return
    }
    setParseError(null)
    setSubmitting(true)
    setSubmitError(null)
    try {
      const job = await submitExperimentJob(client, parsed.document)
      const experimentId =
        typeof parsed.document["experiment_id"] === "string" && parsed.document["experiment_id"] !== ""
          ? parsed.document["experiment_id"]
          : job.target_ref_id
      if (experimentId !== "") {
        navigate(experimentPagePath(experimentId))
      }
    } catch (caught) {
      setSubmitError(caught)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <section aria-label="提交试验文档" className="form-card">
      <h2>提交试验文档</h2>
      <p className="form-card-hint">上传或编辑一份试验规格文档（YAML 或 JSON），提交后按它扫描运行。</p>
      <label className="form-field">
        <span>选择试验规格文件（YAML 或 JSON）</span>
        <input
          type="file"
          accept=".yaml,.yml,.json,application/yaml,application/json,text/plain"
          onChange={(event) => {
            const file = event.target.files?.[0]
            if (file !== undefined) {
              void chooseFile(file)
            }
          }}
        />
      </label>
      <label className="form-field">
        <span>试验规格文档（YAML 或 JSON）</span>
        <textarea
          rows={8}
          value={documentText}
          onChange={(event) => {
            setDocumentText(event.target.value)
            setParseError(null)
          }}
        />
      </label>
      {parseError !== null && <p className="form-error">{parseError}</p>}
      {submitError !== null && <ErrorNotice error={submitError} headline="试验没有被提交：" onRetry={() => void submit()} />}
      <button type="button" onClick={() => void submit()} disabled={submitting}>
        {submitting ? "正在提交…" : "提交试验文档"}
      </button>
    </section>
  )
}

// -- way 2: a scenario and the sweep form -----------------------------------------

interface ParamRowDraft {
  readonly id: number
  path: string
  valuesText: string
}

/** The card that builds an ExperimentSpec out of a scenario and the sweep form. */
function ScenarioSweepCard(): ReactElement {
  const client = useGatewayClient()
  const navigate = useNavigate()
  const [scenarioText, setScenarioText] = useState("")
  const [scenarioError, setScenarioError] = useState<string | null>(null)
  const [experimentId, setExperimentId] = useState("")
  const nextParamRowId = useRef(2)
  const [params, setParams] = useState<ParamRowDraft[]>([{ id: 1, path: "", valuesText: "" }])
  const [seedsText, setSeedsText] = useState("42")
  const [maxCpuWorkers, setMaxCpuWorkers] = useState(4)
  const [gpuWorkerSlots, setGpuWorkerSlots] = useState(1)
  const [formError, setFormError] = useState<string | null>(null)
  const [validationMessage, setValidationMessage] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<unknown>(null)

  // The scenario as one plain specification object, or null when none parsed yet.
  const scenario = useMemo<{ scenario: Record<string, unknown> | null; error: string | null }>(() => {
    if (scenarioText.trim() === "") {
      return { scenario: null, error: null }
    }
    const parsed = parseScenarioDocument(scenarioText)
    return parsed.ok ? { scenario: toPlainObject(parsed.document), error: null } : { scenario: null, error: parsed.error }
  }, [scenarioText])

  const built = useMemo<SpecBuild>(() => {
    if (scenario.scenario === null) {
      return { ok: false, error: "请先在上方提供一份场景文档（上传或编辑）。" }
    }
    return buildExperimentSpec({
      experimentId,
      scenario: scenario.scenario,
      params,
      seedsText,
      maxCpuWorkers,
      gpuWorkerSlots,
    })
  }, [scenario, experimentId, params, seedsText, maxCpuWorkers, gpuWorkerSlots])

  async function chooseFile(file: File): Promise<void> {
    try {
      const text = await readTextFile(file)
      setScenarioText(text)
      setScenarioError(null)
    } catch {
      setScenarioError("文件读不出来，请换一个文件试试。")
    }
  }

  async function submit(): Promise<void> {
    setFormError(null)
    setValidationMessage(null)
    setSubmitError(null)
    if (scenario.error !== null) {
      setScenarioError(scenario.error)
      return
    }
    if (!built.ok) {
      setFormError(built.error)
      return
    }
    setSubmitting(true)
    try {
      // The scenario is validated first: a scenario the platform cannot build
      // is reported here, with the gateway's own reason, before a job exists.
      const validation = await validateScenario(client, built.spec.scenario)
      if (!validation.valid) {
        setValidationMessage(validation.error?.message ?? "场景没有通过网关的校验。")
        return
      }
      await submitExperimentJob(client, built.spec as unknown as Record<string, unknown>)
      navigate(experimentPagePath(built.spec.experiment_id))
    } catch (caught) {
      setSubmitError(caught)
    } finally {
      setSubmitting(false)
    }
  }

  function setParam(id: number, patch: Partial<Omit<ParamRowDraft, "id">>): void {
    setParams((rows) => rows.map((row) => (row.id === id ? { ...row, ...patch } : row)))
  }

  return (
    <section aria-label="按场景填写扫描参数" className="form-card">
      <h2>按场景填写扫描参数</h2>
      <p className="form-card-hint">
        提供一份场景文档，再填写要扫描的参数、各个取值和种子列表；页面生成试验规格并先请网关校验场景，然后提交。
      </p>
      <label className="form-field">
        <span>选择场景文档文件（YAML 或 JSON）</span>
        <input
          type="file"
          accept=".yaml,.yml,.json,application/yaml,application/json,text/plain"
          onChange={(event) => {
            const file = event.target.files?.[0]
            if (file !== undefined) {
              void chooseFile(file)
            }
          }}
        />
      </label>
      <label className="form-field">
        <span>场景文档（YAML 或 JSON）</span>
        <textarea
          rows={8}
          value={scenarioText}
          onChange={(event) => {
            setScenarioText(event.target.value)
            setScenarioError(null)
          }}
        />
      </label>
      {scenario.error !== null && <p className="form-error">{scenario.error}</p>}
      {scenarioError !== null && <p className="form-error">{scenarioError}</p>}

      <label className="form-field">
        <span>试验编号</span>
        <input type="text" value={experimentId} onChange={(event) => setExperimentId(event.target.value)} />
      </label>

      <fieldset className="sweep-params">
        <legend>扫描参数</legend>
        {params.map((row, index) => (
          <div key={row.id} className="sweep-param-row">
            <label className="form-field">
              <span>{`扫描参数 ${index + 1}：路径`}</span>
              <input
                type="text"
                value={row.path}
                placeholder="environment.propagation.params.exponent"
                onChange={(event) => setParam(row.id, { path: event.target.value })}
              />
            </label>
            <label className="form-field">
              <span>{`扫描参数 ${index + 1}：取值`}</span>
              <input
                type="text"
                value={row.valuesText}
                onChange={(event) => setParam(row.id, { valuesText: event.target.value })}
              />
            </label>
            {params.length > 1 && (
              <button
                type="button"
                aria-label={`删除第 ${index + 1} 个扫描参数`}
                onClick={() => setParams((rows) => rows.filter((candidate) => candidate.id !== row.id))}
              >
                删除
              </button>
            )}
          </div>
        ))}
        <button
          type="button"
          onClick={() => setParams((rows) => [...rows, { id: nextParamRowId.current++, path: "", valuesText: "" }])}
        >
          添加扫描参数
        </button>
      </fieldset>

      <label className="form-field">
        <span>种子列表（用逗号分隔）</span>
        <input type="text" value={seedsText} onChange={(event) => setSeedsText(event.target.value)} />
      </label>
      <label className="form-field">
        <span>CPU 工作进程上限</span>
        <input
          type="number"
          min={1}
          step={1}
          value={maxCpuWorkers}
          onChange={(event) => {
            const parsed = Number(event.target.value)
            if (Number.isFinite(parsed)) {
              setMaxCpuWorkers(parsed)
            }
          }}
        />
      </label>
      <label className="form-field">
        <span>GPU 推理槽位</span>
        <input
          type="number"
          min={1}
          step={1}
          value={gpuWorkerSlots}
          onChange={(event) => {
            const parsed = Number(event.target.value)
            if (Number.isFinite(parsed)) {
              setGpuWorkerSlots(parsed)
            }
          }}
        />
      </label>

      {/* The document that will be submitted, recomputed as the form changes;
          what the form is still missing is reported when the user submits. */}
      <h3>提交的试验规格</h3>
      {built.ok ? (
        <pre aria-label="提交的试验规格" className="spec-preview">
          {dump(built.spec, { lineWidth: 200, noRefs: true })}
        </pre>
      ) : (
        <p className="form-card-hint">填写完场景和扫描参数后，这里会显示将要提交的试验规格。</p>
      )}

      {formError !== null && <p className="form-error">{formError}</p>}
      {validationMessage !== null && (
        <section className="request-error">
          <p role="status">场景没有通过网关的校验，什么都没有提交。</p>
          <p className="error-detail">网关返回：{validationMessage}</p>
        </section>
      )}
      {submitError !== null && <ErrorNotice error={submitError} headline="试验没有被提交：" onRetry={() => void submit()} />}
      <button type="button" onClick={() => void submit()} disabled={submitting}>
        {submitting ? "正在提交…" : "提交试验"}
      </button>
    </section>
  )
}

/** What building the spec out of the form answers. */
type SpecBuild = ReturnType<typeof buildExperimentSpec>
