import { render } from "@testing-library/react"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import type { FakeGateway } from "../../testing/fakeGateway"
import { SessionProvider } from "../../session/SessionContext"
import { MeasuredDataPage } from "./MeasuredDataPage"

/**
 * Renders the 实测数据 page the way the console's routes do — inside a router
 * and a session, but without the layout, so the page's own loading, empty and
 * error states are what the test sees (the layout would replace some of them
 * with its whole-console notices).
 */
export function renderPageAt(gateway: FakeGateway, initialPath: string): void {
  render(
    <MemoryRouter initialEntries={[initialPath]}>
      <SessionProvider fetch={gateway.fetch}>
        <Routes>
          <Route path="/measured-data" element={<MeasuredDataPage />} />
        </Routes>
      </SessionProvider>
    </MemoryRouter>,
  )
}
