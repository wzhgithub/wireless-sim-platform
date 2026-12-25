/**
 * The promise rejections no handler caught, as a test counts them. A page that lets a request's
 * refusal go unhandled leaves the browser with an error it cannot show, so a test of a refused
 * request watches for one; the test runner reports them too, and fails the run on them.
 *
 * The rejection is announced by the JavaScript runtime a moment after the promise was left
 * unhandled, so a test lets that moment pass (`letRejectionsSurface`) before it counts.
 */

interface Runtime {
  on(event: "unhandledRejection", listener: () => void): unknown
  off(event: "unhandledRejection", listener: () => void): unknown
}

/** The runtime under the test browser, which announces unhandled rejections; the project's types do not name it. */
const runtime = (globalThis as unknown as { process?: Runtime }).process

/** Counts the rejections no handler caught, from now until the watch is stopped. */
export function watchUnhandledRejections(): { readonly count: () => number; readonly stop: () => void } {
  let counted = 0
  const listener = (): void => {
    counted += 1
  }
  runtime?.on("unhandledRejection", listener)
  return {
    count: () => counted,
    stop: () => runtime?.off("unhandledRejection", listener),
  }
}

/** Lets the moment pass in which the runtime would announce a rejection left unhandled. */
export async function letRejectionsSurface(): Promise<void> {
  await new Promise<void>((resolve) => {
    setTimeout(resolve, 0)
  })
}
