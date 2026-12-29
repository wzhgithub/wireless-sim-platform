/**
 * The bar above the scene of the Twin Workspace: the place, the run on screen, the simulation
 * time, the engine and the load of the host, in one line; and under them the one line that says
 * what the scene on screen simplifies — taken from how the scene's numbers stand and how far they
 * may be trusted, so that it follows the scene and the run and is no sentence written into the
 * page (ADR-0014; the record's Q8 and Round 5).
 *
 * The line is as compact as the reference page's own header: the state first, as a lamp with its
 * word, and then each thing the scene names on a quiet pill, so that the strip takes one row of
 * the window and the scene the rest. What is not known is left as a dash, and never guessed.
 *
 * The two lines are drawn in one of two places. In the console, the console's own bar above every
 * page carries them in the place of the way to the page, so that the workspace has one bar above
 * it and the choice of words, the scheme and the way out stand beside them (ADR-0014: the
 * terminology is switched once, in the bar above the page). Where that bar is not there — the
 * workspace mounted on its own — the workspace draws the two lines as a bar of its own, with the
 * choice of words at its end. What is not known is left as a dash, and never guessed.
 */

import type { ReactElement, ReactNode } from "react"
import { StatusTag } from "../../ui/kit"
import { formatSimClock } from "../playback/SimClock"
import { SCRIPT_PREVIEW_LABEL } from "../shared/scriptPreviewMotion"

/** What GET /api/v1/host/status answers about the host, as the bar reads it. */
export interface HostLoad {
  readonly jobs_running: number
  readonly max_job_workers: number
  readonly gpu_slots_in_use: number | null
  readonly gpu_worker_slots: number
}

/** The workspace's name, as the one heading of the first level of the page. */
export const WORKSPACE_TITLE = "数字孪生工作区"

export interface TwinStatusProps {
  /** The places offered in the bar, and the one chosen; null where there is none to choose. */
  readonly venue: {
    readonly choices: readonly { readonly id: string; readonly label: string }[]
    readonly chosen: string | null
    readonly onChoose: (venueId: string) => void
  } | null
  /** The name of the scene on screen; null where no scene is open. */
  readonly scene: string | null
  /** The id of the run on screen; null where none is. */
  readonly run: string | null
  /** The simulation time at the playhead and the length of the run, in seconds; null where no run is on screen. */
  readonly simTimeS: number | null
  readonly durationS: number | null
  /** Whether the run is being played; null where no run is on screen. */
  readonly playing: boolean | null
  /**
   * Whether the engine is computing for the scene on screen — a session's exact recomputation, a
   * job still going — so that the state word says so rather than reading against the line under it.
   */
  readonly computing?: boolean
  /**
   * The scene on screen is the preview of its script — the engine has made no run of it — and the
   * state word says so, in the words every preview is shown under.
   */
  readonly preview?: boolean
  /** The engine that computed the run, in its own words; null where it is not known. */
  readonly engine: string | null
  /** The load of the host; null until it is read. */
  readonly host: HostLoad | null
  /** The line that says what the scene on screen simplifies. */
  readonly simplification: ReactNode
  /** What stands at the end of the line: the choice of words, where the console's bar is not there. */
  readonly words?: ReactNode
  /** The name of the part of the workspace that is open, where it is not the opening view: the way to the page. */
  readonly part?: string
}

/** How the load of the host reads: the jobs it runs against the number it runs at once. */
export function hostLoadWord(host: HostLoad | null): string {
  if (host === null) {
    return "—"
  }
  const slots = host.gpu_slots_in_use === null ? "—" : String(host.gpu_slots_in_use)
  return `作业 ${host.jobs_running}/${host.max_job_workers} · 推理槽位 ${slots}/${host.gpu_worker_slots}`
}

/** The state of the scene on screen, in a word: the engine's work comes first, then the preview's, then the run's. */
function runStateWord(run: string | null, playing: boolean | null, computing: boolean, preview: boolean): { readonly tone: "processing" | "neutral"; readonly word: string } {
  if (computing) {
    return { tone: "processing", word: "计算中" }
  }
  if (run === null) {
    return { tone: "neutral", word: preview ? SCRIPT_PREVIEW_LABEL : "未运行" }
  }
  return playing ? { tone: "processing", word: "仿真运行中" } : { tone: "neutral", word: "已暂停" }
}

/** One thing the bar names: its quiet name, then its value. */
function Fact({ name, children, ...rest }: { readonly name: string; readonly children: ReactNode } & Omit<React.HTMLAttributes<HTMLSpanElement>, "className">): ReactElement {
  return (
    <span className="twin-workspace-fact" {...rest}>
      <span className="name">{name}</span>
      <span className="value">{children}</span>
    </span>
  )
}

/** The first line: the workspace's name, the place, and what is on screen. */
export function TwinStatusLine({ venue, scene, run, simTimeS, durationS, playing, computing = false, preview = false, engine, host, words, part }: Omit<TwinStatusProps, "simplification">): ReactElement {
  const state = runStateWord(run, playing, computing, preview)
  return (
    <div className="twin-workspace-status-line">
      <h1 className="text-h3 font-heading text-foreground">{WORKSPACE_TITLE}</h1>
      {part !== undefined && (
        <span data-console-part className="flex items-center gap-1.5 text-sm text-muted-foreground">
          <span aria-hidden="true">›</span>
          {part}
        </span>
      )}
      {venue !== null && (
        <span className="twin-workspace-fact">
          <span className="name">场所</span>
          <select
            aria-label="场所"
            className="twin-workspace-venue"
            value={venue.chosen ?? ""}
            onChange={(event) => venue.onChoose(event.target.value)}
          >
            {venue.chosen !== null && !venue.choices.some((choice) => choice.id === venue.chosen) && (
              <option value={venue.chosen}>{venue.chosen}</option>
            )}
            {venue.choices.map((choice) => (
              <option key={choice.id} value={choice.id}>
                {choice.label}
              </option>
            ))}
          </select>
        </span>
      )}
      {/* The state stands first, as the lamp of the reference page's own header does. */}
      <StatusTag tone={state.tone} data-state={state.word}>{state.word}</StatusTag>
      <Fact name="场景" data-fact="scene">{scene ?? "—"}</Fact>
      <Fact name="运行">{run === null ? "—" : <code className="font-mono text-xs">{run}</code>}</Fact>
      <Fact name="时间">
        {simTimeS === null || durationS === null ? (
          "—"
        ) : (
          <time className="font-mono text-xs tabular-nums">
            {formatSimClock(simTimeS)} / {formatSimClock(durationS)}
          </time>
        )}
      </Fact>
      <Fact name="引擎">{engine ?? "—"}</Fact>
      <Fact name="主机">{hostLoadWord(host)}</Fact>
      {words !== undefined && <span className="ml-auto">{words}</span>}
    </div>
  )
}

/** The line under it: what the scene on screen simplifies. */
export function TwinSimplification({ children }: { readonly children: ReactNode }): ReactElement {
  return (
    <div className="twin-workspace-simplification">
      <span className="name">场景说明</span>
      {children}
    </div>
  )
}

/** The two lines as a bar of the workspace's own, where the console's bar is not above it. */
export function TwinStatusBar(props: TwinStatusProps): ReactElement {
  return (
    <div className="twin-workspace-status" data-run={props.run ?? undefined}>
      <TwinStatusLine {...props} />
      <TwinSimplification>{props.simplification}</TwinSimplification>
    </div>
  )
}
