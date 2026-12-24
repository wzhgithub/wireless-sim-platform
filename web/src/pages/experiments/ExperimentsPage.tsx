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
 *
 * The page is built from the console's shared parts: a header, a table of the
 * records, two named panels for the two ways of submitting, and the fields and
 * buttons the console draws everywhere.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement } from "react"
import { useNavigate } from "react-router-dom"
import { Input } from "antd"
import { dump, load } from "js-yaml"
import { Button, DataTable, FileField, LabeledField, NoticeFrame, PageHeader, Panel, StatusTag, TextLink } from "../../ui/kit"
import { EmptyNotice, ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { formatUtcTime } from "../../results/metrics"
import { useGatewayClient } from "../../session/SessionContext"
import { NumberField, readTextFile, SubCard, TextField } from "../scenarios/controls"
import { parseScenarioDocument, toPlainObject } from "../scenarios/model"
import { experimentPagePath } from "../jobs/jobsApi"
import { useIntervalRefresh } from "../jobs/useIntervalRefresh"
import type { ExperimentSummaryJson } from "./experimentsApi"
import {
  buildExperimentSpec,
  experimentStatusLabel,
  fetchExperimentsPage,
  submitExperimentJob,
  TONE_OF_EXPERIMENT_STATUS,
  validateScenario,
} from "./experimentsApi"
import "./experiments.css"

/** How many experiments one page of the listing holds. */
export const EXPERIMENTS_PAGE_SIZE = 50

/** How often the page asks again while an experiment is still running. */
export const EXPERIMENTS_REFRESH_INTERVAL_MS = 2000

/** The listing's columns, in the order the rows give their cells. */
const EXPERIMENT_COLUMNS: readonly string[] = [
  "编号",
  "状态",
  "运行数",
  "成功数",
  "创建时间",
  "结束时间",
  "操作",
]

/** Which documents the file fields of the two submissions read. */
const DOCUMENT_ACCEPT = ".yaml,.yml,.json,application/yaml,application/json,text/plain"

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
      <PageHeader
        title="试验"
        description="您发起的每一次试验，最新的在前；有试验在运行时，列表会自己刷新。"
      />
      {error !== null && <ErrorNotice error={error} onRetry={() => void load()} />}
      {experiments === null && error === null && <LoadingNotice label="正在加载试验…" />}
      {experiments !== null && experiments.length === 0 && (
        <EmptyNotice title="还没有试验" hint="提交一个试验后，它会出现在这里。" />
      )}
      {experiments !== null && experiments.length > 0 && (
        <DataTable caption="试验" columns={EXPERIMENT_COLUMNS}>
          {experiments.map((experiment) => (
            <ExperimentRow key={experiment.experiment_id} experiment={experiment} />
          ))}
        </DataTable>
      )}
      {hasMore && (
        <div className="page-actions">
          <Button onClick={() => void loadMore()} disabled={loadingMore}>
            {loadingMore ? "正在加载…" : "加载更多"}
          </Button>
        </div>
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
      <td>
        <StatusTag tone={TONE_OF_EXPERIMENT_STATUS[experiment.status] ?? "neutral"}>
          {experimentStatusLabel(experiment.status)}
        </StatusTag>
      </td>
      <td>{experiment.run_count}</td>
      <td>{experiment.succeeded_run_count}</td>
      <td>{formatUtcTime(experiment.created_at)}</td>
      <td>{experiment.finished_at === null ? "—" : formatUtcTime(experiment.finished_at)}</td>
      <td>
        <TextLink to={experimentPagePath(experiment.experiment_id)} aria-label={`查看试验 ${experiment.experiment_id} 详情`}>
          详情
        </TextLink>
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

/** The panel that submits an uploaded or edited experiment document. */
function ExperimentDocumentCard(): ReactElement {
  const client = useGatewayClient()
  const navigate = useNavigate()
  const [documentText, setDocumentText] = useState("")
  const [parseError, setParseError] = useState<string | null>(null)
  const [chosenFileName, setChosenFileName] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<unknown>(null)
  // Counts the picks the field has handed over, so a slow read that lands
  // after a newer one writes nothing of the older pick into the form.
  const readSequence = useRef(0)

  async function chooseFile(file: File): Promise<void> {
    const pick = ++readSequence.current
    try {
      const text = await readTextFile(file)
      if (pick !== readSequence.current) {
        return
      }
      setDocumentText(text)
      setParseError(null)
    } catch {
      if (pick !== readSequence.current) {
        return
      }
      setChosenFileName(null)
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
    <Panel label="提交试验文档" className="submit-panel">
      <div className="form-stack">
        <p className="panel-hint">上传或编辑一份试验规格文档（YAML 或 JSON），提交后按它扫描运行。</p>
        <FileField
          label="选择试验规格文件（YAML 或 JSON）"
          accept={DOCUMENT_ACCEPT}
          fileName={chosenFileName}
          onFile={(file) => {
            setChosenFileName(file.name)
            void chooseFile(file)
          }}
        />
        <LabeledField label="试验规格文档（YAML 或 JSON）">
          <Input.TextArea
            rows={8}
            value={documentText}
            onChange={(event) => {
              setDocumentText(event.target.value)
              setParseError(null)
            }}
          />
        </LabeledField>
        {parseError !== null && <p className="form-error">{parseError}</p>}
        {submitError !== null && <ErrorNotice error={submitError} headline="试验没有被提交：" onRetry={() => void submit()} />}
        <div className="form-actions">
          <Button type="primary" onClick={() => void submit()} disabled={submitting}>
            {submitting ? "正在提交…" : "提交试验文档"}
          </Button>
        </div>
      </div>
    </Panel>
  )
}

// -- way 2: a scenario and the sweep form -----------------------------------------

interface ParamRowDraft {
  readonly id: number
  path: string
  valuesText: string
}

/** The panel that builds an ExperimentSpec out of a scenario and the sweep form. */
function ScenarioSweepCard(): ReactElement {
  const client = useGatewayClient()
  const navigate = useNavigate()
  const [scenarioText, setScenarioText] = useState("")
  const [scenarioError, setScenarioError] = useState<string | null>(null)
  const [chosenFileName, setChosenFileName] = useState<string | null>(null)
  const [experimentId, setExperimentId] = useState("")
  const nextParamRowId = useRef(2)
  const [params, setParams] = useState<ParamRowDraft[]>([{ id: 1, path: "", valuesText: "" }])
  const [seedsText, setSeedsText] = useState("42")
  const [maxCpuWorkers, setMaxCpuWorkers] = useState(4)
  const [gpuWorkerSlots, setGpuWorkerSlots] = useState(1)
  // Whether the two number drafts settle to a value the form can send; an
  // unsettled draft commits nothing, so the page refuses to send instead of
  // sending the number the field last committed.
  const [cpuDraftSettled, setCpuDraftSettled] = useState(true)
  const [gpuDraftSettled, setGpuDraftSettled] = useState(true)
  const [formError, setFormError] = useState<string | null>(null)
  const [validationMessage, setValidationMessage] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<unknown>(null)
  // Counts the picks the field has handed over, so a slow read that lands
  // after a newer one writes nothing of the older pick into the form.
  const readSequence = useRef(0)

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
    const pick = ++readSequence.current
    try {
      const text = await readTextFile(file)
      if (pick !== readSequence.current) {
        return
      }
      setScenarioText(text)
      setScenarioError(null)
    } catch {
      if (pick !== readSequence.current) {
        return
      }
      setChosenFileName(null)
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
    if (!cpuDraftSettled || !gpuDraftSettled) {
      setFormError("请把 CPU 工作进程上限和 GPU 推理槽位填写成不小于 1 的整数，再提交。")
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
    <Panel label="按场景填写扫描参数" className="submit-panel">
      <div className="form-stack">
        <p className="panel-hint">
          提供一份场景文档，再填写要扫描的参数、各个取值和种子列表；页面生成试验规格并先请网关校验场景，然后提交。
        </p>
        <FileField
          label="选择场景文档文件（YAML 或 JSON）"
          accept={DOCUMENT_ACCEPT}
          fileName={chosenFileName}
          onFile={(file) => {
            setChosenFileName(file.name)
            void chooseFile(file)
          }}
        />
        <LabeledField label="场景文档（YAML 或 JSON）">
          <Input.TextArea
            rows={8}
            value={scenarioText}
            onChange={(event) => {
              setScenarioText(event.target.value)
              setScenarioError(null)
            }}
          />
        </LabeledField>
        {scenario.error !== null && <p className="form-error">{scenario.error}</p>}
        {scenarioError !== null && <p className="form-error">{scenarioError}</p>}

        <TextField label="试验编号" value={experimentId} onCommit={setExperimentId} />

        <SubCard label="扫描参数">
          <div className="form-stack">
            {params.map((row, index) => (
              <div key={row.id} className="sweep-param-row">
                <LabeledField label={`扫描参数 ${index + 1}：路径`} className="sweep-param-field">
                  <Input
                    value={row.path}
                    placeholder="environment.propagation.params.exponent"
                    onChange={(event) => setParam(row.id, { path: event.target.value })}
                  />
                </LabeledField>
                <LabeledField label={`扫描参数 ${index + 1}：取值`} className="sweep-param-field">
                  <Input
                    value={row.valuesText}
                    onChange={(event) => setParam(row.id, { valuesText: event.target.value })}
                  />
                </LabeledField>
                {params.length > 1 && (
                  <Button
                    className="sweep-param-remove"
                    danger
                    size="small"
                    aria-label={`删除第 ${index + 1} 个扫描参数`}
                    onClick={() => setParams((rows) => rows.filter((candidate) => candidate.id !== row.id))}
                  >
                    删除
                  </Button>
                )}
              </div>
            ))}
            <div className="form-actions">
              <Button
                onClick={() => setParams((rows) => [...rows, { id: nextParamRowId.current++, path: "", valuesText: "" }])}
              >
                添加扫描参数
              </Button>
            </div>
          </div>
        </SubCard>

        <TextField label="种子列表（用逗号分隔）" value={seedsText} onCommit={setSeedsText} />
        <NumberField
          label="CPU 工作进程上限"
          value={maxCpuWorkers}
          onCommit={setMaxCpuWorkers}
          min={1}
          step={1}
          onSettledChange={setCpuDraftSettled}
        />
        <NumberField
          label="GPU 推理槽位"
          value={gpuWorkerSlots}
          onCommit={setGpuWorkerSlots}
          min={1}
          step={1}
          onSettledChange={setGpuDraftSettled}
        />

        {/* The document that will be submitted, recomputed as the form changes;
            what the form is still missing is reported when the user submits.
            While a number draft is unsettled, the field holds the document's
            last committed number behind its error, so nothing shows here. */}
        <h3 className="spec-heading">提交的试验规格</h3>
        {built.ok && cpuDraftSettled && gpuDraftSettled ? (
          <pre aria-label="提交的试验规格" className="spec-preview">
            {dump(built.spec, { lineWidth: 200, noRefs: true })}
          </pre>
        ) : (
          <p className="panel-hint">填写完场景和扫描参数后，这里会显示将要提交的试验规格。</p>
        )}

        {formError !== null && <p className="form-error">{formError}</p>}
        {validationMessage !== null && (
          <section className="request-error">
            <div className="notice">
              <NoticeFrame>
                <p role="status">场景没有通过网关的校验，什么都没有提交。</p>
                <p className="error-detail">网关返回：{validationMessage}</p>
              </NoticeFrame>
            </div>
          </section>
        )}
        {submitError !== null && <ErrorNotice error={submitError} headline="试验没有被提交：" onRetry={() => void submit()} />}
        <div className="form-actions">
          <Button type="primary" onClick={() => void submit()} disabled={submitting}>
            {submitting ? "正在提交…" : "提交试验"}
          </Button>
        </div>
      </div>
    </Panel>
  )
}

/** What building the spec out of the form answers. */
type SpecBuild = ReturnType<typeof buildExperimentSpec>
