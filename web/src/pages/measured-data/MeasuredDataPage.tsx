/**
 * The 实测数据 page: the signed-in user's ingested assets as a table — each with
 * its id, its version, its kind, when it was ingested, whether a measured SINR
 * trace can use it (it carries a reference signal power and a noise floor or a
 * full PSD — the evidence a MEASURED_SINR_TRACE interface needs), and the way
 * to download its canonical Parquet file — and the form that uploads one raw
 * export: the file, the adapter (chosen from the gateway's names, each with a
 * sentence on what it reads), the asset id and version, the Binding Map as
 * JSON, and optionally an alignment policy. The upload is a multipart request,
 * which the JSON-only gateway client cannot send, so the page sends it through
 * its own module with the same credentials and CSRF header; the gateway's
 * refusals — a malformed export, a file too large, an id and version that
 * already exist — are shown in Chinese with the gateway's detail.
 */

import { useCallback, useEffect, useState } from "react"
import type { ReactElement } from "react"
import { EmptyNotice, ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { GatewayError, GatewayUnreachableError } from "../../api/gatewayClient"
import { formatUtcTime } from "../../results/metrics"
import { useGatewayClient } from "../../session/SessionContext"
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
import "./measured-data.css"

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
    <section className="measured-data-page">
      <h1>实测数据</h1>
      {error !== null && <ErrorNotice error={error} onRetry={() => void load()} />}
      {assets === null && error === null && <LoadingNotice label="正在加载实测数据…" />}
      {assets !== null && assets.length === 0 && (
        <EmptyNotice title="还没有实测数据" hint="上传一个实测数据文件并导入后，它会出现在这里。" />
      )}
      {assets !== null && assets.length > 0 && <AssetTable assets={assets} />}
      <UploadCard onIngested={() => void load()} />
    </section>
  )
}

/** The assets as one table: what each is, what a SINR trace can do with it, and its file. */
function AssetTable({ assets }: { assets: AssetSummaryJson[] }): ReactElement {
  return (
    <table className="data-table assets-table">
      <caption>实测数据</caption>
      <thead>
        <tr>
          <th scope="col">编号</th>
          <th scope="col">版本</th>
          <th scope="col">类型</th>
          <th scope="col">导入时间</th>
          <th scope="col">可用于实测 SINR 回放</th>
          <th scope="col">操作</th>
        </tr>
      </thead>
      <tbody>
        {assets.map((asset) => (
          <AssetRow key={`${asset.asset_id}@${asset.version}`} asset={asset} />
        ))}
      </tbody>
    </table>
  )
}

/** One row of the assets listing. */
function AssetRow({ asset }: { asset: AssetSummaryJson }): ReactElement {
  return (
    <tr>
      <td>{asset.asset_id}</td>
      <td>{asset.version}</td>
      <td>{adapterOptionOf(asset.kind).label}</td>
      <td>{formatUtcTime(asset.created_at)}</td>
      <td>{asset.usable_as_measured_sinr_trace ? "是" : "否"}</td>
      <td>
        <a
          href={assetDownloadPath(asset.asset_id, asset.version)}
          download
          aria-label={`下载 ${asset.asset_id} ${asset.version} 的数据文件`}
        >
          下载
        </a>
      </td>
    </tr>
  )
}

/** The upload form: one raw export in, one of the user's assets out. */
function UploadCard({ onIngested }: { onIngested: () => void }): ReactElement {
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
    <section aria-label="上传实测数据" className="form-card">
      <h2>上传实测数据</h2>
      <p className="form-card-hint">
        上传一份采集数据（原始导出），选好读取它的适配器，导入为你自己的数据资产；导入的数据只归你使用。
      </p>
      <p className="form-card-hint">单个文件最大 256 MiB，超过上限的文件会被网关拒绝。</p>
      <label className="form-field">
        <span>实测数据文件（CSV、JSON 或 Parquet）</span>
        <input
          type="file"
          accept=".csv,.json,.parquet,text/csv,application/json,application/octet-stream"
          onChange={(event) => {
            setFile(event.target.files?.[0] ?? null)
            setDraftError(null)
          }}
        />
      </label>
      <label className="form-field">
        <span>数据适配器</span>
        <select
          value={adapter}
          onChange={(event) => {
            setAdapter(event.target.value)
          }}
        >
          {ADAPTER_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </label>
      {chosenAdapter.purpose !== "" && (
        <p className="form-card-hint" role="note">
          {chosenAdapter.purpose}
        </p>
      )}
      <label className="form-field">
        <span>数据资产编号</span>
        <input type="text" value={assetId} onChange={(event) => setAssetId(event.target.value)} />
      </label>
      <label className="form-field">
        <span>版本</span>
        <input type="text" value={version} onChange={(event) => setVersion(event.target.value)} />
      </label>
      <label className="form-field">
        <span>绑定映射（JSON）</span>
        <textarea
          rows={3}
          value={bindingMapJson}
          onChange={(event) => setBindingMapJson(event.target.value)}
        />
      </label>
      <label className="form-field">
        <span>对齐策略（JSON，可选）</span>
        <textarea
          rows={3}
          value={alignmentJson}
          onChange={(event) => setAlignmentJson(event.target.value)}
        />
      </label>
      {draftError !== null && <p className="form-error">{draftError}</p>}
      {ingested && <p role="status">导入成功。</p>}
      {uploadError !== null && <UploadErrorNotice error={uploadError} onRetry={() => void submit()} />}
      <button type="button" onClick={() => void submit()} disabled={uploading}>
        {uploading ? "正在导入…" : "上传并导入"}
      </button>
    </section>
  )
}

/**
 * What the page shows when an upload was refused: the page's own sentence for
 * the reason (each refusal of an upload names one), the gateway's message as
 * detail, and a way to try again. A dead network renders nothing of its own —
 * the layout's notice is the way back.
 */
function UploadErrorNotice({ error, onRetry }: { error: unknown; onRetry: () => void }): ReactElement {
  if (error instanceof GatewayUnreachableError) {
    return <></>
  }
  const detail = error instanceof GatewayError && error.message !== "" ? error.message : null
  return (
    <section className="request-error">
      <p role="status">{uploadRefusalMessage(error)}</p>
      {detail !== null && <p className="error-detail">网关返回：{detail}</p>}
      <button type="button" onClick={onRetry}>
        重试
      </button>
    </section>
  )
}
