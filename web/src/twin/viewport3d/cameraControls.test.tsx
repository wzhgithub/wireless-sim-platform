import { act, renderHook } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { useCameraControls } from "./cameraControls"

describe("the camera controls of a page", () => {
  it("ask for the whole place, following none, until a person asks for another view", () => {
    const { result } = renderHook(() => useCameraControls(null))

    expect(result.current.order.preset).toBe("overview")
    expect(result.current.order.serial).toBe(1)
    expect(result.current.followedNodeId).toBeNull()
  })

  it("follow the node the person chose when asked to follow", () => {
    const { result } = renderHook(() => useCameraControls("ue-004", "ue-001"))

    act(() => result.current.takePreset("follow"))

    expect(result.current.order.preset).toBe("follow")
    expect(result.current.followedNodeId).toBe("ue-004")
  })

  it("follow the scene's own terminal when asked to follow with nothing selected and nothing followed before", () => {
    const { result } = renderHook(() => useCameraControls(null, "ue-001"))

    act(() => result.current.takePreset("follow"))

    expect(result.current.order.preset).toBe("follow")
    expect(result.current.followedNodeId).toBe("ue-001")
  })

  it("follow none where neither a person nor the scene names a node", () => {
    const followedAfterAsking = (): string | null | undefined => {
      const { result } = renderHook(() => useCameraControls(null, null))
      act(() => result.current.takePreset("follow"))
      expect(result.current.order.preset).toBe("follow")
      return result.current.followedNodeId
    }

    // With no terminal named for the scene, and with none given at all.
    expect(followedAfterAsking()).toBeNull()
    const { result } = renderHook(() => useCameraControls(null))
    act(() => result.current.takePreset("follow"))

    expect(result.current.order.preset).toBe("follow")
    expect(result.current.followedNodeId).toBeNull()
  })

  it("stop following when the whole place, the street, the water, the plan from above or a corner is asked for", () => {
    const { result } = renderHook(() => useCameraControls(null, "ue-001"))
    act(() => result.current.takePreset("follow"))
    expect(result.current.followedNodeId).toBe("ue-001")

    for (const preset of ["overview", "street", "riverside", "top-down", "corner"] as const) {
      act(() => result.current.takePreset("follow"))
      act(() => result.current.takePreset(preset))

      expect(result.current.order.preset).toBe(preset)
      expect(result.current.followedNodeId).toBeNull()
    }
  })

  it("stop following, and come close to a node instead, when a node is located", () => {
    const { result } = renderHook(() => useCameraControls(null, "ue-001"))
    act(() => result.current.takePreset("follow"))

    act(() => result.current.locate("gnb-02"))

    expect(result.current.order.preset).toBe("focus")
    expect(result.current.order.nodeId).toBe("gnb-02")
    expect(result.current.followedNodeId).toBeNull()
  })

  it("stop following when the view is reset", () => {
    const { result } = renderHook(() => useCameraControls(null, "ue-001"))
    act(() => result.current.takePreset("follow"))

    act(() => result.current.reset())

    expect(result.current.order.preset).toBe("overview")
    expect(result.current.followedNodeId).toBeNull()
  })

  it("keep following the node followed last when the selection is cleared, in preference to the scene's own", () => {
    const { result, rerender } = renderHook(({ selected }: { readonly selected: string | null }) => useCameraControls(selected, "ue-001"), {
      initialProps: { selected: "ue-004" as string | null },
    })
    act(() => result.current.takePreset("follow"))
    expect(result.current.followedNodeId).toBe("ue-004")

    rerender({ selected: null })
    act(() => result.current.takePreset("corner"))
    act(() => result.current.takePreset("follow"))

    expect(result.current.followedNodeId).toBe("ue-004")
  })

  it("raise the number of the ask each time, so that the same view can be asked for again", () => {
    const { result } = renderHook(() => useCameraControls(null, "ue-001"))

    act(() => result.current.takePreset("follow"))
    const first = result.current.order.serial
    act(() => result.current.takePreset("follow"))

    expect(result.current.order.serial).toBe(first + 1)
  })
})
