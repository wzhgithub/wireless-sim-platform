/**
 * What every twin page is wrapped in: the words the page labels things with, and the notices it
 * shows as things change. A twin page wraps itself in these, so that it is whole wherever the
 * console's routes mount it; and each provider gives way to one already around it, so a page
 * opened inside the console's own providers shares theirs.
 */

import type { ReactElement, ReactNode } from "react"
import { TerminologyProvider } from "../terminology/TerminologyProvider"
import { ToastProvider } from "./ToastStack"

export interface TwinPageProvidersProps {
  readonly children: ReactNode
}

/** The providers a twin page keeps: the vocabulary in use, and the stack of notices. */
export function TwinPageProviders({ children }: TwinPageProvidersProps): ReactElement {
  return (
    <TerminologyProvider>
      <ToastProvider>{children}</ToastProvider>
    </TerminologyProvider>
  )
}
