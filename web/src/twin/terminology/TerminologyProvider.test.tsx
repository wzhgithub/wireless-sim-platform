import { act, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { ReactElement } from "react"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import type { TerminologyProfileJson, TerminologyProfileResponseJson } from "../api/types"
import { BUILTIN_TERMINOLOGY_PROFILES, CANONICAL_TERMS } from "./builtinProfiles"
import { TerminologyProvider, useTerminology } from "./TerminologyProvider"
import type { Terminology } from "./TerminologyProvider"
import { TerminologyImport, TerminologySwitcher } from "./TerminologySwitcher"
import { termKey } from "./termKey"

/** The ids the task brief spells them with; the platform stores the same vocabularies with hyphens. */
const BRIEF_IDS = ["canonical", "campus_binjiang", "lab_workbench", "subject4_3gpp", "high_speed_hetero"]
const SHIPPED_IDS = BUILTIN_TERMINOLOGY_PROFILES.map((profile) => profile.profile_id)

const CANONICAL_TERMINAL = "Terminal Node (终端节点)"

let terminology: Terminology | null = null

/** Shows what the console calls one term, and keeps the terminology it was given. */
function Probe({ term }: { readonly term: string }): ReactElement {
  terminology = useTerminology()
  return <p>{terminology.t(term)}</p>
}

function renderTerminology(gateway: FakeGateway, term = "Terminal Node") {
  return render(
    <SessionProvider fetch={gateway.fetch}>
      <TerminologyProvider>
        <TerminologySwitcher />
        <TerminologyImport />
        <Probe term={term} />
      </TerminologyProvider>
    </SessionProvider>,
  )
}

beforeEach(() => {
  window.localStorage.clear()
})

afterEach(() => {
  terminology = null
})

describe("the terminology the console labels things with", () => {
  it("labels things in the platform's own words until a person chooses another vocabulary", () => {
    renderTerminology(new FakeGateway())

    expect(screen.getByText(CANONICAL_TERMINAL)).toBeDefined()
    expect(terminology?.profileId).toBe("canonical")
  })

  it("switches across the five vocabularies the platform ships, under their ids however they are spelled", async () => {
    renderTerminology(new FakeGateway())
    const select = screen.getByRole("combobox", { name: "术语显示风格" })

    expect(within(select).getAllByRole("option").map((option) => option.getAttribute("value"))).toEqual(SHIPPED_IDS)

    for (const [index, briefId] of BRIEF_IDS.entries()) {
      const shipped = BUILTIN_TERMINOLOGY_PROFILES[index]
      if (shipped === undefined) {
        throw new Error(`no vocabulary at ${index}`)
      }
      // An id spelled with underscores names the vocabulary the platform stores with hyphens.
      act(() => terminology?.setProfileId(briefId))

      expect(terminology?.profileId).toBe(shipped.profile_id)
      expect(terminology?.t("Terminal Node")).toBe(shipped.aliases["terminal node"]?.[0])
    }

    // The control itself chooses by the id the vocabulary is stored under.
    const campus = SHIPPED_IDS[1]
    if (campus === undefined) {
      throw new Error("no second vocabulary shipped")
    }
    await userEvent.selectOptions(select, campus)
    expect(terminology?.profileId).toBe(campus)
  })

  it("gives each of the forty canonical terms a word under every vocabulary", () => {
    renderTerminology(new FakeGateway())

    for (const profile of BUILTIN_TERMINOLOGY_PROFILES) {
      act(() => terminology?.setProfileId(profile.profile_id))

      for (const term of CANONICAL_TERMS) {
        const expected = profile.aliases[termKey(term)]?.[0]
        expect(terminology?.t(term)).toBe(expected)
      }
    }
  })

  it("finds a term however it is cased, widened or spaced with a character that shows nothing", () => {
    renderTerminology(new FakeGateway())
    act(() => terminology?.setProfileId("lab-workbench"))

    const first = terminology?.t("terminal node")
    expect(terminology?.t("Ｔｅｒｍｉｎａｌ\u200b NODE")).toBe(first)
    expect(first).toBe(BUILTIN_TERMINOLOGY_PROFILES[2]?.aliases["terminal node"]?.[0])
  })

  it("keeps the person signed in the only thing called a user, under every vocabulary", () => {
    renderTerminology(new FakeGateway())

    for (const profile of BUILTIN_TERMINOLOGY_PROFILES) {
      act(() => terminology?.setProfileId(profile.profile_id))

      for (const term of CANONICAL_TERMS.filter((term) => term !== "User")) {
        const label = terminology?.t(term) ?? ""
        expect(label).not.toMatch(/用户/)
        expect(label).not.toMatch(/(?<![a-z])users?(?![a-z])/i)
      }
      // The person signed in is named by each vocabulary in its own way, and is never left without a word.
      expect(terminology?.t("User")).toBe(profile.aliases["user"]?.[0])
    }
  })
})

describe("the vocabularies the gateway stores", () => {
  const stored = (profile: TerminologyProfileJson, ownerUserId: string | null): TerminologyProfileResponseJson => ({
    profile,
    sha256: "a".repeat(64),
    owner_user_id: ownerUserId,
    created_at: "2026-12-25T08:00:00Z",
  })

  const subjectSeven: TerminologyProfileJson = {
    profile_id: "subject-seven",
    version: "1.0.0",
    name: "课题七",
    description: "",
    aliases: { "terminal node": ["感知节点"], user: ["值班研究员"] },
  }

  function serveProfiles(gateway: FakeGateway, profiles: readonly TerminologyProfileResponseJson[]): void {
    gateway.answer("GET", "/api/v1/twin/terminology", () => ({ status: 200, body: { profiles } }))
  }

  it("are offered beside the platform's, and a stored vocabulary's label is used once it is chosen", async () => {
    const gateway = new FakeGateway()
    serveProfiles(gateway, [stored(subjectSeven, "usr-researcher")])
    renderTerminology(gateway)

    await screen.findByRole("option", { name: "课题七" })
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "术语显示风格" }), "subject-seven")

    expect(screen.getByText("感知节点")).toBeDefined()
    expect(terminology?.t("User")).toBe("值班研究员")
  })

  it("take the place of the platform's own copy when the gateway has a newer one", async () => {
    const gateway = new FakeGateway()
    const [canonical] = BUILTIN_TERMINOLOGY_PROFILES
    if (canonical === undefined) {
      throw new Error("no vocabulary shipped")
    }
    serveProfiles(gateway, [
      stored(
        { ...canonical, version: "2.0.0", aliases: { ...canonical.aliases, "terminal node": ["Terminal Node (终端)"] } },
        null,
      ),
    ])
    renderTerminology(gateway)

    await waitFor(() => expect(terminology?.t("Terminal Node")).toBe("Terminal Node (终端)"))
    expect(terminology?.hydration).toBe("ready")
  })

  it.each([
    ["a 403", 403, "FORBIDDEN"],
    ["a 404", 404, "RESOURCE_NOT_FOUND"],
    ["a 500", 500, "INTERNAL_ERROR"],
  ])("are done without when the gateway answers %s: the platform's vocabularies stay", async (_what, status, code) => {
    const gateway = new FakeGateway()
    gateway.answer("GET", "/api/v1/twin/terminology", () => ({ status, body: { error_code: code, message: "no", details: {} } }))
    renderTerminology(gateway)

    expect(await screen.findByText(CANONICAL_TERMINAL)).toBeDefined()
    expect(within(screen.getByRole("combobox", { name: "术语显示风格" })).getAllByRole("option")).toHaveLength(5)
    expect(terminology?.hydration).toBe("failed")
  })

  it("are done without when the gateway cannot be reached", async () => {
    const gateway = new FakeGateway()
    gateway.goDown()
    renderTerminology(gateway)

    await waitFor(() => expect(terminology?.hydration).toBe("failed"))
    expect(within(screen.getByRole("combobox", { name: "术语显示风格" })).getAllByRole("option")).toHaveLength(5)
  })
})

describe("a vocabulary imported in the console", () => {
  function packFile(pack: unknown): File {
    return new File([typeof pack === "string" ? pack : JSON.stringify(pack)], "aliases.json", { type: "application/json" })
  }

  const pack = {
    profile_id: "subject-eight",
    version: "1.0.0",
    name: "课题八",
    description: "",
    aliases: { "terminal node": ["观测终端"], "base station": ["锚点"], user: ["值守人"] },
  }

  it("is labelled with at once, and remembered for the next visit", async () => {
    const gateway = new FakeGateway()
    gateway.answer("GET", "/api/v1/twin/terminology", () => ({ status: 200, body: { profiles: [] } }))
    const first = renderTerminology(gateway)

    await userEvent.upload(screen.getByLabelText("导入别名表"), packFile(pack))

    await waitFor(() => expect(terminology?.profileId).toBe("subject-eight"))
    expect(terminology?.t("Terminal Node")).toBe("观测终端")
    expect(terminology?.t("User")).toBe("值守人")
    first.unmount()

    renderTerminology(new FakeGateway())
    expect(terminology?.profileId).toBe("subject-eight")
    expect(terminology?.t("Terminal Node")).toBe("观测终端")
  })

  it.each([
    ["the English word", ["User"]],
    ["the Chinese word", ["用户"]],
    ["the Chinese word inside a longer one", ["步行用户"]],
  ])("is refused when it calls a terminal %s, and the vocabulary in use stays", async (_what, labels) => {
    renderTerminology(new FakeGateway())
    act(() => terminology?.setProfileId("lab-workbench"))
    const labelBefore = screen.getByText(BUILTIN_TERMINOLOGY_PROFILES[2]?.aliases["terminal node"]?.[0] ?? "none")

    await userEvent.upload(
      screen.getByLabelText("导入别名表"),
      packFile({ ...pack, aliases: { "terminal node": labels, user: ["值守人"] } }),
    )

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("用户")
    expect(alert.textContent).toContain(labels[0])
    expect(terminology?.profileId).toBe("lab-workbench")
    expect(screen.getByText(labelBefore.textContent ?? "")).toBeDefined()
    expect(within(screen.getByRole("combobox", { name: "术语显示风格" })).getAllByRole("option")).toHaveLength(5)
  })

  it("is refused when the file is not JSON, and says so without changing anything", async () => {
    renderTerminology(new FakeGateway())

    await userEvent.upload(screen.getByLabelText("导入别名表"), packFile("{ not json"))

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("JSON")
    expect(terminology?.profileId).toBe("canonical")
  })
})
