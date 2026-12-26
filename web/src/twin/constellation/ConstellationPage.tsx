/**
 * The Constellation View page: the Earth, the orbits, the satellites, the Feeder Stations, the
 * park and the reach of the beams, with the controls that work them — which constellation, which
 * view, and the simulation time — floating over the scene as the reference pages float theirs.
 *
 * This page is the component's one point of attachment. Until the lines are merged it is mounted
 * at a route of its own outside the twin's addresses (`CONSTELLATION_VIEW_PATH`, in the console's
 * page registry, and in no navigation); at the merge the Twin Workspace takes the component in,
 * and the page's shell falls away. The way to the park's scene leads to the workbench of today
 * for the same reason (`PARK_SCENE_PATH`).
 *
 * Every place drawn is the gateway's, from the engine's own mathematics of orbits; the page
 * computes no position. It says so, and says what else is assumed, beside the scene.
 */

import { useCallback, useEffect, useRef, useState } from "react"
import type { ReactElement } from "react"
import { useSearchParams } from "react-router-dom"
import { useGatewayClient } from "../../session/SessionContext"
import { chooseSpanS, chooseStepS, fetchConstellationList, fetchConstellationView } from "./api"
import { coloursOfTheDocument } from "./colours"
import type { ConstellationColours } from "./colours"
import { ConstellationCanvas } from "./ConstellationCanvas"
import type { ConstellationCanvasHandle, ViewOrder } from "./ConstellationCanvas"
import type { NamedView } from "./ConstellationScene"
import type {
  BeamPatternJson,
  ConstellationSummaryJson,
  ConstellationViewJson,
  ShellSummaryJson,
} from "./types"
import "./constellation.css"

/** The route the page is mounted at for the time being: the point of attachment that moves at
 * the merge, when the Twin Workspace takes the component in. It stands outside the twin's
 * addresses and in no navigation, since the layout that lists the twin's pages is rebuilt in the
 * appearance line; the console's page registry mounts it here, out of the way. */
export const CONSTELLATION_VIEW_PATH = "/constellation-view"

/**
 * Where the way to the park's scene leads today: the workbench, on the venue of the park. At
 * the merge the Twin Workspace takes its place.
 */
export const PARK_SCENE_PATH = "/twin/workbench?venue=campus-binjiang"

/** The rates the simulation time is played at: how many seconds of it pass per second. */
export const SPEEDS: readonly number[] = [1, 10, 30, 60, 300]

/** The rate the time is played at until a person chooses another: thirty times the clock, at
 * which a low orbit's motion can be followed by eye on the scale of the Earth. */
export const DEFAULT_SPEED = 30

/** The name of a view, as the console shows it. */
export const VIEW_NAMES: Readonly<Record<NamedView, string>> = {
  whole: "整个星座",
  shell: "单个壳层",
  park: "园区区域",
}

/** The names of the marks of the ground, as the legend shows them. */
export const MARK_NAMES = { satellite: "卫星", station: "信关站", park: "园区", beam: "波束的覆盖范围" } as const

/** How an altitude is written: in kilometres, with its thousands set off. */
export function formatKm(kilometres: number): string {
  return kilometres.toLocaleString("zh-CN")
}

/** The name of a shell, as the console shows it: an equatorial orbit by its being one, any
 * other by its inclination; the altitude in both. */
export function shellLabel(shell: Pick<ShellSummaryJson, "altitude_km" | "inclination_deg">): string {
  return shell.inclination_deg === 0
    ? `赤道 ${formatKm(shell.altitude_km)} 公里`
    : `倾角 ${shell.inclination_deg}°，${formatKm(shell.altitude_km)} 公里`
}

/** A simulation time in seconds, as minutes and seconds, with hours when there are any. */
export function formatSimTime(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds))
  const hours = Math.floor(whole / 3600)
  const minutes = Math.floor((whole % 3600) / 60)
  const rest = String(whole % 60).padStart(2, "0")
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`
}

/** A latitude as the console writes it: north or south of the equator, and no more digits than
 * it has. */
export function formatLatitude(degrees: number): string {
  return `${degrees < 0 ? "南纬" : "北纬"} ${Math.abs(degrees).toLocaleString("zh-CN", { maximumFractionDigits: 4 })}°`
}

/** A longitude as the console writes it: east or west of Greenwich, and no more digits than it
 * has. */
export function formatLongitude(degrees: number): string {
  return `${degrees < 0 ? "西经" : "东经"} ${Math.abs(degrees).toLocaleString("zh-CN", { maximumFractionDigits: 4 })}°`
}

/** What the basis of a beam pattern says while its width is taken from the shell's altitude alone,
 * and not from a model of the antenna. */
const ASSUMED_BEAM_BASIS = "assumed_from_altitude"

/** How many beams a satellite has, by the patterns of a view: one count when every shell's is the
 * same, and each of them when they differ. */
function beamCounts(patterns: readonly BeamPatternJson[]): string {
  return [...new Set(patterns.map((pattern) => pattern.beam_count))].sort((one, other) => one - other).join("、")
}

/** How the notes speak of a satellite's beams. The width is said to be an assumption only while
 * every pattern says it is one: the task of the channel replaces the assumption, and the note
 * must not outlive it. */
export function beamNote(patterns: readonly BeamPatternJson[]): string | null {
  if (patterns.length === 0) {
    return null
  }
  const perSatellite = `每颗卫星 ${beamCounts(patterns)} 个波束`
  return patterns.every((pattern) => pattern.basis === ASSUMED_BEAM_BASIS)
    ? `波束的宽度暂按轨道高度估算，${perSatellite}；待链路模型定义后替换。`
    : `${perSatellite}，宽度与方向按网关给出的波束模型绘制。`
}

/** The query parameter that names the constellation the page opens on. */
const CONSTELLATION_QUERY = "constellation"

interface State {
  readonly summaries: readonly ConstellationSummaryJson[] | null
  readonly view: ConstellationViewJson | null
  readonly failure: string | null
}

/**
 * The Constellation View.
 */
export function ConstellationPage(): ReactElement {
  const client = useGatewayClient()
  const [params, setParams] = useSearchParams()
  const [state, setState] = useState<State>({ summaries: null, view: null, failure: null })
  const chosen = params.get(CONSTELLATION_QUERY)
  const [order, setOrder] = useState<ViewOrder>({ view: "whole", serial: 0 })
  const [shellId, setShellId] = useState<string | null>(null)
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState(DEFAULT_SPEED)
  const [nearPark, setNearPark] = useState(false)
  const [beamsShown, setBeamsShown] = useState(true)
  // The simulation time is written to the scrubber and the clock as it moves, frame by frame,
  // without the page being drawn again for each of them.
  const scrub = useRef<HTMLInputElement | null>(null)
  const clock = useRef<HTMLOutputElement | null>(null)
  const [unavailable, setUnavailable] = useState(false)
  const [colours, setColours] = useState<ConstellationColours>(coloursOfTheDocument)
  const canvas = useRef<ConstellationCanvasHandle | null>(null)

  // The colours are the design tokens' values, read again when the console changes its scheme.
  useEffect(() => {
    if (typeof MutationObserver !== "function") {
      return
    }
    const observer = new MutationObserver(() => setColours(coloursOfTheDocument()))
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] })
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    let live = true
    setState((known) => ({ ...known, failure: null }))
    fetchConstellationList(client)
      .then(async (listed) => {
        if (!live) {
          return
        }
        const opened =
          listed.constellations.find((entry) => entry.ref === chosen) ?? listed.constellations[0]
        if (opened === undefined) {
          throw new Error("the platform ships no constellation")
        }
        setState({ summaries: listed.constellations, view: null, failure: null })
        const spanS = chooseSpanS(opened)
        const view = await fetchConstellationView(client, opened.ref, {
          fromS: 0,
          toS: spanS,
          stepS: chooseStepS(opened, spanS),
        })
        if (live) {
          setState({ summaries: listed.constellations, view, failure: null })
        }
      })
      .catch((error: unknown) => {
        if (live) {
          setState({ summaries: null, view: null, failure: messageOf(error) })
        }
      })
    return () => {
      live = false
    }
  }, [client, chosen])

  useEffect(() => {
    if (state.view === null) {
      return
    }
    setShellId(null)
    setOrder({ view: "whole", serial: 0 })
    setPlaying(false)
  }, [state.view])

  /** Writes the simulation time to the scrubber and the clock. */
  const showTime = useCallback((seconds: number) => {
    if (scrub.current !== null) {
      scrub.current.value = String(seconds)
    }
    if (clock.current !== null) {
      clock.current.textContent = formatSimTime(seconds)
    }
  }, [])

  const nameView = useCallback((view: NamedView, shell: string | null = null) => {
    setShellId(shell)
    setOrder((known) => ({ view, shellId: shell ?? undefined, serial: known.serial + 1 }))
  }, [])

  const chooseConstellation = (ref: string): void => {
    setParams(
      (known) => {
        const next = new URLSearchParams(known)
        next.set(CONSTELLATION_QUERY, ref)
        return next
      },
      { replace: true },
    )
  }

  // The constellation opened: the one whose view is drawn, else the one chosen, else the first.
  const openedRef = state.view?.constellation_ref ?? chosen ?? state.summaries?.[0]?.ref
  const opened = state.summaries?.find((entry) => entry.ref === openedRef)
  const shells = opened?.shells ?? []
  const span = state.view?.times_s ?? [0]
  const least = span[0] ?? 0
  const most = span[span.length - 1] ?? 0
  const namedShell = shells.find((shell) => shell.shell_id === shellId)
  const currentViewName =
    order.view === "park"
      ? VIEW_NAMES.park
      : namedShell === undefined
        ? VIEW_NAMES.whole
        : `${VIEW_NAMES.shell}：${shellLabel(namedShell)}`
  // What the notes say of a satellite's beams is read from the view, so that it cannot contradict
  // the drawing when the task of the channel changes the beams.
  const beamsNote = state.view === null ? null : beamNote(state.view.beams)

  return (
    <section className="constellation-page twin-page" aria-labelledby="constellation-view-title">
      <header className="constellation-toolbar">
        <div>
          <h1 id="constellation-view-title">星座视图</h1>
          {opened !== undefined && <p className="constellation-toolbar__summary">{opened.description}</p>}
        </div>
        <div className="constellation-toolbar__controls">
          <label className="constellation-field">
            <span>星座</span>
            <select
              value={opened?.ref ?? ""}
              onChange={(event) => chooseConstellation(event.target.value)}
              disabled={state.summaries === null}
            >
              {state.summaries?.map((entry) => (
                <option key={entry.ref} value={entry.ref}>
                  {entry.name}（{entry.satellite_count} 颗卫星）
                </option>
              ))}
            </select>
          </label>
          <div role="group" aria-label="视角" className="constellation-views">
            <button type="button" onClick={() => nameView("whole")}>
              {VIEW_NAMES.whole}
            </button>
            <button type="button" onClick={() => nameView("park")}>
              {VIEW_NAMES.park}
            </button>
            <label className="constellation-field">
              <span>轨道壳层</span>
              <select value={shellId ?? ""} onChange={(event) => nameView("shell", event.target.value || null)}>
                <option value="">全部壳层</option>
                {shells.map((shell) => (
                  <option key={shell.shell_id} value={shell.shell_id}>
                    {shellLabel(shell)}
                  </option>
                ))}
              </select>
            </label>
            <output role="status" aria-label="当前视角" className="constellation-views__current">
              {currentViewName}
            </output>
          </div>
        </div>
      </header>

      {state.failure !== null && (
        <p role="alert" className="constellation-failure">
          读取星座数据失败：{state.failure}
        </p>
      )}
      {state.failure === null && state.view === null && (
        <p role="status" className="constellation-loading">
          正在读取星座数据…
        </p>
      )}

      {state.view !== null && (
        <div className="constellation-stage">
          <ConstellationCanvas
            ref={canvas}
            data={state.view}
            colours={colours}
            playing={playing}
            beamsShown={beamsShown}
            speed={speed}
            view={order}
            onTime={showTime}
            onNearPark={setNearPark}
            onUnavailable={() => setUnavailable(true)}
          />
          <div role="group" aria-label="时间控制" className="constellation-hud constellation-hud--time">
            <button
              type="button"
              className="constellation-hud__play"
              onClick={() => setPlaying((known) => !known)}
              aria-label={playing ? "暂停" : "播放"}
            >
              {playing ? "暂停" : "播放"}
            </button>
            <input
              ref={scrub}
              type="range"
              className="constellation-hud__scrub"
              aria-label="仿真时间"
              min={least}
              max={most}
              step={state.view.step_s / 10}
              defaultValue={least}
              onChange={(event) => {
                setPlaying(false)
                canvas.current?.seek(Number(event.target.value))
              }}
            />
            <output ref={clock} role="status" aria-label="仿真时间" className="constellation-hud__clock" />
            <label className="constellation-field">
              <span>播放速度</span>
              <select value={speed} onChange={(event) => setSpeed(Number(event.target.value))}>
                {SPEEDS.map((rate) => (
                  <option key={rate} value={rate}>
                    {rate} 倍
                  </option>
                ))}
              </select>
            </label>
          </div>

          <ul aria-label="图例" className="constellation-hud constellation-hud--legend">
            <li>
              <span className="constellation-swatch constellation-swatch--satellite" style={swatchOf(colours.shells[0])} />
              {MARK_NAMES.satellite}
            </li>
            <li>
              <span className="constellation-swatch constellation-swatch--station" style={swatchOf(colours.station)} />
              {MARK_NAMES.station}
            </li>
            <li>
              <span className="constellation-swatch constellation-swatch--park" style={swatchOf(colours.park)} />
              园区（假设位置）
            </li>
            <li>
              <label className="constellation-toggle">
                <input
                  type="checkbox"
                  checked={beamsShown}
                  onChange={(event) => setBeamsShown(event.target.checked)}
                />
                <span className="constellation-swatch constellation-swatch--beam" style={swatchOf(colours.shells[0])} />
                {MARK_NAMES.beam}
              </label>
            </li>
            {shells.map((shell, index) => (
              <li key={shell.shell_id}>
                <span className="constellation-swatch" style={swatchOf(colours.shells[index % colours.shells.length])} />
                {shellLabel(shell)}，{shell.satellite_count} 颗卫星
              </li>
            ))}
          </ul>

          {nearPark && (
            <a href={PARK_SCENE_PATH} className="constellation-hud constellation-hud--park">
              进入园区场景
            </a>
          )}
          {unavailable && (
            <p role="status" className="constellation-hud constellation-hud--unavailable">
              这个浏览器不能绘制三维场景。
            </p>
          )}
        </div>
      )}

      <section className="constellation-notes" aria-label="数据来源与假设">
        <h2>数据来源与假设</h2>
        <ul>
          <li>卫星和轨道的位置由引擎的轨道模型计算，视图与运行结果不会不一致；两个采样时刻之间按直线插值。</li>
          {/* Where the park stands is read from the view too, for the same reason. */}
          <li>
            {state.view === null
              ? "园区的位置是假设的。"
              : `园区的位置是假设的：${formatLatitude(state.view.park.latitude_deg)}、${formatLongitude(state.view.park.longitude_deg)}。`}
          </li>
          {beamsNote !== null && <li>{beamsNote}</li>}
          <li>波束的覆盖范围只画出园区上空可见的卫星：离园区远时，每颗卫星画一圈轮廓；视角靠近园区时，只画出离园区最近的几颗卫星的每个波束，其余卫星的不再画出，以免线条重叠、无法分辨。</li>
        </ul>
      </section>
    </section>
  )
}

/** A colour of the scene as a swatch's background, for the legend; none where there is no
 * colour, as in a test browser without the console's stylesheet. */
function swatchOf(colour: { getStyle(): string } | undefined): { readonly backgroundColor: string } {
  return { backgroundColor: colour?.getStyle() ?? "transparent" }
}

/** What a refusal says, in the gateway's words. */
function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}
