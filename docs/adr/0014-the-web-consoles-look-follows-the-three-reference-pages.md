---
status: accepted
---

# The Web Console's look follows the three reference pages

This decision supersedes ADR-0012. The owner, looking at the console drawn in the manner of shadcn/ui, found it plain and its layout ugly, and named three single-file pages as what it is to meet: one for the look of the whole console, one for the three-dimensional scene, one for the Digital Twin's workflow. The three are kept unchanged under `docs/reference/twin-console/`, and the console is drawn in their manner: light by default, with deep navy text on a pale ground, white rounded panels, a few colours that each mean one thing, large numbers on a tinted ground, and controls that float over the scene. The Digital Twin, which had been nine pages of the navigation, becomes one workspace whose first screen is the place. The questions put to the owner and the owner's answers are recorded in `docs/design/redesign-deploy-ntn-grill.md`.

## The Decision

- **One look for the whole console.** The reference pages' visual language is used everywhere. The management pages (scenarios, experiments, jobs, measured data) take the same colours, type and panels as the twin, arranged more compactly and with less decoration.
- **Light by default.** The dark scheme remains a choice. It is kept usable and its text contrast is checked; it is not designed to match the reference pages.
- **One place, one screen.** The Digital Twin is a workspace, and the console opens on it. The scene fills the window. A status bar stays at the top with the venue, the run, the simulation time, the engine and the host's load. The view, playback and layer controls float over the scene. One panel is docked at the right and the experiment timeline at the bottom. The lab page's workflow — directing actions, the experiment library, the recommendation of stations, the origin of the data — opens from the scene as panels and drawers. The nine twin pages of the navigation are gathered into the workspace, the sidebar has two groups, and every run's page leads to its playback.
- **The scene carries the place.** The scene fills the available area. Its ground has roads, greens, water and the shadows of what stands on it; its buildings are solid, with facades and the venue's materials; it has a sky, a sun that casts shadows and a distance that fades. A terminal is known by its kind at any distance, a station stands on its roof with a tag, and access lines, traffic, handover and blockage are drawn in the scene. A coverage field can be laid over the scene with its legend, in the same colours as the plan. The views are named and swappable with a follow view, with a compass and touch. The scene draws only when something moves and runs on an integrated GPU, and nothing in it is loaded from another site. The ten criteria are written out in the record named above.
- **The numbers are the engine's, and each says where it came from.** No simplified model runs in the console: where a page shows a quantity, the engine computes it. What is carried over from the pages is their way of saying what stands behind a number and what a model is not. Every coverage field, link and metric shows who computed it — Sionna RT, the built-in ray caster, a measurement or an estimate — and a run's manifest records the GPU and the tracer. A scenario may require Sionna RT and is then refused on a host without it. A venue that has no measurement says so. A calibrated field reports its error on measured data it was not fitted on, beside the error before calibration.
- **Plain words.** The console reads in plain Chinese by default: 基站, 终端, 行人, 车辆, 机器狗. The platform's canonical terms remain a choice in the terminology setting. A terminal is never called 用户, as the glossary holds; the reference park page's column of that name is not carried over.

## Considered Options

- **Keep ADR-0012's manner (rejected).** The owner had seen it and found it plain. It was the second look the console had been given.
- **Adopt the reference look on the twin pages only (rejected).** Two looks in one console read as unfinished.
- **A dark scheme as the main design (rejected).** The three reference pages are light, and a scene's shadows, textures and distance fade are drawn for one ground.
- **Reproduce the pages' models in the console (rejected).** They are simplified and each page says so. The platform has an engine, and the twin's numbers are to be its.
- **A static sample for the owner to approve before the console's code changes (not taken).** The owner chose to have the console changed directly and to accept it once, when all the work is complete, against the ten criteria and photographs beside the reference pages.

## Consequences

- ADR-0012 is superseded. The values in `web/src/index.css` are replaced: the navy text, the pale ground, a brand colour on primary actions and on the active navigation item, and the radius and elevation of the reference pages. The chart palette, which is held apart in `web/src/ui/chartTheme.ts`, takes its colours from the same values. The print rules keep the light values.
- The frame changes with the workspace. The sidebar's groups and the nine twin routes are reorganised, and the tests that name them change with the code. Tests that read a page by role and label are kept as they are.
- The park venue is rebuilt from the geometry embedded in the reference page. Its pedestrians and vehicles move along the venue's routes with handovers computed by the engine, where today they stand still and keep one station.
- The gateway's security policy is unchanged: nothing comes from another site. A ground texture is drawn by the console's own script or shipped with its build.
- A coverage field that falls back from Sionna RT to the built-in caster is labelled so where it is shown, and no longer only in the trace file's metadata.
- ADR-0010's decision — a Web Console served by the Remote Job Gateway, for users who sign in, over HTTPS — is unchanged.
