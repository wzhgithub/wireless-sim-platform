/**
 * The Live Site's data as it reaches the platform (feature 61): the page of the Realtime Ingest.
 *
 * A stream is chosen or configured; events a person has offline are previewed and pushed to it;
 * and from then on the page follows the stream's socket, where every event arrives bound to a
 * node of the scenario. A node stands where its newest report put it, each of its readings says it
 * was measured live, and the events the platform refused are one opening away with their reasons.
 * The pollers that make the gateway fetch a stream are an Administrator's alone.
 */

import { useCallback, useEffect, useState } from "react"
import type { ReactElement } from "react"
import { useSearchParams } from "react-router-dom"
import { useGatewayClient, useSession } from "../../session/SessionContext"
import { Button, DescriptionList, Panel } from "../../ui/kit"
import type { DescriptionItem } from "../../ui/kit"
import type { RealtimeStreamResponseJson } from "../api/types"
import { ToastStack } from "../shared/ToastStack"
import { EventUploadPanel } from "./EventUploadPanel"
import { LiveBindingPanel } from "./LiveBindingPanel"
import { PollerPanel } from "./PollerPanel"
import { RejectionsDrawer } from "./RejectionsDrawer"
import { StreamConfigPanel } from "./StreamConfigPanel"
import { fetchStreams } from "./realtimeApi"
import { useRealtimeStream } from "./useRealtimeStream"

/** The stream a page is opened on, as its address names one. */
const STREAM_PARAMETER = "stream_id"

/** The page of the Realtime Ingest: the Live Site's data as it arrives. */
export function RealtimePage(): ReactElement {
  const client = useGatewayClient()
  const { user, resolving } = useSession()
  const [searchParams] = useSearchParams()
  const [attempt, setAttempt] = useState(0)
  const [streams, setStreams] = useState<readonly RealtimeStreamResponseJson[] | null>(null)
  const [failure, setFailure] = useState<unknown>(null)
  const [chosenId, setChosenId] = useState<string | null>(searchParams.get(STREAM_PARAMETER))
  const [drawerOpen, setDrawerOpen] = useState(false)

  const reload = useCallback((): void => setAttempt((tries) => tries + 1), [])

  useEffect(() => {
    let current = true
    setFailure(null)
    fetchStreams(client).then(
      (answer) => {
        if (current) {
          setStreams(answer.streams)
        }
      },
      (error: unknown) => {
        if (current) {
          setFailure(error)
          setStreams(null)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, attempt])

  // The stream followed is the one named in the address, else the first the user may read.
  const streamId = chosenId !== null ? chosenId : (streams?.[0]?.config.stream_id ?? "")
  const followed = streams?.find((stream) => stream.config.stream_id === streamId) ?? null
  const live = useRealtimeStream(streamId === "" ? null : streamId)

  const followedItems: DescriptionItem[] =
    followed === null
      ? []
      : [
          { label: "事件来源", content: followed.config.source_kind === "live_field" ? "现场实时" : "回放" },
          { label: "有效期", content: `${followed.config.stale_after_ms} 毫秒` },
          { label: "未来容差", content: `${followed.config.future_tolerance_ms} 毫秒` },
          {
            label: "绑定映射",
            content: `${Object.keys(followed.config.binding_map.raw_to_node_id).length} 个对象、${Object.keys(followed.config.binding_map.raw_to_interface_id).length} 个接口`,
          },
          { label: "状态", content: followed.config.enabled ? "启用" : "停用" },
        ]

  return (
    <div className="flex min-w-0 flex-col gap-6">
      <StreamConfigPanel
        streams={streams}
        failure={failure}
        value={streamId}
        onSelect={setChosenId}
        onReload={reload}
        onSaved={(saved) => {
          setStreams((current) => [...(current ?? []).filter((stream) => stream.config.stream_id !== saved.config.stream_id), saved])
          setChosenId(saved.config.stream_id)
        }}
      />

      {followed !== null && (
        <Panel label="所选数据流" description="这条数据流现在如何对待它的事件。">
          <DescriptionList items={followedItems} />
        </Panel>
      )}

      <EventUploadPanel stream={followed?.config ?? null} counts={live.counts} noteCounts={live.noteCounts} />

      <LiveBindingPanel live={live} snapshot={live.snapshot} />

      {streamId !== "" && (
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="outline" aria-expanded={drawerOpen} onClick={() => setDrawerOpen((open) => !open)}>
            {drawerOpen ? "收起拒绝明细" : "查看拒绝明细"}
          </Button>
          <Button variant="ghost" onClick={live.refresh}>
            重新读取数据流状态
          </Button>
        </div>
      )}
      {drawerOpen && streamId !== "" && <RejectionsDrawer streamId={streamId} onClose={() => setDrawerOpen(false)} />}

      {/* Who may set up a poller is known only once the gateway has said who is signed in. */}
      {!resolving && user?.is_admin === true && streams !== null && <PollerPanel streams={streams} />}
      <ToastStack />
    </div>
  )
}
