/**
 * The environment panel (the propagation model, its exponent, the noise
 * figure and the ambient PSD) and the jammer panel (a waveform on one node's
 * interface, with its pulse parameters and its active times).
 *
 * The propagation model's parameters beyond the exponent, and waveform
 * parameters beyond the pulsed jammer's two, are edited in the text view:
 * those are the fields the platform's model references define per model.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { Button } from "../../ui/kit"
import { FoldCard, NumberField, SelectField, SubCard, TextField } from "./controls"
import { addJammer, interfaceIdsOf, removeJammer, updateEnvironment, updateJammer } from "./model"
import type { JammerSpec, KnownBundle, ScenarioDocument } from "./model"

// ---------------------------------------------------------------------------
// The environment
// ---------------------------------------------------------------------------

export interface EnvironmentSectionProps {
  readonly doc: ScenarioDocument
  apply(next: ScenarioDocument): void
}

export function EnvironmentSection({ doc, apply }: EnvironmentSectionProps): ReactElement {
  const environment = doc.common.environment
  const propagation = environment.propagation
  const exponent = propagation.params?.["exponent"]
  return (
    <FoldCard label="环境" active={false}>
      <div className="scenario-form-grid">
        <TextField
          label="传播模型"
          value={propagation.type}
          onCommit={(type) => apply(updateEnvironment(doc, { propagationType: type }))}
        />
        <TextField
          label="传播模型版本"
          value={propagation.version}
          onCommit={(version) => apply(updateEnvironment(doc, { propagationVersion: version }))}
        />
        <NumberField
          label="路径损耗指数"
          value={typeof exponent === "number" ? exponent : undefined}
          onCommit={(value) => apply(updateEnvironment(doc, { exponent: value }))}
        />
        <NumberField
          label="噪声系数（dB）"
          value={environment.noise_figure_db}
          onCommit={(value) => apply(updateEnvironment(doc, { noiseFigureDb: value }))}
        />
        <NumberField
          label="环境噪声功率谱密度（dBm/Hz）"
          value={environment.ambient_psd_dbm_hz}
          onCommit={(value) => apply(updateEnvironment(doc, { ambientPsdDbmHz: value }))}
        />
      </div>
      <p className="scenario-hint">传播模型的其他参数在「文本视图」里编辑。</p>
    </FoldCard>
  )
}

// ---------------------------------------------------------------------------
// Jammers
// ---------------------------------------------------------------------------

export interface JammerSectionProps {
  readonly doc: ScenarioDocument
  readonly bundles: readonly KnownBundle[]
  apply(next: ScenarioDocument): void
  readonly selectedJammerId: string | null
  onSelectJammer(jammerId: string | null): void
}

interface JammerFormState {
  readonly nodeId: string
  readonly interfaceId: string
  readonly waveformType: string
  readonly waveformVersion: string
  readonly pulsePeriodS: number
  readonly dutyCycle: number
  readonly startS: number
  readonly stopS: number | undefined
}

const JAMMER_WAVEFORM_TYPE = "jammer.pulsed.v1"

function waveformParam(jammer: JammerSpec, key: string, fallback: number): number {
  const value = jammer.waveform.params?.[key]
  return typeof value === "number" ? value : fallback
}

function stateOfJammer(jammer: JammerSpec): JammerFormState {
  return {
    nodeId: jammer.node_id,
    interfaceId: jammer.interface_id,
    waveformType: jammer.waveform.type,
    waveformVersion: jammer.waveform.version,
    pulsePeriodS: waveformParam(jammer, "pulse_period_s", 0.05),
    dutyCycle: waveformParam(jammer, "duty_cycle", 0.2),
    startS: jammer.start_s ?? 0,
    stopS: jammer.stop_s ?? undefined,
  }
}

function JammerFields({
  state,
  setState,
  nodeIds,
  interfaceIds,
}: {
  state: JammerFormState
  setState(next: JammerFormState): void
  nodeIds: readonly string[]
  interfaceIds: readonly string[]
}): ReactElement {
  return (
    <div className="scenario-form-grid">
      <SelectField
        label="节点"
        value={state.nodeId}
        options={nodeIds.map((id) => ({ value: id, label: id }))}
        blankLabel="（未选择）"
        onCommit={(nodeId) => setState({ ...state, nodeId, interfaceId: "" })}
      />
      <SelectField
        label="接口"
        value={state.interfaceId}
        options={interfaceIds.map((id) => ({ value: id, label: id }))}
        onCommit={(interfaceId) => setState({ ...state, interfaceId })}
      />
      <TextField label="波形类型" value={state.waveformType} onCommit={(waveformType) => setState({ ...state, waveformType })} />
      <TextField label="波形版本" value={state.waveformVersion} onCommit={(waveformVersion) => setState({ ...state, waveformVersion })} />
      <NumberField label="脉冲周期（秒）" value={state.pulsePeriodS} onCommit={(pulsePeriodS) => setState({ ...state, pulsePeriodS })} />
      <NumberField label="占空比" value={state.dutyCycle} onCommit={(dutyCycle) => setState({ ...state, dutyCycle })} />
      <NumberField label="开始时间（秒）" value={state.startS} onCommit={(startS) => setState({ ...state, startS })} />
      <NumberField label="结束时间（秒）" value={state.stopS} onCommit={(stopS) => setState({ ...state, stopS })} />
    </div>
  )
}

export function JammerSection({ doc, bundles, apply, selectedJammerId, onSelectJammer }: JammerSectionProps): ReactElement {
  const jammers = Object.values(doc.common.jammers ?? {})
  const selected = selectedJammerId !== null ? (jammers.find((jammer) => jammer.jammer_id === selectedJammerId) ?? null) : null
  const nodeIds = Object.keys(doc.common.nodes ?? {})
  const [addState, setAddState] = useState<JammerFormState>({
    nodeId: "",
    interfaceId: "",
    waveformType: JAMMER_WAVEFORM_TYPE,
    waveformVersion: "1.0.0",
    pulsePeriodS: 0.05,
    dutyCycle: 0.2,
    startS: 0,
    stopS: undefined,
  })
  const jammerOptions = jammers.map((jammer) => ({ value: jammer.jammer_id, label: jammer.jammer_id }))

  return (
    <FoldCard label="干扰机" active={selectedJammerId !== null}>
      <SelectField
        label="选择干扰机"
        value={selectedJammerId ?? ""}
        options={jammerOptions}
        blankLabel="（未选择干扰机）"
        onCommit={(value) => onSelectJammer(value === "" ? null : value)}
      />
      {nodeIds.length === 0 ? (
        <p className="scenario-hint">还没有节点：干扰机需要挂在某个节点的接口上，先添加节点。</p>
      ) : (
        <SubCard label="新建干扰机">
          <JammerFields
            state={addState}
            setState={setAddState}
            nodeIds={nodeIds}
            interfaceIds={interfaceIdsOf(doc, bundles, addState.nodeId)}
          />
          <Button
            variant="outline"
            disabled={addState.nodeId === ""}
            onClick={() => {
              const added = addJammer(doc, {
                nodeId: addState.nodeId,
                interfaceId:
                  addState.interfaceId === "" ? (interfaceIdsOf(doc, bundles, addState.nodeId)[0] ?? "rf0") : addState.interfaceId,
                waveformType: addState.waveformType,
                waveformVersion: addState.waveformVersion,
                pulsePeriodS: addState.pulsePeriodS,
                dutyCycle: addState.dutyCycle,
                startS: addState.startS,
                stopS: addState.stopS ?? null,
              })
              apply(added.document)
              onSelectJammer(added.jammerId)
            }}
          >
            添加干扰机
          </Button>
        </SubCard>
      )}
      {selected !== null && (
        <SelectedJammerForm
          doc={doc}
          bundles={bundles}
          apply={apply}
          jammer={selected}
          onDeleted={() => onSelectJammer(null)}
        />
      )}
    </FoldCard>
  )
}

/** The selected jammer's form: every change commits through the model at once. */
function SelectedJammerForm({
  doc,
  bundles,
  apply,
  jammer,
  onDeleted,
}: {
  doc: ScenarioDocument
  bundles: readonly KnownBundle[]
  apply(next: ScenarioDocument): void
  jammer: JammerSpec
  onDeleted(): void
}): ReactElement {
  const [state, setState] = useState<JammerFormState>(stateOfJammer(jammer))
  useEffect(() => {
    setState(stateOfJammer(jammer))
  }, [jammer])
  const commit = (next: JammerFormState): void => {
    setState(next)
    apply(
      updateJammer(doc, jammer.jammer_id, {
        nodeId: next.nodeId,
        interfaceId: next.interfaceId,
        waveformType: next.waveformType,
        waveformVersion: next.waveformVersion,
        pulsePeriodS: next.pulsePeriodS,
        dutyCycle: next.dutyCycle,
        startS: next.startS,
        stopS: next.stopS ?? null,
      }),
    )
  }
  return (
    <SubCard label="选中干扰机">
      <JammerFields
        state={state}
        setState={commit}
        nodeIds={Object.keys(doc.common.nodes ?? {})}
        interfaceIds={interfaceIdsOf(doc, bundles, state.nodeId)}
      />
      <div className="scenario-actions">
        <Button variant="destructive"
          onClick={() => {
            apply(removeJammer(doc, jammer.jammer_id))
            onDeleted()
          }}
        >
          删除选中干扰机
        </Button>
      </div>
    </SubCard>
  )
}
