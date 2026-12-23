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
    // The console's own scripts only ever talk to the gateway through relative addresses.
    globals: true,
  },
})

export default mergeConfig(build, test)
