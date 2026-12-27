/**
 * The console's own parts (src/ui/kit.tsx): what each one is for a reader and for a test — the
 * names and roles the pages' tests address — and that a drop-down list of the library's can be
 * driven the way `src/testing/select.ts` drives one.
 */

import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeAll, describe, expect, it } from "vitest"
import { MemoryRouter } from "react-router-dom"
import {
  AlertNotice,
  Button,
  CheckField,
  DataTable,
  DescriptionList,
  Dialog,
  FileField,
  FormActions,
  LabeledField,
  PageHeader,
  Panel,
  PasswordInput,
  RadioChoice,
  SegmentedControl,
  SelectBox,
  StatCard,
  StatGrid,
  StatusTag,
  TextLink,
} from "./kit"

describe("the console's parts", () => {
  it("a page's heading is a heading of the first level, with its sentence beneath", () => {
    render(
      <PageHeader title="作业" description="最新的在前。" extra={<Button>提交</Button>} />,
    )
    expect(screen.getByRole("heading", { level: 1, name: "作业" })).toBeDefined()
    expect(screen.getByText("最新的在前。")).toBeDefined()
    expect(screen.getByRole("button", { name: "提交" })).toBeDefined()
  })

  it("a panel is a region of its name, with a heading of its own", () => {
    render(<Panel label="示例场景">内容</Panel>)
    const region = screen.getByRole("region", { name: "示例场景" })
    expect(within(region).getByRole("heading", { level: 2, name: "示例场景" })).toBeDefined()
    expect(within(region).getByText("内容")).toBeDefined()
  })

  it("a button keeps the name it was given, of two Chinese characters too", () => {
    render(<Button>登录</Button>)
    const button = screen.getByRole("button", { name: "登录" })
    expect(button.textContent).toBe("登录")
  })

  it("keeps the colour of a leading button's label beside the step of its type scale", () => {
    render(<Button>登录</Button>)
    // A simulated browser draws nothing, so the classes are what is read: the label's colour must
    // survive being joined with the button's size — taken for a colour, that size would drop it,
    // and the label would be drawn in the button's own ground.
    const classes = screen.getByRole("button", { name: "登录" }).className.split(" ")
    expect(classes).toEqual(expect.arrayContaining(["text-primary-foreground", "text-field"]))
  })

  it.each([
    ["a leading one", {}],
    ["one that takes something away", { variant: "destructive" }],
    ["a quiet one", { variant: "ghost" }],
  ] as const)("leaves a button's outline to the keyboard's ring: %s", (_name, props) => {
    render(<Button {...props}>登录</Button>)
    // The ring of the keyboard's way through a page is the control's own outline. A button that
    // turned its outline off would be reached by the keyboard and never show it.
    const classes = screen.getByRole("button", { name: "登录" }).className.split(" ")
    expect(classes).not.toContain("outline-none")
    expect(classes).not.toContain("outline-hidden")
  })

  it("a table names its columns and holds the rows the page gives", () => {
    render(
      <DataTable caption="作业" columns={["类型", "状态"]}>
        <tr>
          <td>单次运行</td>
          <td>已完成</td>
        </tr>
      </DataTable>,
    )
    const table = screen.getByRole("table")
    expect(within(table).getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual([
      "类型",
      "状态",
    ])
    expect(within(table).getAllByRole("row")).toHaveLength(2)
  })

  it("a description list gives each value its name, and a status its colour", () => {
    render(
      <>
        <DescriptionList items={[{ label: "状态", content: <StatusTag tone="success">已完成</StatusTag> }]} />
        <StatGrid>
          <StatCard label="送达率" value="60%" />
        </StatGrid>
      </>,
    )
    const term = screen.getByText("状态")
    expect(term.tagName).toBe("DT")
    expect(term.nextElementSibling?.textContent).toBe("已完成")
    expect(screen.getByText("送达率")).toBeDefined()
    expect(screen.getByText("60%")).toBeDefined()
  })

  it("a number a listing counts stands at the end of its name's line, so the list is not pushed down", () => {
    render(<StatCard label="运行中" value="0" inline />)
    const card = screen.getByText("0").parentElement
    // One line: the name, then the number at the far end — on the tint the number's meaning has.
    expect(card?.className.split(" ")).toEqual(expect.arrayContaining(["items-center", "justify-between"]))
    expect(card?.textContent).toBe("运行中0")
  })

  it("a name wider than its card is cut with an ellipsis, not hard at the card's edge: the name's text is a run of its own", () => {
    render(<StatCard label="Terminal Node (终端节点)" value="200" inline />)
    // A browser draws an ellipsis only for the inline content of a box that hides its overflow. The
    // name's line is a flex container (it may carry an icon beside the name), and a flex container
    // has no inline content of its own: with the text directly inside it, a name wider than the
    // card is cut hard where the card ends — as the Twin Workspace's dock showed for the canonical
    // "Terminal Node (终端节点)". So the text sits in a run of its own that can be cut.
    const name = screen.getByText("Terminal Node (终端节点)")
    expect(name.tagName).toBe("SPAN")
    expect(name.className.split(" ")).toEqual(expect.arrayContaining(["min-w-0", "truncate"]))
    expect(name.parentElement?.textContent).toBe("Terminal Node (终端节点)")
  })

  it("a record's fields read as a strip set each value under its name, not in a two-column list", () => {
    render(<DescriptionList stacked items={[{ label: "状态", content: "已完成" }]} />)
    const list = screen.getByText("状态").closest("dl")
    expect(list?.className.split(" ")).toContain("is-stacked")
    // Still a term and its description, one after the other, whatever way it is drawn.
    const term = screen.getByText("状态")
    expect(term.tagName).toBe("DT")
    expect(term.nextElementSibling?.tagName).toBe("DD")
    expect(term.nextElementSibling?.textContent).toBe("已完成")
  })

  it("a strip's fields share its whole width: no empty column is left standing at its end", () => {
    render(<DescriptionList stacked items={[{ label: "状态", content: "已完成" }, { label: "场景", content: "a" }]} />)
    const columns = screen.getByText("状态").closest("dl")!.className.split(" ").filter((name) => name.startsWith("grid-cols-"))
    // However many fields there are, they fill the line they make: a track with no field in it
    // collapses (auto-fit) instead of keeping a field's width and leaving the row's end empty.
    expect(columns.some((name) => name.includes("auto-fit"))).toBe(true)
    expect(columns.some((name) => name.includes("auto-fill"))).toBe(false)
  })

  it("a form's actions stand at its foot, on the right", () => {
    render(<FormActions><Button>提交试验</Button></FormActions>)
    const actions = screen.getByRole("button", { name: "提交试验" }).parentElement
    expect(actions?.className.split(" ")).toEqual(expect.arrayContaining(["justify-end"]))
  })

  it("a link to another page is a link of its name", () => {
    render(
      <MemoryRouter>
        <TextLink to="/jobs">详情</TextLink>
      </MemoryRouter>,
    )
    expect(screen.getByRole("link", { name: "详情" }).getAttribute("href")).toBe("/jobs")
  })

  it("a drop-down list keeps its options addressable by their values", async () => {
    const user = userEvent.setup()
    let chosen = "log"
    render(
      <LabeledField label="传播模型">
        <SelectBox defaultValue="log" onChange={(event) => (chosen = event.target.value)}>
          <option value="log">对数距离</option>
          <option value="free">自由空间</option>
        </SelectBox>
      </LabeledField>,
    )
    const field = screen.getByLabelText("传播模型") as HTMLSelectElement
    expect(Array.from(field.options).map((option) => option.value)).toEqual(["log", "free"])

    await user.selectOptions(field, "free")

    expect(chosen).toBe("free")
  })

  it("a choice among a few is a group named by its legend, its radios named by their labels", async () => {
    const user = userEvent.setup()
    let chosen: "log" | "live" = "log"
    render(
      <RadioChoice<"log" | "live">
        legend="复现方式"
        name="replay-mode"
        value={chosen}
        onChange={(value) => (chosen = value)}
        options={[
          { value: "log", label: "按记录回放控制决策" },
          { value: "live", label: "重新执行仿真" },
        ]}
        hint="按记录回放直接重放运行记录下的控制决策。"
      />,
    )
    const group = screen.getByRole("group", { name: "复现方式" })
    expect(within(group).getByRole("radio", { name: "按记录回放控制决策" })).toBeDefined()
    expect(within(group).getByRole("radio", { name: "重新执行仿真" })).toBeDefined()
    expect(screen.getByText("按记录回放直接重放运行记录下的控制决策。")).toBeDefined()

    await user.click(within(group).getByRole("radio", { name: "重新执行仿真" }))

    expect(chosen).toBe("live")
  })

  it("a yes-or-no choice is one checkbox named by its text, and can be disabled", async () => {
    const user = userEvent.setup()
    let checked = false
    const view = render(
      <CheckField label="加入一个干扰机" checked={checked} onChange={(value) => (checked = value)} />,
    )
    const box = screen.getByRole("checkbox", { name: "加入一个干扰机" })

    await user.click(box)

    expect(checked).toBe(true)

    view.rerender(<CheckField label="加入一个干扰机" checked={false} onChange={() => {}} disabled />)
    expect((screen.getByRole("checkbox", { name: "加入一个干扰机" }) as HTMLInputElement).disabled).toBe(true)
  })

  it("a file field names the browser's own input by its label and says what was chosen", async () => {
    const user = userEvent.setup()
    const received: { file: File | null } = { file: null }
    render(
      <FileField label="场景文件" accept=".yaml,.yml,.json" onFile={(file) => (received.file = file)} />,
    )

    const input = screen.getByLabelText("场景文件") as HTMLInputElement
    expect(input.getAttribute("type")).toBe("file")
    expect(input.getAttribute("accept")).toBe(".yaml,.yml,.json")
    // The chooser's own input is out of the tab order: the Button is the
    // keyboard's way in, so no invisible tab stop sits before it.
    expect(input.getAttribute("tabindex")).toBe("-1")
    await user.upload(input, new File(["内容"], "plan.yaml", { type: "application/yaml" }))

    expect(received.file?.name).toBe("plan.yaml")
    expect(screen.getByText("已选择：plan.yaml")).toBeDefined()
    expect(screen.getByRole("button", { name: "选择文件…" })).toBeDefined()
  })

  it("a file field shows the name the page owns, and nothing once the page takes it back", async () => {
    const user = userEvent.setup()
    const received: { file: File | null } = { file: null }
    const view = render(<FileField label="场景文件" onFile={(file) => (received.file = file)} fileName={null} />)
    expect(screen.queryByText(/已选择：/)).toBeNull()

    // The page owns the name, so its `null` stands even after a chooser pick:
    // a pick the page then refuses leaves no stale name behind.
    await user.upload(screen.getByLabelText("场景文件") as HTMLInputElement, new File(["内容"], "plan.yaml", { type: "application/yaml" }))
    expect(received.file?.name).toBe("plan.yaml")
    expect(screen.queryByText(/已选择：/)).toBeNull()

    view.rerender(<FileField label="场景文件" onFile={(file) => (received.file = file)} fileName="plan.yaml" />)
    expect(screen.getByText("已选择：plan.yaml")).toBeDefined()

    // Left out again, the field keeps its own record of the chooser's pick.
    view.rerender(<FileField label="场景文件" onFile={(file) => (received.file = file)} />)
    expect(screen.getByText("已选择：plan.yaml")).toBeDefined()
  })

  it("a refused request is one alert carrying the page's sentence and its 重试", async () => {
    const user = userEvent.setup()
    let retried = 0
    render(
      <AlertNotice onRetry={() => (retried += 1)}>
        <p>审计记录加载失败。the store is locked</p>
      </AlertNotice>,
    )

    const alert = screen.getByRole("alert")
    expect(alert.textContent).toContain("审计记录加载失败。")
    expect(alert.textContent).toContain("the store is locked")

    await user.click(within(alert).getByRole("button", { name: "重试" }))

    expect(retried).toBe(1)
  })

  it("the button that shows a password is a control of its own, and does what it says", async () => {
    const user = userEvent.setup()
    render(
      <LabeledField label="口令">
        <PasswordInput name="password" defaultValue="a-secret" />
      </LabeledField>,
    )
    const field = screen.getByLabelText("口令") as HTMLInputElement
    expect(field.type).toBe("password")

    await user.click(screen.getByRole("button", { name: "显示口令" }))

    expect((screen.getByLabelText("口令") as HTMLInputElement).type).toBe("text")
    expect(screen.getByRole("button", { name: "隐藏口令" })).toBeDefined()
  })
})

describe("a segmented control", () => {
  it("is a group named by its legend, with one radio for each option, and chooses the one clicked", async () => {
    const user = userEvent.setup()
    let chosen: "day" | "hour" = "day"
    render(
      <SegmentedControl<"day" | "hour">
        label="统计窗"
        value={chosen}
        onChange={(value) => (chosen = value)}
        options={[
          { value: "day", label: "按天" },
          { value: "hour", label: "按时辰" },
        ]}
      />,
    )
    const group = screen.getByRole("group", { name: "统计窗" })
    expect((within(group).getByRole("radio", { name: "按天" }) as HTMLInputElement).checked).toBe(true)

    await user.click(within(group).getByRole("radio", { name: "按时辰" }))

    expect(chosen).toBe("hour")
  })

  it("takes no choice while it is disabled", () => {
    render(
      <SegmentedControl
        label="统计窗"
        value="day"
        onChange={() => undefined}
        disabled
        options={[{ value: "day", label: "按天" }]}
      />,
    )
    expect((screen.getByRole("radio", { name: "按天" }) as HTMLInputElement).disabled).toBe(true)
  })
})

describe("a dialog", () => {
  // The simulated browser does not open a dialog itself; opening one is made to set it open.
  beforeAll(() => {
    HTMLDialogElement.prototype.showModal = function open(this: HTMLDialogElement): void {
      this.setAttribute("open", "")
    }
    HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement): void {
      this.removeAttribute("open")
    }
  })

  it("is a window named by its title, carrying what it says and what it offers to do", () => {
    render(
      <Dialog open title="删除场景" onClose={() => undefined} actions={<Button variant="destructive">删除</Button>}>
        <p>场景和它的运行记录都会删除。</p>
      </Dialog>,
    )
    const dialog = screen.getByRole("dialog", { name: "删除场景" })
    expect(within(dialog).getByText("场景和它的运行记录都会删除。")).toBeDefined()
    expect(within(dialog).getByRole("button", { name: "删除" })).toBeDefined()
    expect(within(dialog).getByRole("button", { name: "关闭" })).toBeDefined()
  })

  it("is not there while it is closed", () => {
    render(
      <Dialog open={false} title="删除场景" onClose={() => undefined}>
        内容
      </Dialog>,
    )
    expect(screen.queryByRole("dialog")).toBeNull()
    expect(screen.queryByText("内容")).toBeNull()
  })

  it("closes by its button, by the Escape key and by a click on the dimmed page", async () => {
    const user = userEvent.setup()
    let closed = 0
    render(
      <Dialog open title="删除场景" onClose={() => (closed += 1)}>
        <p>场景和它的运行记录都会删除。</p>
      </Dialog>,
    )
    const dialog = screen.getByRole("dialog", { name: "删除场景" })

    await user.click(within(dialog).getByRole("button", { name: "关闭" }))
    await user.keyboard("{Escape}")
    dialog.dispatchEvent(new MouseEvent("click", { bubbles: true }))

    expect(closed).toBe(3)
  })

  it("keeps a click on what it says from closing it", async () => {
    const user = userEvent.setup()
    let closed = 0
    render(
      <Dialog open title="删除场景" onClose={() => (closed += 1)}>
        <p>场景和它的运行记录都会删除。</p>
      </Dialog>,
    )
    await user.click(screen.getByText("场景和它的运行记录都会删除。"))
    expect(closed).toBe(0)
  })
})
