/**
 * The browser's WebSocket as a test holds it: every socket a page opened, what address it was
 * opened on, and the way to send to it. A test puts it in place of the browser's own with
 * `vi.stubGlobal("WebSocket", FakeSocket)`.
 */

import { vi } from "vitest"

export class FakeSocket {
  static instances: FakeSocket[] = []
  onopen: (() => void) | null = null
  onmessage: ((event: { readonly data: unknown }) => void) | null = null
  onerror: (() => void) | null = null
  onclose: (() => void) | null = null
  readonly close = vi.fn()
  constructor(readonly url: string | URL) {
    FakeSocket.instances.push(this)
  }
  /** The socket a page opened last. */
  static newest(): FakeSocket {
    return FakeSocket.instances.at(-1) as FakeSocket
  }
  /** Sends one message as the browser would hand it to the page: as text. */
  receive(message: unknown): void {
    this.onmessage?.({ data: typeof message === "string" ? message : JSON.stringify(message) })
  }
}

/** Forgets every socket opened so far. */
export function forgetSockets(): void {
  FakeSocket.instances = []
}
