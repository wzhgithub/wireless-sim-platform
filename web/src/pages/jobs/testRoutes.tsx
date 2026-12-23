import { render } from "@testing-library/react"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import type { FakeGateway } from "../../testing/fakeGateway"
import { SessionProvider } from "../../session/SessionContext"
import { JobsPage } from "./JobsPage"
import { JobDetailPage } from "./JobDetailPage"
import { RunPage } from "./RunPage"

/**
 * Renders one of the job pages the way the console's routes do — inside a router
 * and a session, but without the layout, so a page's own loading, empty and
 * error states are what the test sees (the layout would replace some of them
 * with its whole-console notices).
 */
export function renderPageAt(gateway: FakeGateway, initialPath: string): void {
  render(
    <MemoryRouter initialEntries={[initialPath]}>
      <SessionProvider fetch={gateway.fetch}>
        <Routes>
          <Route path="/jobs" element={<JobsPage />} />
          <Route path="/jobs/:jobId" element={<JobDetailPage />} />
          <Route path="/runs/:runId" element={<RunPage />} />
        </Routes>
      </SessionProvider>
    </MemoryRouter>,
  )
}
