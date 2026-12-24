// Runs before any test in every process the test runner starts.
//
// The gateway writes every instant in UTC, and the console shows an instant in the time zone of
// the person reading it. A test that looks for a time on a page therefore depends on the zone
// of the machine it runs on: the same test passes in Shanghai and fails in London. The zone is
// fixed here, for every test, so that the result is the same on every machine.
//
// A JavaScript runtime reads the zone when a `Date` is made, so the variable itself has to be
// set: the test runner's own way of replacing an environment variable keeps the change for the
// whole run, without a Node.js type in a project whose pages run only in a browser.
import { configure } from "@testing-library/react"
import { vi } from "vitest"

vi.stubEnv("TZ", "Asia/Shanghai")

// A test waits for a page to show something, and the wait ends as soon as it is there. The wait
// is given up after one second by default, which a page drawn by the component library does not
// always meet on a machine that is busy with other work: the same test then fails here and passes
// on a quiet one. A test that waits is given five seconds; one whose page is there sooner is not
// held up by this.
configure({ asyncUtilTimeout: 5000 })

// The component library asks the browser which colour scheme and which width the window has
// before it draws a page (a panel that folds on a narrow window; the scheme a person prefers). The
// test browser answers none of these questions, so it is told: a light scheme, a window that
// matches no width in particular, and that never changes.
Object.defineProperty(window, "matchMedia", {
  configurable: true,
  writable: true,
  value: (query: string): MediaQueryList => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    dispatchEvent: () => false,
  }),
})

// The library also watches the size of what it draws — a list that opens under a field, a table
// that keeps its columns — through the browser's size observer. The test browser has none; one
// that sees nothing is put in its place, so that the parts can be drawn without it. Both
// replacements may themselves be replaced by a test file that needs one of its own.
class ResizeObserverStub implements ResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

Object.defineProperty(window, "ResizeObserver", {
  configurable: true,
  writable: true,
  value: ResizeObserverStub,
})
