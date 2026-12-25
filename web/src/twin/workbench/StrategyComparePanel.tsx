/**
 * Which scheduler the stations' downlink runs, and the runs compared (features 49 and 50).
 *
 * A Radio Interface scheduled in Physical Resource Blocks (`mac.prb_ofdma.v1`) runs one of three
 * schedulers — round robin, proportional fairness, or priority. Choosing one here is a live edit of
 * every such interface, so its effect is estimated at once and recomputed exactly, and the run
 * before it stays as the one the new run is read against. The gateway's comparison puts the runs
 * side by side, each quantity with its distance from the baseline's.
 *
 * A scene whose stations are not scheduled in resource blocks has no scheduler to choose. Such a
 * scene can be given one: the stations' access interfaces are set to schedule in resource blocks
 * with a scheduler, which is a change to the scenario itself, so a session is opened on the scene
 * as it then stands.
 *
 * 「采纳为当前配置」 makes the scheduler of an earlier run the one the scene runs now, as a live
 * edit. Every number of a recommendation or a comparison that is an estimate says so.
 */

import { useCallback, useEffect, useRef, useState } from "react"
import type { ReactElement } from "react"
import type { GatewayClient } from "../../api/gatewayClient"
import { Button, DataTable, RadioChoice, StatusTag } from "../../ui/kit"
import type { CompareRunsResponseJson } from "./workbenchApi"
import { compareRuns, workbenchErrorMessage } from "./workbenchApi"
import { PRB_SCHEDULERS, prbInterfacesOf } from "./liveEditModel"
import type { PrbScheduler, WorkbenchDraft } from "./liveEditModel"
import type { SessionRun } from "./useLiveEditSession"

export interface StrategyCompareProps {
  readonly client: GatewayClient
  readonly draft: WorkbenchDraft
  readonly disabled: boolean
  /** Every exact run the workbench has shown, oldest first. */
  readonly runs: readonly SessionRun[]
  readonly activeRunId: string | null
  readonly baselineRunId: string | null
  /** The scheduler each run was made with, by the run's id. */
  readonly strategies: ReadonlyMap<string, PrbScheduler>
  readonly onChoose: (scheduler: PrbScheduler) => void
  /** Gives the stations a scheduler where they had none. */
  readonly onEnable: (scheduler: PrbScheduler) => void
}

const SCHEDULER_WORD: Readonly<Record<PrbScheduler, string>> = {
  rr: "等权轮询 RR",
  pf: "比例公平 PF",
  priority: "优先级优先",
}

/** The quantities of a comparison the table shows, and how each reads. */
const QUANTITIES: readonly (readonly [string, string, (value: number | null) => string])[] = [
  ["hop_delivery_ratio", "送达比", (value) => (value === null ? "—" : `${Math.round(value * 100)}%`)],
  ["mean_sinr_db", "平均 SINR", (value) => (value === null ? "—" : `${value.toFixed(1)} dB`)],
  ["effective_throughput_mbps", "有效吞吐", (value) => (value === null ? "—" : `${value.toFixed(2)} Mbit/s`)],
  ["packet_delivery_ratio", "分组送达率", (value) => (value === null ? "—" : `${Math.round(value * 100)}%`)],
]

/** The scheduler the stations run, the runs compared, and the way to adopt one of their schedulers. */
export function StrategyComparePanel({
  client,
  draft,
  disabled,
  runs,
  activeRunId,
  baselineRunId,
  strategies,
  onChoose,
  onEnable,
}: StrategyCompareProps): ReactElement {
  const [comparison, setComparison] = useState<CompareRunsResponseJson | null>(null)
  const [comparing, setComparing] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const generation = useRef(0)
  // A station the Live Site owns keeps its scheduler: only the others' can be chosen.
  const scheduled = prbInterfacesOf(draft).filter((item) => !draft.lockedNodeIds.includes(item.nodeId))
  const current: PrbScheduler = PRB_SCHEDULERS.find((scheduler) => scheduler === scheduled[0]?.scheduler) ?? "pf"
  const live = useRef({ activeRunId, baselineRunId, strategies })
  live.current = { activeRunId, baselineRunId, strategies }

  /** Puts the active run and the ones before it side by side, as the gateway compares them. */
  const compare = useCallback(
    async (runIds: readonly string[]): Promise<void> => {
      if (runIds.length === 0) {
        return
      }
      generation.current += 1
      const mine = generation.current
      setComparing(true)
      setFailure(null)
      try {
        const answer = await compareRuns(client, { run_ids: runIds, baseline_run_id: runIds[runIds.length - 1] })
        if (mine === generation.current) {
          setComparison(answer)
        }
      } catch (error) {
        if (mine === generation.current) {
          setFailure(workbenchErrorMessage(error))
        }
      } finally {
        if (mine === generation.current) {
          setComparing(false)
        }
      }
    },
    [client],
  )

  // A run made with another scheduler is compared with the one before it as soon as it is shown.
  const strategyRun = activeRunId !== null && strategies.has(activeRunId) ? activeRunId : null
  useEffect(() => {
    const { baselineRunId: before } = live.current
    if (strategyRun === null) {
      return
    }
    // The run before it comes first among the others, then the earlier runs made with a scheduler.
    const others = [...new Set([before, ...runs.map((run) => run.runId)])].filter(
      (runId): runId is string => runId !== null && runId !== strategyRun && strategies.get(runId) !== undefined,
    )
    void compare([strategyRun, ...others].slice(0, 3))
    // The comparison is made for each run a scheduler brings; the runs list is read as it stands then.
  }, [strategyRun])

  return (
    <section aria-label="调度策略" className="flex min-w-0 flex-col gap-3">
      <RadioChoice
        legend="PRB 调度策略"
        name="workbench-prb-scheduler"
        value={current}
        options={PRB_SCHEDULERS.map((scheduler) => ({ value: scheduler, label: SCHEDULER_WORD[scheduler] }))}
        disabled={disabled || scheduled.length === 0}
        onChange={onChoose}
      />
      {scheduled.length === 0 && (
        <div className="flex min-w-0 flex-col gap-2">
          <p className="text-sm text-muted-foreground">
            这个场景的基站没有用 mac.prb_ofdma.v1 调度，所以暂时没有可切换的 PRB 调度策略。可以为基站启用它：这是对场景本身的改动，工作台会按新的场景重新开会话并精确计算。
          </p>
          <div>
            <Button variant="outline" size="sm" disabled={disabled} onClick={() => onEnable("pf")}>
              在基站上启用 PRB 调度
            </Button>
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="outline"
          size="sm"
          disabled={disabled || comparing || activeRunId === null}
          onClick={() => void compare([activeRunId ?? "", ...(baselineRunId !== null && baselineRunId !== activeRunId ? [baselineRunId] : [])])}
        >
          对比运行
        </Button>
        <span className="text-xs leading-5 text-muted-foreground">
          对比的是各次运行全程的统计（由网关从运行记录中读出），与播放头所在的位置无关。
        </span>
      </div>
      {comparing && <p className="text-xs text-muted-foreground">正在对比运行…</p>}
      {failure !== null && <p className="text-sm text-destructive">{failure}</p>}
      {comparison !== null && (
        <DataTable caption="运行对比" bare columns={["运行", "调度策略", ...QUANTITIES.map(([, word]) => word), ""]}>
          {comparison.runs.map((run) => {
            const strategy = strategies.get(run.run_id)
            const isBaseline = run.run_id === comparison.baseline_run_id
            return (
              <tr key={run.run_id} data-compare-run={run.run_id} aria-selected={run.run_id === activeRunId}>
                <td className="font-mono text-xs">{run.run_id}</td>
                <td>
                  {strategy === undefined ? "—" : SCHEDULER_WORD[strategy]}
                  {isBaseline && <StatusTag tone="neutral">对照</StatusTag>}
                </td>
                {QUANTITIES.map(([metric, , read]) => (
                  <td key={metric} className="cell-number">
                    {read(run.metrics[metric] ?? null)}
                  </td>
                ))}
                <td>
                  {strategy !== undefined && run.run_id !== activeRunId && (
                    <Button variant="ghost" size="sm" disabled={disabled} aria-label={`采纳为当前配置 ${run.run_id}`} onClick={() => onChoose(strategy)}>
                      采纳为当前配置
                    </Button>
                  )}
                </td>
              </tr>
            )
          })}
        </DataTable>
      )}
      {comparison !== null && !comparison.comparable && (
        <p className="text-xs text-muted-foreground">这些运行不是在同一引擎、同一置信级别下做出的，数字不宜直接比较。</p>
      )}
    </section>
  )
}
