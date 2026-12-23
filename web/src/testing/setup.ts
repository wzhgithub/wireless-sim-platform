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
import { vi } from "vitest"

vi.stubEnv("TZ", "Asia/Shanghai")
