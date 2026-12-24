/**
 * The profile panel: the scenario's own node profiles, editable in a form;
 * the 新增画像 button that starts a new one; and the copy of a Scenario
 * Preset bundle's profile, which is how a read-only preset profile becomes
 * the user's own and can then be changed.
 */

import { useState } from "react"
import type { ReactElement } from "react"
import { Button } from "../../ui/kit"
import { FoldCard, NumberField, SelectField, SubCard, TextField } from "./controls"
import {
  CHANNEL_MODES,
  CHANNEL_MODE_LABELS,
  NODE_ROLES,
  ROLE_LABELS,
  addProfile,
  addProfileInterface,
  copyPresetProfileIntoDocument,
  defaultProfile,
  referencedBundles,
  removeProfile,
  removeProfileInterface,
  uniqueId,
  updateProfile,
  updateProfileInterface,
  updateProfileMobility,
} from "./model"
import type { KnownBundle, NodeProfileSpec, RadioInterfaceSpec, ScenarioDocument } from "./model"

export interface ProfileSectionProps {
  readonly doc: ScenarioDocument
  readonly bundles: readonly KnownBundle[]
  apply(next: ScenarioDocument): void
  readonly selectedProfileId: string | null
  onSelectProfile(profileId: string | null): void
}

const ROLE_OPTIONS = NODE_ROLES.map((role) => ({ value: role, label: ROLE_LABELS[role] ?? role }))
const CHANNEL_MODE_OPTIONS = CHANNEL_MODES.map((mode) => ({ value: mode, label: CHANNEL_MODE_LABELS[mode] ?? mode }))

export function ProfileSection({ doc, bundles, apply, selectedProfileId, onSelectProfile }: ProfileSectionProps): ReactElement {
  const ownProfiles = doc.common.node_profiles ?? {}
  const selected = selectedProfileId !== null ? (ownProfiles[selectedProfileId] ?? null) : null
  const ownOptions = Object.keys(ownProfiles).map((id) => ({ value: id, label: id }))

  // The preset profiles the scenario's references bring, offered read-only to copy.
  const copyChoices: { value: string; label: string }[] = []
  for (const bundle of referencedBundles(doc, bundles)) {
    for (const id of Object.keys(bundle.profiles)) {
      copyChoices.push({ value: `${bundle.presetId}@${bundle.version}|${id}`, label: `${bundle.presetId} · ${id}` })
    }
  }
  const [copyChoice, setCopyChoice] = useState("")

  return (
    <FoldCard label="画像" active={selectedProfileId !== null}>
      <div className="scenario-form-grid">
        <SelectField
          label="选择画像"
          value={selectedProfileId ?? ""}
          options={ownOptions}
          blankLabel="（未选择画像）"
          onCommit={(value) => onSelectProfile(value === "" ? null : value)}
        />
        <Button
          variant="outline"
          onClick={() => {
            const id = uniqueId(Object.keys(ownProfiles), "profile-")
            apply(addProfile(doc, defaultProfile(id)))
            onSelectProfile(id)
          }}
        >
          新增画像
        </Button>
      </div>
      {selected !== null && <ProfileForm doc={doc} apply={apply} profileId={selected.profile_id} profile={selected} />}
      <SubCard label="复制预设包画像">
        {copyChoices.length === 0 ? (
          <p className="scenario-hint">场景还没有引用场景预设包；在「预设包」里添加引用后，这里会列出预设包带来的画像。</p>
        ) : (
          <div className="scenario-form-grid">
            <SelectField
              label="选择要复制的预设包画像"
              value={copyChoice}
              options={copyChoices}
              blankLabel="（未选择）"
              onCommit={setCopyChoice}
            />
            <Button
              variant="outline"
              disabled={copyChoice === ""}
              onClick={() => {
                const [bundleKey, profileId] = copyChoice.split("|")
                const [presetId, version] = (bundleKey ?? "").split("@")
                const bundle = bundles.find(
                  (candidate) => candidate.presetId === presetId && candidate.version === version,
                )
                const profile = bundle?.profiles[profileId ?? ""]
                if (bundle !== undefined && profile !== undefined) {
                  const copied = copyPresetProfileIntoDocument(doc, profile)
                  apply(copied.document)
                  onSelectProfile(copied.profileId)
                  setCopyChoice("")
                }
              }}
            >
              复制为自有画像
            </Button>
          </div>
        )}
        <p className="scenario-hint">预设包带来的画像是只读的：复制一份成为自己的画像后才能修改。</p>
      </SubCard>
    </FoldCard>
  )
}

function InterfaceFields({
  doc,
  apply,
  profileId,
  index,
  iface,
}: {
  doc: ScenarioDocument
  apply(next: ScenarioDocument): void
  profileId: string
  index: number
  iface: RadioInterfaceSpec
}): ReactElement {
  const edit = (changes: Partial<RadioInterfaceSpec>): void => {
    apply(updateProfileInterface(doc, profileId, index, changes))
  }
  return (
    <fieldset className="scenario-interface">
      <legend>
        接口 {index + 1}（{iface.interface_id}）
      </legend>
      <div className="scenario-form-grid">
        <TextField label="接口编号" value={iface.interface_id} onCommit={(interface_id) => edit({ interface_id })} />
        <NumberField label="中心频率（Hz）" value={iface.band_center_hz} onCommit={(band_center_hz) => edit({ band_center_hz })} />
        <NumberField label="带宽（Hz）" value={iface.bandwidth_hz} onCommit={(bandwidth_hz) => edit({ bandwidth_hz })} />
        <NumberField label="发射功率（dBm）" value={iface.tx_power_dbm} onCommit={(tx_power_dbm) => edit({ tx_power_dbm })} />
        <SelectField
          label="信道模式"
          value={iface.channel_mode ?? "physical_model"}
          options={CHANNEL_MODE_OPTIONS}
          onCommit={(channel_mode) => edit({ channel_mode })}
        />
        <TextField label="天线模型" value={iface.antenna.type} onCommit={(type) => edit({ antenna: { ...iface.antenna, type } })} />
        <TextField
          label="天线模型版本"
          value={iface.antenna.version}
          onCommit={(version) => edit({ antenna: { ...iface.antenna, version } })}
        />
        <TextField
          label="协议栈模型"
          value={iface.protocol_stack.type}
          onCommit={(type) => edit({ protocol_stack: { ...iface.protocol_stack, type } })}
        />
        <TextField
          label="协议栈模型版本"
          value={iface.protocol_stack.version}
          onCommit={(version) => edit({ protocol_stack: { ...iface.protocol_stack, version } })}
        />
      </div>
      <div className="scenario-actions">
        <Button variant="destructive" onClick={() => apply(removeProfileInterface(doc, profileId, index))}>
          删除此接口
        </Button>
      </div>
    </fieldset>
  )
}

function ProfileForm({
  doc,
  apply,
  profileId,
  profile,
}: {
  doc: ScenarioDocument
  apply(next: ScenarioDocument): void
  profileId: string
  profile: NodeProfileSpec
}): ReactElement {
  return (
    <SubCard label="选中画像">
      <div className="scenario-form-grid">
        <TextField label="画像编号" value={profile.profile_id} disabled />
        <SelectField
          label="角色"
          value={profile.role}
          options={ROLE_OPTIONS}
          onCommit={(role) => apply(updateProfile(doc, profileId, { role }))}
        />
        <TextField
          label="移动模型"
          value={profile.mobility.type}
          onCommit={(type) => apply(updateProfileMobility(doc, profileId, { type }))}
        />
        <TextField
          label="移动模型版本"
          value={profile.mobility.version}
          onCommit={(version) => apply(updateProfileMobility(doc, profileId, { version }))}
        />
      </div>
      {profile.interfaces.map((iface, index) => (
        <InterfaceFields key={`${profileId}-${index}`} doc={doc} apply={apply} profileId={profileId} index={index} iface={iface} />
      ))}
      <div className="scenario-actions">
        <Button variant="outline" onClick={() => apply(addProfileInterface(doc, profileId))}>
          添加接口
        </Button>
        <Button variant="destructive" onClick={() => apply(removeProfile(doc, profileId))}>
          删除画像
        </Button>
      </div>
    </SubCard>
  )
}
