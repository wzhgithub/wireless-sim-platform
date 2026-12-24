/**
 * The side panels that edit the topology: the node panel (name, profile,
 * position, subnets), the link panel (its two interfaces and its role), and
 * the traffic flow panel (rate, times, packet size, MCS).
 *
 * Each panel shows a list select for what there is, a form for a new entry,
 * and — once something is selected — a form for it. The forms commit through
 * the editor's model operations and never hold document state of their own.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { Button } from "../../ui/kit"
import { FoldCard, NumberField, SelectField, SubCard, TextField } from "./controls"
import {
  LINK_ROLES,
  LINK_ROLE_LABELS,
  addFlow,
  addLink,
  documentToCanvas,
  interfaceIdsOf,
  moveNode,
  nodePositionOf,
  profileChoices,
  removeFlow,
  removeLink,
  removeNode,
  renameNode,
  setNodePositionZ,
  setNodeProfile,
  setNodeSubnets,
  updateFlow,
  updateLink,
} from "./model"
import type { KnownBundle, ScenarioDocument } from "./model"

/** What every topology panel needs to read the document and commit a change. */
export interface SectionProps {
  readonly doc: ScenarioDocument
  readonly bundles: readonly KnownBundle[]
  /** Commits an editor change: the document and the text view both follow. */
  apply(next: ScenarioDocument): void
}

function nodeOptions(doc: ScenarioDocument): { value: string; label: string }[] {
  return Object.keys(doc.common.nodes ?? {}).map((id) => ({ value: id, label: id }))
}

// ---------------------------------------------------------------------------
// Nodes
// ---------------------------------------------------------------------------

export interface NodeSectionProps extends SectionProps {
  readonly selectedNodeId: string | null
  onSelectNode(nodeId: string | null): void
}

export function NodeSection({ doc, bundles, apply, selectedNodeId, onSelectNode }: NodeSectionProps): ReactElement {
  const nodes = doc.common.nodes ?? {}
  const selected = selectedNodeId !== null ? (nodes[selectedNodeId] ?? null) : null
  const [renameDraft, setRenameDraft] = useState(selected?.node_id ?? "")
  const [renameError, setRenameError] = useState<string | null>(null)
  useEffect(() => {
    setRenameDraft(selected?.node_id ?? "")
    setRenameError(null)
  }, [selected?.node_id])

  const position = nodePositionOf(selected ?? undefined)

  const commitRename = (): void => {
    if (selected === null) {
      return
    }
    const next = renameNode(doc, selected.node_id, renameDraft)
    if (next === doc) {
      setRenameError("无法重命名：编号不能为空，也不能与其他节点重复。")
      return
    }
    setRenameError(null)
    apply(next)
    onSelectNode(renameDraft.trim())
  }

  return (
    <FoldCard label="节点" active={selectedNodeId !== null}>
      <SelectField
        label="选择节点"
        value={selectedNodeId ?? ""}
        options={nodeOptions(doc)}
        blankLabel="（未选择节点）"
        onCommit={(value) => onSelectNode(value === "" ? null : value)}
      />
      {selected === null ? (
        <p className="scenario-hint">在上方选择一个节点，或在画布上点选它，修改它的编号、画像、位置和子网。</p>
      ) : (
        <SubCard label="选中节点">
          <div className="scenario-form-grid">
            <TextField label="节点编号" value={renameDraft} onCommit={setRenameDraft} />
            <Button variant="outline" onClick={commitRename}>
              重命名
            </Button>
            <SelectField
              label="节点画像"
              value={profileChoices(doc, bundles).find((choice) => choice.profileId === selected.profile_id)?.key ?? ""}
              options={profileChoices(doc, bundles).map((choice) => ({ value: choice.key, label: choice.label }))}
              onCommit={(key) => {
                const choice = profileChoices(doc, bundles).find((candidate) => candidate.key === key)
                if (choice !== undefined) {
                  apply(setNodeProfile(doc, selected.node_id, choice.profileId))
                }
              }}
            />
            <NumberField
              label="坐标 X（米）"
              value={position[0]}
              onCommit={(x) => apply(moveNode(doc, selected.node_id, x, position[1]))}
            />
            <NumberField
              label="坐标 Y（米）"
              value={position[1]}
              onCommit={(y) => apply(moveNode(doc, selected.node_id, position[0], y))}
            />
            <NumberField
              label="高度（米）"
              value={position[2]}
              onCommit={(z) => apply(setNodePositionZ(doc, selected.node_id, z))}
            />
            <TextField
              label="子网（逗号分隔）"
              value={(selected.subnet_ids ?? []).join(",")}
              onCommit={(value) => apply(setNodeSubnets(doc, selected.node_id, value.split(",")))}
            />
          </div>
          {renameError !== null && <p role="alert">{renameError}</p>}
          <div className="scenario-actions">
            <Button variant="destructive" onClick={() => { apply(removeNode(doc, selected.node_id)); onSelectNode(null) }}>
              删除节点
            </Button>
          </div>
        </SubCard>
      )}
    </FoldCard>
  )
}

// ---------------------------------------------------------------------------
// Links
// ---------------------------------------------------------------------------

export interface LinkSectionProps extends SectionProps {
  readonly selectedLinkId: string | null
  onSelectLink(linkId: string | null): void
}

export function LinkSection({ doc, bundles, apply, selectedLinkId, onSelectLink }: LinkSectionProps): ReactElement {
  const links = Object.values(doc.common.logical_links ?? {})
  const selected = selectedLinkId !== null ? (links.find((link) => link.link_id === selectedLinkId) ?? null) : null
  const [addSrc, setAddSrc] = useState("")
  const [addDst, setAddDst] = useState("")
  const [addRole, setAddRole] = useState<string>("access")
  const [addSrcIface, setAddSrcIface] = useState("")
  const [addDstIface, setAddDstIface] = useState("")
  useEffect(() => {
    setAddSrcIface(interfaceIdsOf(doc, bundles, addSrc)[0] ?? "")
  }, [doc, bundles, addSrc])
  useEffect(() => {
    setAddDstIface(interfaceIdsOf(doc, bundles, addDst)[0] ?? "")
  }, [doc, bundles, addDst])
  const linkOptions = links.map((link) => ({ value: link.link_id, label: link.link_id }))
  const chosen = documentToCanvas(doc).edges.find((edge) => edge.id === selected?.link_id)
  const roleOptions = LINK_ROLES.map((role) => ({ value: role, label: LINK_ROLE_LABELS[role] ?? role }))

  return (
    <FoldCard label="链路" active={selectedLinkId !== null}>
      <SelectField
        label="选择链路"
        value={selectedLinkId ?? ""}
        options={linkOptions}
        blankLabel="（未选择链路）"
        onCommit={(value) => onSelectLink(value === "" ? null : value)}
      />
      <SubCard label="新建链路">
        <div className="scenario-form-grid">
          <SelectField label="起点节点" value={addSrc} options={nodeOptions(doc)} blankLabel="（未选择）" onCommit={setAddSrc} />
          <SelectField
            label="起点接口"
            value={addSrcIface}
            options={interfaceIdsOf(doc, bundles, addSrc).map((id) => ({ value: id, label: id }))}
            onCommit={setAddSrcIface}
          />
          <SelectField label="终点节点" value={addDst} options={nodeOptions(doc)} blankLabel="（未选择）" onCommit={setAddDst} />
          <SelectField
            label="终点接口"
            value={addDstIface}
            options={interfaceIdsOf(doc, bundles, addDst).map((id) => ({ value: id, label: id }))}
            onCommit={setAddDstIface}
          />
          <SelectField label="角色" value={addRole} options={roleOptions} onCommit={setAddRole} />
        </div>
        <Button
          variant="outline"
          disabled={addSrc === "" || addDst === "" || addSrc === addDst}
          onClick={() => {
            const added = addLink(doc, {
              srcNodeId: addSrc,
              srcInterfaceId: addSrcIface === "" ? "rf0" : addSrcIface,
              dstNodeId: addDst,
              dstInterfaceId: addDstIface === "" ? "rf0" : addDstIface,
              linkRole: addRole,
            })
            apply(added.document)
            onSelectLink(added.linkId)
          }}
        >
          添加链路
        </Button>
      </SubCard>
      {selected !== null && (
        <SubCard label="选中链路">
          <p className="scenario-hint">
            {chosen !== undefined ? `距离：${chosen.label}` : "两个端点之一已不存在，这条链路会在校验时报错。"}
          </p>
          <div className="scenario-form-grid">
            <SelectField
              label="角色"
              value={selected.link_role ?? "access"}
              options={roleOptions}
              onCommit={(role) => apply(updateLink(doc, selected.link_id, { linkRole: role }))}
            />
            <SelectField
              label="源接口"
              value={selected.src_interface_id}
              options={interfaceIdsOf(doc, bundles, selected.src_node_id).map((id) => ({ value: id, label: id }))}
              onCommit={(iface) => apply(updateLink(doc, selected.link_id, { srcInterfaceId: iface }))}
            />
            <SelectField
              label="目标接口"
              value={selected.dst_interface_id}
              options={interfaceIdsOf(doc, bundles, selected.dst_node_id).map((id) => ({ value: id, label: id }))}
              onCommit={(iface) => apply(updateLink(doc, selected.link_id, { dstInterfaceId: iface }))}
            />
          </div>
          <div className="scenario-actions">
            <Button variant="destructive"
              onClick={() => {
                apply(removeLink(doc, selected.link_id))
                onSelectLink(null)
              }}
            >
              删除选中链路
            </Button>
          </div>
        </SubCard>
      )}
    </FoldCard>
  )
}

// ---------------------------------------------------------------------------
// Traffic flows
// ---------------------------------------------------------------------------

export interface FlowSectionProps extends SectionProps {
  readonly selectedFlowId: string | null
  onSelectFlow(flowId: string | null): void
}

export function FlowSection({ doc, apply, selectedFlowId, onSelectFlow }: FlowSectionProps): ReactElement {
  const flows = Object.values(doc.common.traffic_flows ?? {})
  const selected = selectedFlowId !== null ? (flows.find((flow) => flow.flow_id === selectedFlowId) ?? null) : null
  const nodeIds = Object.keys(doc.common.nodes ?? {})
  const [addSrc, setAddSrc] = useState("")
  const [addDst, setAddDst] = useState("")
  const [addRate, setAddRate] = useState(10)
  const [addStart, setAddStart] = useState(0)
  const [addStop, setAddStop] = useState(doc.common.duration_s)
  const [addMcs, setAddMcs] = useState(2)
  const [addSize, setAddSize] = useState(512)
  const flowOptions = flows.map((flow) => ({ value: flow.flow_id, label: flow.flow_id }))

  return (
    <FoldCard label="业务流" active={selectedFlowId !== null}>
      <SelectField
        label="选择业务流"
        value={selectedFlowId ?? ""}
        options={flowOptions}
        blankLabel="（未选择业务流）"
        onCommit={(value) => onSelectFlow(value === "" ? null : value)}
      />
      <SubCard label="新建业务流">
        <div className="scenario-form-grid">
          <SelectField label="起点节点" value={addSrc} options={nodeIds.map((id) => ({ value: id, label: id }))} blankLabel="（未选择）" onCommit={setAddSrc} />
          <SelectField label="终点节点" value={addDst} options={nodeIds.map((id) => ({ value: id, label: id }))} blankLabel="（未选择）" onCommit={setAddDst} />
          <NumberField label="发送速率（包/秒）" value={addRate} onCommit={setAddRate} />
          <NumberField label="开始时间（秒）" value={addStart} onCommit={setAddStart} />
          <NumberField label="结束时间（秒）" value={addStop} onCommit={setAddStop} />
          <NumberField label="MCS" value={addMcs} onCommit={setAddMcs} />
          <NumberField label="数据包大小（字节）" value={addSize} onCommit={setAddSize} />
        </div>
        <Button
          variant="outline"
          disabled={addSrc === "" || addDst === ""}
          onClick={() => {
            const added = addFlow(doc, {
              srcNodeId: addSrc,
              dstNodeId: addDst,
              ratePps: addRate,
              startS: addStart,
              stopS: addStop,
              mcs: addMcs,
              packetSizeBytes: addSize,
            })
            apply(added.document)
            onSelectFlow(added.flowId)
          }}
        >
          添加业务流
        </Button>
      </SubCard>
      {selected !== null && (
        <SubCard label="选中业务流">
          <div className="scenario-form-grid">
            <SelectField
              label="起点节点"
              value={selected.src_node_id}
              options={nodeIds.map((id) => ({ value: id, label: id }))}
              onCommit={(id) => apply(updateFlow(doc, selected.flow_id, { srcNodeId: id }))}
            />
            <SelectField
              label="终点节点"
              value={selected.dst_node_id}
              options={nodeIds.map((id) => ({ value: id, label: id }))}
              onCommit={(id) => apply(updateFlow(doc, selected.flow_id, { dstNodeId: id }))}
            />
            <NumberField
              label="发送速率（包/秒）"
              value={typeof selected.model.params?.["rate_pps"] === "number" ? (selected.model.params["rate_pps"] as number) : undefined}
              onCommit={(rate) => apply(updateFlow(doc, selected.flow_id, { ratePps: rate }))}
            />
            <NumberField
              label="开始时间（秒）"
              value={selected.start_s}
              onCommit={(start) => apply(updateFlow(doc, selected.flow_id, { startS: start }))}
            />
            <NumberField
              label="结束时间（秒）"
              value={selected.stop_s}
              onCommit={(stop) => apply(updateFlow(doc, selected.flow_id, { stopS: stop }))}
            />
            <NumberField
              label="MCS"
              value={selected.mcs}
              onCommit={(mcs) => apply(updateFlow(doc, selected.flow_id, { mcs }))}
            />
            <NumberField
              label="数据包大小（字节）"
              value={selected.packet_size_bytes}
              onCommit={(size) => apply(updateFlow(doc, selected.flow_id, { packetSizeBytes: size }))}
            />
          </div>
          <div className="scenario-actions">
            <Button variant="destructive"
              onClick={() => {
                apply(removeFlow(doc, selected.flow_id))
                onSelectFlow(null)
              }}
            >
              删除选中业务流
            </Button>
          </div>
        </SubCard>
      )}
    </FoldCard>
  )
}
