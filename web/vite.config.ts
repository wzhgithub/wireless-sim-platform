import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import { mergeConfig } from 'vitest/config'

// The gateway serves this directory's build products at the root of the application, so every
// address the console uses is relative to that root: the build's base is '/'.
// The build products go to `static/`, not to Vite's default `dist/`: the repository ignores
// every `dist/` directory, and the console's build products are part of the repository, so
// that installing and running the platform needs no Node.js.
const build = defineConfig({
  plugins: [react()],
  build: {
    outDir: 'static',
    emptyOutDir: true,
    sourcemap: false,
  },
})

// The tests render the console's components in a simulated browser, in this process.
const test = defineConfig({
  test: {
    environment: 'jsdom',
    // No more than four test files run at the same time. Each of them draws pages of the
    // component library in a simulated browser, which takes a whole processor for itself; with
    // more of them at once they hold each other up, and a test that waits for a page runs out of
    // time — the same test passes on a quiet machine and fails on a busy one. Four run in about
    // two minutes, and pass as well when the machine is busy as when it is not.
    maxWorkers: 4,
    // A test of a page drawn by the component library takes a few seconds on a machine at rest,
    // and several times that when the machine is busy with other work: with five seconds, the
    // default, the same test passed on a quiet machine and failed on a busy one. Each test and
    // its hooks are given a minute. A test whose page is there sooner ends sooner; only a test
    // that is waiting for something that never comes waits the minute out, and fails then.
    testTimeout: 60000,
    hookTimeout: 60000,
    // The console's own scripts only ever talk to the gateway through relative addresses.
    globals: true,
    // Runs first in every test process: it fixes the time zone, so that a test that looks
    // for a time on a page gives the same result on every machine.
    setupFiles: ['./src/testing/setup.ts'],
  },
})

export default mergeConfig(build, test)
