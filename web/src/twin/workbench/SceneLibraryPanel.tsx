/**
 * The scene library, the files a scene travels in, and the runs (features 57, 58 and 59): the
 * scenes saved, the way to save the scene as it stands, to export it and bring one in, to give a
 * venue an appearance model, and the runs the user has made.
 *
 * A scene saved to the library is the scene as it stands — the scenario, the script of timed
 * actions and the venue version it names — and the library answers with the canonical digest of
 * its content, which is the scene's fingerprint.
 *
 * A file is never trusted because it came from this page. A scene brought in is read field by
 * field and refused whole unless it is a scene document, before any of it is sent to the gateway,
 * which then holds it to the frozen contract. An appearance model is taken only as a `.gltf` or
 * `.glb` file within the gateway's limit, and is sent as its bytes. What the page writes out is
 * kept from being read as something else: a cell that begins the way a spreadsheet formula does
 * is written so that a spreadsheet reads it as text.
 */

import { useCallback, useEffect, useState } from "react"
import type { ReactElement } from "react"
import { Download, ExternalLink } from "lucide-react"
import type { GatewayClient } from "../../api/gatewayClient"
import { Button, DataTable, FileField, Input, LabeledField, Panel, StatusTag, TextLink } from "../../ui/kit"
import type { TwinSceneBundleJson, TwinVenueJson, TwinVenueRefJson } from "../api/types"
import type { Toasts } from "../shared/ToastStack"
import {
  FileRefusedError,
  buildWorkbenchCsv,
  fetchRunHistory,
  gltfDownloadPath,
  gltfUploadProblem,
  saveScene,
  sceneExportDocument,
  sceneFileProblemWord,
  readSceneBundleFile,
  uploadVenueGltf,
  workbenchErrorMessage,
} from "./workbenchApi"
import type { RunSummaryJson, TwinSceneBundleSummaryJson } from "./workbenchApi"
import { draftBundle } from "./liveEditModel"
import type { WorkbenchDraft } from "./liveEditModel"
import { downloadText, fileText } from "./files"

export interface SceneLibraryProps {
  readonly client: GatewayClient
  readonly scenes: readonly TwinSceneBundleSummaryJson[]
  readonly draft: WorkbenchDraft | null
  /** The scene as it was opened, which a saved or exported scene is named after. */
  readonly base: { readonly bundleId: string; readonly description: string } | null
  /** The venue version the session's scene names now, with its digest. */
  readonly venueRef: TwinVenueRefJson | null
  readonly disabled: boolean
  /** The ids of the runs this workbench has shown, to tell them from the user's other runs. */
  readonly sessionRunIds: readonly string[]
  /** A scene was saved: the library is read again. */
  readonly onSaved: () => void
  /** A scene brought in as a file is opened, with the venue document the file carried if it did. */
  readonly onOpen: (bundle: TwinSceneBundleJson, venue: TwinVenueJson | null) => void
  readonly toasts: Toasts
  /** Drawn inside a drawer that already names the library: the library's panel draws no heading of its own. */
  readonly unheaded?: boolean
}

/** The scene library, the scene's files, the venue's appearance models and the runs. */
export function SceneLibraryPanel({
  client,
  scenes,
  draft,
  base,
  venueRef,
  disabled,
  sessionRunIds,
  onSaved,
  onOpen,
  toasts,
  unheaded = false,
}: SceneLibraryProps): ReactElement {
  const [name, setName] = useState("")
  const [fingerprint, setFingerprint] = useState<string | null>(null)
  const [runs, setRuns] = useState<readonly RunSummaryJson[] | null>(null)
  const [runsFailure, setRunsFailure] = useState<unknown>(null)
  const [runsAttempt, setRunsAttempt] = useState(0)
  const [model, setModel] = useState<{ readonly sha256: string; readonly sizeBytes: number } | null>(null)

  useEffect(() => {
    let current = true
    fetchRunHistory(client).then(
      (listed) => {
        if (current) {
          setRuns(listed)
          setRunsFailure(null)
        }
      },
      (error: unknown) => {
        if (current) {
          setRunsFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, runsAttempt, sessionRunIds.length])

  const sceneNow = useCallback(
    (title: string): TwinSceneBundleJson | null =>
      draft !== null && base !== null && venueRef !== null
        ? draftBundle(draft, { bundleId: base.bundleId, name: title, description: base.description }, venueRef)
        : null,
    [draft, base, venueRef],
  )

  const save = async (): Promise<void> => {
    const title = name.trim()
    if (title === "") {
      toasts.push({ tone: "warning", title: "请先给场景起个名字", body: "场景库按名称列出场景。" })
      return
    }
    const bundle = sceneNow(title)
    if (bundle === null) {
      return
    }
    try {
      const saved = await saveScene(client, bundle)
      setFingerprint(saved.sha256)
      toasts.push({ tone: "success", title: "场景已保存到场景库", body: `规范指纹：${saved.sha256.slice(0, 16)}…` })
      onSaved()
    } catch (error) {
      toasts.push({ tone: "error", title: "场景没有保存", body: workbenchErrorMessage(error) })
    }
  }

  const exportScene = (): void => {
    const bundle = sceneNow(name.trim() === "" ? (base?.bundleId ?? "scene") : name.trim())
    if (bundle !== null) {
      downloadText(`${bundle.bundle_id}.scene.json`, `${JSON.stringify(sceneExportDocument(draft?.venue ?? null, bundle), null, 2)}\n`, "application/json;charset=utf-8")
    }
  }

  const exportScript = (): void => {
    if (draft === null) {
      return
    }
    const csv = buildWorkbenchCsv(
      ["action_id", "kind", "at_s", "target_id"],
      draft.timeline.map((action) => ({ action_id: action.action_id, kind: action.kind, at_s: action.at_s, target_id: action.target_id })),
    )
    downloadText(`${base?.bundleId ?? "scene"}.timeline.csv`, csv, "text/csv;charset=utf-8")
  }

  /** A scene file brought in: read, and refused whole unless it is a scene document. */
  const takeSceneFile = async (file: File): Promise<void> => {
    let text: string
    try {
      text = await fileText(file)
    } catch {
      toasts.push({ tone: "error", title: "场景文件没有读取", body: "这个文件无法读取。" })
      return
    }
    const read = readSceneBundleFile(text)
    if (!read.ok) {
      toasts.push({ tone: "error", title: "这个文件不是可读取的场景文档", body: sceneFileProblemWord(read.problem) })
      return
    }
    onOpen(read.bundle, read.venue)
  }

  /** An appearance model: refused here unless it is a glTF file within the limit, then sent as its bytes. */
  const takeModel = async (file: File): Promise<void> => {
    const problem = gltfUploadProblem(file)
    if (problem !== null) {
      toasts.push({ tone: "error", title: "这个文件不是外观模型", body: problem })
      return
    }
    try {
      const stored = await uploadVenueGltf(fetch, venueRef?.venue_id ?? draft?.venue.venue_id ?? "", file)
      setModel({ sha256: stored.sha256, sizeBytes: stored.size_bytes })
      toasts.push({ tone: "success", title: "外观模型已存储", body: `按内容摘要 ${stored.sha256.slice(0, 16)}… 存储。` })
    } catch (error) {
      toasts.push({
        tone: "error",
        title: "外观模型没有上传",
        body: error instanceof FileRefusedError ? error.message : workbenchErrorMessage(error),
      })
    }
  }

  return (
    <section aria-label="场景库" className="flex min-w-0 flex-col gap-4">
      <Panel label="场景库" unheaded={unheaded} description={unheaded ? undefined : "平台与您保存的场景，各带规范输入指纹（sha256）。"}>
        {scenes.length === 0 ? (
          <p className="text-sm text-muted-foreground">场景库里还没有场景。</p>
        ) : (
          <DataTable caption="场景库" bare columns={["场景", ""]}>
            {scenes.map((summary) => (
              <tr key={summary.bundle_id} data-library-scene={summary.bundle_id}>
                {/* The scene's place and its fingerprint are named under its name: the library is
                    read in a drawer a few hundred pixels wide. */}
                <td className="min-w-0 text-foreground">
                  <span className="block truncate">{summary.name}</span>
                  <span className="block truncate font-mono text-xs text-muted-foreground" title={`${summary.venue_id}@${summary.venue_version} · ${summary.sha256}`}>
                    {summary.venue_id}@{summary.venue_version} · {summary.sha256.slice(0, 12)}…
                  </span>
                </td>
                <td>
                  <TextLink to={`/twin/workbench?bundle_id=${encodeURIComponent(summary.bundle_id)}`}>打开</TextLink>
                </td>
              </tr>
            ))}
          </DataTable>
        )}
      </Panel>

      <Panel label="保存、导出与导入" description="保存的是场景当前的样子：场景、定时动作与它所在的场所版本。">
        <div className="flex min-w-0 flex-col gap-3">
          <div className="flex flex-wrap items-end gap-3">
            <LabeledField label="场景名称" className="w-full max-w-xs">
              <Input value={name} disabled={disabled} onChange={(event) => setName(event.target.value)} />
            </LabeledField>
            <Button variant="outline" size="sm" disabled={disabled || draft === null} onClick={() => void save()}>
              保存到场景库
            </Button>
          </div>
          {fingerprint !== null && (
            <p role="status" aria-label="已保存场景的指纹" className="font-mono text-xs leading-5 text-foreground">
              {fingerprint}
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" icon={<Download />} disabled={disabled || draft === null} onClick={exportScene}>
              导出场景 JSON
            </Button>
            <Button variant="outline" size="sm" icon={<Download />} disabled={disabled || draft === null} onClick={exportScript}>
              导出时间轴 CSV
            </Button>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <FileField label="导入场景文件" accept=".json,application/json" onFile={(file) => void takeSceneFile(file)} />
            <FileField label="上传外观模型" accept=".gltf,.glb,model/gltf+json,model/gltf-binary" onFile={(file) => void takeModel(file)} />
          </div>
          <p role="status" aria-label="外观模型" className="text-xs leading-5 text-muted-foreground">
            {model === null
              ? `外观模型只接受 .gltf 或 .glb 文件，最大 32 MiB；按内容摘要存储。这个场所已关联 ${(draft?.venue.gltf_assets.length ?? 0)} 个外观模型。`
              : `已存储：${model.sha256.slice(0, 16)}…（${model.sizeBytes} 字节）`}
            {model !== null && (
              <>
                {" "}
                ·{" "}
                <a href={gltfDownloadPath(model.sha256)} download={`${model.sha256.slice(0, 16)}.gltf`} className="text-link underline-offset-4 hover:underline">
                  下载
                </a>
              </>
            )}
          </p>
          {draft !== null && draft.venue.gltf_assets.length > 0 && (
            <ul aria-label="已关联的外观模型" className="flex flex-col gap-1 text-xs">
              {draft.venue.gltf_assets.map((asset) => (
                <li key={asset.asset_sha256} className="font-mono">
                  {asset.asset_sha256.slice(0, 16)}…
                </li>
              ))}
            </ul>
          )}
        </div>
      </Panel>

      <Panel label="运行记录" description="您提交的运行，最新的在前；运行清单永久保存，可随时回看。">
        {runsFailure !== null ? (
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="text-destructive">{workbenchErrorMessage(runsFailure)}</span>
            <Button variant="outline" size="sm" onClick={() => setRunsAttempt((tries) => tries + 1)}>
              重试
            </Button>
          </div>
        ) : runs === null ? (
          <p className="text-sm text-muted-foreground">正在读取运行记录…</p>
        ) : runs.length === 0 ? (
          <p className="text-sm text-muted-foreground">还没有运行记录。</p>
        ) : (
          <DataTable caption="运行记录" bare columns={["运行", "场景", "状态", "置信级别", "来源", ""]}>
            {runs.map((run) => (
              <tr key={run.run_id} data-run-id={run.run_id}>
                <td className="font-mono text-xs">{run.run_id}</td>
                <td className="font-mono text-xs">{run.scenario_id}</td>
                <td>
                  <StatusTag tone={run.runner_state === "succeeded" ? "success" : "neutral"}>{run.runner_state}</StatusTag>
                </td>
                <td className="text-xs">{run.confidence_level}</td>
                <td className="text-xs">{sessionRunIds.includes(run.run_id) ? <StatusTag tone="processing">本次工作台</StatusTag> : "—"}</td>
                <td>
                  <TextLink to={`/twin/playback?run_id=${encodeURIComponent(run.run_id)}`}>
                    <ExternalLink aria-hidden="true" className="mr-1 inline size-3" />
                    回放
                  </TextLink>
                </td>
              </tr>
            ))}
          </DataTable>
        )}
      </Panel>
    </section>
  )
}
