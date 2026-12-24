import { configure, fireEvent, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { FakeGateway, fakeUser } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import { experimentDetailFixture, experimentSummaryFixture } from "../../testing/experimentFixtures"
import { jobFixture } from "../../testing/jobFixtures"
import { renderPageAt } from "./testRoutes"

// The page tests render into the simulated browser while this machine serves
// other work: five seconds is not always enough for one test, and the waits
// for elements to appear need more patience than the library's default too.
vi.setConfig({ testTimeout: 15000 })
configure({ asyncUtilTimeout: 5000 })

const SCENARIO_YAML = [
  "scenario_id: scenario-p2p",
  "duration_s: 60",
  "environment:",
  "  propagation:",
  '    type: free_space',
  '    version: "1.0"',
  "    params:",
  "      exponent: 2.5",
].join("\n")

const EXPERIMENT_YAML = [
  "experiment_id: exp-doc-1",
  "scenario:",
  "  scenario_id: scenario-p2p",
  "  duration_s: 60",
  "sweep_params:",
  "  environment.propagation.params.exponent:",
  "    - 2.5",
  "    - 3.5",
  "seed_list:",
  "    - 42",
].join("\n")

function serveSubmission(gateway: FakeGateway): FakeRequest[] {
  const submissions: FakeRequest[] = []
  gateway.answer("POST", "/api/v1/jobs", (request) => {
    submissions.push(request)
    return {
      status: 201,
      body: jobFixture({
        job_id: "job-exp-1",
        job_kind: "experiment",
        status: "pending",
        target_ref_id: "exp-doc-1",
        result: { run_count: 2 },
      }),
    }
  })
  return submissions
}

describe("submitting an experiment document", () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it("submits an uploaded document as an experiment job and follows it to the experiment's page", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const submissions = serveSubmission(gateway)
    gateway.answer("GET", "/api/v1/experiments/exp-doc-1", () => ({
      status: 200,
      body: experimentDetailFixture({ experiment_id: "exp-doc-1" }),
    }))
    renderPageAt(gateway, "/experiments")
    await screen.findByRole("region", { name: "提交试验文档" })

    const card = screen.getByRole("region", { name: "提交试验文档" })
    const file = new File([EXPERIMENT_YAML], "experiment.yaml", { type: "application/yaml" })
    await user.upload(within(card).getByLabelText("选择试验规格文件（YAML 或 JSON）"), file)
    const textarea = within(card).getByLabelText("试验规格文档（YAML 或 JSON）") as HTMLTextAreaElement
    await waitFor(() => expect(textarea.value).toContain("experiment_id: exp-doc-1")) // the file's text landed in the editor

    await user.click(within(card).getByRole("button", { name: "提交试验文档" }))

    const submission = submissions[0]
    expect(submission).toBeDefined()
    expect(submission!.path).toBe("/api/v1/jobs")
    const body = submission!.body as { job_kind: string; experiment: Record<string, unknown> }
    expect(body.job_kind).toBe("experiment")
    expect(body.experiment["experiment_id"]).toBe("exp-doc-1")
    expect(body.experiment["seed_list"]).toEqual([42])

    // A success takes the user to the experiment's page, which loads its detail.
    expect(await screen.findByRole("heading", { name: "试验 exp-doc-1" })).toBeDefined()
    expect(
      gateway.requests.some((request) => request.path === "/api/v1/experiments/exp-doc-1"),
    ).toBe(true)
  })

  it("reports a document the console cannot parse without sending anything", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const submissions = serveSubmission(gateway)
    renderPageAt(gateway, "/experiments")
    await screen.findByRole("region", { name: "提交试验文档" })

    const card = screen.getByRole("region", { name: "提交试验文档" })
    const textarea = within(card).getByLabelText("试验规格文档（YAML 或 JSON）") as HTMLTextAreaElement
    // user.type reads brackets and braces as key names, so the broken text is set directly.
    fireEvent.change(textarea, { target: { value: "experiment_id: [broken" } })
    await user.click(within(card).getByRole("button", { name: "提交试验文档" }))

    expect(screen.getByText(/无法解析试验文档/)).toBeDefined()
    expect(submissions).toHaveLength(0)
    // The page's own read-only loads (who am I, the listing) are all that was sent.
    expect(gateway.requests.every((request) => request.method === "GET")).toBe(true)
  })
})

describe("submitting an experiment from a scenario and the sweep form", () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  interface Submission {
    validate: FakeRequest[]
    jobs: FakeRequest[]
  }

  function serveValidateAndSubmit(gateway: FakeGateway, valid: boolean): Submission {
    const validate: FakeRequest[] = []
    const jobs: FakeRequest[] = []
    gateway.answer("POST", "/api/v1/validate", (request) => {
      validate.push(request)
      return {
        status: 200,
        body: valid
          ? { valid: true, build_plan: null, error: null }
          : {
              valid: false,
              build_plan: null,
              error: {
                error_code: "VALIDATION_FAILED",
                message: "the scenario is not valid: node node-1 has no profile",
                details: {},
              },
            },
      }
    })
    gateway.answer("POST", "/api/v1/jobs", (request) => {
      jobs.push(request)
      return {
        status: 201,
        body: jobFixture({
          job_id: "job-exp-2",
          job_kind: "experiment",
          status: "pending",
          target_ref_id: "exp-sweep-1",
          result: { run_count: 2 },
        }),
      }
    })
    return { validate, jobs }
  }

  async function fillSweepForm(user: ReturnType<typeof userEvent.setup>, gateway: FakeGateway): Promise<void> {
    renderPageAt(gateway, "/experiments")
    const card = await screen.findByRole("region", { name: "按场景填写扫描参数" })

    const file = new File([SCENARIO_YAML], "scenario.yaml", { type: "application/yaml" })
    await user.upload(within(card).getByLabelText("选择场景文档文件（YAML 或 JSON）"), file)
    const scenario = within(card).getByLabelText("场景文档（YAML 或 JSON）") as HTMLTextAreaElement
    await waitFor(() => expect(scenario.value).toContain("scenario_id: scenario-p2p")) // the file's text landed in the editor

    await user.type(within(card).getByLabelText("试验编号"), "exp-sweep-1")
    await user.type(
      within(card).getByLabelText("扫描参数 1：路径"),
      "environment.propagation.params.exponent",
    )
    await user.type(within(card).getByLabelText("扫描参数 1：取值"), "2.5, 3.5")
    const seeds = within(card).getByLabelText("种子列表（用逗号分隔）") as HTMLInputElement
    await user.clear(seeds) // the field starts with the usual single seed 42
    await user.type(seeds, "42, 43")
  }

  it("shows the document that will be submitted, built out of the scenario and the form", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    serveValidateAndSubmit(gateway, true)
    await fillSweepForm(user, gateway)

    const card = screen.getByRole("region", { name: "按场景填写扫描参数" })
    const preview = within(card).getByLabelText("提交的试验规格")
    expect(preview.textContent).toContain("experiment_id: exp-sweep-1")
    expect(preview.textContent).toContain("sweep_params")
    expect(preview.textContent).toContain("environment.propagation.params.exponent")
    expect(preview.textContent).toContain("seed_list")
  })

  it("builds the ExperimentSpec, validates the scenario first, submits it, and follows the experiment", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const served = serveValidateAndSubmit(gateway, true)
    gateway.answer("GET", "/api/v1/experiments/exp-sweep-1", () => ({
      status: 200,
      body: experimentDetailFixture({ experiment_id: "exp-sweep-1" }),
    }))
    await fillSweepForm(user, gateway)

    const card = screen.getByRole("region", { name: "按场景填写扫描参数" })
    await user.click(within(card).getByRole("button", { name: "提交试验" }))

    // The scenario is validated before anything is submitted.
    const validation = served.validate[0]
    expect(validation).toBeDefined()
    expect(validation!.path).toBe("/api/v1/validate")
    const validatedScenario = (validation!.body as { scenario: Record<string, unknown> }).scenario
    expect(validatedScenario["scenario_id"]).toBe("scenario-p2p")
    // The order the gateway saw: the dry-run first, the submission after it.
    const validateIndex = gateway.requests.findIndex((request) => request.path === "/api/v1/validate")
    const jobsIndex = gateway.requests.findIndex((request) => request.path === "/api/v1/jobs")
    expect(validateIndex).toBeGreaterThanOrEqual(0)
    expect(jobsIndex).toBeGreaterThan(validateIndex)

    const submission = served.jobs[0]
    expect(submission).toBeDefined()
    expect(submission!.path).toBe("/api/v1/jobs")
    const body = submission!.body as { job_kind: string; experiment: Record<string, unknown> }
    expect(body.job_kind).toBe("experiment")
    expect(body.experiment["experiment_id"]).toBe("exp-sweep-1")
    expect(body.experiment["sweep_params"]).toEqual({
      "environment.propagation.params.exponent": [2.5, 3.5],
    })
    expect(body.experiment["seed_list"]).toEqual([42, 43])
    expect(body.experiment["max_cpu_workers"]).toBe(4)
    expect(body.experiment["gpu_worker_slots"]).toBe(1)
    expect((body.experiment["scenario"] as Record<string, unknown>)["scenario_id"]).toBe("scenario-p2p")

    // A success takes the user to the experiment's page, which loads its detail.
    expect(await screen.findByRole("heading", { name: "试验 exp-sweep-1" })).toBeDefined()
    expect(
      gateway.requests.some((request) => request.path === "/api/v1/experiments/exp-sweep-1"),
    ).toBe(true)
  })

  it("reports a scenario the gateway cannot build before anything is submitted", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const served = serveValidateAndSubmit(gateway, false)
    await fillSweepForm(user, gateway)

    const card = screen.getByRole("region", { name: "按场景填写扫描参数" })
    await user.click(within(card).getByRole("button", { name: "提交试验" }))

    expect(served.validate).toHaveLength(1)
    expect(served.jobs).toHaveLength(0)
    const notice = await screen.findByText("场景没有通过网关的校验，什么都没有提交。")
    expect(notice.getAttribute("role")).toBe("status")
    expect(screen.getByText("网关返回：the scenario is not valid: node node-1 has no profile")).toBeDefined()
    // Nothing was submitted, so no experiment page was asked for or reached.
    expect(gateway.requests.every((request) => request.method !== "POST" || request.path === "/api/v1/validate")).toBe(true)
    expect(gateway.requests.every((request) => !request.path.startsWith("/api/v1/experiments/exp-sweep-1"))).toBe(true)
  })

  it("reports a form the console cannot build a spec out of without sending anything", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const served = serveValidateAndSubmit(gateway, true)
    await fillSweepForm(user, gateway)

    const card = screen.getByRole("region", { name: "按场景填写扫描参数" })
    // The experiment id is what makes the spec: clear it and nothing can be built.
    await user.clear(within(card).getByLabelText("试验编号"))
    await user.click(within(card).getByRole("button", { name: "提交试验" }))

    expect(screen.getByText("请填写试验编号。")).toBeDefined()
    expect(served.validate).toHaveLength(0)
    expect(served.jobs).toHaveLength(0)
  })

  it("refuses to submit while a number draft does not settle, and sends nothing", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const served = serveValidateAndSubmit(gateway, true)
    await fillSweepForm(user, gateway)

    const card = screen.getByRole("region", { name: "按场景填写扫描参数" })
    const cpu = within(card).getByLabelText("CPU 工作进程上限") as HTMLInputElement
    // Clearing the field commits nothing, so the page still holds the last
    // committed 4 behind it: the preview stands down and submit refuses
    // instead of sending that number.
    await user.clear(cpu)
    expect(screen.queryByLabelText("提交的试验规格")).toBeNull()
    await user.click(within(card).getByRole("button", { name: "提交试验" }))

    expect(screen.getByText("请把 CPU 工作进程上限和 GPU 推理槽位填写成不小于 1 的整数，再提交。")).toBeDefined()
    expect(served.validate).toHaveLength(0)
    expect(served.jobs).toHaveLength(0)

    // Below the field's least value reads the same way, with the field's own
    // sentence, and still sends nothing.
    await user.type(cpu, "0")
    expect(screen.getByText("请输入不小于 1 的整数。")).toBeDefined()
    await user.click(within(card).getByRole("button", { name: "提交试验" }))
    expect(served.validate).toHaveLength(0)
    expect(served.jobs).toHaveLength(0)

    // A number the field can vouch for settles it again: the preview returns
    // and the form submits the freshly committed value.
    gateway.answer("GET", "/api/v1/experiments/exp-sweep-1", () => ({
      status: 200,
      body: experimentDetailFixture({ experiment_id: "exp-sweep-1" }),
    }))
    await user.clear(cpu)
    await user.type(cpu, "2")
    expect(screen.getByLabelText("提交的试验规格")).toBeDefined()
    await user.click(within(card).getByRole("button", { name: "提交试验" }))
    expect(await screen.findByRole("heading", { name: "试验 exp-sweep-1" })).toBeDefined()
    const submission = served.jobs[0]
    expect(submission).toBeDefined()
    const body = submission!.body as { experiment: Record<string, unknown> }
    expect(body.experiment["max_cpu_workers"]).toBe(2)
  })

  it("lists the experiments once they exist, beside the submission forms", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", "/api/v1/experiments", () => ({
      status: 200,
      body: [experimentSummaryFixture({ experiment_id: "exp-earlier" })],
    }))
    renderPageAt(gateway, "/experiments")

    const table = await screen.findByRole("table", { name: "试验" })
    expect(within(table).getByRole("link", { name: "查看试验 exp-earlier 详情" })).toBeDefined()
    expect(screen.getByRole("region", { name: "提交试验文档" })).toBeDefined()
    expect(screen.getByRole("region", { name: "按场景填写扫描参数" })).toBeDefined()
  })
})
