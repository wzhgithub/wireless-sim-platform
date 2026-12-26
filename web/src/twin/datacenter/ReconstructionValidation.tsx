/**
 * A reconstruction checked against measured data (feature 55): a measured sampling asset and a
 * historical run are paired with the registered algorithms' outputs, and the error of each
 * reconstruction — MAE, NMAE and RMSE — is listed by the method it belongs to.
 *
 * The errors are the algorithms' own, as the platform's comparison answers them: MC-FM scores four
 * ways of reconstructing a field against the field where it is truly known, and an algorithm set
 * beside an archived curve reports its distance from the curve. Each number says whether it was
 * modelled by the algorithm or read from the archive; nothing is scored in the console.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Button, CheckField, DataTable, LabeledField, Panel, SelectBox } from "../../ui/kit"
import type { AlgorithmBenchmarkResultJson, AlgorithmSummaryJson } from "../api/types"
import { fetchAlgorithms } from "../algorithms/algorithmsApi"
import { benchmarkInputOf } from "../algorithms/benchmarkInput"
import { compareAlgorithms } from "../algorithms/algorithmsApi"
import { CurveChart } from "../algorithms/CurvesChart"
import { originLabel } from "../algorithms/provenance"
import { assetDatasetName, fetchAssets, fetchRuns } from "./datacenterApi"
import type { AssetSummaryJson, RunSummaryJson } from "./datacenterApi"
import { errorRowsOf } from "./datacenterLogic"
import { formatWithUnit } from "./format"

/** How many of the newest runs are offered as the historical runs. */
const RUNS_OFFERED = 25

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

/** The historical runs offered, as the page reads them once. */
function useHistoricalRuns(): { readonly runs: readonly RunSummaryJson[] | null; readonly failure: Failure } {
  const client = useGatewayClient()
  const [runs, setRuns] = useState<readonly RunSummaryJson[] | null>(null)
  const [failure, setFailure] = useState<Failure>(null)
  useEffect(() => {
    let current = true
    fetchRuns(client, RUNS_OFFERED).then(
      (answer) => {
        if (current) {
          setRuns(answer)
        }
      },
      (error: unknown) => {
        if (current) {
          setFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client])
  return { runs, failure }
}

/** A reconstruction checked against a measured asset and a historical run. */
export function ReconstructionValidation(): ReactElement {
  const client = useGatewayClient()
  const { runs, failure: runsFailure } = useHistoricalRuns()
  const [assets, setAssets] = useState<readonly AssetSummaryJson[] | null>(null)
  const [algorithms, setAlgorithms] = useState<readonly AlgorithmSummaryJson[] | null>(null)
  const [readFailure, setReadFailure] = useState<Failure>(null)
  const [datasetName, setDatasetName] = useState("")
  const [chosenRunId, setChosenRunId] = useState("")
  const [chosenAlgorithms, setChosenAlgorithms] = useState<readonly string[]>([])
  const [results, setResults] = useState<readonly AlgorithmBenchmarkResultJson[] | null>(null)
  const [compareFailure, setCompareFailure] = useState<Failure>(null)
  const [comparing, setComparing] = useState(false)

  useEffect(() => {
    let current = true
    Promise.all([fetchAssets(client), fetchAlgorithms(client)]).then(
      ([assetAnswer, algorithmAnswer]) => {
        if (current) {
          setAssets(assetAnswer)
          setAlgorithms(algorithmAnswer.algorithms)
          // Every algorithm registered is checked, until a person leaves some out.
          setChosenAlgorithms(algorithmAnswer.algorithms.map((algorithm) => algorithm.algorithm_id))
          setReadFailure(null)
        }
      },
      (error: unknown) => {
        if (current) {
          setReadFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client])

  const dataset = (assets ?? []).find((asset) => assetDatasetName(asset) === datasetName) ?? null
  const rows = errorRowsOf(results ?? [])
  const nameOf = (algorithmId: string): string => algorithms?.find((algorithm) => algorithm.algorithm_id === algorithmId)?.name ?? algorithmId

  const validate = (): void => {
    if (chosenAlgorithms.length === 0 || comparing) {
      return
    }
    setComparing(true)
    setCompareFailure(null)
    compareAlgorithms(client, {
      algorithm_ids: chosenAlgorithms,
      input: benchmarkInputOf({ dataset, runId: chosenRunId === "" ? null : chosenRunId }),
      params: {},
    }).then(
      (answer) => {
        setResults(answer.results)
        setComparing(false)
      },
      (error: unknown) => {
        setCompareFailure(error)
        setComparing(false)
      },
    )
  }

  return (
    <Panel
      label="重构验证"
      description="把一份实测采样资产、一次历史运行与各注册算法的输出放到一起，按重构方法列出 MAE、NMAE 与 RMSE。"
      extra={
        <Button loading={comparing} disabled={chosenAlgorithms.length === 0} onClick={validate}>
          验证重构
        </Button>
      }
    >
      {readFailure !== null && <ErrorNotice error={readFailure} headline="无法读取资产与算法：" />}
      {runsFailure !== null && <ErrorNotice error={runsFailure} headline="无法读取历史运行：" />}
      {assets === null && readFailure === null && <LoadingNotice label="正在读取资产与算法…" />}
      {assets !== null && (
        <div className="grid gap-x-6 gap-y-4 md:grid-cols-2">
          <LabeledField label="实测采样资产" hint="一份实测采集的数据资产；算法以它作为对照。">
            <SelectBox value={datasetName} onChange={(event) => setDatasetName(event.target.value)}>
              <option value="">不绑定资产</option>
              {assets.map((asset) => (
                <option key={assetDatasetName(asset)} value={assetDatasetName(asset)}>
                  {`${assetDatasetName(asset)} · ${asset.kind}`}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
          <LabeledField label="历史运行" hint="一次已归档的运行；读取运行数据的算法以它为信道。">
            <SelectBox value={chosenRunId} onChange={(event) => setChosenRunId(event.target.value)}>
              <option value="">不绑定运行</option>
              {(runs ?? []).map((run) => (
                <option key={run.run_id} value={run.run_id}>
                  {`${run.run_id} · ${run.scenario_id}`}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
        </div>
      )}
      {algorithms !== null && (
        <fieldset className="flex flex-col gap-2">
          <legend className="mb-1 text-sm font-medium text-foreground">参与验证的算法</legend>
          <div className="flex flex-wrap gap-x-6 gap-y-2">
            {algorithms.map((algorithm) => (
              <CheckField
                key={algorithm.algorithm_id}
                label={algorithm.name}
                checked={chosenAlgorithms.includes(algorithm.algorithm_id)}
                onChange={(checked) =>
                  setChosenAlgorithms((current) =>
                    checked ? [...current, algorithm.algorithm_id] : current.filter((id) => id !== algorithm.algorithm_id),
                  )
                }
              />
            ))}
          </div>
        </fieldset>
      )}
      {compareFailure !== null && <ErrorNotice error={compareFailure} headline="无法验证这次重构：" />}
      {results !== null && (
        <>
          {rows.length === 0 ? (
            <p className="text-sm leading-6 text-muted-foreground">这些算法没有报告重构误差。</p>
          ) : (
            <DataTable caption="重构误差表" bare columns={["算法", "方法", "MAE", "NMAE", "RMSE", "来源"]} tableClassName="text-xs">
              {rows.map((row) => {
                const origins = [...new Set([row.mae, row.nmae, row.rmse].flatMap((metric) => (metric === undefined ? [] : [originLabel(metric.origin)])))]
                const cell = (metric: typeof row.mae): string => (metric === undefined ? "—" : formatWithUnit(metric.value, metric.unit))
                return (
                  <tr key={`${row.algorithmId}:${row.method}`}>
                    <td>{nameOf(row.algorithmId)}</td>
                    <td className="font-mono">{row.method}</td>
                    <td className="cell-number">{cell(row.mae)}</td>
                    <td className="cell-number">{cell(row.nmae)}</td>
                    <td className="cell-number">{cell(row.rmse)}</td>
                    <td className="text-muted-foreground">{origins.join("、")}</td>
                  </tr>
                )
              })}
            </DataTable>
          )}
          {results.flatMap((result) =>
            Object.entries(result.curves)
              .filter(([key, curve]) => key.includes("error") || curve.label.includes("error"))
              .map(([key, curve]) => (
                <CurveChart key={`${result.algorithm_id}:${key}`} name={curve.label === "" ? key : curve.label} unit={curve.unit} lines={[{ label: curve.label === "" ? key : curve.label, values: curve.values, origin: curve.origin }]} />
              )),
          )}
        </>
      )}
      {runs !== null && (
        <div className="flex flex-col gap-2">
          <h3 className="text-sm font-medium text-foreground">历史运行</h3>
          <DataTable caption="历史运行表" bare columns={["运行", "场景", "状态", "置信级别", "端到端送达率"]} tableClassName="text-xs">
            {runs.map((run) => (
              <tr key={run.run_id}>
                <td className="font-mono">{run.run_id}</td>
                <td className="font-mono">{run.scenario_id}</td>
                <td>{run.runner_state}</td>
                <td className="font-mono">{run.confidence_level}</td>
                <td className="cell-number">{formatWithUnit(run.metrics.e2e_delivery_ratio * 100, "%")}</td>
              </tr>
            ))}
          </DataTable>
        </div>
      )}
    </Panel>
  )
}
