/**
 * The preset panel: the Scenario Preset bundles the console knows (the ones
 * the repository ships, and any the user pastes or uploads here), registering
 * one for the submission through POST /api/v1/presets, and the preset
 * references the scenario carries.
 *
 * The gateway answers a preset listing with ids, versions and digests only —
 * no contents — so a bundle's contents reach the panel by being shipped with
 * the console or by the user pasting its document here; see `shipped.ts` and
 * the notes the panel shows.
 */

import { useCallback, useEffect, useRef, useState } from "react"
import type { ReactElement } from "react"
import { TextArea } from "../../ui/kit"
import { GatewayError, GatewayUnreachableError } from "../../api/gatewayClient"
import { useGatewayClient } from "../../session/SessionContext"
import { Button, FileField, LabeledField, StatusTag } from "../../ui/kit"
import { FoldCard, SelectField, SubCard, readTextFile } from "./controls"
import { addPresetRef, parseBundleDocument, removePresetRef } from "./model"
import type { KnownBundle, ScenarioDocument } from "./model"

/** The PresetSummary the gateway's preset routes answer with. */
interface PresetSummary {
  readonly preset_id: string
  readonly version: string
  readonly sha256: string
}

/** A registration the gateway refused, shown inside the bundle's own card. */
interface RegisterFailure {
  readonly label: string
  readonly code: string
  readonly message: string
}

export interface PresetSectionProps {
  readonly doc: ScenarioDocument
  readonly bundles: readonly KnownBundle[]
  setBundles(next: readonly KnownBundle[]): void
  apply(next: ScenarioDocument): void
}

export function PresetSection({ doc, bundles, setBundles, apply }: PresetSectionProps): ReactElement {
  const client = useGatewayClient()
  const [registered, setRegistered] = useState<readonly PresetSummary[] | null>(null)
  const [registeredFailed, setRegisteredFailed] = useState(false)
  const [reloadTick, setReloadTick] = useState(0)

  const readRegistered = useCallback((): void => {
    setRegisteredFailed(false)
    client
      .request<readonly PresetSummary[]>("GET", "/api/v1/presets")
      .then((list) => setRegistered(list))
      .catch((error) => {
        // An unreachable gateway is the layout's notice to answer, not this panel's.
        if (!(error instanceof GatewayUnreachableError)) {
          setRegisteredFailed(true)
        }
      })
  }, [client])
  useEffect(() => {
    readRegistered()
  }, [readRegistered, reloadTick])

  const [registeringLabel, setRegisteringLabel] = useState<string | null>(null)
  const [registerError, setRegisterError] = useState<RegisterFailure | null>(null)

  const registerBundle = async (bundle: KnownBundle): Promise<void> => {
    setRegisteringLabel(bundle.label)
    setRegisterError(null)
    try {
      await client.request<PresetSummary>("POST", "/api/v1/presets", { preset: bundle.document })
      setReloadTick((tick) => tick + 1)
    } catch (error) {
      if (!(error instanceof GatewayUnreachableError)) {
        if (error instanceof GatewayError) {
          setRegisterError({ label: bundle.label, code: error.code, message: error.message })
        } else {
          setRegisterError({ label: bundle.label, code: "", message: error instanceof Error ? error.message : String(error) })
        }
      }
    } finally {
      setRegisteringLabel(null)
    }
  }

  const [pasteText, setPasteText] = useState("")
  const [pasteError, setPasteError] = useState<string | null>(null)
  const [pasteNotice, setPasteNotice] = useState<string | null>(null)
  const [bundleFileName, setBundleFileName] = useState<string | null>(null)
  // Counts the picks the field has handed over, so a slow read that lands
  // after a newer one writes nothing of the older pick into the panel.
  const readSequence = useRef(0)

  const addBundleText = (text: string, label: string): boolean => {
    setPasteError(null)
    setPasteNotice(null)
    const parsed = parseBundleDocument(text, label)
    if (!parsed.ok) {
      setPasteError(parsed.error)
      return false
    }
    const bundle: KnownBundle = { ...parsed.bundle, label: `预设包 ${parsed.bundle.presetId}` }
    setBundles([...bundles.filter((candidate) => candidate.presetId !== bundle.presetId || candidate.version !== bundle.version), bundle])
    setPasteNotice(`已添加预设包：${bundle.label}（${bundle.presetId}@${bundle.version}）。`)
    setPasteText("")
    return true
  }

  const readBundleFile = async (file: File): Promise<void> => {
    const pick = ++readSequence.current
    let text: string
    try {
      text = await readTextFile(file)
    } catch {
      if (pick !== readSequence.current) {
        return
      }
      setBundleFileName(null)
      setPasteError("文件读不出来，请换一个文件试试。")
      return
    }
    if (pick !== readSequence.current) {
      return
    }
    if (!addBundleText(text, file.name)) {
      setBundleFileName(null)
    }
  }

  const isRegistered = (bundle: KnownBundle): boolean =>
    registered?.some((summary) => summary.preset_id === bundle.presetId && summary.version === bundle.version) ?? false

  const refs = doc.common.preset_refs ?? []
  const [refChoice, setRefChoice] = useState("")

  return (
    <FoldCard label="预设包" active={false}>
      <p className="scenario-hint">
        场景预设包带来画像和控制策略，场景通过引用使用它们。注册后的预设包才能被作业使用。
      </p>
      {registeredFailed ? (
        <p role="alert">读取已注册预设包失败。</p>
      ) : registered === null ? (
        <p role="status">正在读取已注册的预设包…</p>
      ) : (
        <p>网关上已注册 {registered.length} 个预设包版本。</p>
      )}
      {registeredFailed && (
        <Button variant="outline" onClick={readRegistered}>
          重试
        </Button>
      )}
      {bundles.map((bundle) => (
        <SubCard key={`${bundle.presetId}@${bundle.version}`} label={bundle.label}>
          <p className="font-mono text-xs text-muted-foreground">
            {bundle.presetId} · 版本 {bundle.version}
          </p>
          <p>
            <StatusTag tone={isRegistered(bundle) ? "success" : "neutral"}>
              {isRegistered(bundle) ? "已注册" : "尚未注册"}
            </StatusTag>
          </p>
          <div>
            <Button
              variant="outline"
              disabled={registeringLabel !== null}
              onClick={() => void registerBundle(bundle)}
            >
              {registeringLabel === bundle.label ? "正在注册…" : "注册此预设包"}
            </Button>
          </div>
          {registerError?.label === bundle.label && (
            <>
              <p role="alert">预设包注册失败。</p>
              <p className="scenario-detail">
                原因（{registerError.code}）：{registerError.message}
              </p>
            </>
          )}
        </SubCard>
      ))}
      <SubCard label="添加自有预设包">
        <FileField
          label="预设包文件"
          accept=".yaml,.yml,.json,application/json,text/plain"
          fileName={bundleFileName}
          onFile={(file) => {
            setBundleFileName(file.name)
            void readBundleFile(file)
          }}
        />
        <LabeledField label="预设包文档">
          <TextArea
            className="scenario-paste"
            value={pasteText}
            rows={8}
            spellCheck={false}
            onChange={(event) => setPasteText(event.target.value)}
          />
        </LabeledField>
        <Button variant="outline" disabled={pasteText.trim() === ""} onClick={() => addBundleText(pasteText, "粘贴的文档")}>
          解析预设包文档
        </Button>
        {pasteError !== null && <p role="alert">{pasteError}</p>}
        {pasteNotice !== null && <p role="status">{pasteNotice}</p>}
      </SubCard>
      <SubCard label="场景引用的预设包">
        {refs.length === 0 ? (
          <p className="scenario-hint">场景还没有引用任何预设包。</p>
        ) : (
          <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
            {refs.map((ref) => (
              <li key={`${ref.preset_id}@${ref.version}`} className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-sm">{ref.preset_id}@{ref.version}</span>
                <Button variant="destructive" size="sm" onClick={() => apply(removePresetRef(doc, ref))}>
                  删除引用
                </Button>
              </li>
            ))}
          </ul>
        )}
        <div className="scenario-form-grid">
          <SelectField
            label="选择要引用的预设包"
            value={refChoice}
            options={bundles.map((bundle) => ({
              value: `${bundle.presetId}@${bundle.version}`,
              label: bundle.label,
            }))}
            blankLabel="（未选择）"
            onCommit={setRefChoice}
          />
          <Button
            variant="outline"
            disabled={refChoice === ""}
            onClick={() => {
              const [presetId, version] = refChoice.split("@")
              if (presetId !== undefined && version !== undefined) {
                apply(addPresetRef(doc, { preset_id: presetId, version }))
                setRefChoice("")
              }
            }}
          >
            添加引用
          </Button>
        </div>
      </SubCard>
      <p className="scenario-hint">
        提示：网关只列出已注册预设包的编号和版本；要在别的场景里使用某个预设包的画像，把它的文档粘贴到上面即可。
      </p>
    </FoldCard>
  )
}
