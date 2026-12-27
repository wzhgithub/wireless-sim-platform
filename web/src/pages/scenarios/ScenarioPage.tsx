/**
 * The 场景 page: the ways to start a scenario — an empty one, one of the
 * repository's examples, an uploaded document, or a network the platform's own
 * scenario generator makes from parameters (POST /api/v1/scenarios/generate) —
 * then the editor over it.
 *
 * The ways to start are cards in the reference pages' manner: a mark on a tinted
 * tile, a name, one sentence, and what the way offers to do at the foot on the
 * right.
 *
 * The editor is laid out as a screen of the reference pages: the page's heading
 * carries, at its right, the state of the document's validation and what can be
 * done about it — validate again, and submit the scenario as one single_run job
 * through POST /api/v1/jobs, which lands on the job's own page — and says under
 * it what the validation found. The topology canvas takes the whole width of the
 * wide column under the heading, with the whole document as text under it; the
 * side panels for the common parts of the specification stand in a column of
 * their own at the right, the basics first. The document is validated live
 * through POST /api/v1/validate as it changes.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement, ReactNode } from "react"
import { ArrowLeftRight, FilePlus2, FileUp, RefreshCw, Swords, Waypoints, Workflow } from "lucide-react"
import type { LucideIcon } from "lucide-react"
import { useNavigate } from "react-router-dom"
import { GatewayError, GatewayUnreachableError } from "../../api/gatewayClient"
import { LoadingNotice } from "../../results/RequestStates"
import { useGatewayClient } from "../../session/SessionContext"
import {
  AlertNotice,
  Button,
  Card as KitCard,
  CheckField,
  EmptyState,
  FileField,
  Input,
  LabeledField,
  PageHeader,
  Panel,
  StatusTag,
  TextArea,
} from "../../ui/kit"
import { cn } from "../../lib/utils"
import { Card, NumberField, SelectField, SubCard, TextField, readTextFile } from "./controls"
import { EnvironmentSection, JammerSection } from "./environmentPanel"
import { LinkSection, FlowSection, NodeSection } from "./panels"
import { PresetSection } from "./presetPanel"
import { ProfileSection } from "./profilePanel"
import {
  CONFIDENCE_LABELS,
  addLink,
  addNode,
  documentToCanvas,
  emptyScenario,
  interfaceIdsOf,
  moveNode,
  parseBundleDocument,
  parseScenarioDocument,
  serializeScenarioDocument,
  toPlainObject,
  updateBasics,
} from "./model"
import type { KnownBundle, ScenarioDocument } from "./model"
import "./scenarios.css"
import { EXAMPLE_SCENARIOS, SHIPPED_BUNDLES } from "./shipped"
import type { ExampleScenario } from "./shipped"
import { TopologyCanvas } from "./TopologyCanvas"

/** The parsed bundles the console knows the contents of: the shipped ones first. */
function parseShippedBundles(): KnownBundle[] {
  const bundles: KnownBundle[] = []
  for (const shipped of SHIPPED_BUNDLES) {
    const parsed = parseBundleDocument(shipped.text, shipped.label)
    if (parsed.ok) {
      bundles.push(parsed.bundle)
    }
  }
  return bundles
}

// ---------------------------------------------------------------------------
// The start screen: the ways to begin
// ---------------------------------------------------------------------------

/**
 * One way to begin, as a card in the reference pages' manner: a mark on the
 * accent's tint, its name in the heading type, one sentence on it, and what it
 * offers to do at its foot on the right. It is the console's own card — the
 * kit's, named apart from the editor's own card of a panel — and a named
 * region, which the tests address. Its colour is the design
 * system's alone: the mark's tile is the accent's tint, as a panel's mark is.
 */
function StartCard({
  label,
  icon,
  description,
  className,
  children,
  footer,
  spreadFooter = false,
}: {
  label: string
  icon: LucideIcon
  description: string
  className?: string
  children?: ReactNode
  footer?: ReactNode
  /** The foot holds a choice at its left and the action at its right, instead of the action alone
   * at the right. */
  readonly spreadFooter?: boolean
}): ReactElement {
  const Icon = icon
  return (
    <KitCard
      role="region"
      aria-label={label}
      className={cn("flex min-w-0 flex-col gap-3 p-4", className)}
    >
      <div className="flex min-w-0 flex-col gap-2">
        <span
          aria-hidden="true"
          className="flex size-9 shrink-0 items-center justify-center rounded-tile bg-blue-soft text-blue-text [&_svg]:size-[18px]"
        >
          <Icon />
        </span>
        <h2 className="text-h3 font-heading text-foreground">{label}</h2>
        <p className="text-field leading-5 text-muted-foreground">{description}</p>
      </div>
      {children}
      {footer !== undefined && (
        <div
          className={cn(
            "mt-auto flex flex-wrap items-center gap-x-4 gap-y-3 pt-1",
            spreadFooter ? "justify-between" : "justify-end",
          )}
        >
          {footer}
        </div>
      )}
    </KitCard>
  )
}

/** The icon of an example scenario, by what the example shows. */
const EXAMPLE_ICONS: Record<string, LucideIcon> = {
  "plain-link": ArrowLeftRight,
  "tdma-backbone": Waypoints,
  "red-blue-jamming": Swords,
}

/**
 * The example's sentence and its place in the repository, which shipped.ts writes as one string
 * ending in a parenthesised path: the path is shown as its own quiet line of its own, so the
 * sentence reads as prose and the path as metadata instead of a path breaking inside it.
 */
function splitExamplePath(description: string): { prose: string; path: string | null } {
  const matched = /^(.*)（([^（）]*\/[^（）]*)）$/.exec(description)
  if (matched === null) {
    return { prose: description, path: null }
  }
  return { prose: (matched[1] ?? "").trim(), path: matched[2] ?? null }
}

function StartScreen({ onStart }: { onStart(doc: ScenarioDocument): void }): ReactElement {
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [chosenFileName, setChosenFileName] = useState<string | null>(null)
  // Counts the picks the field has handed over, so a slow read that lands after
  // a newer one writes nothing of the older pick into the start screen.
  const readSequence = useRef(0)
  const startExample = (example: ExampleScenario): void => {
    const parsed = parseScenarioDocument(example.text)
    if (parsed.ok) {
      onStart(parsed.document)
    }
  }
  const startUpload = async (file: File): Promise<void> => {
    const pick = ++readSequence.current
    setUploadError(null)
    let text: string
    try {
      text = await readTextFile(file)
    } catch {
      if (pick !== readSequence.current) {
        return
      }
      setChosenFileName(null)
      setUploadError("文件读不出来，请换一个文件试试。")
      return
    }
    if (pick !== readSequence.current) {
      return
    }
    const parsed = parseScenarioDocument(text)
    if (parsed.ok) {
      onStart(parsed.document)
    } else {
      setChosenFileName(null)
      setUploadError(`无法使用上传的文件：${parsed.error}`)
    }
  }
  return (
    <div className="scenario-page">
      <PageHeader title="场景" description="选择一种方式开始编辑场景。" />
      <div className="scenario-start-grid">
        <div className="scenario-start-pair">
          <StartCard
            label="空白场景"
            icon={FilePlus2}
            description="从一张空画布开始：自己添加画像、节点、链路和业务流。"
            footer={
              <Button onClick={() => onStart(emptyScenario())}>空白场景</Button>
            }
          />
          <StartCard
            label="上传场景文件"
            icon={FileUp}
            description="上传已有的场景规格文件（YAML 或 JSON），装载后进入编辑器，可以继续修改。"
            footer={
              <FileField
                className="w-full"
                label="场景文件"
                accept=".yaml,.yml,.json,application/json,text/plain"
                fileName={chosenFileName}
                onFile={(file) => {
                  setChosenFileName(file.name)
                  void startUpload(file)
                }}
              />
            }
          >
            {uploadError !== null && <AlertNotice>{uploadError}</AlertNotice>}
          </StartCard>
        </div>
        <GenerateCard onStart={onStart} />
      </div>
      <Panel label="示例场景" description="仓库里自带的示例场景，装载后可以随意修改。">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {EXAMPLE_SCENARIOS.map((example) => {
            const Icon = EXAMPLE_ICONS[example.id] ?? Waypoints
            const { prose, path } = splitExamplePath(example.description)
            return (
              // An example is a tile with a hairline: its mark, its name, its sentence, its place in
              // the repository, and its way in at the foot on the right.
              <div
                key={example.id}
                className="flex min-w-0 flex-col gap-1.5 rounded-tile border border-border bg-card p-3.5"
              >
                <span
                  aria-hidden="true"
                  className="flex size-8 shrink-0 items-center justify-center rounded-tile bg-blue-soft text-blue-text [&_svg]:size-4"
                >
                  <Icon />
                </span>
                <h3 className="text-[15px] leading-[21px] font-heading text-foreground">{example.label}</h3>
                <p className="text-field leading-5 text-muted-foreground">{prose}</p>
                {path !== null && (
                  <p className="min-w-0 font-mono text-xs leading-5 break-words text-muted-foreground">{path}</p>
                )}
                <div className="mt-auto flex flex-wrap items-center justify-end gap-2 pt-2">
                  <Button variant="outline" size="sm" aria-label={example.label} onClick={() => startExample(example)}>
                    使用这个示例
                  </Button>
                </div>
              </div>
            )
          })}
        </div>
      </Panel>
    </div>
  )
}

/**
 * The generator's parameters the form offers, and the text it shows for each: the common ones
 * a user sets to shape a network. Every one may be left empty, and then the platform's
 * generator uses its own default for it.
 */
interface GeneratorField {
  /** The generator's own name of the parameter, as the gateway receives it. */
  readonly name: string
  /** What the form calls it. */
  readonly label: string
  /** The step of a field that takes a fraction; a whole number has none. */
  readonly step?: number
}

const GENERATOR_FIELDS: readonly GeneratorField[] = [
  { name: "clusters", label: "集群数量" },
  { name: "terminals_per_cluster", label: "每个集群的终端数量" },
  { name: "gateways", label: "网关数量" },
  { name: "monitors", label: "监测节点数量" },
  { name: "bravo_terminals", label: "第二类终端数量" },
  { name: "duration_s", label: "仿真时长（秒）", step: 0.1 },
  { name: "base_seed", label: "随机种子" },
  { name: "position_jitter_m", label: "位置抖动（米）", step: 0.1 },
]

/** The third way to start: a network the platform's own generator makes from parameters. */
function GenerateCard({ onStart }: { onStart(doc: ScenarioDocument): void }): ReactElement {
  const client = useGatewayClient()
  const [values, setValues] = useState<Readonly<Record<string, string>>>({})
  const [withJammer, setWithJammer] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [refusal, setRefusal] = useState<string | null>(null)

  const generate = async (): Promise<void> => {
    setGenerating(true)
    setRefusal(null)
    // A field left empty is not sent: the platform's generator uses its own default for it.
    // Text that is not a number is sent as it is, so that the gateway names the field.
    const parameters: Record<string, number | boolean | string> = {}
    for (const field of GENERATOR_FIELDS) {
      const text = values[field.name]?.trim()
      if (text !== undefined && text !== "") {
        const value = Number(text)
        parameters[field.name] = text !== "" && Number.isNaN(value) ? text : value
      }
    }
    if (withJammer) {
      parameters.with_jammer = true
    }
    try {
      const answer = await client.request<{ readonly scenario: unknown }>(
        "POST",
        "/api/v1/scenarios/generate",
        parameters,
      )
      const parsed = parseScenarioDocument(JSON.stringify(answer.scenario))
      if (!parsed.ok) {
        setRefusal(`网关返回的场景无法使用：${parsed.error}`)
        return
      }
      onStart(parsed.document)
    } catch (error) {
      if (error instanceof GatewayUnreachableError) {
        return // the layout's notice is the user's way back
      }
      setRefusal(error instanceof GatewayError ? describeRefusal(error) : "生成网络失败，请稍后重试。")
    } finally {
      setGenerating(false)
    }
  }

  return (
    <StartCard
      label="按参数生成网络"
      icon={Workflow}
      className="scenario-start-generate"
      spreadFooter
      description="填写参数，由平台已有的场景生成器生成一个网络，然后进入编辑器继续修改。留空的参数使用生成器的默认值。"
      footer={
        <>
          <CheckField label="加入一个干扰机" checked={withJammer} onChange={setWithJammer} />
          <Button disabled={generating} onClick={() => void generate()}>
            {generating ? "正在生成…" : "生成网络"}
          </Button>
        </>
      }
    >
      <div className="scenario-generator-fields">
        {GENERATOR_FIELDS.map((field) => (
          <LabeledField key={field.name} label={field.label}>
            <Input
              type="number"
              inputMode="decimal"
              step={field.step ?? 1}
              value={values[field.name] ?? ""}
              onChange={(event) =>
                setValues((previous) => ({ ...previous, [field.name]: event.target.value }))
              }
            />
          </LabeledField>
        ))}
      </div>
      {refusal !== null && <AlertNotice onRetry={() => void generate()}>{refusal}</AlertNotice>}
    </StartCard>
  )
}

/**
 * A refusal of the generator route in the user's language: which parameter, under the name the
 * form gives it, and what is wrong with it, as the gateway says.
 *
 * The gateway names the parameter at the start of its message — `clusters: Input should be...`
 * — so the name is read from there; a refusal that names none is shown without one.
 */
function describeRefusal(error: GatewayError): string {
  const named = /^the POST .*? request is not valid:\s*([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$/i.exec(
    error.message,
  )
  if (named === null) {
    return `无法生成网络：${error.message}`
  }
  const label = generatorLabel(named[1] ?? "")
  return `参数“${label}”不正确，请修改后重试。（${named[2] ?? ""}）`
}

/** The form's label for a generator parameter the gateway names, or the name itself. */
function generatorLabel(name: string): string {
  return GENERATOR_FIELDS.find((field) => field.name === name)?.label ?? name
}

// ---------------------------------------------------------------------------
// The editor: validation, submission, the text view and the canvas
// ---------------------------------------------------------------------------

/** What POST /api/v1/validate answers, reduced to what the page shows. */
interface ValidateAnswer {
  readonly valid: boolean
  readonly build_plan?: { readonly confidence_level?: string } | null
  readonly error?: { readonly error_code: string; readonly message: string } | null
}

type ValidationState =
  | { readonly kind: "idle" }
  | { readonly kind: "validating" }
  | { readonly kind: "valid"; readonly confidence: string | null }
  | { readonly kind: "invalid"; readonly code: string; readonly message: string }
  | { readonly kind: "refused"; readonly code: string; readonly message: string }
  | { readonly kind: "unreachable" }

type SubmitState =
  | { readonly kind: "idle" }
  | { readonly kind: "submitting" }
  | { readonly kind: "refused"; readonly code: string; readonly message: string }
  | { readonly kind: "unreachable" }

function Editor({ initialDocument }: { initialDocument: ScenarioDocument }): ReactElement {
  const client = useGatewayClient()
  const navigate = useNavigate()
  const [doc, setDoc] = useState<ScenarioDocument>(initialDocument)
  const [text, setText] = useState(() => serializeScenarioDocument(initialDocument))
  const [textError, setTextError] = useState<string | null>(null)
  const [bundles, setBundles] = useState<readonly KnownBundle[]>(parseShippedBundles)

  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [selectedLinkId, setSelectedLinkId] = useState<string | null>(null)
  const [selectedFlowId, setSelectedFlowId] = useState<string | null>(null)
  const [selectedJammerId, setSelectedJammerId] = useState<string | null>(null)
  const [selectedProfileId, setSelectedProfileId] = useState<string | null>(null)
  const [paletteKey, setPaletteKey] = useState("")

  /** Commits an editor change: the document follows, and the text view is rewritten. */
  const apply = useCallback((next: ScenarioDocument): void => {
    setDoc(next)
    setText(serializeScenarioDocument(next))
    setTextError(null)
  }, [])

  const onTextChange = useCallback((value: string): void => {
    setText(value)
    const parsed = parseScenarioDocument(value)
    if (parsed.ok) {
      setDoc(parsed.document)
      setTextError(null)
    } else {
      setTextError(parsed.error)
    }
  }, [])

  // -- validation: after every change, stopped typing, and on request ----------

  const [validation, setValidation] = useState<ValidationState>({ kind: "idle" })
  const validationRunRef = useRef(0)
  const runValidation = useCallback(
    async (target: ScenarioDocument): Promise<void> => {
      const run = ++validationRunRef.current
      setValidation({ kind: "validating" })
      try {
        const answer = await client.request<ValidateAnswer>("POST", "/api/v1/validate", {
          scenario: toPlainObject(target),
          no_cache: false,
        })
        if (run !== validationRunRef.current) {
          return // a newer validation is on its way; the older answer is stale
        }
        if (answer.valid) {
          setValidation({ kind: "valid", confidence: answer.build_plan?.confidence_level ?? null })
        } else if (answer.error !== null && answer.error !== undefined) {
          setValidation({ kind: "invalid", code: answer.error.error_code, message: answer.error.message })
        } else {
          setValidation({ kind: "unreachable" })
        }
      } catch (error) {
        if (run !== validationRunRef.current) {
          return
        }
        if (error instanceof GatewayError && !(error instanceof GatewayUnreachableError)) {
          setValidation({ kind: "refused", code: error.code, message: error.message })
        } else {
          setValidation({ kind: "unreachable" })
        }
      }
    },
    [client],
  )

  useEffect(() => {
    const timer = setTimeout(() => void runValidation(doc), 800)
    return () => clearTimeout(timer)
  }, [doc, runValidation])

  // -- submission ---------------------------------------------------------------

  const [submitState, setSubmitState] = useState<SubmitState>({ kind: "idle" })
  const submitJob = useCallback(
    async (target: ScenarioDocument): Promise<void> => {
      setSubmitState({ kind: "submitting" })
      try {
        const job = await client.request<{ readonly job_id: string }>("POST", "/api/v1/jobs", {
          job_kind: "single_run",
          scenario: toPlainObject(target),
        })
        navigate(`/jobs/${job.job_id}`)
      } catch (error) {
        if (error instanceof GatewayError && !(error instanceof GatewayUnreachableError)) {
          setSubmitState({ kind: "refused", code: error.code, message: error.message })
        } else {
          setSubmitState({ kind: "unreachable" })
        }
      }
    },
    [client, navigate],
  )

  // -- the canvas and the palette ------------------------------------------------

  const canvas = useMemo(() => documentToCanvas(doc), [doc])
  const nodeCount = Object.keys(doc.common.nodes ?? {}).length
  const paletteChoices = useMemo(() => {
    const choices: { value: string; label: string; profileId: string }[] = []
    for (const id of Object.keys(doc.common.node_profiles ?? {})) {
      choices.push({ value: id, label: id, profileId: id })
    }
    for (const bundle of bundles) {
      const referenced = (doc.common.preset_refs ?? []).some(
        (ref) => ref.preset_id === bundle.presetId && ref.version === bundle.version,
      )
      if (!referenced) {
        continue
      }
      for (const [id, profile] of Object.entries(bundle.profiles)) {
        if (doc.common.node_profiles?.[id] !== undefined) {
          continue // the scenario's own profile with that id wins
        }
        choices.push({ value: `preset|${bundle.presetId}@${bundle.version}|${id}`, label: `${id}（预设包）`, profileId: profile.profile_id })
      }
    }
    return choices
  }, [doc, bundles])

  const addFromPalette = (): void => {
    const choice = paletteChoices.find((candidate) => candidate.value === paletteKey)
    if (choice === undefined) {
      return
    }
    const added = addNode(doc, { profileId: choice.profileId, position: { x: 40 + 45 * nodeCount, y: 40 + (nodeCount % 3) * 45 } })
    apply(added.document)
    setSelectedNodeId(added.nodeId)
  }

  // -- what the heading says of the document ------------------------------------------------

  /** The state of the validation, at the right of the heading: what the document is, in a word, or
   * the sentence that says it is being checked. A document that was refused is said under the
   * heading instead, where its reason has room. */
  const validationReadout = (): ReactNode => {
    switch (validation.kind) {
      case "idle":
        return <span className="text-xs leading-5 text-muted-foreground">文档改动后会自动校验，也可以在这里立即校验。</span>
      case "validating":
        return <LoadingNotice label="正在校验…" />
      case "valid":
        return (
          <span role="status">
            <StatusTag tone="success">校验通过。</StatusTag>
          </span>
        )
      default:
        return null
    }
  }

  /** What the validation found, under the heading: the document's confidence level when it passed,
   * the gateway's reason when it did not. An unreachable gateway is the layout's notice to answer,
   * not this page's. */
  const validationNote = (): ReactNode => {
    if (validation.kind === "valid") {
      return validation.confidence === null ? null : (
        <p className="scenario-hint">置信级别：{CONFIDENCE_LABELS[validation.confidence] ?? validation.confidence}。</p>
      )
    }
    if (validation.kind === "invalid" || validation.kind === "refused") {
      return (
        <p role="alert" className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <StatusTag tone="error">{validation.kind === "invalid" ? "场景未通过校验。" : "校验请求失败。"}</StatusTag>
          <span className="scenario-detail">
            原因（{validation.code}）：{validation.message}
          </span>
        </p>
      )
    }
    return null
  }

  return (
    <div className="scenario-page scenario-editor">
      {/* The heading carries the document's state and what can be done about it, as the reference
          page's heading carries its state and its actions; what the validation found is said
          under it. */}
      <div className="flex min-w-0 flex-col gap-3">
        <PageHeader
          title="场景"
          description="在画布和侧栏表单里编辑场景，或直接改文档文本；改动会自动校验，通过后可作为作业提交。"
          extra={
            <>
              {validationReadout()}
              <Button variant="outline" icon={<RefreshCw />} disabled={validation.kind === "validating"} onClick={() => void runValidation(doc)}>
                重新校验
              </Button>
              <Button disabled={submitState.kind === "submitting"} onClick={() => void submitJob(doc)}>
                {submitState.kind === "submitting" ? "正在提交…" : "提交作业"}
              </Button>
            </>
          }
        />
        {validationNote()}
        {submitState.kind === "refused" && (
          <AlertNotice>
            <p>作业被网关拒绝。</p>
            <p className="scenario-detail">
              原因（{submitState.code}）：{submitState.message}
            </p>
          </AlertNotice>
        )}
      </div>
      <div className="scenario-editor-grid">
        <div className="scenario-editor-left">
          <Card label="画布" className="scenario-editor-canvas">
            <SubCard label="添加节点">
              <div className="scenario-palette">
                <SelectField
                  label="新节点的画像"
                  value={paletteKey}
                  options={paletteChoices.map((choice) => ({ value: choice.value, label: choice.label }))}
                  blankLabel="（先选择一个画像）"
                  onCommit={setPaletteKey}
                />
                <Button variant="outline" disabled={paletteKey === ""} onClick={addFromPalette}>
                  添加节点
                </Button>
              </div>
            </SubCard>
            {nodeCount === 0 ? (
              <EmptyState
                className="scenario-canvas-empty"
                icon={<Waypoints />}
                title="画布上还没有节点"
                hint="先在「画像」里新增或复制一个画像，再在这里添加节点；画布是场景的俯视图，节点的高低在「高度（米）」里填写。"
              />
            ) : (
              <TopologyCanvas
                nodes={canvas.nodes}
                edges={canvas.edges}
                selectedNodeId={selectedNodeId}
                selectedLinkId={selectedLinkId}
                onMoveNode={(nodeId, x, y) => apply(moveNode(doc, nodeId, x, y))}
                onConnectNodes={(srcId, dstId) => {
                  const added = addLink(doc, {
                    srcNodeId: srcId,
                    srcInterfaceId: interfaceIdsOf(doc, bundles, srcId)[0] ?? "rf0",
                    dstNodeId: dstId,
                    dstInterfaceId: interfaceIdsOf(doc, bundles, dstId)[0] ?? "rf0",
                    linkRole: "access",
                  })
                  apply(added.document)
                  setSelectedLinkId(added.linkId)
                }}
                onSelectNode={setSelectedNodeId}
                onSelectLink={setSelectedLinkId}
              />
            )}
          </Card>
          <Card label="文本视图" className="scenario-editor-text">
            <p className="scenario-hint">
              整个场景文档（YAML 或 JSON）。画布和各个表单没有覆盖的部分——故障、干扰剪裁策略、数据绑定、插件绑定、remove_ids、输出级别——也在这里编辑，两边的修改互相跟随。
            </p>
            <LabeledField label="场景文档">
              <TextArea
                className="scenario-text"
                value={text}
                rows={22}
                spellCheck={false}
                onChange={(event) => onTextChange(event.target.value)}
              />
            </LabeledField>
            {textError !== null && <p role="alert">{textError}</p>}
          </Card>
        </div>
        <div className="scenario-editor-panels">
          {/* The basics come first among the side panels: the scenario's own name and length. */}
          <Card label="基本设置">
            <div className="scenario-form-grid">
              <TextField label="场景编号" value={doc.common.scenario_id} onCommit={(value) => apply(updateBasics(doc, { scenarioId: value }))} />
              <NumberField
                label="仿真时长（秒）"
                value={doc.common.duration_s}
                onCommit={(value) => apply(updateBasics(doc, { durationS: value }))}
              />
            </div>
          </Card>
          <NodeSection doc={doc} bundles={bundles} apply={apply} selectedNodeId={selectedNodeId} onSelectNode={setSelectedNodeId} />
          <LinkSection doc={doc} bundles={bundles} apply={apply} selectedLinkId={selectedLinkId} onSelectLink={setSelectedLinkId} />
          <FlowSection doc={doc} bundles={bundles} apply={apply} selectedFlowId={selectedFlowId} onSelectFlow={setSelectedFlowId} />
          <EnvironmentSection doc={doc} apply={apply} />
          <JammerSection doc={doc} bundles={bundles} apply={apply} selectedJammerId={selectedJammerId} onSelectJammer={setSelectedJammerId} />
          <ProfileSection doc={doc} bundles={bundles} apply={apply} selectedProfileId={selectedProfileId} onSelectProfile={setSelectedProfileId} />
          <PresetSection doc={doc} bundles={bundles} setBundles={setBundles} apply={apply} />
        </div>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// The page: start screen or editor
// ---------------------------------------------------------------------------

export function ScenarioPage(): ReactElement {
  // Each start gets a fresh editor, and the editor is not keyed on the
  // scenario's id: renaming the scenario must not remount it.
  const [editor, setEditor] = useState<{ readonly initialDocument: ScenarioDocument; readonly start: number } | null>(null)
  const start = useCallback((next: ScenarioDocument) => {
    setEditor((previous) => ({ initialDocument: next, start: (previous?.start ?? 0) + 1 }))
  }, [])
  return editor === null ? (
    <StartScreen onStart={start} />
  ) : (
    <Editor key={editor.start} initialDocument={editor.initialDocument} />
  )
}
