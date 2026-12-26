/**
 * A WebGL context that answers whatever a renderer asks of it and draws nothing: enough for
 * Three.js to start a renderer over a canvas in a test browser that has no graphics card. Every
 * constant the renderer names gets a number of its own; every method returns something the
 * renderer can go on with.
 */

/** How many contexts the renderer gave up, as a browser lets it: one for each canvas that went away. */
let contextsReleased = 0

/** How many frames the renderer drew: a frame begins with the renderer clearing its canvas. */
let framesCleared = 0

export function standInOutcomes(): { readonly contextsReleased: number; readonly framesCleared: number } {
  return { contextsReleased, framesCleared }
}

export function resetStandIn(): void {
  contextsReleased = 0
  framesCleared = 0
}

export function fakeWebGLContext(viewport: { readonly width: number; readonly height: number }): unknown {
  let next = 100
  const constants = new Map<string, number>()
  const known: Record<string, number> = {
    VERSION: 1,
    SHADING_LANGUAGE_VERSION: 2,
    SCISSOR_BOX: 3,
    VIEWPORT: 4,
    HIGH_FLOAT: 5,
    MEDIUM_FLOAT: 6,
    HIGH_INT: 7,
    MEDIUM_INT: 8,
    MAX_TEXTURE_SIZE: 9,
    MAX_TEXTURE_IMAGE_UNITS: 10,
    MAX_VERTEX_TEXTURE_IMAGE_UNITS: 11,
    MAX_COMBINED_TEXTURE_IMAGE_UNITS: 12,
    MAX_VERTEX_ATTRIBS: 13,
    MAX_VERTEX_UNIFORM_VECTORS: 14,
    MAX_FRAGMENT_UNIFORM_VECTORS: 15,
    MAX_VARYING_VECTORS: 16,
  }
  const answers: Record<string, unknown> = {
    getParameter: (parameter: number) =>
      parameter === 1
        ? "WebGL 2.0"
        : parameter === 2
          ? "WebGL GLSL ES 3.00"
          : parameter === 3 || parameter === 4
            ? new Int32Array([0, 0, viewport.width, viewport.height])
            : parameter === 9 || parameter === 10 || parameter === 11 || parameter === 12
              ? 16
              : parameter === 13 || parameter === 14 || parameter === 15 || parameter === 16
                ? 4096
                : 16,
    getExtension: (name: string) =>
      name === "WEBGL_lose_context" ? { loseContext: () => void (contextsReleased += 1) } : null,
    getSupportedExtensions: () => [],
    getShaderPrecisionFormat: () => ({ precision: 23, rangeMin: 127, rangeMax: 127 }),
    getContextAttributes: () => ({
      alpha: true,
      antialias: true,
      depth: true,
      stencil: false,
      premultipliedAlpha: true,
      preserveDrawingBuffer: false,
    }),
    checkFramebufferStatus: () => 36053,
    isContextLost: () => false,
    getProgramParameter: () => true,
    getShaderParameter: () => true,
    getProgramInfoLog: () => "",
    getShaderInfoLog: () => "",
    getActiveUniform: () => ({ name: "x", size: 1, type: 0 }),
    getActiveAttrib: () => ({ name: "a", size: 1, type: 0 }),
    getUniformLocation: () => ({}),
    getAttribLocation: () => 0,
    getError: () => 0,
    createProgram: () => ({}),
    createShader: () => ({}),
    createTexture: () => ({}),
    createBuffer: () => ({}),
    createFramebuffer: () => ({}),
    createVertexArray: () => ({}),
    createQuery: () => ({}),
  }
  return new Proxy<Record<string, unknown>>({}, {
    get(_item, property: string) {
      if (property in answers) {
        return answers[property]
      }
      if (property === "clear") {
        return () => void (framesCleared += 1)
      }
      if (known[property] !== undefined) {
        return known[property]
      }
      if (/^[A-Z][A-Z0-9_]*$/.test(property)) {
        if (!constants.has(property)) {
          next += 1
          constants.set(property, next)
        }
        return constants.get(property)
      }
      return () => undefined
    },
    set: () => true,
  })
}
