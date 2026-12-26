# The Constellation View

The `Constellation View` of the Digital Twin (ADR-0015, "In the twin"; Q21 of
`docs/design/redesign-deploy-ntn-grill.md`): the Earth, the orbits, the satellites, the
`Feeder Station` s, the park and the reach of the beams on the ground, with the controls that
work them. It is built as a component of its own, in this directory and nowhere else, with one
point of attachment, so that it can be taken into the new Twin Workspace when the lines are
merged without having been written against the console the appearance line is replacing.

## What it draws

| In the scene | How |
| --- | --- |
| The Earth | A sphere of 6,371 km, as in TR 38.811, with a texture the console's own script paints (`earthTexture.ts`): the ocean and a coarse outline of the continents from the points shipped in `continents.ts`. Nothing is loaded from anywhere. |
| The orbits | One line of positions for every orbital plane of every shell (`LineLoop`), as the gateway gives it at the first instant of the span, turned about the Earth's axis by the angle the gateway gives as time moves. |
| The satellites | A point of a fixed size in pixels of the page (`sizeAttenuation: false`), a disc, so that a satellite is as visible from beyond the highest orbit as from the region of the park. Three.js scales a point's size by the renderer's pixel ratio when it gives it to the graphics card, so the marks are as wide on the page on a screen of several device pixels to one as on any other. |
| The Feeder Stations and the park | Points of a fixed size in pixels — a square for a station, a diamond for the park — with labels placed where they are drawn, and hidden when the Earth is in the way. |
| The reach of the beams | The line where each beam's cone meets the ground, drawn for every satellite the park sees at or above the least elevation of its shell's pattern. Far from the park each satellite's reach is one outline. Near it (the camera within 2,500 km of the park) every beam is drawn for the satellites nearest to the park only — those whose point on the ground below them lies nearest to it, as many as draw no more circles than `MOST_BEAM_CIRCLES_OVER_PARK` (152: eight satellites of nineteen beams, four of thirty-seven) — and nothing for the rest: from there the beams of each of two hundred satellites, or their outlines, cover the ground they are drawn on. A satellite's beams are drawn whole or not at all, so the nearest one is drawn however many it has. The layer can be switched off from the legend. |

Marks of a kind are told apart by shape as well as by colour. Every colour is the value of a
design token of `web/src/index.css`, read by the token's name (`colours.ts`); the stylesheet of
the component (`constellation.css`) uses the same tokens by name and defines none. The
orbital shells take their colours in turn from five tokens, so that satellites, orbits and beams
of one shell read alike.

The canvas draws only when something changes: the time while it is played, a flight to a named
view, the camera while a person moves it, the data, the colours or the room. A view at rest asks
for no frame.

## Where its data comes from

The gateway answers the view under `/api/v1/constellations` (`wsim/gateway/constellation_routes.py`,
built in `wsim/gateway/constellation_view.py`):

* `GET /api/v1/constellations` — the constellations the platform ships;
* `GET /api/v1/constellations/{constellation_ref}/view?from_s=0&to_s=600&step_s=10` — one of them
  over a span of simulation time: every satellite's position at each sampled instant, every
  orbital plane as a line, the `Feeder Station` s, the park (said to be an assumption), how far
  the Earth has turned at each instant, and the beams of each shell.

Every position comes from `wsim.engine_ref.orbits` and from nowhere else, so the view and a run
never disagree about where a satellite is. Between two sampled instants the view interpolates
in a straight line; the step is the view's to choose (`chooseStepS` in `api.ts`), and the gateway
refuses an answer that would hold more positions than an answer carries, naming the least step
that fits. The first generation of Starlink (4,408 satellites) is asked by 30 s over its 1,200 s:
41 instants and 180,728 positions, a satellite moving nearly 230 km between two of them. A step too
small for its span is refused before any instant is built — the gateway finds the size of the
answer by arithmetic first — and a bound or a step that is not a finite number (`nan`, `inf`) is a
400 that names the parameter.

A view built once is kept by the gateway to be answered again, as it cannot change: the view of
the first generation of Starlink takes 1.4 s to build. The cache is bounded by what it holds and
not by how many answers it counts (`ConstellationViewCache`, `MAX_CACHED_POSITIONS`): no more
positions in all than one answer may, about 86 MB, giving up the span asked for longest ago first.
Sixteen answers of the largest constellation would otherwise have been held for good, more than a
gigabyte of them.

### What the task of the channel must provide

The width and the directions of a satellite's beams are, until the task of the channel (N3)
defines them, an assumption the gateway makes and says it makes: `beam_pattern` in
`wsim/gateway/constellation_view.py` draws nineteen beams per satellite in a hexagonal pattern
about the nadir — one looking straight down, a ring of six one beam's width from it and a ring of
twelve two widths from it, each ring at its angular distance from the nadir. A beam is a cone a
third as wide as the angle at which the satellite sees the nearest place on the ground that looks
up at it ten degrees above its horizon, so the outermost beams end where that reach ends and fall
a little short of it between them (3.5 degrees for the 550 km shells, in a reach of 65). The
answer carries `basis: "assumed_from_altitude"` and the least elevation it was drawn down to. The
scene draws the same reach as one outline far from the park and as the nineteen beams near it, and
a test holds the two drawings to each other.

The task of the channel is to replace that function with the width and the directions its
antenna model gives, per altitude: for each shell, the number of beams (nineteen by default, as
ADR-0015 says), the half-power width of a beam and the direction of each beam's axis, and
`basis` set to what it then is. The component needs nothing else to change: it draws whatever
`beams` it is given.

## The point of attachment

The component is mounted by one entry of the console's page registry (`web/src/pages/registry.tsx`), at
a route of its own until the lines are merged. The entry is:

```tsx
import { CONSTELLATION_VIEW_PATH, ConstellationPage } from "../twin/constellation/ConstellationPage"

// in CONSOLE_PAGES, after the demonstrations:
{
  path: CONSTELLATION_VIEW_PATH,
  title: "星座视图",
  adminOnly: false,
  inNavigation: false,
  element: <ConstellationPage />,
}
```

`CONSTELLATION_VIEW_PATH` is `/constellation-view`: outside the twin's addresses, and `inNavigation`
is false, so the side panel does not list it and the console reaches it by its address. Both are
deliberate. The layout of the console — which pages the side panel lists under the Digital Twin, and
the test that holds it to that list (`GROUPS` and `TWIN_PAGES` in `web/src/layout/`) — is being rebuilt
by the appearance line at this moment, and this line does not edit `web/src/layout`. So the view is
mounted where it needs nothing from the layout, and `web/static` carries it: the build of this
branch opens `/constellation-view`. The registry's own test holds the entry to this
(`web/src/pages/registry.test.ts`): the registry lists one page more than it did, the navigation
lists no entry more, and the nine pages under `/twin` are still nine.

At the merge the Twin Workspace takes the component in: the entry then moves to the workspace's own
route, or goes, and the path joins the Digital Twin's group. Its way to the park's scene leads to the
workbench of today (`PARK_SCENE_PATH`, `/twin/workbench?venue=campus-binjiang`); at the merge the
workspace takes its place, and that one constant is all that changes.

## The files

| File | What it holds |
| --- | --- |
| `ConstellationPage.tsx` | The page: which constellation, which view, the simulation time, the legend, what is assumed, and the way to the park's scene. |
| `ConstellationCanvas.tsx` | The canvas: the renderer, the control of the camera, the clock, and the loop that draws only on change. |
| `ConstellationScene.ts` | The scene in Three.js: what is drawn, where the camera stands for each named view, and where a place falls on the viewport. |
| `api.ts`, `types.ts` | The two routes, the span and step a view asks by, and the shapes the gateway answers. |
| `colours.ts`, `marks.ts`, `frame.ts` | The tokens read by name; the shapes and sizes of the marks; the scene's frame. |
| `continents.ts`, `earthTexture.ts` | The outline of the land and the texture painted from it. |
| `constellation.css` | The page's styles, in the console's tokens. |
| `fixtures.ts`, `webglStandIn.ts` | What the tests are given: a view of two shells, and a graphics context that draws nothing. |

The tests hold the component to what it is for: one mark to a satellite of the data; marks that
keep their size in pixels; a satellite moved along the data it was given; a camera that changes
when a view is named; the way to the park's scene offered when the view is near enough; a canvas
that draws only when something changes; near the park, every beam of the satellites nearest to it
and nothing for the others, however many the park sees, and the nearest satellite drawn however many
beams it has; the legend's switch reaching the scene, so that no reach is drawn after it is put off
and some again after it is put on; and nothing in the directory loaded from another site, no colour
that is not a token, and no token added.
