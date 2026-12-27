/**
 * The repository's example scenarios and official Scenario Preset bundles,
 * shipped inside the console as static text.
 *
 * The gateway serves no route that lists example scenarios, none that runs a
 * network generator, and none that returns a registered bundle's contents (it
 * only answers `preset_id`/`version`/`sha256` summaries), so the console carries
 * these documents itself: the same files the repository ships under
 * `scenarios_examples/` and `presets_examples/`, imported verbatim as text at
 * build time. `gaps` records what the gateway would have to serve for this
 * module to go away.
 */

import campusWalkBundle from "../../../../presets_examples/campus_walk.yaml?raw"
import measuredBundle from "../../../../presets_examples/measured_link_replay.yaml?raw"
import redBlueBundle from "../../../../presets_examples/red_blue_jamming.json?raw"
import tdmaBundle from "../../../../presets_examples/tdma_backbone.yaml?raw"
import campusWalk from "../../../../scenarios_examples/campus_walk.yaml?raw"
import campusWalkFirst from "../../../../scenarios_examples/campus_walk_pedestrian_first.yaml?raw"
import plainLink from "../../../../scenarios_examples/plain_link.yaml?raw"
import redBlueJamming from "../../../../scenarios_examples/red_blue_jamming.yaml?raw"
import tdmaBackbone from "../../../../scenarios_examples/tdma_backbone.yaml?raw"

export interface ExampleScenario {
  /** A stable key the page uses internally. */
  readonly id: string
  /** The name the start screen shows the user. */
  readonly label: string
  /** One sentence saying what the example shows. */
  readonly description: string
  /** The document, exactly as the repository ships it. */
  readonly text: string
}

/** The repository's five example scenarios, one of the three ways to start. */
export const EXAMPLE_SCENARIOS: readonly ExampleScenario[] = [
  {
    id: "plain-link",
    label: "点对点链路",
    description: "两个终端相距 60 米，一条恒定速率业务流（scenarios_examples/plain_link.yaml）",
    text: plainLink,
  },
  {
    id: "tdma-backbone",
    label: "单中继骨干网",
    description: "两个终端、一个中继和一个网关，使用 wsim.tdma-backbone 预设包（scenarios_examples/tdma_backbone.yaml）",
    text: tdmaBackbone,
  },
  {
    id: "red-blue-jamming",
    label: "红蓝对抗",
    description: "蓝方两个终端与红方脉冲干扰机，使用 wsim.red-blue-jamming 预设包（scenarios_examples/red_blue_jamming.yaml）",
    text: redBlueJamming,
  },
  {
    id: "campus-walk",
    label: "步行园区：行人被楼遮挡",
    description:
      "参考页面「课题四」的场景：一座基站、步行 80 m 的行人 A 与固定终端 B，中心楼 16 dB 的遮挡由内置射线投射器沿步行路线计算（scenarios_examples/campus_walk.yaml）",
    text: campusWalk,
  },
  {
    id: "campus-walk-pedestrian-first",
    label: "步行园区：行人优先",
    description:
      "同一场景在行人优先轮次下：十个上行时隙中六个给行人 A、四个给终端 B，遮挡同样由内置射线投射器计算（scenarios_examples/campus_walk_pedestrian_first.yaml）",
    text: campusWalkFirst,
  },
]

export interface ShippedBundle {
  /** The name the preset panel shows the user; names the bundle's id. */
  readonly label: string
  /** The bundle document, exactly as the repository ships it. */
  readonly text: string
}

/**
 * The repository's four official Scenario Preset bundles. The preset panel
 * lists them so the user can register one for the submission and reference it
 * from the scenario; its node profiles then appear in the editor's palette.
 */
export const SHIPPED_BUNDLES: readonly ShippedBundle[] = [
  { label: "TDMA 骨干网预设包（wsim.tdma-backbone）", text: tdmaBundle },
  { label: "红蓝对抗预设包（wsim.red-blue-jamming）", text: redBlueBundle },
  { label: "实测链路回放预设包（wsim.measured-link-replay）", text: measuredBundle },
  { label: "步行园区预设包（wsim.campus-walk）", text: campusWalkBundle },
]
