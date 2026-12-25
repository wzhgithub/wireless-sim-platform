/**
 * Why a metric moved (feature 32): the causal correlation analysis the platform makes of a run —
 * which events line up with a metric's falls, how closely, and what explains most of it.
 *
 * The report is the platform's own (`GET /api/v1/twin/runs/{run_id}/correlation`), and it is a
 * correlation: an event that happens whenever a metric falls is a candidate cause, not a proven
 * one, since both may follow from a third thing. The page says so beside every report.
 */

import { useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Button, DataTable, DescriptionList, LabeledField, Panel, SelectBox, StatusTag } from "../../ui/kit"
import type { DescriptionItem } from "../../ui/kit"
import type { CorrelationAnalysisResponseJson, PlaybackMetaJson } from "../api/types"
import { useTerminology } from "../terminology/TerminologyProvider"
import { correlationPath, fetchCorrelation } from "./datacenterApi"
import { formatMeasure } from "./format"

/** The metrics a report can be about, with the word each is shown in. */
export const CORRELATION_METRICS: readonly { readonly name: string; readonly word: string; readonly ofATerminal: boolean }[] = [
  { name: "delivery_ratio", word: "端到端送达率（全网）", ofATerminal: false },
  { name: "mean_sinr_db", word: "平均 SINR（全网）", ofATerminal: false },
  { name: "effective_throughput_mbps", word: "有效吞吐（单个终端）", ofATerminal: true },
  { name: "sinr_db", word: "SINR（单个终端）", ofATerminal: true },
  { name: "rsrp_dbm", word: "RSRP（单个终端）", ofATerminal: true },
]

/** The kinds of factor the platform weighs, in a word; one it has no word for is named as it wrote it. */
const FACTOR_WORD: Readonly<Record<string, string>> = {
  occlusion: "遮挡",
  handover: "小区切换",
  interference: "干扰",
  congestion: "拥塞",
  fault: "故障",
  control_decision: "控制决策",
}

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

export interface CorrelationPanelProps {
  readonly runId: string
  readonly meta: PlaybackMetaJson | null
}

/** Why a metric of one run moved, as the platform's report says. */
export function CorrelationPanel({ runId, meta }: CorrelationPanelProps): ReactElement {
  const client = useGatewayClient()
  const { t } = useTerminology()
  const [metric, setMetric] = useState("delivery_ratio")
  const [nodeId, setNodeId] = useState("")
  const [report, setReport] = useState<CorrelationAnalysisResponseJson | null>(null)
  const [failure, setFailure] = useState<Failure>(null)
  const [analysing, setAnalysing] = useState(false)

  const ofATerminal = CORRELATION_METRICS.find((candidate) => candidate.name === metric)?.ofATerminal ?? false
  const terminals = (meta?.nodes ?? []).filter((node) => node.role === "terminal")

  const analyse = (): void => {
    if (analysing || (ofATerminal && nodeId === "")) {
      return
    }
    setAnalysing(true)
    setFailure(null)
    fetchCorrelation(client, runId, { metric, node_id: ofATerminal ? nodeId : undefined }).then(
      (answer) => {
        setReport(answer)
        setAnalysing(false)
      },
      (error: unknown) => {
        setFailure(error)
        setAnalysing(false)
      },
    )
  }

  const factors = [...(report?.factors ?? [])].sort((earlier, later) => later.contribution - earlier.contribution)
  const items: DescriptionItem[] =
    report === null
      ? []
      : [
          { label: "指标", content: CORRELATION_METRICS.find((candidate) => candidate.name === report.metric)?.word ?? report.metric },
          ...(report.node_id === null ? [] : [{ label: t("Terminal Node"), content: <span className="font-mono text-sm">{report.node_id}</span> }]),
          ...(report.baseline_run_id === null ? [] : [{ label: "对照运行", content: <span className="font-mono text-sm">{report.baseline_run_id}</span> }]),
          ...(report.primary_factor === null ? [] : [{ label: "主要因子", content: FACTOR_WORD[report.primary_factor] ?? report.primary_factor }]),
        ]

  return (
    <Panel label="关联分析" description="一次运行里，哪些事件与某个指标的变化同步出现、相关程度多高，以及最能解释它的因子。">
      <div className="flex flex-wrap items-end gap-3">
        <LabeledField label="指标" className="w-64">
          <SelectBox value={metric} onChange={(event) => setMetric(event.target.value)}>
            {CORRELATION_METRICS.map((candidate) => (
              <option key={candidate.name} value={candidate.name}>
                {candidate.word}
              </option>
            ))}
          </SelectBox>
        </LabeledField>
        {ofATerminal && (
          <LabeledField label={`分析的${t("Terminal Node")}`} className="w-48">
            <SelectBox value={nodeId} onChange={(event) => setNodeId(event.target.value)}>
              <option value="">选择终端</option>
              {terminals.map((node) => (
                <option key={node.node_id} value={node.node_id}>
                  {node.node_id}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
        )}
        <Button loading={analysing} disabled={ofATerminal && nodeId === ""} onClick={analyse}>
          分析原因
        </Button>
      </div>
      {failure !== null && <ErrorNotice error={failure} headline="无法分析这次运行：" />}
      {analysing && <LoadingNotice label="正在分析这次运行…" />}
      {report !== null && (
        <>
          <p className="text-sm leading-6 text-foreground">{report.summary}</p>
          {items.length > 0 && <DescriptionList items={items} />}
          <DataTable caption="关联因子表" bare columns={["因子", "相关系数", "贡献", "节点", "解释", ""]} tableClassName="text-xs">
            {factors.map((factor) => (
              <tr key={factor.kind}>
                <td>{FACTOR_WORD[factor.kind] ?? factor.kind}</td>
                <td className="cell-number">{formatMeasure(factor.correlation)}</td>
                <td className="cell-number">{Math.round(factor.contribution * 100)}%</td>
                <td className="font-mono">{factor.node_id ?? "全网"}</td>
                <td className="text-muted-foreground">{factor.explanation}</td>
                <td>{report.primary_factor === factor.kind ? <StatusTag tone="processing">主要因子</StatusTag> : null}</td>
              </tr>
            ))}
          </DataTable>
        </>
      )}
      {report === null && !analysing && failure === null && (
        <p className="text-sm leading-6 text-muted-foreground">选一个指标并点击「分析原因」。报告路径：{correlationPath(runId)}。</p>
      )}
      <p className="text-xs leading-5 text-muted-foreground">相关不等于因果：与指标同步出现的事件是可能的原因，而非已证实的因果，两者也可能同出于第三个因素。</p>
    </Panel>
  )
}
