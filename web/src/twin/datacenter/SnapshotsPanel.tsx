/**
 * The snapshots of a twin session (feature 60): the state of a session saved at one virtual time —
 * the moment of the playback, the node chosen and the parameters as they stood — kept by the
 * gateway in its own store, to be restored later or downloaded.
 *
 * A Twin Snapshot is a view of a session and not a checkpoint of the engine: restoring one puts
 * the page back where the snapshot was taken, and changes nothing that was run. Only the session's
 * owner or an Administrator may save or delete one; the gateway answers anyone else with a refusal.
 */

import { useCallback, useEffect, useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Button, DataTable, EmptyState, Input, LabeledField, Panel, StatusTag, SuccessNotice } from "../../ui/kit"
import type { TwinSnapshotJson, TwinSnapshotResponseJson } from "../api/types"
import { jsonDocument, saveTextFile } from "./exports"
import { formatMeasure } from "./format"
import { deleteSnapshot, fetchSnapshot, fetchSnapshots, saveSnapshot } from "./datacenterApi"

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

/** What a page asks a snapshot to put back. */
export interface SnapshotState {
  readonly run_id: string | null
  readonly window_index: number
  readonly terminal_id: string | null
}

export interface SnapshotsPanelProps {
  /** The session whose snapshots are managed; empty when the address names none. */
  readonly sessionId: string
  /** The state saved with a new snapshot: where the page stands now. */
  readonly state: SnapshotState
  readonly simTimeS: number
  /** Puts the page back where a snapshot was taken. */
  readonly onRestore: (snapshot: TwinSnapshotJson) => void
}

/** The snapshots of a session: saved, listed, restored, downloaded and deleted. */
export function SnapshotsPanel({ sessionId, state, simTimeS, onRestore }: SnapshotsPanelProps): ReactElement {
  const client = useGatewayClient()
  const [attempt, setAttempt] = useState(0)
  const [snapshots, setSnapshots] = useState<readonly TwinSnapshotResponseJson[] | null>(null)
  const [readFailure, setReadFailure] = useState<Failure>(null)
  const [actionFailure, setActionFailure] = useState<Failure>(null)
  const [restored, setRestored] = useState<string | null>(null)
  const [removed, setRemoved] = useState<string | null>(null)
  const [name, setName] = useState("")
  const [simTime, setSimTime] = useState("")
  const [busy, setBusy] = useState(false)

  const reload = useCallback((): void => setAttempt((tries) => tries + 1), [])

  useEffect(() => {
    if (sessionId === "") {
      return
    }
    let current = true
    setReadFailure(null)
    fetchSnapshots(client, sessionId).then(
      (answer) => {
        if (current) {
          setSnapshots(answer.snapshots)
        }
      },
      (error: unknown) => {
        if (current) {
          setReadFailure(error)
          setSnapshots(null)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, sessionId, attempt])

  // The moment offered for a new snapshot follows the page until a person writes another.
  useEffect(() => {
    setSimTime(String(simTimeS))
  }, [simTimeS])

  const save = (): void => {
    const moment = Number(simTime)
    if (name.trim() === "" || simTime.trim() === "" || !Number.isFinite(moment) || moment < 0) {
      return
    }
    setBusy(true)
    setActionFailure(null)
    setRestored(null)
    setRemoved(null)
    saveSnapshot(client, {
      session_id: sessionId,
      name: name.trim(),
      run_id: state.run_id,
      sim_time_s: moment,
      state: { ...state, window_index: Math.max(0, state.window_index) },
    }).then(
      () => {
        setBusy(false)
        setName("")
        reload()
      },
      (error: unknown) => {
        setBusy(false)
        setActionFailure(error)
      },
    )
  }

  const restore = (snapshot: TwinSnapshotResponseJson): void => {
    setActionFailure(null)
    setRestored(null)
    fetchSnapshot(client, snapshot.snapshot.snapshot_id).then(
      (answer) => {
        onRestore(answer.snapshot)
        setRestored(answer.snapshot.name)
      },
      (error: unknown) => {
        setActionFailure(error)
      },
    )
  }

  const download = (snapshot: TwinSnapshotResponseJson): void => {
    setActionFailure(null)
    fetchSnapshot(client, snapshot.snapshot.snapshot_id).then(
      (answer) => {
        saveTextFile(`${answer.snapshot.snapshot_id}.json`, jsonDocument(answer), "application/json;charset=utf-8")
      },
      (error: unknown) => {
        setActionFailure(error)
      },
    )
  }

  const remove = (snapshot: TwinSnapshotResponseJson): void => {
    setActionFailure(null)
    setRemoved(null)
    deleteSnapshot(client, snapshot.snapshot.snapshot_id).then(
      () => {
        setRemoved(snapshot.snapshot.name)
        reload()
      },
      (error: unknown) => {
        setActionFailure(error)
      },
    )
  }

  return (
    <Panel label="快照" description="把会话在某一时刻的回放位置与所选终端存为快照，由网关持久保存；可随时恢复到页面、下载或删除。">
      {sessionId === "" ? (
        <EmptyState title="地址中没有给出要管理快照的会话。" hint="在地址中以 session_id 给出会话，例如 /twin/datacenter?session_id=session-1。" />
      ) : (
        <>
          {readFailure !== null && <ErrorNotice error={readFailure} headline="无法读取快照：" onRetry={reload} />}
          {snapshots === null && readFailure === null && <LoadingNotice label="正在读取快照…" />}
          {snapshots !== null &&
            (snapshots.length === 0 ? (
              <p className="text-sm leading-6 text-muted-foreground">这个会话还没有快照。</p>
            ) : (
              <DataTable caption="快照表" bare columns={["名称", "时刻", "运行", "保存时间", "操作"]} tableClassName="text-xs">
                {snapshots.map((snapshot) => (
                  <tr key={snapshot.snapshot.snapshot_id}>
                    <th scope="row" className="text-left font-normal">
                      {snapshot.snapshot.name}
                    </th>
                    <td className="cell-number">{formatMeasure(snapshot.snapshot.sim_time_s)} s</td>
                    <td className="font-mono">{snapshot.snapshot.run_id ?? "—"}</td>
                    <td className="font-mono text-muted-foreground">{snapshot.created_at}</td>
                    <td>
                      <span className="flex flex-wrap gap-1">
                        <Button variant="ghost" size="sm" aria-label={`恢复「${snapshot.snapshot.name}」`} onClick={() => restore(snapshot)}>
                          恢复
                        </Button>
                        <Button variant="ghost" size="sm" aria-label={`下载「${snapshot.snapshot.name}」`} onClick={() => download(snapshot)}>
                          下载
                        </Button>
                        <Button variant="ghost" size="sm" aria-label={`删除「${snapshot.snapshot.name}」`} onClick={() => remove(snapshot)}>
                          删除
                        </Button>
                      </span>
                    </td>
                  </tr>
                ))}
              </DataTable>
            ))}
          {restored !== null && <SuccessNotice>已恢复快照「{restored}」：页面回到它保存时的窗口与所选终端。</SuccessNotice>}
          {removed !== null && <p className="text-sm leading-6 text-muted-foreground">已删除快照「{removed}」。</p>}
          {actionFailure !== null && <ErrorNotice error={actionFailure} headline="网关拒绝了这次快照操作：" />}
          <form
            className="grid gap-x-6 gap-y-4 md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_auto]"
            onSubmit={(event) => {
              event.preventDefault()
              save()
            }}
          >
            <LabeledField label="快照名称" hint="保存这一刻的回放位置、所选终端与运行。">
              <Input value={name} required onChange={(event) => setName(event.target.value)} />
            </LabeledField>
            <LabeledField label="时刻（秒）" hint="快照对应的仿真时刻。">
              <Input type="number" inputMode="decimal" min={0} step={0.1} value={simTime} required onChange={(event) => setSimTime(event.target.value)} />
            </LabeledField>
            <div className="flex items-end">
              <Button type="submit" loading={busy}>
                保存快照
              </Button>
            </div>
          </form>
          <StatusTag tone="neutral">运行 {state.run_id ?? "—"} · 窗口 {state.window_index}</StatusTag>
        </>
      )}
    </Panel>
  )
}
