/**
 * The 场景 page: the ways to start a scenario — an empty one, one of the
 * repository's examples, an uploaded document, or a network the platform's own
 * scenario generator makes from parameters (POST /api/v1/scenarios/generate) —
 * then the editor over it: the topology canvas on the left, the whole document
 * as text beside it, the side panels for the common parts of the specification,
 * live validation through POST /api/v1/validate, and the submission of the
 * scenario as one single_run job through POST /api/v1/jobs, which lands on the
 * job's own page in the 作业 page.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement } from "react"
import { useNavigate } from "react-router-dom"
import { GatewayError, GatewayUnreachableError } from "../../api/gatewayClient"
import { useGatewayClient } from "../../session/SessionContext"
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
import { EXAMPLE_SCENARIOS, SHIPPED_BUNDLES, exampleCannotRun } from "./shipped"
import type { EngineCapabilities, ExampleScenario } from "./shipped"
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

function StartScreen({ onStart }: { onStart(doc: ScenarioDocument): void }): ReactElement {
  const [uploadError, setUploadError] = useState<string | null>(null)
  // Which engine the gateway runs decides which of the shipped examples can run at all: the
  // documents are written for the Python reference engine, and a deployment that runs the C++
  // engine refuses every one of them. The gateway is asked once, when the screen opens.
  const client = useGatewayClient()
  const [capabilities, setCapabilities] = useState<EngineCapabilities | null>(null)
  useEffect(() => {
    let current = true
    void client
      .request<EngineCapabilities>("GET", "/api/v1/capabilities")
      .then((answer) => {
        if (current) {
          setCapabilities(answer)
        }
      })
      .catch(() => {
        // Not known: every example is offered, as before this screen asked.
      })
    return () => {
      current = false
    }
  }, [client])
  const offered = EXAMPLE_SCENARIOS.filter(
    (example) => capabilities === null || exampleCannotRun(example, capabilities) === null,
  )
  const withheld = EXAMPLE_SCENARIOS.filter(
    (example) => capabilities !== null && exampleCannotRun(example, capabilities) !== null,
  )
  const startExample = (example: ExampleScenario): void => {
    const parsed = parseScenarioDocument(example.text)
    if (parsed.ok) {
      onStart(parsed.document)
    }
  }
  const startUpload = async (file: File): Promise<void> => {
    setUploadError(null)
    const parsed = parseScenarioDocument(await readTextFile(file))
    if (parsed.ok) {
      onStart(parsed.document)
    } else {
      setUploadError(`无法使用上传的文件：${parsed.error}`)
    }
  }
  return (
    <div className="scenario-page">
      <h1>场景</h1>
      <p>选择一种方式开始编辑场景。</p>
      <Card label="空白场景">
        <p>从一张空画布开始：自己添加画像、节点、链路和业务流。</p>
        <button type="button" onClick={() => onStart(emptyScenario())}>
          空白场景
        </button>
      </Card>
      <Card label="示例场景">
        <p>仓库里自带的示例场景，装载后可以随意修改。</p>
        <div className="scenario-example-list">
          {offered.map((example) => (
            <div key={example.id} className="scenario-example">
              <h3>{example.label}</h3>
              <p>{example.description}</p>
              <button type="button" aria-label={example.label} onClick={() => startExample(example)}>
                使用这个示例
              </button>
            </div>
          ))}
        </div>
        {withheld.length > 0 && (
          <p className="scenario-hint">
            <span>不适用于当前引擎：</span>
            {withheld.map((example) => example.label).join("、")}
            。这些示例是为 Python 参考引擎编写的，当前部署使用的仿真引擎不接受它们的参数
            {withheld.some((example) => exampleCannotRun(example, capabilities as EngineCapabilities)?.observables.length)
              ? "，也不提供其中控制策略需要读取的信息"
              : ""}
            。可以用空白场景或按参数生成网络来开始。
          </p>
        )}
      </Card>
      <Card label="上传场景文件">
        <p>上传已有的场景规格文件（YAML 或 JSON），装载后进入编辑器，可以继续修改。</p>
        <label className="scenario-field">
          <span>场景文件</span>
          <input
            type="file"
            accept=".yaml,.yml,.json,application/json,text/plain"
            onChange={(event) => {
              const file = event.target.files?.[0]
              if (file !== undefined) {
                void startUpload(file)
                event.target.value = ""
              }
            }}
          />
        </label>
        {uploadError !== null && <p role="alert">{uploadError}</p>}
      </Card>
      <GenerateCard onStart={onStart} />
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
    <Card label="按参数生成网络">
      <p className="scenario-hint">
        填写参数，由平台已有的场景生成器生成一个网络，然后进入编辑器继续修改。留空的参数使用生成器的默认值。
      </p>
      <div className="scenario-generator-fields">
        {GENERATOR_FIELDS.map((field) => (
          <label key={field.name} className="scenario-field">
            <span>{field.label}</span>
            <input
              type="number"
              inputMode="decimal"
              step={field.step ?? 1}
              value={values[field.name] ?? ""}
              onChange={(event) =>
                setValues((previous) => ({ ...previous, [field.name]: event.target.value }))
              }
            />
          </label>
        ))}
      </div>
      <label className="scenario-check">
        <input
          type="checkbox"
          checked={withJammer}
          onChange={(event) => setWithJammer(event.target.checked)}
        />
        <span>加入一个干扰机</span>
      </label>
      <button type="button" disabled={generating} onClick={() => void generate()}>
        {generating ? "正在生成…" : "生成网络"}
      </button>
      {refusal !== null && <p role="alert">{refusal}</p>}
    </Card>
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

  return (
    <div className="scenario-page">
      <h1>场景</h1>
      <div className="scenario-toprow">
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
        <Card label="校验">
          {validation.kind === "validating" && <p role="status">正在校验…</p>}
          {validation.kind === "valid" && (
            <>
              <p role="status">校验通过。</p>
              {validation.confidence !== null && (
                <p>置信级别：{CONFIDENCE_LABELS[validation.confidence] ?? validation.confidence}。</p>
              )}
            </>
          )}
          {validation.kind === "invalid" && (
            <>
              <p role="alert">场景未通过校验。</p>
              <p className="scenario-detail">
                原因（{validation.code}）：{validation.message}
              </p>
            </>
          )}
          {validation.kind === "refused" && (
            <>
              <p role="alert">校验请求失败。</p>
              <p className="scenario-detail">
                原因（{validation.code}）：{validation.message}
              </p>
            </>
          )}
          {/* An unreachable gateway is the layout's notice to answer, not this page's. */}
          {validation.kind === "idle" && <p className="scenario-hint">文档改动后会自动校验，也可以在这里立即校验。</p>}
          <button
            type="button"
            disabled={validation.kind === "validating"}
            onClick={() => void runValidation(doc)}
          >
            重新校验
          </button>
        </Card>
        <Card label="提交作业">
          <p className="scenario-hint">把这个场景作为一个作业提交（single_run），完成后在「作业」页面查看。</p>
          <button
            type="button"
            disabled={submitState.kind === "submitting"}
            onClick={() => void submitJob(doc)}
          >
            {submitState.kind === "submitting" ? "正在提交…" : "提交作业"}
          </button>
          {submitState.kind === "refused" && (
            <>
              <p role="alert">作业被网关拒绝。</p>
              <p className="scenario-detail">
                原因（{submitState.code}）：{submitState.message}
              </p>
            </>
          )}
          {/* An unreachable gateway is the layout's notice to answer, not this page's. */}
        </Card>
      </div>
      <div className="scenario-columns">
        <div className="scenario-column">
          <Card label="画布">
            <SubCard label="添加节点">
              <div className="scenario-form-grid">
                <SelectField
                  label="新节点的画像"
                  value={paletteKey}
                  options={paletteChoices.map((choice) => ({ value: choice.value, label: choice.label }))}
                  blankLabel="（先选择一个画像）"
                  onCommit={setPaletteKey}
                />
                <button type="button" disabled={paletteKey === ""} onClick={addFromPalette}>
                  添加节点
                </button>
              </div>
            </SubCard>
            {nodeCount === 0 ? (
              <p className="scenario-hint">
                画布上还没有节点。先在「画像」里新增或复制一个画像，再在这里添加节点；画布是场景的俯视图，节点的高低在「高度（米）」里填写。
              </p>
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
          <Card label="文本视图">
            <p className="scenario-hint">
              整个场景文档（YAML 或 JSON）。画布和各个表单没有覆盖的部分——故障、干扰剪裁策略、数据绑定、插件绑定、remove_ids、输出级别——也在这里编辑，两边的修改互相跟随。
            </p>
            <label className="scenario-field">
              <span>场景文档</span>
              <textarea
                className="scenario-text"
                value={text}
                rows={22}
                spellCheck={false}
                onChange={(event) => onTextChange(event.target.value)}
              />
            </label>
            {textError !== null && <p role="alert">{textError}</p>}
          </Card>
        </div>
        <div className="scenario-column">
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
