/**
 * The 实测数据 page: the signed-in user's ingested assets — each with its id,
 * its version, its kind (as a quiet badge), when it was ingested, whether a
 * measured SINR trace can use it (it carries a reference signal power and a
 * noise floor or a full PSD — the evidence a MEASURED_SINR_TRACE interface
 * needs), and the way to download its canonical Parquet file — and the form
 * that uploads one raw export and turns it into one of the user's assets.
 *
 * The page leads with the list, which is what a person comes to see. The upload
 * form stands beside it only where the list keeps room beside it — from a
 * window of 1536px — in a column of its own at the right; on a narrower window
 * it follows the list, no wider than a form reads well across, so the form
 * never fills the first screen ahead of the data. The list's table is never
 * wider than its panel: its columns take only the room their one value needs,
 * and an id too long for the room left breaks inside its cell.
 *
 * The page is built from the console's parts: its heading, a panel
 * for the list and its table, a panel for the form with its short fields side by
 * side and its main action at the foot on the right, the fields with their
 * labels, the browser's own drop-down list drawn as the console draws an input,
 * the shared loading, empty and refusal notices, and a status for what a SINR
 * trace can use. The upload is a multipart request, which the JSON-only gateway
 * client cannot send, so the page sends it through its own module with the same
 * credentials and CSRF header; the gateway's refusals — a malformed export, a
 * file too large, an id and version that already exist — are shown in Chinese
 * with the gateway's detail.
 */

import { useCallback, useEffect, useState } from "react"
import type { ReactElement } from "react"
import { Input, SuccessNotice, TextArea } from "../../ui/kit"
import { GatewayError, GatewayUnreachableError } from "../../api/gatewayClient"
import { EmptyNotice, ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { formatUtcTime } from "../../results/metrics"
import { useGatewayClient } from "../../session/SessionContext"
import {
  AlertNotice,
  Badge,
  Button,
  DataTable,
  FileField,
  FormActions,
  LabeledField,
  PageHeader,
  Panel,
  SelectBox,
  StatusTag,
  TextAnchor,
} from "../../ui/kit"
import type { AssetSummaryJson, AssetUploadDraft } from "./measuredDataApi"
import {
  ADAPTER_OPTIONS,
  adapterOptionOf,
  assetDownloadPath,
  fetchAssets,
  uploadAsset,
  uploadDraftError,
  uploadRefusalMessage,
} from "./measuredDataApi"

/** The 实测数据 page. */
export function MeasuredDataPage(): ReactElement {
  const client = useGatewayClient()
  const [assets, setAssets] = useState<AssetSummaryJson[] | null>(null)
  const [error, setError] = useState<unknown>(null)

  const load = useCallback(async (): Promise<void> => {
    try {
      setAssets(await fetchAssets(client))
      setError(null)
    } catch (caught) {
      setError(caught)
    }
  }, [client])

  useEffect(() => {
    void load()
  }, [load])

  return (
    <section className="flex min-w-0 flex-col gap-6">
      <PageHeader
        title="实测数据"
        description="把一份采集数据导入为您自己的数据资产，以及查看您已导入的实测数据。"
      />
      {/* The list has the whole width of the page until the window is wide enough for it to keep
          room beside the form: from 1536px, where its six columns have 800px beside the 26rem
          form. Below that it had 704px at 1440 and 544px at 1280, and its table was wider than its
          panel. The form follows the list on those windows. */}
      <div className="grid min-w-0 items-start gap-6 2xl:grid-cols-[minmax(0,1fr)_26rem]">
        <div className="flex min-w-0 flex-col gap-6">
          {error !== null && <ErrorNotice error={error} onRetry={() => void load()} />}
          {assets === null && error === null && <LoadingNotice label="正在加载实测数据…" />}
          {assets !== null && assets.length === 0 && (
            <EmptyNotice title="还没有实测数据" hint="上传一个实测数据文件并导入后，它会出现在这里。" />
          )}
          {assets !== null && assets.length > 0 && (
            <Panel label="数据资产" description="您已导入的数据资产，每一条都可以下载它的 Parquet 文件。" flush>
              <DataTable
                bare
                caption="实测数据"
                // Every column but the first is only as wide as the one value it holds, kept on one
                // line (`w-px` with the header's own rule and the cell's): the room the panel has
                // beyond them belongs to the id. An id that does not fit breaks inside its cell
                // (the stylesheet's rule for a machine's name), so the table is never wider than
                // its panel and 下载 is never pushed out of view.
                columns={[
                  { label: "编号" },
                  { label: "版本", className: "w-px" },
                  { label: "类型", className: "w-px" },
                  { label: "导入时间", className: "w-px" },
                  { label: "可用于实测 SINR 回放", className: "w-px" },
                  { label: "操作", className: "w-px" },
                ]}
              >
                {assets.map((asset) => (
                  <AssetRow key={`${asset.asset_id}@${asset.version}`} asset={asset} />
                ))}
              </DataTable>
            </Panel>
          )}
        </div>
        <UploadPanel onIngested={() => void load()} />
      </div>
    </section>
  )
}

/** One row of the assets listing: what each is, what a SINR trace can do with it, and its file. */
function AssetRow({ asset }: { asset: AssetSummaryJson }): ReactElement {
  return (
    <tr>
      <td className="cell-code">{asset.asset_id}</td>
      <td className="cell-code whitespace-nowrap">{asset.version}</td>
      <td className="whitespace-nowrap">
        <Badge tone="outline">{adapterOptionOf(asset.kind).label}</Badge>
      </td>
      <td className="whitespace-nowrap">{formatUtcTime(asset.created_at)}</td>
      <td className="whitespace-nowrap">
        <StatusTag tone={asset.usable_as_measured_sinr_trace ? "success" : "neutral"}>
          {asset.usable_as_measured_sinr_trace ? "是" : "否"}
        </StatusTag>
      </td>
      <td className="whitespace-nowrap">
        <TextAnchor
          href={assetDownloadPath(asset.asset_id, asset.version)}
          download
          aria-label={`下载 ${asset.asset_id} ${asset.version} 的数据文件`}
        >
          下载
        </TextAnchor>
      </td>
    </tr>
  )
}

/** The upload form: one raw export in, one of the user's assets out. */
function UploadPanel({ onIngested }: { onIngested: () => void }): ReactElement {
  const [file, setFile] = useState<File | null>(null)
  const [adapter, setAdapter] = useState(ADAPTER_OPTIONS[0]?.value ?? "trajectory_attitude")
  const [assetId, setAssetId] = useState("")
  const [version, setVersion] = useState("1.0.0")
  const [bindingMapJson, setBindingMapJson] = useState("{}")
  const [alignmentJson, setAlignmentJson] = useState("")
  const [draftError, setDraftError] = useState<string | null>(null)
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState<unknown>(null)
  const [ingested, setIngested] = useState(false)

  function draft(): AssetUploadDraft {
    return { file, adapter, assetId, version, bindingMapJson, alignmentJson }
  }

  async function submit(): Promise<void> {
    setIngested(false)
    setUploadError(null)
    const problem = uploadDraftError(draft())
    if (problem !== null) {
      setDraftError(problem)
      return
    }
    setDraftError(null)
    setUploading(true)
    try {
      await uploadAsset(fetch, draft())
      setIngested(true)
      setFile(null)
      setAssetId("")
      setBindingMapJson("{}")
      setAlignmentJson("")
      onIngested()
    } catch (caught) {
      setUploadError(caught)
    } finally {
      setUploading(false)
    }
  }

  const chosenAdapter = adapterOptionOf(adapter)

  return (
    <Panel
      label="上传实测数据"
      description="上传一份采集数据（原始导出），选好读取它的适配器，导入为你自己的数据资产；导入的数据只归你使用。"
      // Under the list the form keeps to a measure a form reads well across, instead of
      // stretching the width of the page; beside the list it is its column's whole width.
      className="max-w-3xl 2xl:max-w-none"
    >
      {/* The form is one column: its short fields stand side by side where the column has room. */}
      <div className="flex min-w-0 flex-col gap-4">
        <p className="text-xs leading-5 text-muted-foreground">单个文件最大 256 MiB，超过上限的文件会被网关拒绝。</p>
        <div className="grid gap-4 sm:grid-cols-2">
          <FileField
            label="实测数据文件（CSV、JSON 或 Parquet）"
            accept=".csv,.json,.parquet,text/csv,application/json,application/octet-stream"
            className="sm:col-span-2"
            fileName={file === null ? null : file.name}
            onFile={(file) => {
              setFile(file)
              setDraftError(null)
            }}
          />
          <LabeledField
            label="数据适配器"
            className="sm:col-span-2"
            hint={chosenAdapter.purpose === "" ? undefined : chosenAdapter.purpose}
          >
            <SelectBox value={adapter} onChange={(event) => setAdapter(event.target.value)}>
              {ADAPTER_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
          <LabeledField label="数据资产编号">
            <Input
              type="text"
              value={assetId}
              placeholder="例如 my-link-loss"
              onChange={(event) => setAssetId(event.target.value)}
            />
          </LabeledField>
          <LabeledField label="版本">
            <Input type="text" value={version} onChange={(event) => setVersion(event.target.value)} />
          </LabeledField>
          <LabeledField label="绑定映射（JSON）" className="sm:col-span-2">
            <TextArea lines={3} value={bindingMapJson} onChange={(event) => setBindingMapJson(event.target.value)} />
          </LabeledField>
          <LabeledField label="对齐策略（JSON，可选）" className="sm:col-span-2">
            <TextArea
              lines={3}
              value={alignmentJson}
              onChange={(event) => setAlignmentJson(event.target.value)}
            />
          </LabeledField>
        </div>
        {draftError !== null && <p role="alert" className="text-sm text-destructive">{draftError}</p>}
        {ingested && (
          <SuccessNotice>导入成功。</SuccessNotice>
        )}
        {uploadError !== null && <UploadErrorNotice error={uploadError} onRetry={() => void submit()} />}
        {/* The form's main action is at its foot, on the right. */}
        <FormActions>
          <Button onClick={() => void submit()} disabled={uploading}>
            {uploading ? "正在导入…" : "上传并导入"}
          </Button>
        </FormActions>
      </div>
    </Panel>
  )
}

/**
 * What the page shows when an upload was refused: the page's own sentence for
 * the reason (each refusal of an upload names one), the gateway's message as
 * detail, and a way to try again — the console's alert, as every page's own
 * refusal. A dead network renders nothing of its own — the layout's notice is
 * the way back.
 */
function UploadErrorNotice({ error, onRetry }: { error: unknown; onRetry: () => void }): ReactElement {
  if (error instanceof GatewayUnreachableError) {
    return <></>
  }
  const detail = error instanceof GatewayError && error.message !== "" ? error.message : null
  return (
    <AlertNotice onRetry={onRetry}>
      <p>{uploadRefusalMessage(error)}</p>
      {detail !== null && (
        <p className="mt-1 text-xs leading-5 break-words text-muted-foreground">网关返回：{detail}</p>
      )}
    </AlertNotice>
  )
}
