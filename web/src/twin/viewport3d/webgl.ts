/**
 * Whether the browser knows WebGL at all.
 *
 * Asked without opening a context, so that the viewport can keep to the plan at once where three
 * dimensions are not to be had, and nowhere else: a graphics context is opened only by the canvas
 * that is drawn on, when it is drawn on (`SceneCanvas`), since a browser keeps a small number of
 * them and one opened for nothing is one taken from the next.
 */

/** Whether this browser defines WebGL, as every browser that can draw in three dimensions does. */
export function knowsWebGL(): boolean {
  return typeof WebGLRenderingContext !== "undefined" || typeof WebGL2RenderingContext !== "undefined"
}
