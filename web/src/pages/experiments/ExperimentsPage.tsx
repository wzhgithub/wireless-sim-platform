/**
 * The 试验 page: the signed-in user's experiments, newest first, one row per
 * experiment with its status, its run counts, when it was created and finished,
 * and a link to the experiment's own page (its comparison table and line chart
 * live there). Older pages load behind the first one through the listing's
 * cursor, and the page asks the gateway again every couple of seconds while an
 * experiment is still running (design summary 8.4).
 *
 * Submitting an experiment has the design's two ways under the list (design
 * summary 3.4), side by side on a wide window, each in a panel with its own
 * mark and one sentence on what it is for: an experiment document, uploaded or
 * edited as YAML/JSON text, submitted as one experiment job; or a scenario
 * provided as a document, with a form of the sweep — each swept parameter's
 * dotted path into the scenario and its values, and the seeds — out of which
 * the page builds the ExperimentSpec, shows it as the document that will be
 * submitted, has the gateway validate the scenario first, and submits it. A
 * refusal shows its reason; a success takes the user to the experiment's page.
 *
 * The page is built from the console's shared parts: a header, a table of the
 * records, and two named panels for the two ways of submitting. The panel with
 * a mark before its name is built here of the kit's card, for the kit's panel
 * carries no mark of its own.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement, ReactNode } from "react"
import { useNavigate } from "react-router-dom"
import { FileText, FlaskConical, Plus, Activity, CircleCheck, CircleX, Trash2 } from "lucide-react"
import { Input, TextArea } from "../../ui/kit"
import { dump, load } from "js-yaml"
import { Button, DataTable, FileField, LabeledField, PageHeader, StatCard, StatGrid, StatusTag, TextLink } from "../../ui/kit"
import type { DataTableColumnLike } from "../../ui/kit"
import { NoticeFrame, politeNoticeClasses } from "../../ui/notice"
import { EmptyNotice, ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { formatCount, formatUtcTime } from "../../results/metrics"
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

/** The listing's columns, in the order the rows give their cells; the widths keep the
 * times and the counts the room they need instead of stretching every column alike. */
const EXPERIMENT_COLUMNS: readonly DataTableColumnLike[] = [
  { label: "编号" },
  { label: "状态", className: "w-28" },
  { label: "运行数", className: "w-20 text-right" },
  { label: "成功数", className: "w-20 text-right" },
  { label: "创建时间", className: "w-44" },
  { label: "结束时间", className: "w-44" },
  { label: "操作", className: "w-20" },
]

/** The numbers the page leads with: the states the loaded listing's experiments are in. The
 * listing comes back a page at a time, so the page leads with the states alone — a total of the
 * user's experiments is a number the gateway does not hand over, and a count of the loaded pages
 * would read as one and grow as older pages load. */
function ExperimentStats({ experiments }: { experiments: ExperimentSummaryJson[] }): ReactElement {
  const counts = useMemo(() => {
    const tally = { running: 0, succeeded: 0, failed: 0 }
    for (const experiment of experiments) {
      if (experiment.status in tally) {
        tally[experiment.status as keyof typeof tally] += 1
      }
    }
    return tally
  }, [experiments])
  return (
    <StatGrid className="grid-cols-1 sm:grid-cols-3 md:grid-cols-3" note="统计范围为已加载的试验。">
      <StatCard label="运行中" value={formatCount(counts.running)} icon={<Activity />} tone="processing" />
      <StatCard label="已完成" value={formatCount(counts.succeeded)} icon={<CircleCheck />} tone="success" />
      <StatCard label="失败" value={formatCount(counts.failed)} icon={<CircleX />} tone="error" />
    </StatGrid>
  )
}

/** Which documents the file fields of the two submissions read. */
const DOCUMENT_ACCEPT = ".yaml,.yml,.json,application/yaml,application/json,text/plain"

/** Folds one fresh first page into the loaded list: updates in place, new rows on top. */
function mergeExperiments(fresh: ExperimentSummaryJson[], previous: ExperimentSummaryJson[]): ExperimentSummaryJson[] {
  const freshIds = new Set(fresh.map((experiment) => experiment.experiment_id))
  return [...fresh, ...previous.filter((experiment) => !freshIds.has(experiment.experiment_id))]
}

/**
 * A named form panel: the kit's card with a mark of its own before its name and
 * one sentence under it. The kit's panel carries no mark, and the two ways of
 * submitting are the page's two offers, so each says what it is with one.
 */
function SubmitPanel({
  icon,
  label,
  description,
  children,
}: {
  readonly icon: ReactNode
  readonly label: string
  readonly description: string
  readonly children: ReactNode
}): ReactElement {
  return (
    <section
      aria-label={label}
      className="flex min-w-0 flex-col overflow-hidden rounded-xl border border-border bg-card shadow-card"
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border px-5 py-3.5">
        <span
          aria-hidden="true"
          className="flex size-9 shrink-0 items-center justify-center rounded-md bg-link-soft text-link [&_svg]:size-[18px]"
        >
          {icon}
        </span>
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <h2 className="text-sm leading-5 font-semibold text-foreground">{label}</h2>
          <p className="text-xs leading-5 text-muted-foreground">{description}</p>
        </div>
      </div>
      <div className="flex min-w-0 flex-1 flex-col gap-4 p-5">{children}</div>
    </section>
  )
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
    <section className="experiments-page flex flex-col gap-6">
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
        <>
          <ExperimentStats experiments={experiments} />
          <DataTable caption="试验" columns={EXPERIMENT_COLUMNS} className="experiments-table">
            {experiments.map((experiment) => (
              <ExperimentRow key={experiment.experiment_id} experiment={experiment} />
            ))}
          </DataTable>
        </>
      )}
      {hasMore && (
        <div className="page-actions">
          <Button variant="outline" loading={loadingMore} onClick={() => void loadMore()}>
            {loadingMore ? "正在加载…" : "加载更多"}
          </Button>
        </div>
      )}

      <div className="grid items-start gap-4 xl:grid-cols-2">
        <ExperimentDocumentCard />
        <ScenarioSweepCard />
      </div>
    </section>
  )
}

/** One row of the listing: the experiment as the user scans it. */
function ExperimentRow({ experiment }: { experiment: ExperimentSummaryJson }): ReactElement {
  return (
    <tr>
      <td className="cell-code">{experiment.experiment_id}</td>
      <td>
        <StatusTag tone={TONE_OF_EXPERIMENT_STATUS[experiment.status] ?? "neutral"}>
          {experimentStatusLabel(experiment.status)}
        </StatusTag>
      </td>
      <td className="cell-number">{experiment.run_count}</td>
      <td className="cell-number">{experiment.succeeded_run_count}</td>
      <td className="cell-time">{formatUtcTime(experiment.created_at)}</td>
      <td className="cell-time">{experiment.finished_at === null ? "—" : formatUtcTime(experiment.finished_at)}</td>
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
    <SubmitPanel
      icon={<FileText />}
      label="提交试验文档"
      description="上传或编辑一份试验规格文档（YAML 或 JSON），提交后按它扫描运行。"
    >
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
        <TextArea
          lines={12}
          className="font-mono text-[13px] leading-5"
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
        <Button loading={submitting} onClick={() => void submit()}>
          提交试验文档
        </Button>
      </div>
    </SubmitPanel>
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
  // A chooser's pick the browser could not read at all — the document's own refusals are the
  // parsed text's, and are shown under the editor as they are.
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
    // A document the console cannot read is already shown under the editor, word for word.
    if (scenario.error !== null) {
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
    <SubmitPanel
      icon={<FlaskConical />}
      label="按场景填写扫描参数"
      description="提供一份场景文档，再填写要扫描的参数、各个取值和种子列表；页面生成试验规格并先请网关校验场景，然后提交。"
    >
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
        <TextArea
          lines={10}
          className="font-mono text-[13px] leading-5"
          value={scenarioText}
          onChange={(event) => {
            setScenarioText(event.target.value)
            setScenarioError(null)
          }}
        />
      </LabeledField>
      {scenario.error !== null && <p className="form-error">{scenario.error}</p>}
      {scenarioError !== null && <p className="form-error">{scenarioError}</p>}

      <div className="field-pair">
        <TextField label="试验编号" value={experimentId} onCommit={setExperimentId} />
        <TextField label="种子列表（用逗号分隔）" value={seedsText} onCommit={setSeedsText} />
      </div>

      <SubCard label="扫描参数">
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
              // Taking a draft row back is not taking data away: the quiet icon carries the
              // danger on its hover, and the filled red stays for what destroys real records.
              <Button
                className="sweep-param-remove hover:bg-destructive/10 hover:text-destructive"
                variant="ghost"
                size="icon-sm"
                icon={<Trash2 aria-hidden="true" />}
                aria-label={`删除第 ${index + 1} 个扫描参数`}
                onClick={() => setParams((rows) => rows.filter((candidate) => candidate.id !== row.id))}
              />
            )}
          </div>
        ))}
        <Button
          className="self-start"
          icon={<Plus />}
          variant="outline"
          onClick={() => setParams((rows) => [...rows, { id: nextParamRowId.current++, path: "", valuesText: "" }])}
        >
          添加扫描参数
        </Button>
      </SubCard>

      <div className="field-pair">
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
      </div>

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
          <div className={politeNoticeClasses}>
            <NoticeFrame>
              <p role="status">场景没有通过网关的校验，什么都没有提交。</p>
              <p className="error-detail mt-1 text-xs leading-5 break-words text-muted-foreground">
                网关返回：{validationMessage}
              </p>
            </NoticeFrame>
          </div>
        </section>
      )}
      {submitError !== null && <ErrorNotice error={submitError} headline="试验没有被提交：" onRetry={() => void submit()} />}
      <div className="form-actions">
        <Button loading={submitting} onClick={() => void submit()}>
          提交试验
        </Button>
      </div>
    </SubmitPanel>
  )
}

/** What building the spec out of the form answers. */
type SpecBuild = ReturnType<typeof buildExperimentSpec>
