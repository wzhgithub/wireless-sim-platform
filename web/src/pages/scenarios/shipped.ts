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

import measuredBundle from "../../../../presets_examples/measured_link_replay.yaml?raw"
import redBlueBundle from "../../../../presets_examples/red_blue_jamming.json?raw"
import tdmaBundle from "../../../../presets_examples/tdma_backbone.yaml?raw"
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
  /**
   * What the example needs of the engine that runs it, so that the start screen offers it only
   * where it can run. The documents here are written for the Python reference engine, and the
   * C++ engine differs from it in two ways that make every one of them refused there.
   */
  readonly needs: ExampleNeeds
}

export interface ExampleNeeds {
  /**
   * The parameters of the TDMA interface the document gives. The reference engine takes a frame
   * and its slots; the C++ engine takes a slot duration and refuses the reference engine's.
   */
  readonly tdmaParameters: "reference" | "none"
  /** Observables a control policy of the document reads that the engine must report. */
  readonly observables: readonly string[]
}

/** The reference engine's TDMA parameters, which the C++ engine does not accept. */
const REFERENCE_TDMA: ExampleNeeds = { tdmaParameters: "reference", observables: [] }

/** The repository's three example scenarios, one of the three ways to start. */
export const EXAMPLE_SCENARIOS: readonly ExampleScenario[] = [
  {
    id: "plain-link",
    label: "点对点链路",
    description: "两个终端相距 60 米，一条恒定速率业务流（scenarios_examples/plain_link.yaml）",
    text: plainLink,
    needs: REFERENCE_TDMA,
  },
  {
    id: "tdma-backbone",
    label: "单中继骨干网",
    description: "两个终端、一个中继和一个网关，使用 wsim.tdma-backbone 预设包（scenarios_examples/tdma_backbone.yaml）",
    text: tdmaBackbone,
    needs: {
      tdmaParameters: "reference",
      observables: ["center_freq_hz", "noise_dbm", "tx_power_dbm", "interference_dbm", "sinr_db"],
    },
  },
  {
    id: "red-blue-jamming",
    label: "红蓝对抗",
    description: "蓝方两个终端与红方脉冲干扰机，使用 wsim.red-blue-jamming 预设包（scenarios_examples/red_blue_jamming.yaml）",
    text: redBlueJamming,
    needs: {
      tdmaParameters: "reference",
      observables: ["center_freq_hz", "noise_dbm", "tx_power_dbm", "interference_dbm", "sinr_db"],
    },
  },
]

/**
 * The TDMA parameters an engine's manifest accepts for a `mac.tdma.v1` interface: the reference
 * engine's when it names `frame_duration_s`, otherwise another's.
 */
export function tdmaParametersOf(capabilities: EngineCapabilities): "reference" | "other" {
  for (const primitive of capabilities.primitives) {
    if (primitive.primitive_id === "mac.tdma.v1") {
      const properties = (primitive.params_json_schema as { properties?: object } | undefined)
        ?.properties
      return properties !== undefined && "frame_duration_s" in properties ? "reference" : "other"
    }
  }
  return "other"
}

/** What an engine's manifest says it provides, reduced to what an example needs of it. */
export interface EngineCapabilities {
  readonly primitives: readonly {
    readonly primitive_id: string
    readonly params_json_schema?: unknown
  }[]
  readonly observables: Readonly<Record<string, unknown>>
}

/** What an example needs of the engine and the engine does not provide, or null if it runs. */
export function exampleCannotRun(
  example: ExampleScenario,
  capabilities: EngineCapabilities,
): { readonly tdmaParameters: boolean; readonly observables: readonly string[] } | null {
  const tdma =
    example.needs.tdmaParameters === "reference" && tdmaParametersOf(capabilities) !== "reference"
  const observables = example.needs.observables.filter((name) => !(name in capabilities.observables))
  return tdma || observables.length > 0 ? { tdmaParameters: tdma, observables } : null
}

export interface ShippedBundle {
  /** The name the preset panel shows the user; names the bundle's id. */
  readonly label: string
  /** The bundle document, exactly as the repository ships it. */
  readonly text: string
}

/**
 * The repository's three official Scenario Preset bundles. The preset panel
 * lists them so the user can register one for the submission and reference it
 * from the scenario; its node profiles then appear in the editor's palette.
 */
export const SHIPPED_BUNDLES: readonly ShippedBundle[] = [
  { label: "TDMA 骨干网预设包（wsim.tdma-backbone）", text: tdmaBundle },
  { label: "红蓝对抗预设包（wsim.red-blue-jamming）", text: redBlueBundle },
  { label: "实测链路回放预设包（wsim.measured-link-replay）", text: measuredBundle },
]
