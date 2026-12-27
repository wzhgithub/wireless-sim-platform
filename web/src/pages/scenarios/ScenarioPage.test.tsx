/**
 * Tests for the 场景 page, driven the way a user drives it: through the
 * controls it renders — the three ways to start, the palette and the side
 * panels, the text view, the validation strip and the submission. The canvas
 * library itself is exercised through the editor's model (see model.test.ts);
 * these tests stub the browser API the canvas needs so the page can mount.
 */

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { ReactElement } from "react"
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom"
import { SessionProvider } from "../../session/SessionContext"
import { Card } from "../../ui/kit"
import { FakeGateway, fakeUser } from "../../testing/fakeGateway"
import {
  answerJobSubmission,
  answerPresets,
  answerScenarioGeneration,
  answerScenarioGenerationRefused,
  answerSubmissionRefused,
  answerValidateFailure,
  answerValidateOk,
  type FakePreset,
} from "../../testing/fakeScenarioRoutes"
import { ScenarioPage } from "./ScenarioPage"

/** jsdom has no ResizeObserver, which the canvas library needs to measure itself. */
class ResizeObserverStub {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", ResizeObserverStub)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

/** Where a submission lands: the 作业 page another implementer builds. */
function JobPageStub(): ReactElement {
  const params = useParams()
  return <p>作业页面：{params.jobId}</p>
}

function renderScenarioPage(gateway: FakeGateway): void {
  render(
    <MemoryRouter initialEntries={["/scenarios"]}>
      <SessionProvider fetch={gateway.fetch}>
        <Routes>
          <Route path="/scenarios" element={<ScenarioPage />} />
          <Route path="/jobs/:jobId" element={<JobPageStub />} />
        </Routes>
      </SessionProvider>
    </MemoryRouter>,
  )
}

/** Opens the editor from an empty scenario and returns the user handle. */
async function openEmptyScenario(gateway: FakeGateway, user: ReturnType<typeof userEvent.setup>): Promise<void> {
  renderScenarioPage(gateway)
  await user.click(screen.getByRole("button", { name: "空白场景" }))
  await screen.findByLabelText("场景文档")
}

/** Adds one profile and one node through the palette, and returns the node's id. */
async function addProfileAndNode(
  user: ReturnType<typeof userEvent.setup>,
  profileId = "profile-1",
): Promise<string> {
  await user.click(within(screen.getByRole("region", { name: "画像" })).getByRole("button", { name: "新增画像" }))
  const profileSelect = within(screen.getByRole("region", { name: "画像" })).getByLabelText("选择画像")
  await waitFor(() => expect((profileSelect as HTMLSelectElement).value).toBe(profileId))
  const palette = within(screen.getByRole("region", { name: "画布" })).getByLabelText("新节点的画像")
  await user.selectOptions(palette, profileId)
  await user.click(within(screen.getByRole("region", { name: "画布" })).getByRole("button", { name: "添加节点" }))
  return profileId === "profile-1" ? "node-1" : profileId
}

function nodeSelect(): HTMLSelectElement {
  return within(screen.getByRole("region", { name: "节点" })).getByLabelText("选择节点") as HTMLSelectElement
}

describe("the 场景 page's ways to start", () => {
  it("offers an empty scenario, the repository's examples, and a network generated from parameters", () => {
    renderScenarioPage(new FakeGateway(fakeUser()))
    expect(screen.getByRole("button", { name: "空白场景" })).toBeDefined()
    for (const label of ["点对点链路", "单中继骨干网", "红蓝对抗"]) {
      expect(screen.getByRole("button", { name: label })).toBeDefined()
    }
    // The third way asks the platform's own scenario generator, through the gateway.
    expect(screen.getByRole("button", { name: "生成网络" })).toBeDefined()
    expect(screen.queryByText(/网关目前还没有提供运行场景生成器的接口/)).toBeNull()
  })

  it("generates a network from the parameters given and opens it in the editor", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    answerScenarioGeneration(gateway, {
      scenario_id: "generated-mesh",
      duration_s: 1.0,
      environment: { propagation: { type: "prop.log_distance.v1", version: "1.0.0", params: { exponent: 3.0 } } },
      node_profiles: {
        terminal: {
          profile_id: "terminal",
          role: "terminal",
          mobility: { type: "mob.static.v1", version: "1.0.0" },
          interfaces: [
            {
              interface_id: "rf0",
              band_center_hz: 2400000000,
              bandwidth_hz: 20000000,
              tx_power_dbm: 18,
              antenna: { type: "ant.isotropic.v1", version: "1.0.0" },
              protocol_stack: { type: "mac.tdma.v1", version: "1.0.0" },
              channel_mode: "physical_model",
            },
          ],
        },
      },
      nodes: {
        "cluster-0-a": { node_id: "cluster-0-a", profile_id: "terminal", position_m: [0, 0, 1.5] },
        "cluster-0-b": { node_id: "cluster-0-b", profile_id: "terminal", position_m: [40, 0, 1.5] },
      },
      logical_links: {
        "generated-link": {
          link_id: "generated-link",
          src_node_id: "cluster-0-a",
          src_interface_id: "rf0",
          dst_node_id: "cluster-0-b",
          dst_interface_id: "rf0",
          link_role: "access",
        },
      },
    })
    renderScenarioPage(gateway)

    const card = screen.getByRole("region", { name: "按参数生成网络" })
    await user.type(within(card).getByLabelText("集群数量"), "1")
    await user.type(within(card).getByLabelText("每个集群的终端数量"), "2")
    await user.click(within(card).getByRole("button", { name: "生成网络" }))

    const document = (await screen.findByLabelText("场景文档")) as HTMLTextAreaElement
    expect(document.value).toContain("generated-mesh")
    expect(document.value).toContain("cluster-0-a")
    // The gateway was asked for exactly the parameters the user filled in.
    const request = gateway.requests.find((made) => made.path === "/api/v1/scenarios/generate")
    expect(request?.body).toEqual({ clusters: 1, terminals_per_cluster: 2 })
  })

  it("shows a parameter the gateway refuses, naming it, and stays on the start screen", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    // The message is the real gateway's own shape: it names the parameter first.
    answerScenarioGenerationRefused(gateway, {
      code: "SCHEMA_VALIDATION_ERROR",
      message:
        "the POST /api/v1/scenarios/generate request is not valid: clusters: Input should be greater than or equal to 1",
    })
    renderScenarioPage(gateway)

    const card = screen.getByRole("region", { name: "按参数生成网络" })
    await user.type(within(card).getByLabelText("集群数量"), "0")
    await user.click(within(card).getByRole("button", { name: "生成网络" }))

    expect(await within(card).findByRole("alert")).toBeDefined()
    expect(within(card).getByRole("alert").textContent).toContain("集群数量")
    expect(screen.queryByLabelText("场景文档")).toBeNull()
  })

  it("renders nothing of its own when the generator cannot be reached", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    renderScenarioPage(gateway)
    const card = screen.getByRole("region", { name: "按参数生成网络" })
    gateway.goDown()

    await user.click(within(card).getByRole("button", { name: "生成网络" }))

    await waitFor(() =>
      expect(gateway.requests.some((made) => made.path === "/api/v1/scenarios/generate")).toBe(true),
    )
    expect(within(card).queryByRole("alert")).toBeNull()
  })

  it("starts an empty scenario into the editor", async () => {
    const user = userEvent.setup()
    await openEmptyScenario(new FakeGateway(fakeUser()), user)
    expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("scenario_id: new-scenario")
    expect(screen.getByText(/画布上还没有节点/)).toBeDefined()
  })

  it("starts from an example scenario, with its nodes and links", async () => {
    const user = userEvent.setup()
    renderScenarioPage(new FakeGateway(fakeUser()))
    await user.click(screen.getByRole("button", { name: "点对点链路" }))
    await screen.findByLabelText("场景文档")
    expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("scenario_id: plain-link")
    expect((nodeSelect() as HTMLSelectElement).options).toHaveLength(3) // blank, a, b
    const links = within(screen.getByRole("region", { name: "链路" })).getByLabelText("选择链路")
    expect((links as HTMLSelectElement).options).toHaveLength(2) // blank, a>b
  })

  it("starts from an uploaded scenario document", async () => {
    const user = userEvent.setup()
    renderScenarioPage(new FakeGateway(fakeUser()))
    const yaml = [
      "scenario_id: uploaded",
      "duration_s: 3",
      "environment:",
      "  propagation:",
      "    type: prop.log_distance.v1",
      "    version: '1.0.0'",
      "",
    ].join("\n")
    await user.upload(screen.getByLabelText("场景文件"), new File([yaml], "uploaded.yaml", { type: "application/yaml" }))
    expect(await screen.findByLabelText("场景文档")).toBeDefined()
    expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("scenario_id: uploaded")
  })

  it("reports an uploaded file it cannot use, and stays on the start screen", async () => {
    const user = userEvent.setup()
    renderScenarioPage(new FakeGateway(fakeUser()))
    await user.upload(
      screen.getByLabelText("场景文件"),
      new File(["just: some text"], "wrong.json", { type: "application/json" }),
    )
    expect(await screen.findByRole("alert")).toBeDefined()
    expect(screen.getByRole("button", { name: "空白场景" })).toBeDefined()
  })
})

describe("editing nodes", () => {
  // These three drive dozens of real keystrokes through the editor, each one
  // re-serializing the document; on a loaded machine the default 5 s is not
  // enough, so they carry their own budget. No assertion depends on the clock.
  it("adds a node from the palette, names it, moves it and removes it", { timeout: 20000 }, async () => {
    const user = userEvent.setup()
    await openEmptyScenario(new FakeGateway(fakeUser()), user)

    const nodeId = await addProfileAndNode(user)
    expect(nodeId).toBe("node-1")
    expect((nodeSelect() as HTMLSelectElement).value).toBe("node-1")
    expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("node_id: node-1")

    // Naming: the node is renamed in the document and in every select.
    const nameInput = within(screen.getByRole("region", { name: "选中节点" })).getByLabelText("节点编号")
    await user.clear(nameInput)
    await user.type(nameInput, "alpha")
    await user.click(within(screen.getByRole("region", { name: "选中节点" })).getByRole("button", { name: "重命名" }))
    await waitFor(() => expect((nodeSelect() as HTMLSelectElement).value).toBe("alpha"))
    expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("node_id: alpha")

    // Moving: the coordinates the panel shows are the document's positions.
    const x = within(screen.getByRole("region", { name: "选中节点" })).getByLabelText("坐标 X（米）")
    await user.clear(x)
    await user.type(x, "15")
    await waitFor(() => expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("- 15"))

    // Removing: the node and its entries disappear.
    await user.click(within(screen.getByRole("region", { name: "选中节点" })).getByRole("button", { name: "删除节点" }))
    await waitFor(() => expect((nodeSelect() as HTMLSelectElement).value).toBe(""))
    expect(screen.getByText(/画布上还没有节点/)).toBeDefined()
  })
})

describe("editing links", () => {
  it("draws a link from one node to another and edits its role", { timeout: 20000 }, async () => {
    const user = userEvent.setup()
    await openEmptyScenario(new FakeGateway(fakeUser()), user)
    await addProfileAndNode(user)
    await user.click(within(screen.getByRole("region", { name: "画布" })).getByRole("button", { name: "添加节点" }))

    const newLink = within(screen.getByRole("region", { name: "新建链路" }))
    await user.selectOptions(newLink.getByLabelText("起点节点"), "node-1")
    await user.selectOptions(newLink.getByLabelText("终点节点"), "node-2")
    await user.click(newLink.getByRole("button", { name: "添加链路" }))

    const linkSelect = within(screen.getByRole("region", { name: "链路" })).getByLabelText("选择链路") as HTMLSelectElement
    await waitFor(() => expect(linkSelect.value).toBe("node-1>node-2"))
    expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("link_role: access")

    await user.selectOptions(within(screen.getByRole("region", { name: "选中链路" })).getByLabelText("角色"), "backbone")
    await waitFor(() =>
      expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("link_role: backbone"),
    )
  })
})

describe("editing traffic flows", () => {
  it("adds a flow between two nodes and edits its rate", { timeout: 20000 }, async () => {
    const user = userEvent.setup()
    await openEmptyScenario(new FakeGateway(fakeUser()), user)
    await addProfileAndNode(user)
    await user.click(within(screen.getByRole("region", { name: "画布" })).getByRole("button", { name: "添加节点" }))

    const newFlow = within(screen.getByRole("region", { name: "新建业务流" }))
    await user.selectOptions(newFlow.getByLabelText("起点节点"), "node-1")
    await user.selectOptions(newFlow.getByLabelText("终点节点"), "node-2")
    await user.click(newFlow.getByRole("button", { name: "添加业务流" }))

    const flowSelect = within(screen.getByRole("region", { name: "业务流" })).getByLabelText("选择业务流") as HTMLSelectElement
    await waitFor(() => expect(flowSelect.value).toBe("flow-1"))
    expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("rate_pps: 10")

    const chosen = within(screen.getByRole("region", { name: "选中业务流" }))
    const rate = chosen.getByLabelText("发送速率（包/秒）")
    await user.clear(rate)
    await user.type(rate, "25")
    await waitFor(() =>
      expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("rate_pps: 25"),
    )
  })
})

describe("editing the environment", () => {
  it("changes the noise figure and the path-loss exponent in the document", async () => {
    const user = userEvent.setup()
    await openEmptyScenario(new FakeGateway(fakeUser()), user)
    const environment = within(screen.getByRole("region", { name: "环境" }))
    await user.clear(environment.getByLabelText("噪声系数（dB）"))
    await user.type(environment.getByLabelText("噪声系数（dB）"), "7")
    await waitFor(() =>
      expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("noise_figure_db: 7"),
    )
    await user.clear(environment.getByLabelText("路径损耗指数"))
    await user.type(environment.getByLabelText("路径损耗指数"), "2.5")
    await waitFor(() =>
      expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("exponent: 2.5"),
    )
  })
})

describe("the text view", () => {
  it("applies a document typed as text to the editor's forms", async () => {
    const user = userEvent.setup()
    await openEmptyScenario(new FakeGateway(fakeUser()), user)
    const textarea = screen.getByLabelText("场景文档") as HTMLTextAreaElement
    // The document text carries `[` and `{`, which the keyboard API reads as
    // modifiers; the change event is the path the textarea's own onChange takes.
    fireEvent.change(
      textarea,
      {
        target: {
          value: [
            "scenario_id: text-edited",
            "duration_s: 2",
            "environment:",
            "  propagation:",
            "    type: prop.log_distance.v1",
            "    version: '1.0.0'",
            "nodes:",
            "  beta:",
            "    node_id: beta",
            "    profile_id: some-profile",
            "    position_m: [35, 5, 2]",
            "",
          ].join("\n"),
        },
      },
    )
    await waitFor(() =>
      expect(Array.from((nodeSelect() as HTMLSelectElement).options).map((option) => option.value)).toContain("beta"),
    )
    await user.selectOptions(nodeSelect(), "beta")
    expect((within(screen.getByRole("region", { name: "选中节点" })).getByLabelText("坐标 X（米）") as HTMLInputElement).value).toBe("35")
    expect((within(screen.getByRole("region", { name: "选中节点" })).getByLabelText("高度（米）") as HTMLInputElement).value).toBe("2")
  })

  it("reports text it cannot parse instead of losing it", async () => {
    const user = userEvent.setup()
    await openEmptyScenario(new FakeGateway(fakeUser()), user)
    const textarea = screen.getByLabelText("场景文档") as HTMLTextAreaElement
    fireEvent.change(textarea, { target: { value: "scenario_id: [broken" } })
    expect(await within(screen.getByRole("region", { name: "文本视图" })).findByRole("alert")).toBeDefined()
    // The document itself is untouched: the node list still shows what there was.
    expect((nodeSelect() as HTMLSelectElement).value).toBe("")
  })
})

describe("validation", () => {
  it("reports a scenario the gateway cannot compile, with the gateway's detail", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    answerValidateFailure(gateway, {
      code: "SEMANTIC_VALIDATION_ERROR",
      message: "logical link a>b references unknown node c",
    })
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "点对点链路" }))
    await screen.findByLabelText("场景文档")
    await user.click(screen.getByRole("button", { name: "重新校验" }))
    expect(await screen.findByText("场景未通过校验。")).toBeDefined()
    expect(document.body.textContent).toContain("logical link a>b references unknown node c")
  })

  it("reports a passing validation with the confidence level in Chinese", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    answerValidateOk(gateway, "hybrid_calibrated")
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "点对点链路" }))
    await screen.findByLabelText("场景文档")
    await user.click(screen.getByRole("button", { name: "重新校验" }))
    expect(await screen.findByText("校验通过。")).toBeDefined()
    expect(screen.getByText("置信级别：混合校准。")).toBeDefined()
  })

  it("renders nothing of its own when the gateway cannot be asked", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "点对点链路" }))
    await screen.findByLabelText("场景文档")
    await user.click(screen.getByRole("button", { name: "重新校验" }))
    // The page did ask the gateway, and then left the saying to the layout:
    // its notice is the way back, so the page shows no message of its own.
    await waitFor(() =>
      expect(gateway.requests.some((request) => request.method === "POST" && request.path === "/api/v1/validate")).toBe(true),
    )
    expect(screen.queryByRole("alert")).toBeNull()
  })
})

describe("submitting a job", () => {
  it("submits the scenario as a single_run job and opens the job's page", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    answerValidateOk(gateway)
    answerJobSubmission(gateway)
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "点对点链路" }))
    await screen.findByLabelText("场景文档")
    await user.click(screen.getByRole("button", { name: "提交作业" }))
    expect(await screen.findByText("作业页面：job-123")).toBeDefined()
    const submission = gateway.requests.find((request) => request.method === "POST" && request.path === "/api/v1/jobs")
    expect(submission).toBeDefined()
    expect((submission!.body as Record<string, unknown>)["job_kind"]).toBe("single_run")
    expect(((submission!.body as Record<string, unknown>)["scenario"] as Record<string, unknown>)["scenario_id"]).toBe("plain-link")
  })

  it("shows a refused submission with its reason", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    answerSubmissionRefused(gateway, {
      code: "SEMANTIC_VALIDATION_ERROR",
      message: "traffic flow victim has no route",
    })
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "点对点链路" }))
    await screen.findByLabelText("场景文档")
    await user.click(screen.getByRole("button", { name: "提交作业" }))
    expect(await screen.findByText("作业被网关拒绝。")).toBeDefined()
    expect(document.body.textContent).toContain("traffic flow victim has no route")
    // The user stays on the page and can try again.
    expect(screen.getByRole("button", { name: "提交作业" })).toBeDefined()
  })

  it("renders nothing of its own when a submission cannot reach the gateway", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "点对点链路" }))
    await screen.findByLabelText("场景文档")
    await user.click(screen.getByRole("button", { name: "提交作业" }))
    await waitFor(() =>
      expect(gateway.requests.some((request) => request.method === "POST" && request.path === "/api/v1/jobs")).toBe(true),
    )
    // The layout's notice is the way back; the page itself says nothing here.
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.getByRole("button", { name: "提交作业" })).toBeDefined()
  })
})

describe("Scenario Preset bundles", () => {
  it("registers a shipped bundle for the submission", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const registered: FakePreset[] = []
    answerPresets(gateway, registered)
    gateway.answer("POST", "/api/v1/presets", () => {
      registered.push({ preset_id: "wsim.red-blue-jamming", version: "1.0.0", sha256: "c".repeat(64) })
      return { status: 201, body: registered[0] }
    })
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "空白场景" }))
    await screen.findByLabelText("场景文档")
    const bundleRegion = screen.getByRole("region", { name: "红蓝对抗预设包（wsim.red-blue-jamming）" })
    expect(within(bundleRegion).getByText("尚未注册")).toBeDefined()
    await user.click(within(bundleRegion).getByRole("button", { name: "注册此预设包" }))
    await waitFor(() => expect(within(bundleRegion).getByText("已注册")).toBeDefined())
    const registration = gateway.requests.find(
      (request) => request.method === "POST" && request.path === "/api/v1/presets",
    )
    expect(((registration!.body as Record<string, unknown>)["preset"] as Record<string, unknown>)["preset_id"]).toBe(
      "wsim.red-blue-jamming",
    )
  })

  it("reports a registration the gateway refuses", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    answerPresets(gateway, [])
    gateway.answer("POST", "/api/v1/presets", () => ({
      status: 409,
      body: { error_code: "ARTIFACT_INTEGRITY_ERROR", message: "preset wsim.tdma-backbone@1.0.0 already exists", details: {} },
    }))
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "空白场景" }))
    await screen.findByLabelText("场景文档")
    const bundleRegion = screen.getByRole("region", { name: "TDMA 骨干网预设包（wsim.tdma-backbone）" })
    await user.click(within(bundleRegion).getByRole("button", { name: "注册此预设包" }))
    expect(await within(bundleRegion).findByText("预设包注册失败。")).toBeDefined()
    expect(bundleRegion.textContent).toContain("already exists")
  })

  it("adds a reference to a bundle, whose profiles become available read-only and copyable", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    answerPresets(gateway, [{ preset_id: "wsim.tdma-backbone", version: "1.0.0", sha256: "d".repeat(64) }])
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "空白场景" }))
    await screen.findByLabelText("场景文档")

    const refsQueries = within(
      within(screen.getByRole("region", { name: "预设包" })).getByRole("region", { name: "场景引用的预设包" }),
    )
    await user.selectOptions(refsQueries.getByLabelText("选择要引用的预设包"), "wsim.tdma-backbone@1.0.0")
    await user.click(refsQueries.getByRole("button", { name: "添加引用" }))
    expect(await screen.findByText("wsim.tdma-backbone@1.0.0")).toBeDefined()

    // The bundle's profiles appear in the palette, marked as preset profiles.
    const palette = within(screen.getByRole("region", { name: "画布" })).getByLabelText("新节点的画像")
    expect(Array.from((palette as HTMLSelectElement).options).map((option) => option.textContent)).toContain(
      "terminal（预设包）",
    )

    // A preset profile is never among the editable ones; a copy of it is.
    const profiles = within(screen.getByRole("region", { name: "画像" }))
    const ownOptions = Array.from((profiles.getByLabelText("选择画像") as HTMLSelectElement).options).map((option) => option.value)
    expect(ownOptions).not.toContain("terminal")
    await user.selectOptions(profiles.getByLabelText("选择要复制的预设包画像"), "wsim.tdma-backbone@1.0.0|terminal")
    await user.click(profiles.getByRole("button", { name: "复制为自有画像" }))
    await waitFor(() =>
      expect(
        Array.from((profiles.getByLabelText("选择画像") as HTMLSelectElement).options).map((option) => option.value),
      ).toContain("terminal-copy"),
    )
    // The copy is editable: its role can be changed in the form.
    await user.selectOptions(profiles.getByLabelText("选择画像"), "terminal-copy")
    await user.selectOptions(profiles.getByLabelText("角色"), "gateway")
    await waitFor(() =>
      expect((screen.getByLabelText("场景文档") as HTMLTextAreaElement).value).toContain("role: gateway"),
    )
  })

  it("brings an example's bundle along: the example's references resolve to the shipped bundles", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    answerPresets(gateway, [])
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "单中继骨干网" }))
    await screen.findByLabelText("场景文档")
    expect(screen.getByText("wsim.tdma-backbone@1.0.0")).toBeDefined()
    const palette = within(screen.getByRole("region", { name: "画布" })).getByLabelText("新节点的画像")
    const labels = Array.from((palette as HTMLSelectElement).options).map((option) => option.textContent)
    expect(labels).toContain("relay（预设包）")
    expect(labels).toContain("gateway（预设包）")
  })

  it("adds a preset bundle pasted as a document", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    answerPresets(gateway, [])
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "空白场景" }))
    await screen.findByLabelText("场景文档")
    const ownQueries = within(within(screen.getByRole("region", { name: "预设包" })).getByRole("region", { name: "添加自有预设包" }))
    // The pasted document carries `{...}` mappings, which the keyboard API reads
    // as modifiers; the change event is the path the textarea's own onChange takes.
    fireEvent.change(
      ownQueries.getByLabelText("预设包文档"),
      {
        target: {
          value: [
            "preset_id: my-circle",
            "version: '2.0'",
            "node_profiles:",
            "  circle:",
            "    profile_id: circle",
            "    role: terminal",
            "    mobility: {type: mob.static.v1, version: '1.0.0'}",
            "    interfaces:",
            "      - interface_id: rf0",
            "        band_center_hz: 2400000000",
            "        bandwidth_hz: 20000000",
            "        tx_power_dbm: 18",
            "        antenna: {type: ant.isotropic.v1, version: '1.0.0'}",
            "        protocol_stack: {type: mac.tdma.v1, version: '1.0.0'}",
            "",
          ].join("\n"),
        },
      },
    )
    await user.click(ownQueries.getByRole("button", { name: "解析预设包文档" }))
    expect(await screen.findByText(/已添加预设包/)).toBeDefined()
    expect(screen.getByRole("region", { name: "预设包 my-circle" })).toBeDefined()
  })

  it("offers a way to retry when the registered presets cannot be read", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", "/api/v1/presets", () => ({
      status: 500,
      body: { error_code: "INTERNAL", message: "the gateway broke", details: {} },
    }))
    renderScenarioPage(gateway)
    await user.click(screen.getByRole("button", { name: "空白场景" }))
    expect(await screen.findByText("读取已注册预设包失败。")).toBeDefined()
    answerPresets(gateway, [{ preset_id: "wsim.tdma-backbone", version: "1.0.0", sha256: "e".repeat(64) }])
    await user.click(screen.getByRole("button", { name: "重试" }))
    await waitFor(() => expect(screen.getByText(/网关上已注册 1 个预设包版本/)).toBeDefined())
  })
})

describe("the 场景 page's layout", () => {
  /** Every class name the start screen writes, on every element it draws. */
  function classesOfStartScreen(): string[] {
    return Array.from(document.querySelectorAll(".scenario-page [class]")).flatMap((element) =>
      (element.getAttribute("class") ?? "").split(/\s+/),
    )
  }

  /** A class of the stylesheet tool's own palette: a colour by a name of its own, not by what it means. */
  const TOOL_PALETTE =
    /(^|:)(bg|text|border|from|to|via|ring|fill|stroke|outline|decoration)-(slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3}/

  it("draws its ways to begin with the design system's colours alone", () => {
    renderScenarioPage(new FakeGateway(fakeUser()))

    expect(classesOfStartScreen().filter((name) => TOOL_PALETTE.test(name))).toEqual([])
  })

  it("draws each way to begin as the console's own card, the one the kit gives a page", () => {
    renderScenarioPage(new FakeGateway(fakeUser()))

    // A page takes its parts from the kit, so the console keeps one card — one edge, one corner,
    // one shadow — everywhere: everything the kit's Card gives a card, a way to begin carries.
    const card = screen.getByRole("region", { name: "空白场景" })
    const kitCard = render(<Card />)
    const given = Array.from(kitCard.container.firstElementChild!.classList)
    kitCard.unmount()
    expect(given.length).toBeGreaterThan(0)
    for (const name of given) {
      expect(card.classList.contains(name), name).toBe(true)
    }
  })

  it("sets each way to begin's main action at its foot, on the right", () => {
    renderScenarioPage(new FakeGateway(fakeUser()))

    expect(screen.getByRole("button", { name: "空白场景" }).closest("[class*='justify-end']")).not.toBeNull()
    expect(screen.getByRole("button", { name: "点对点链路" }).closest("[class*='justify-end']")).not.toBeNull()
    expect(screen.getByRole("button", { name: "生成网络" }).closest("[class*='justify-between']")).not.toBeNull()
  })

  it("keeps the validation and the submission at the heading's line, and gives the canvas the whole width beside the side panels", async () => {
    const user = userEvent.setup()
    await openEmptyScenario(new FakeGateway(fakeUser()), user)

    // The page's heading carries the state of the document and what can be done about it, as the
    // reference page's heading carries its state and its actions.
    const header = screen.getByRole("heading", { level: 1, name: "场景" }).closest("header")!
    expect(header.contains(screen.getByRole("button", { name: "重新校验" }))).toBe(true)
    expect(header.contains(screen.getByRole("button", { name: "提交作业" }))).toBe(true)
    expect(within(header).getByText("文档改动后会自动校验，也可以在这里立即校验。")).toBeDefined()

    // The canvas and the text view share the wide column, one above the other; the side panels,
    // the basics first, have a column of their own beside it.
    const canvas = screen.getByRole("region", { name: "画布" })
    const text = screen.getByRole("region", { name: "文本视图" })
    const basics = screen.getByRole("region", { name: "基本设置" })
    expect(canvas.parentElement).toBe(text.parentElement)
    expect(canvas.compareDocumentPosition(text) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(canvas.parentElement!.nextElementSibling?.contains(basics) ?? false).toBe(true)
    expect(basics.parentElement!.contains(screen.getByRole("region", { name: "节点" }))).toBe(true)
  })
})
