import { StrictMode } from "react"
import { act, renderHook, waitFor } from "@testing-library/react"
import { GatewayClient } from "../../api/gatewayClient"
import { FakeGateway } from "../../testing/fakeGateway"
import { letRejectionsSurface, watchUnhandledRejections } from "../datacenter/testRejections"
import { DEFAULT_RUN_ID, JOB_ID, SESSION_ID, defaultJobFixture, requestsTo, serveDefaultRun, sessionsAskedOf } from "./workspaceFixtures"
import type { JobStanding } from "./workspaceFixtures"
import { walkBundleFixture } from "./workspaceFixtures"
import { MOST_WAIT_MS, useDefaultRun } from "./useDefaultRun"

/** A scene to run, as the opening view hands one to the hook. */
const sceneOf = (bundleId = "campus-walk-scene-granted-rr") => ({ bundle: walkBundleFixture({ scheduler: bundleId.endsWith("rr") ? "rr" : "pf" }), key: `${bundleId}@f` })

/** A gateway that answers the default run with its job standing as `standing` says until a test moves it. */
function gatewayWithJob(standing: JobStanding = "succeeded"): { readonly gateway: FakeGateway; readonly setStanding: (next: JobStanding) => void } {
  const gateway = new FakeGateway()
  let current = standing
  gateway.answer("POST", "/api/v1/twin/sessions", () => ({ status: 201, body: { session_id: SESSION_ID, engine_backend: "python_ref", window_ms: 100 } }))
  gateway.answer("POST", `/api/v1/twin/sessions/${SESSION_ID}/run`, () => ({ status: 202, body: defaultJobFixture("running") }))
  gateway.answer("GET", `/api/v1/jobs/${JOB_ID}`, () => ({ status: 200, body: defaultJobFixture(current) }))
  return { gateway, setStanding: (next) => void (current = next) }
}

/** How the hook stands, in a word. */
const stateOf = (view: { readonly result: { readonly current: { readonly state: string } } }): string => view.result.current.state

describe("the default run of a scene", () => {
  it("asks the gateway for one run of the scene — a session, its run and the job — and names the run once the job has made it", async () => {
    const gateway = new FakeGateway()
    const client = new GatewayClient({ fetch: gateway.fetch })
    serveDefaultRun(gateway)
    const view = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }))

    // The scene is asked of the gateway at once, as the workbench asks it: a session on the scene, on the reference engine...
    expect(stateOf(view)).toBe("asking")
    await waitFor(() => expect(stateOf(view)).toBe("ready"))
    expect(view.result.current).toEqual({ state: "ready", runId: DEFAULT_RUN_ID })

    const session = gateway.requests.find((request) => request.path === "/api/v1/twin/sessions")
    expect(session?.method).toBe("POST")
    expect(session?.body).toMatchObject({ engine_backend: "python_ref", window_ms: 100, bundle: { bundle_id: "campus-walk-scene-granted-rr" } })
    // ...the run asked of that session once, and the job read until it stood as made.
    expect(requestsTo(gateway, "POST", `/sessions/${SESSION_ID}/run`)).toHaveLength(1)
    expect(requestsTo(gateway, "GET", `/jobs/${JOB_ID}`).length).toBeGreaterThanOrEqual(1)
  })

  it("is asked of the gateway at most once for a scene, whatever strict mode's second mount or a later page does", async () => {
    // Strict mode mounts a page, lets it go and mounts it again: the run is asked for once.
    const strict = new FakeGateway()
    serveDefaultRun(strict)
    const client = new GatewayClient({ fetch: strict.fetch })
    const view = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }), { wrapper: StrictMode })
    await waitFor(() => expect(stateOf(view)).toBe("ready"))
    // A page drawn again for anything else asks nothing more.
    view.rerender()
    view.rerender()
    expect(sessionsAskedOf(strict)).toEqual(["campus-walk-scene-granted-rr"])

    // A page that comes back to the same scene on the same gateway session finds the run that was asked for, and asks for no other.
    view.unmount()
    const again = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }), { wrapper: StrictMode })
    await waitFor(() => expect(stateOf(again)).toBe("ready"))
    expect(again.result.current).toEqual({ state: "ready", runId: DEFAULT_RUN_ID })
    expect(sessionsAskedOf(strict)).toEqual(["campus-walk-scene-granted-rr"])
  })

  it("is asked once for each scene, where the place opens another", async () => {
    const gateway = new FakeGateway()
    serveDefaultRun(gateway)
    const client = new GatewayClient({ fetch: gateway.fetch })
    const view = renderHook(({ scene }) => useDefaultRun(client, scene, { autoplay: true, pollMs: 1 }), { initialProps: { scene: sceneOf("campus-walk-scene-granted-rr") } })
    await waitFor(() => expect(stateOf(view)).toBe("ready"))
    view.rerender({ scene: sceneOf("campus-walk-scene-granted-pf") })
    expect(stateOf(view)).toBe("asking")
    await waitFor(() => expect(stateOf(view)).toBe("ready"))
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr", "campus-walk-scene-granted-pf"])
  })

  it("is not asked where there is no scene to run", () => {
    const gateway = new FakeGateway()
    const client = new GatewayClient({ fetch: gateway.fetch })
    const view = renderHook(() => useDefaultRun(client, null, { autoplay: true, pollMs: 1 }))
    expect(view.result.current).toEqual({ state: "idle", reason: "no-scene" })
    expect(gateway.requests).toHaveLength(0)
  })

  it("is not asked where the address says nothing is to play: the scene stays a preview of its script", () => {
    const gateway = new FakeGateway()
    const client = new GatewayClient({ fetch: gateway.fetch })
    const view = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: false, pollMs: 1 }))
    expect(view.result.current).toEqual({ state: "idle", reason: "not-asked" })
    expect(gateway.requests).toHaveLength(0)
  })

  it.each([
    ["refuses it for the boundary of a Live Site", 403, "只读"],
    ["has no engine to run it", 503, "引擎当前不可用"],
    ["knows nothing of the scene or its place", 404, "网关中没有这个场景"],
    ["will not have the request at all", 401, "登录"],
  ])("is given up with a sentence of the console's own where the gateway %s, and no run is asked for again", async (_what, status, words) => {
    const gateway = new FakeGateway()
    serveDefaultRun(gateway, { sessionStatus: status })
    const client = new GatewayClient({ fetch: gateway.fetch })
    const rejections = watchUnhandledRejections()
    const view = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }), { wrapper: StrictMode })

    expect(stateOf(view)).toBe("asking")
    await waitFor(() => expect(stateOf(view)).toBe("refused"))
    const refused = view.result.current
    if (refused.state !== "refused") {
      throw new Error("the run was not refused")
    }
    expect(refused.message).toContain("没有自动计算")
    expect(refused.message).toContain(words)
    // The refusal is not thrown at the page, and the scene is not asked of the gateway a second time while the page stays on it.
    await letRejectionsSurface()
    expect(rejections.count()).toBe(0)
    rejections.stop()
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr"])
  })

  it.each(["failed", "cancelled"] as const)("is given up where the job %s before it made a run, saying what became of it", async (standing) => {
    const gateway = new FakeGateway()
    const client = new GatewayClient({ fetch: gateway.fetch })
    serveDefaultRun(gateway, { job: standing })
    const view = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }))
    await waitFor(() => expect(stateOf(view)).toBe("refused"))
    const refused = view.result.current
    if (refused.state !== "refused") {
      throw new Error("the run was not refused")
    }
    expect(refused.message).toContain(standing === "failed" ? "ENGINE_UNAVAILABLE" : "cancelled")
  })

  it("reads the job until it ends, and names the run only then", async () => {
    const { gateway, setStanding } = gatewayWithJob("pending")
    const client = new GatewayClient({ fetch: gateway.fetch })
    const view = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }))

    await waitFor(() => expect(requestsTo(gateway, "GET", `/jobs/${JOB_ID}`).length).toBeGreaterThan(1))
    expect(stateOf(view)).toBe("asking")

    await act(async () => {
      setStanding("running")
      await letRejectionsSurface()
    })
    expect(stateOf(view)).toBe("asking")

    await act(async () => {
      setStanding("succeeded")
    })
    await waitFor(() => expect(view.result.current).toEqual({ state: "ready", runId: DEFAULT_RUN_ID }))
  })

  it("asks again for a scene whose run was refused once the page comes back to it", async () => {
    const gateway = new FakeGateway()
    gateway.answer("POST", "/api/v1/twin/sessions", () => ({ status: 503, body: { error_code: "ENGINE_UNAVAILABLE", message: "no engine", details: {} } }))
    const client = new GatewayClient({ fetch: gateway.fetch })
    const first = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }), { wrapper: StrictMode })
    await waitFor(() => expect(stateOf(first)).toBe("refused"))
    expect(sessionsAskedOf(gateway)).toHaveLength(1)
    first.unmount()

    // The engine is back: the page that comes back asks once more, and this time the run is made.
    serveDefaultRun(gateway)
    const second = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }), { wrapper: StrictMode })
    await waitFor(() => expect(stateOf(second)).toBe("ready"))
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr", "campus-walk-scene-granted-rr"])
  })

  it("is not shown as the run of another scene when the place changes while it is being computed", async () => {
    const gateway = new FakeGateway()
    let release: (() => void) | null = null
    gateway.answer("POST", "/api/v1/twin/sessions", () => ({ status: 201, body: { session_id: SESSION_ID, engine_backend: "python_ref", window_ms: 100 } }))
    gateway.answer("POST", `/api/v1/twin/sessions/${SESSION_ID}/run`, async () => {
      await new Promise<void>((resolve) => {
        release = () => resolve()
      })
      return { status: 202, body: defaultJobFixture("succeeded") }
    })
    const client = new GatewayClient({ fetch: gateway.fetch })
    const view = renderHook(({ scene }) => useDefaultRun(client, scene, { autoplay: true, pollMs: 1 }), {
      initialProps: { scene: sceneOf("campus-walk-scene-granted-rr") as ReturnType<typeof sceneOf> | null },
    })
    await waitFor(() => expect(release).not.toBeNull())

    // The scene on screen is let go before its run is made...
    view.rerender({ scene: null })
    expect(view.result.current).toEqual({ state: "idle", reason: "no-scene" })
    // ...and the run that is made meanwhile is not shown as anyone's.
    await act(async () => {
      release?.()
      await letRejectionsSurface()
    })
    expect(view.result.current).toEqual({ state: "idle", reason: "no-scene" })
  })
})

/** How many times the gateway was asked how one job stands. */
const jobReads = (gateway: FakeGateway, jobId: string = JOB_ID): number => requestsTo(gateway, "GET", `/api/v1/jobs/${jobId}`).length

/** Lets real time pass, so that anything a page left scheduled would run. */
const letTimePass = (ms = 80): Promise<void> =>
  act(async () => {
    await new Promise<void>((resolve) => {
      setTimeout(resolve, ms)
    })
  })

/** The job of the scene under proportional fairness, as the stand-in names it. */
const OTHER_JOB_ID = "job-default-pf"

describe("the reading of the job that makes the run", () => {
  it("stops as soon as the page that waited on the run goes away: no request and no pause outlive the page", async () => {
    const { gateway } = gatewayWithJob("running")
    const client = new GatewayClient({ fetch: gateway.fetch })
    const view = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }))

    // The job stands as running, and the page reads it again and again while it waits on it.
    await waitFor(() => expect(jobReads(gateway)).toBeGreaterThanOrEqual(3))
    view.unmount()
    const whenThePageWentAway = jobReads(gateway)

    await letTimePass()
    // Time went by, and the job was not read once more.
    expect(jobReads(gateway)).toBe(whenThePageWentAway)
  })

  it("stops for the scene a page has left for another scene, and waits on the other scene's job alone", async () => {
    const gateway = new FakeGateway()
    serveDefaultRun(gateway, { job: "running" })
    const client = new GatewayClient({ fetch: gateway.fetch })
    const view = renderHook(({ scene }) => useDefaultRun(client, scene, { autoplay: true, pollMs: 1 }), {
      initialProps: { scene: sceneOf("campus-walk-scene-granted-rr") as ReturnType<typeof sceneOf> | null },
    })
    await waitFor(() => expect(jobReads(gateway)).toBeGreaterThanOrEqual(3))

    view.rerender({ scene: sceneOf("campus-walk-scene-granted-pf") })
    await waitFor(() => expect(jobReads(gateway, OTHER_JOB_ID)).toBeGreaterThan(0))
    const readsOfTheFirstScene = jobReads(gateway)

    await letTimePass()
    // The first scene's job is read no more; the second scene's is, while its run is waited on.
    expect(jobReads(gateway)).toBe(readsOfTheFirstScene)
    expect(jobReads(gateway, OTHER_JOB_ID)).toBeGreaterThan(1)
    expect(stateOf(view)).toBe("asking")
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr", "campus-walk-scene-granted-pf"])
  })

  it("gives up where the job does not end within the time a page waits, and says so", async () => {
    const { gateway } = gatewayWithJob("running")
    const client = new GatewayClient({ fetch: gateway.fetch })
    const view = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1, maxWaitMs: 12 }))

    await waitFor(() => expect(stateOf(view)).toBe("refused"))
    const refused = view.result.current
    if (refused.state !== "refused") {
      throw new Error("the wait was not given up")
    }
    // The page says what became of the run, in the words every refusal of it is shown in, and how long it waited.
    expect(refused.message).toContain("没有自动计算这个场景")
    expect(refused.message).toContain("没有算完这次运行")

    // Nothing is read any more, and the run was submitted once and is not submitted again while the page stays.
    const whenItGaveUp = jobReads(gateway)
    await letTimePass()
    expect(jobReads(gateway)).toBe(whenItGaveUp)
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr"])
  })

  it("waits on a job for two minutes by default, and no longer", () => {
    expect(MOST_WAIT_MS).toBe(120_000)
  })

  it("is begun again against the same job where a page comes back to a scene whose run is still being computed, and no second run is submitted", async () => {
    const { gateway, setStanding } = gatewayWithJob("running")
    const client = new GatewayClient({ fetch: gateway.fetch })
    const first = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }))
    await waitFor(() => expect(jobReads(gateway)).toBeGreaterThanOrEqual(2))
    first.unmount()
    const whenThePageWentAway = jobReads(gateway)
    await letTimePass(40)
    expect(jobReads(gateway)).toBe(whenThePageWentAway)

    // The page comes back: it finds the run that was submitted, and reads its job; it opens no other session.
    const again = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }))
    await waitFor(() => expect(jobReads(gateway)).toBeGreaterThan(whenThePageWentAway))
    expect(stateOf(again)).toBe("asking")
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr"])

    await act(async () => {
      setStanding("succeeded")
    })
    await waitFor(() => expect(again.result.current).toEqual({ state: "ready", runId: DEFAULT_RUN_ID }))
    expect(requestsTo(gateway, "POST", `/sessions/${SESSION_ID}/run`)).toHaveLength(1)
  })

  it("reads the same job again where a page comes back after its wait ran out, and submits no other run", async () => {
    const { gateway, setStanding } = gatewayWithJob("running")
    const client = new GatewayClient({ fetch: gateway.fetch })
    const first = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1, maxWaitMs: 6 }))
    await waitFor(() => expect(stateOf(first)).toBe("refused"))
    const whenItGaveUp = jobReads(gateway)
    first.unmount()

    const again = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1, maxWaitMs: 200 }))
    await waitFor(() => expect(jobReads(gateway)).toBeGreaterThan(whenItGaveUp))
    expect(stateOf(again)).toBe("asking")
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr"])

    await act(async () => {
      setStanding("succeeded")
    })
    await waitFor(() => expect(again.result.current).toEqual({ state: "ready", runId: DEFAULT_RUN_ID }))
  })

  it("asks for nothing, not even a reading of the job, where the run of the scene was already made for this gateway session", async () => {
    const { gateway } = gatewayWithJob("succeeded")
    const client = new GatewayClient({ fetch: gateway.fetch })
    const first = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }))
    await waitFor(() => expect(stateOf(first)).toBe("ready"))
    first.unmount()
    const reads = jobReads(gateway)

    const again = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }))
    await waitFor(() => expect(stateOf(again)).toBe("ready"))
    await letTimePass(40)
    expect(jobReads(gateway)).toBe(reads)
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr"])
  })

  it("submits one run under strict mode while the job stands as running, and goes over to the run when the job ends", async () => {
    const { gateway, setStanding } = gatewayWithJob("running")
    const client = new GatewayClient({ fetch: gateway.fetch })
    const view = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }), { wrapper: StrictMode })

    // Strict mode mounts the page, lets it go and mounts it again while the job is still running.
    await waitFor(() => expect(jobReads(gateway)).toBeGreaterThanOrEqual(3))
    expect(stateOf(view)).toBe("asking")
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr"])
    expect(requestsTo(gateway, "POST", `/sessions/${SESSION_ID}/run`)).toHaveLength(1)

    await act(async () => {
      setStanding("succeeded")
    })
    await waitFor(() => expect(view.result.current).toEqual({ state: "ready", runId: DEFAULT_RUN_ID }))
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr"])
    expect(requestsTo(gateway, "POST", `/sessions/${SESSION_ID}/run`)).toHaveLength(1)
  })

  it("asks for the run again where a page comes back to a scene whose job ended without one", async () => {
    const { gateway } = gatewayWithJob("failed")
    const client = new GatewayClient({ fetch: gateway.fetch })
    const first = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }))
    await waitFor(() => expect(stateOf(first)).toBe("refused"))
    const readsWhenItEnded = jobReads(gateway)
    first.unmount()

    // The job's failure is not held against the scene: the page that comes back submits a run and reads its job.
    const again = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }))
    await waitFor(() => expect(jobReads(gateway)).toBeGreaterThan(readsWhenItEnded))
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr", "campus-walk-scene-granted-rr"])
    await waitFor(() => expect(stateOf(again)).toBe("refused"))
  })

  it("lets a page that has gone away be told nothing, though the job's answer arrives after it", async () => {
    const gateway = new FakeGateway()
    let release: (() => void) | null = null
    gateway.answer("POST", "/api/v1/twin/sessions", () => ({ status: 201, body: { session_id: SESSION_ID, engine_backend: "python_ref", window_ms: 100 } }))
    gateway.answer("POST", `/api/v1/twin/sessions/${SESSION_ID}/run`, () => ({ status: 202, body: defaultJobFixture("running") }))
    // The reading of the job is held back until the test lets it go.
    gateway.answer("GET", `/api/v1/jobs/${JOB_ID}`, async () => {
      await new Promise<void>((resolve) => {
        release = () => resolve()
      })
      return { status: 200, body: defaultJobFixture("succeeded") }
    })
    const client = new GatewayClient({ fetch: gateway.fetch })
    const view = renderHook(() => useDefaultRun(client, sceneOf(), { autoplay: true, pollMs: 1 }))
    await waitFor(() => expect(release).not.toBeNull())
    expect(jobReads(gateway)).toBe(1)

    view.unmount()
    await act(async () => {
      release?.()
      await letRejectionsSurface()
    })
    // The answer is not read into a page that has gone away, and nothing follows it.
    const reads = jobReads(gateway)
    await letTimePass(40)
    expect(jobReads(gateway)).toBe(reads)
  })
})
