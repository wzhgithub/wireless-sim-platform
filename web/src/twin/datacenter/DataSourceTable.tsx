/**
 * Where a run's data comes from, and what it may be trusted for (features 55, 60 and 69): a table
 * made from the run's own manifest — its scenario, its build plan, the engine, each asset it bound,
 * each table computed for it, each trace it wrote and each plugin it locked — each by digest, with
 * the channel authority the data can stand under and the run's ConfidenceLevel.
 *
 * Two things in it are read, not worked out. The channel authority of an asset is the asset's own:
 * whether it carries what a measured SINR trace needs. And how far the numbers may be trusted is
 * the ConfidenceLevel the platform gave the run, with the sentence that says what it holds for.
 */

import type { ReactElement } from "react"
import { DataTable, Panel } from "../../ui/kit"
import { confidenceBoundary, confidenceLevelOf } from "../shared/ConfidenceBadge"
import { confidenceLevelLabel } from "../../results/runData"
import { dataSourceRowsOf } from "./datacenterLogic"
import type { AssetSummaryJson, DataRunManifestJson } from "./datacenterApi"
import { shortDigest } from "./format"

/** The three ways a Radio Interface's channel may be authoritative, and what each one holds for. */
const AUTHORITY_MEANING: Readonly<Record<"physical_model" | "measured_loss_trace" | "measured_sinr_trace", string>> = {
  physical_model: "由物理模型计算",
  measured_loss_trace: "以实测的传播损耗轨迹为准",
  measured_sinr_trace: "以实测的 SINR 轨迹为准",
}

export interface DataSourceTableProps {
  readonly manifest: DataRunManifestJson | null
  readonly assets: readonly AssetSummaryJson[] | null
}

/** One thing a run's data comes from, as a row of the table. */
function SourceRow({ item, digest, authority, note, levelWord }: { readonly item: string; readonly digest: string | null; readonly authority: string | null; readonly note: string; readonly levelWord: string }): ReactElement {
  return (
    <tr>
      <td>{item}</td>
      <td className="font-mono text-xs" title={digest ?? undefined}>
        {shortDigest(digest, 12)}
      </td>
      <td className="font-mono text-xs">{authority === null ? "由射频接口声明" : authority}</td>
      <td>{levelWord}</td>
      <td className="text-muted-foreground">{note}</td>
    </tr>
  )
}

/** Where a run's data comes from, and how far each part may be trusted. */
export function DataSourceTable({ manifest, assets }: DataSourceTableProps): ReactElement {
  const level = manifest === null ? null : confidenceLevelOf(manifest.confidence_level)
  const levelWord = level === null ? (manifest?.confidence_level ?? "—") : confidenceLevelLabel(level)
  return (
    <Panel label="数据来源与适用范围" description="由这次运行的清单自动生成：每项数据的内容摘要、它能承载的信道权威模式，以及这次运行的置信级别。">
      {manifest === null ? (
        <p className="text-sm leading-6 text-muted-foreground">选定一次运行后，这里列出它的数据来源。</p>
      ) : (
        <>
          <DataTable caption="数据来源表" bare columns={["数据项", "sha256", "信道权威模式", "置信级别", "说明"]} tableClassName="text-xs">
            {dataSourceRowsOf(manifest, assets ?? []).map((row) => (
              <SourceRow key={row.item} item={row.item} digest={row.digest} authority={row.authority} note={row.note} levelWord={levelWord} />
            ))}
            <tr>
              <td className="font-medium">信道权威模式的三种取值</td>
              <td colSpan={2} className="font-mono text-xs">
                physical_model · measured_loss_trace · measured_sinr_trace
              </td>
              <td colSpan={2} className="text-muted-foreground">
                {AUTHORITY_MEANING.physical_model}；{AUTHORITY_MEANING.measured_loss_trace}；{AUTHORITY_MEANING.measured_sinr_trace}
                （需同时具备参考信号功率与噪声加干扰，或完整功率谱）。三种模式互斥；一次运行的输出本身不带权威模式，由场景中各射频接口的声明决定。
              </td>
            </tr>
          </DataTable>
          {level !== null && (
            <p className="text-sm leading-6 text-muted-foreground">
              这次运行的置信级别是「{levelWord}」：{confidenceBoundary(level)}
            </p>
          )}
        </>
      )}
    </Panel>
  )
}
