/**
 * Whether the browser can draw in three dimensions here, and the canvas to draw on when it can.
 *
 * A browser that has no WebGL at all is told by what it defines, without asking it for a context
 * it cannot give. One that has it is asked once: the canvas the context was opened on is the one
 * the renderer draws on, so no second context is spent.
 */

export interface PreparedCanvas {
  readonly canvas: HTMLCanvasElement
  /** Whether a WebGL context was opened on the canvas. */
  readonly hasContext: boolean
}

/** Makes the canvas the 3D viewport draws on, and says whether this browser can draw on it. */
export function prepareWebGLCanvas(): PreparedCanvas {
  const canvas = document.createElement("canvas")
  if (typeof WebGLRenderingContext === "undefined" && typeof WebGL2RenderingContext === "undefined") {
    return { canvas, hasContext: false }
  }
  try {
    return { canvas, hasContext: canvas.getContext("webgl2") !== null }
  } catch {
    return { canvas, hasContext: false }
  }
}
