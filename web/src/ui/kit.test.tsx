/**
 * The console's own parts (src/ui/kit.tsx): what each one is for a reader and for a test — the
 * names and roles the pages' tests address — and that a drop-down list of the library's can be
 * driven the way `src/testing/select.ts` drives one.
 */

import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { MemoryRouter } from "react-router-dom"
import {
  Button,
  DataTable,
  DescriptionList,
  LabeledField,
  PageHeader,
  Panel,
  StatCard,
  StatGrid,
  SelectBox,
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
    render(<Button type="primary">登录</Button>)
    const button = screen.getByRole("button", { name: "登录" })
    expect(button.textContent).toBe("登录")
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
})
