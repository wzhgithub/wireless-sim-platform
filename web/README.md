# web — the Web Console

The wireless simulation platform's browser interface: researchers sign in, submit scenarios and
experiments, and read their results here. The gateway serves the console (`docs/adr/0010-*.md`,
`wsim/gateway/console.py`): one process, one port, HTTPS only.

## Development

The console is a React + TypeScript application built with Vite. Node.js is needed only to change
the console's code; running the platform needs none (see below).

```sh
npm install        # once, into node_modules/ (not committed)
npm run build      # type-check, then build into static/
npm test           # vitest, in a simulated browser
npm run lint       # eslint
npm run check      # type-check only (tsc --noEmit)
```

## The committed build products

`static/` holds the build products and **is committed**, while `node_modules/` is not: the gateway
serves `static/` at the root of the application, so a deployment needs no Node.js — only the files
the repository already carries. After changing anything under `src/`, run `npm run build` so
`static/` matches the sources; never edit anything in `static/` by hand. The stylesheet tool scans
the project for class names, so `src/index.css` leaves two files out of its sources: `static/`
itself (a build that read the build before it would keep alive every utility that build named) and
this README (which names utilities only to speak of them).

## The rules a page keeps

- **The security policy.** The gateway sends every page a strict Content-Security-Policy:
  scripts only from the console's own files (no inline script, no script and no connection to any
  other site), styles only from its own files or set by its own script, images only from its own
  files or `data:` addresses. A page therefore writes no script into its markup, loads no style or
  font from a network address, and talks to no origin but the gateway's own. `src/csp.test.ts`
  checks the committed build against this policy.
- **The user reads Chinese.** Every text a user sees — page titles, labels, buttons, messages, the
  names of the pages — is written in Chinese, with the vocabulary of `GLOSSARY.md` and the design
  summary (用户, 管理员, 登录, 作业, 试验, 运行, 场景, 实测数据, 审计记录). Code, identifiers,
  comments and test names are in English.
- **Plain words by default** (`src/twin/terminology/`, the record's Q12, ADR-0014 "plain words").
  The console opens on the vocabulary 平实中文, which names each canonical term in plain Chinese —
  基站, 终端, 行人, 车辆, 机器狗 — and keeps the word the glossary gives a term wherever that word
  is already plain (数字孪生, 现场, 小区切换, 覆盖场). 平台规范, the platform's own words as
  `GLOSSARY.md` names each term (`Terminal Node (终端节点)`), stays as the other choice of the
  terminology setting, and a choice is remembered in the browser. The four alias packs of the
  design's terminology table follow them. Their copies in the console (`builtinProfiles.ts`) are
  corrected where the table filed a word under a term whose thing it does not name: a blockage by a
  building and a propagation path are not a `Logical Link`, the ratio of signal to interference and
  noise and a propagation loss are not the received power, and the name of one term is never filed
  under another (`glossary.test.ts` reads every pack against `GLOSSARY.md` itself). A name the
  glossary says to avoid is left out of every pack in its Chinese reading as well as in English:
  the bare 资源块, 吞吐量, a heatmap (热图, 场强热图), 传播场 and 负载, which the glossary's lists
  name in English alone. A corrected
  copy carries a version of its own, and of two vocabularies offered under one id — the console's
  copy and one the gateway stores — the one with the greater version stands; so a gateway seeded
  before the correction, which answers the earlier words under the same id, does not put them back.
  The builder of the vocabularies the gateway seeds (`presets_examples/venues/terminology.py`)
  makes the same words at the same versions, and `tests/test_twin_store/test_terminology.py` holds
  the builder and these copies to each other.
- **The gateway client.** A page sends every request through `src/api/gatewayClient.ts`
  (`useGatewayClient()`), never with a bare `fetch`. The client carries the session cookie
  (`credentials: "include"`) and the `X-CSRF-Token` header on every state-changing request, and
  turns every refusal into one typed error (`GatewayError`, `NotSignedInError` for 401,
  `GatewayUnreachableError` when no answer arrives). It never holds a token or a credential.
- **One place knows who is signed in.** `src/session/SessionContext.tsx` (`useSession()`) holds
  the signed-in user or none, whether that is still being determined, and whether the gateway is
  unreachable. A 401 from any request clears the user; every page asks this one place. An
  administrator is known from the user's `is_admin`.
- **The pages and their routes are one list.** `src/pages/registry.tsx` names every page, its
  route and its element; the navigation and the routes both follow it, and `adminOnly` keeps a
  page out of an ordinary user's navigation and behind a plain notice. A new page is added by
  adding one entry there. The Digital Twin is the first page, which the console opens on after
  signing in; the side panel has two groups, 仿真 and 平台, and one entry for the twin, whose
  other addresses are reached by links and bookmarks and are not listed (`inNavigation: false`).
- **The design system.** The console's look follows the three reference pages kept under
  `docs/reference/twin-console/` (`docs/adr/0014-*.md`): a pale blue-grey ground, deep navy ink,
  white panels set off by a hairline and a soft shadow, and a few colours that each mean one thing.
  Every value is named once, in `src/ui/tokens.css`, and the stylesheet tool (Tailwind CSS) turns
  each into a utility through `src/index.css` (`bg-card`, `text-muted-foreground`, `border-border`,
  `rounded-panel`, `text-h1`, …). The rules are these.
  - **Light by default.** The light scheme is the root of the file; the dark scheme is a choice that
    holds wherever the page's root carries the class `dark`, and on a screen alone — a page on paper
    takes the light values whatever scheme it was shown in, the browser's own parts of a control
    included (the arrow of a drop-down, the edge of a box): the print rules of `src/index.css` tell
    the browser the page is light, by a rule that outweighs the scheme the page's script writes on
    the root. The dark scheme keeps the same roles on deep blue-grey grounds, with the same accents
    lightened; it is kept usable and its contrast is checked, and is not drawn to match the
    reference pages. The console does not yet open in the
    light scheme on every machine: on a first visit, with nothing chosen on that machine, it is
    drawn in the scheme the system asks for, and the switch in the bar above the page then offers
    light, dark or the system's own setting and remembers the choice. Whether a first visit is to
    be light instead is an open question put to the owner.
  - **Colours that mean one thing.** Blue leads — the action a page mainly offers, the active page,
    the uplink, what is still going. Teal is what runs and what went right. Purple is the downlink.
    Orange warns. Red is what went wrong and what takes something away. Each comes in three steps —
    a mark (3 to 1 against its ground), the same role as text (4.5 to 1), and its tint, a ground for
    a number or a state of that meaning (`--blue`, `--blue-text`, `--blue-soft`; as utilities
    `text-blue`, `text-blue-text`, `bg-blue-soft`). The names the pages were first written against
    (`--primary`, `--accent`, `--success`, `--ring`, the side panel's) are kept, and each is one of
    these roles. A page writes no colour of its own for what means something, and takes no colour
    from the stylesheet tool's palette.
  - **Type.** Latin text is set in Inter, Chinese in the system's own font for it (PingFang SC,
    Microsoft YaHei, Noto Sans CJK SC). Inter ships with the build as font files of the console's
    own, through the `@fontsource-variable/inter` package; its licence, the SIL Open Font License
    1.1, ships beside it (`public/licenses/inter-OFL-1.1.txt`). No Chinese font file is added. The
    body is 14px on a line of 1.45 with figures that keep their width; a control and a table's cell
    are 13px (`text-field` — not `text-control`: `control` is the name of a colour, and the
    stylesheet tool would draw a size of that name as the colour); a heading is 21, 17 or 15px
    (`text-h1`, `text-h2`, `text-h3`); a number a page leads with is 28px, or 35px where the window
    has room (`text-figure`, `text-figure-lg`).
  - **Corners and elevation.** Corners are 7px for a tag, 9px for a control, 11px for a small tile,
    13px for the brand mark and the small view, 17px for a panel and 18px for a dialog
    (`rounded-tag`, `rounded-control`, `rounded-tile`, `rounded-mark`, `rounded-panel`,
    `rounded-dialog`). Each thing that stands up from the page has one soft shadow
    (`shadow-card` for a panel, `shadow-xs` for a button, `shadow-float` for what floats over a
    scene, `shadow-dialog`).
  - **One source for a chart's colours.** `src/ui/chartTheme.ts` holds no colour of its own: it
    reads the same token file as text (`src/ui/tokens.ts`), so a figure and a card can never
    disagree, and a chart's marks keep 3 to 1 against the ground they are drawn on.
  - **Nothing comes to the page from another site** — no font, no image, no stylesheet, no script
    by a network address: the security policy above refuses it (for a font, the console's own
    origin alone, and no `data:` address), and `src/csp.test.ts` checks the committed build against
    it. The contrast rules of both schemes are held by `src/ui/tokens.test.ts` against the tokens
    themselves.
- **The console's parts.** A page takes its parts from `src/ui/kit.tsx` and not from elsewhere:
  the page's heading (`PageHeader`), a card and a named panel (`Card`, `Panel`), the numbers a page
  leads with (`StatGrid`, `StatCard`, on the tint of what each number says; drawn `inline`, a number
  stands at the end of its name's line — a tally a listing counts, which does not push the list
  down — and where the name alone is wider than the card, the number takes a line of its own and
  the name is cut with an ellipsis, by a run of its own inside its line: a flex container has no
  inline content for the browser to cut), a table of records and the fields of one record
  (`DataTable`, `DescriptionList`, which
  `stacked` reads as a strip: each value under its name, as many to a line as the window has room
  for, the fields sharing the whole line they make), what a form offers at its foot (`FormActions`,
  by which every form of the console places its main action), the state of a thing in a word and the
  word that sorts a thing (`StatusTag`, `Badge`), the button and the fields (`Button`, `Input`,
  `PasswordInput`, `TextArea`, `SelectBox`, `LabeledField`, `CheckField`, `RadioChoice`,
  `FileField`), a choice among a few set side by side (`SegmentedControl`), a dialog over the page
  (`Dialog`), the links and the notices (`TextLink`, `TextAnchor`, `AlertNotice`, `SuccessNotice`,
  `NoticeFrame`, `EmptyState`, `Spinner`), and `cn` to join a part's classes with a page's own.
  Each part is written one kind to a file under `src/ui/`: the scheme a page is drawn in comes from
  `src/ui/theme.tsx`, and what a chart is drawn with from `src/ui/chartTheme.ts`; a part more than
  one page needs is added to the kit. A page begins with its heading, stacks its blocks 24 pixels
  apart, leads with what a person came for, sets short blocks side by side on a wide window, keeps
  a form's main action at the bottom right, and stays usable in the dark scheme. A management page
  is as wide as the window up to a measure a table and two short blocks beside each other read well
  across (1600px); a page that draws a scene — the scenario editor, a twin page — is as wide as the
  window.
- **Tables fit their panel, and a list keeps room beside a form.** A table of records is never
  wider than the panel it sits in for the sake of one long value, on every page that lists records
  — 作业, 试验, the comparison of an experiment's runs, 用户, 访问令牌, 实测数据. The columns that
  hold one short value are only as wide as it — `w-px` on the header, the value kept on one line —
  so the room the panel has beyond them goes to the column of names (the scenario on 作业, the
  number on 试验, the swept values of each run on 试验详情); a name a machine gave breaks wherever it
  must (`cell-code`, and on 作业 `cell-name`: `overflow-wrap: anywhere`), and no row's action is
  pushed out of view. Below a window of 48rem a time breaks after its date and the actions of a
  row of the 用户 page fold onto a second line, for the same reason. The one table that may still
  scroll inside its panel is the comparison of an experiment's runs, below a window of about
  800px: its eight columns have no column that can give further way. A list shares its row with a
  form only where it keeps room beside it. From a window of 1440px, where the form is a short one —
  the 用户 page's form (300px) and the 访问令牌 page's offer (24rem) — and from 1536px, where the
  form is the 实测数据 page's upload form (26rem) and its six columns have 800px beside it. Below
  those widths the list has the whole width of the page and the form follows it, no wider than a
  form reads well across (the 实测数据 form 48rem, the offer the 24rem it has beside the list).
- **The Twin Workspace is one screen** (`src/twin/workspace/`, ADR-0014 "one place, one
  screen"). What were nine pages of the navigation are parts of one workspace, each still at the
  address it had (`twin/workspace/workspaceRoutes.ts`): `/twin` opens a place — the Binjiang park
  first, the laboratory second — as its venue and its scene's script set it out, with no run on
  screen; `/twin/workbench` opens it on the scene library and the edits (the workbench, as
  `WorkbenchMode`); `/twin/playback?run_id=…` plays that run (`PlaybackMode`); `/twin/high-speed`
  opens the workspace on the high-speed corridor (`CorridorMode`: the corridor drawn in the
  workspace's own scene, the way to run it on either engine and the inspection of the run in the
  panel, the thousand terminals in a list, the breakdown of the nodes and — as a drawer — the
  comparison of two runs, and live data bound to the nodes); and the addresses of the algorithm
  engines, the job pipeline, the run data centre, the live data and the demonstrations open the
  sheet that holds what each page held. The frame
  (`TwinWorkspaceFrame`) lays the screen out: the scene fills the room; the controls of the view,
  the layers and the playback float over it on frosted grounds; a panel is docked at the right
  with five pages as tabs — 概览, 基站, 终端, 实验, 数据 — the numbers of the scene always in reach
  above them; the experiment's timeline is docked under the scene; and the laboratory's workflow
  (the scene library, the action director, the recommendation of stations, the scheduling
  strategies, the origin of the data, the curves of a run) opens from the scene as drawers
  (`WorkspaceDrawer`), which leave the scene worked beside them. A drawer is named once: the
  panel it holds that carries the drawer's own name draws no heading of its own (`Panel`'s
  `unheaded`), and the Escape key is the drawer's alone while it is open — it is marked as
  handled, so the playback's own Escape stands down. Below 760 pixels of width the scene stands
  above and the panels below, and the stack is taller than the window: there the document itself
  scrolls to the tabs and the pages of the panel, by the wheel, by a key or by a touch, because the
  console's root holds the workspace to the window's height and hides what goes past it from 760
  pixels up alone (`min-[760px]:has-[.twin-workspace]:h-svh` and `…:overflow-hidden` in
  `src/layout/ConsoleLayout.tsx`; the stylesheet's own condition for the narrow stack,
  `width < 760px`, is its exact complement, so that at every width one of the two lays the screen
  out). From 760 pixels up the document itself never scrolls: the workspace is one screen and its
  own parts scroll. The page of the dock and the timeline, which scroll what they hold, are also
  the containing block of what they hold (`position: relative` in `workspace.css`) — an absolutely
  positioned element in them that has no positioned ancestor, as the visually hidden caption of
  every table, would otherwise take the page itself as its containing block, escape their clipping
  and stand far below the window, which made the document scrollable: a wheel over the console's
  bar pushed the whole workspace up and left the window blank below it. The bar above the scene is
  the console's own bar: the
  workspace claims the place of the way to the page in it (`src/layout/consoleBar.ts`) and draws
  there the place, the run, the simulation time, the engine, the load of the host and one line on
  what the scene simplifies — taken from how the scene's numbers stand (`EditStatus`) and how far
  they may be trusted (`ConfidenceBadge`), never a sentence written into the page; in the opening
  view it names the place and the scene that are drawn and what is left out (no run, no engine
  result). The state word follows the engine before the run: while a session's exact
  recomputation or a job is going it reads 计算中, whatever run is on screen. The place is chosen
  once, in that bar's select; the dock's panel shows the chosen place's card (`VenueCard`) at the
  panel's width, and never a second select. The choice of words stands once, in that bar. A page's panels keep the names and roles their tests address: a
  panel that is not the page chosen is hidden by the `hidden` attribute, so what is folded for a
  person is folded for a test. The viewports are used as they are: a viewport is mounted only once
  its place is read, as its camera is posed when it is drawn.
- **Never an empty page.** While the session is being determined, the console says so; while the
  gateway cannot be reached, the layout replaces the page with its notice and a 重试 button, and a
  page renders nothing of its own for that case (its `src/results/RequestStates.tsx` notices render
  nothing for a `GatewayUnreachableError`); an unknown address has a notice and a way back; a page
  not yet implemented says 此页面尚未实现.
- **Accessibility.** Every control is reachable with the keyboard, every field has a label (and a
  hint it carries as its description), errors are reported in text and announced — what went
  wrong or was refused as an assertive live region (the kit's `AlertNotice` and the layout's
  unreachable notice, both `role="alert"`), what was refused without anything going wrong and
  what went right as polite live regions (`ErrorNotice` and `SuccessNotice`, `role="status"`) —
  and colour is never the only sign of a state; every chart carries the same values as a table
  beside it. Text keeps a contrast of 4.5:1 with its ground in either scheme, and a mark of 3:1.

## The three-dimensional scene

The twin's scene is `src/twin/viewport3d/`, drawn from the same `TwinScene` as the plan
(`src/twin/viewport2d/`), so that a node stands at the same place, is picked by the same id, and
wears the same colour in both. It is drawn in the manner of the reference pages kept under
`docs/reference/twin-console/` (ADR-0014), and what it shows is the place the venue names:

- **The ground** is one picture, painted once by the console's own script from the venue's
  scenery (`groundTexture.ts`): the streets with their pavements, kerbs and markings, the greens
  and what each holds — a pond, a pitch or a plaza, by its name — the water with its banks, the
  routes, and the places' names. The picture covers the place and an apron of ground beyond it,
  and a street or a stretch of water that runs the width of the place runs on to the edge of the
  picture, so that a place seen from above does not end at a line. Where a browser offers no
  canvas the same things are drawn as flat shapes. Nothing is loaded: a texture is either painted
  by the script or shipped with the build.
- **The buildings** are solid. Their walls carry a facade painted by the script (`facades.ts`),
  one tile to a floor of 3.8 m and a column of windows of 1.85 m, repeated in whole floors and
  whole columns along each wall; the look follows the material the venue names — glass, metal,
  concrete or wood — with variants chosen by each building's own name. The walls of every
  building of one look are merged into one drawing and the roofs and their plant into one each
  (`buildings.ts`), so the park's 312 buildings cost a few draws.
- **The light** is a sky that is a gradient, a sun that casts shadows into a map drawn once for
  the place and fitted again when the camera comes to look at another stretch of it, and a
  distance that fades into the colour of the sky at its horizon (`sky.ts`). The light the sky and
  the ground give from every side stands to the sun's as four to five, so that a shadow keeps the
  colour of what it falls on and a shadowed street reads as blue-grey, not as black.
- **A node is known at any distance** by a mark drawn over the scene at a size in pixels of the
  page, the same on a screen of two device pixels to a pixel as on one, in the shape the plan
  draws for its type and in the colour of its station (`marks.ts`); near the camera a body stands
  on the ground under the mark — on the roof, for a node fixed to one — and a drone's flies at the
  height the drone is reported at (`bodies.ts`). A station stands on the roof under it, with a
  mast, three panels and a tag that names it; a click on a mark picks its node, and a click
  anywhere in a station's tag picks the station — over whatever stands behind the tag. Each
  station has a colour of its own, and its terminals and their access lines wear it too.
- **A core gateway is drawn and named apart from the stations.** A station no terminal is linked
  to — the park's core, to which its five stations hand what they receive over their backhauls —
  is a node of its own kind in the scene (`core` in `src/twin/shared/twinScene.ts`), told from the
  stations by the scenario's `Logical Links` (`linksOf`, which the opening view, the workbench and
  the corridor pass to `buildTwinScene`): a link with a terminal at one end names the station at its
  other end as one a terminal reaches, and a link between two stations says nothing of access. In
  the scene it is a cabinet with a short mast, not a mast carrying antenna panels; on the plan a
  cabinet and not a mast; its tag and its line read 核心网关, where a station's tag is its own name.
  It takes no station's colour, so the five stations keep five colours of their own, and the
  opening view lists it under 核心网关 and counts it with neither the stations nor the terminals.
  A page that knows no links tells the core by the cast instead: a run's cast carries each node's
  type (`terminal_type`), and the park's scenario types its core `core_gateway`. The playback of a
  run (`PlaybackMode`) knows the run's venue and its cast and nothing of the scenario's links — the
  playback's metadata (`PlaybackMeta`) carries none, and no route returns a run's scenario — and
  tells the park's core by that type, so a park run's core gateway is drawn there as it is in the
  opening view. Where neither a link nor a type says so, every station is drawn as a station. The
  stations' page of the playback's dock still lists the core among the stations, as the gateway's
  window lists every node of a station's role.
- **Access lines** are drawn in the station's colour, bright for the station or the terminal
  chosen on the page, with dots of traffic that run towards the station for uplink and away from
  it for downlink, as many of them as the traffic's rate. The dots are an illustration, and a word
  under the scene says so. A handover rings the terminal once in the window it happened in, and
  names the station it came to; a chosen terminal whose way is blocked has the building outlined
  that blocks it, the ray through it, and a tag that says so.
- **The named views** are the whole place, a street close up, the river, the view from above,
  following a node and a corner of the place; the camera flies between them, keeps the point it
  looks at inside the place, and each view keeps it within a distance. The main view and the small
  view can be exchanged, and a compass, zoom and full screen sit over the scene. One finger turns
  the camera on a touch screen and two fingers pan and zoom it.
- **The scene is drawn only when something changes** — a window of the run, a flight, a handover's
  ring, the dots of traffic, the person's own turn — and for as long as it goes on changing. The
  renderer's tone mapping, the page's colour space, the shadows and a pixel ratio kept within two
  device pixels to a pixel are set once for the canvas.

What a page passes the viewport (`Viewport3D`, which keeps every property it had):

- `coverage`: a field to lay over the ground with its legend. A page makes it from the gateway's
  answer with `coverageOfField(field)` for reference-signal power or throughput, or
  `coverageOfDelta(delta)` for a difference against a baseline (`coverageOverlay.ts`); for a
  throughput field it gives `mostMbps`, the top of the scale. The field is drawn with the legend
  beside it, over the same ground as the plan lays the same cells and in the colours the plan
  gives them, and the legend says who computed the field as the gateway's answer names it
  (`coverageOriginWords` in `src/twin/shared/coverageSource.ts`: Sionna RT, the built-in ray
  caster, a measurement — and, where the host fell back from Sionna RT, both the one asked and the
  one that traced). The colour
  of a point is decided in one place for the plan and the scene alike
  (`src/twin/shared/coverageColours.ts`: `coverageColour` for a field, `deltaColour` for a
  difference); neither the plan's arithmetic (`workbench/coverageMath.ts`) nor the scene's
  (`viewport3d/coverageOverlay.ts`) keeps a copy of it.
- `coverageLegend`: false where a page draws the legend elsewhere on its screen and the viewport
  is to draw the field alone. The workbench does so: the legend of its field stands with the
  numbers in the dock, where it covers nothing of the scene, and is hidden with the field.
- `trafficFlowing`: false stills the dots on the lines, as while a playback is paused — in the
  scene and, where the plan stands in for it, in the plan alike; they run unless a page says
  otherwise. The workbench, the playback of a run and the corridor pass whether their playback is
  playing, so the dots stand still whenever it is paused.
- `onScene`: told the scene each time one is made for the viewport, for a page that wants to ask
  it things while it is drawn.

A page that knows a scenario's Traffic Flows tells the scene which way each terminal's traffic ran
by passing `linkTraffic` to `buildTwinScene`; where it does not, a line is taken to carry what the
window says towards its station. The record is made in `src/twin/shared/twinScene.ts`:
`trafficFlowsOf(scenario.traffic_flows)` reads each flow's way and the rate it offers (its packets
a second by their size, the contract's 512 bytes where the scenario names none), and
`linkTrafficOf(flows, terminalIds, frame)` says, for every terminal with a readable flow, how much
ran each way — what the scenario offers before any window is read, and the window's own rate for
the terminal shared between the two ways as the scenario's flows share it. The workbench and the
corridor pass it.

The workbench (`WorkbenchMode`) lays its coverage field over the scene as it lays it over the
plan: the field — as computed, or with its Calibration applied while the calibration is switched
on — or its difference from the one kept as the baseline, whichever layer is chosen, in the colours
the plan gives each point. Its layers are offered over the scene as over the plan (覆盖场 and 图例
in both; 编辑手柄 on the plan alone, where the editors work), so the field can be hidden from the
scene or the plan at once.

## Where a number comes from, and the calibration

- **A metric of a run says who computed it.** The number cards of the workbench and of a
  playback carry the badge of the data origin (`ConfidenceBadge`): the engine's statistic — with
  the engine that computed it — an estimate shown while the exact result is awaited, or a Live
  Site's report as it happened. The inspectors of a station and of a terminal, and the panel of a
  node's slots, say in a sentence that their numbers are the engine's statistics of the run and
  not estimates; a terminal's serving station, which the access lines are drawn from, is the
  engine's own finding.
- **Every field of the Run Data Center's dictionary says what stands behind it.** The gateway
  answers the Data Origin of each field beside it (`origin`, `GET /api/v1/twin/data-dictionary`),
  and the field dictionary shows it in a column of its own, 数据来源 (`FieldDictionary.tsx`): which
  of the five things the glossary names stands behind the value and who computed it, in Chinese —
  配置, 由几何推导, 仿真引擎统计 · 仿真引擎, 由真实采集数据资产推导 · 实测, 网络身份或事件 — and an
  estimate is marked 估算, so that it is never read as an exact value (`fieldOriginWords`). A field
  that is not a quantity — an identifier, a digest, a unit, a statement of confidence — has nothing
  behind it, the gateway answers no origin for it, and the column says so with a dash. The CSV
  download writes the origin in the gateway's own words in three columns (`origin_kind`,
  `origin_computed_by`, `origin_is_estimate`), and the JSON download keeps each field whole.
- **Who computed a coverage field** is read from the gateway's answer alone, never chosen by the
  console: the field's `source` names who traced it and its grid's `method` names who was asked.
  The panel, the legend in the dock and the drawer of the data origin all take their words from
  `coverageOriginWords` (`src/twin/shared/coverageSource.ts`), and say beside every field that it
  is an estimate — a link budget, not a run of the engine. A field asked of Sionna RT on a host
  without it is answered by the built-in ray caster, and the console says both. The drawer of the
  data origin says of the field shown how far it may be trusted, and of that field alone: the
  boundary of its own confidence level (`confidenceBoundary`) — of the field as computed, that the
  model's numbers were not calibrated against any measurement — and, while the calibrated field is
  shown, what its Calibration was made against (`calibratedFieldBoundary`). Walks a campaign
  recorded make it trustworthy near the measured points; walks made as synthetic reference data
  bring nothing measured, and the drawer says so — it never calls a calibrated field uncalibrated,
  nor one fitted to program-made walks calibrated against a measurement.
- **The console names no tracer until a person chooses one.** The grid of a request for a coverage
  field carries `method` only where the 射线追踪方法 control names a tracer; otherwise the gateway
  traces the field with the best one the host has — Sionna RT where it is installed (ADR-0016) —
  and the console reads who traced it from the answer.
- **The Calibration is the gateway's** (the record's Q5). Of a field as computed of which the
  console holds no Calibration it asks `POST /api/v1/twin/coverage/calibration` and shows the fit's
  error on the readings held out of it (the Hold-out Error) beside the field's error on the same
  readings before any calibration, with how many readings were held out and how they were chosen.
  The field is asked for again whenever the scene may have changed — 重算射线, each turn of the
  switch, each edit — and the gateway keeps one id for one field, the digest of its values and of
  its grid: a field it answers again as the scene stands is the same field, and the Calibration
  already read of it (of that id, in that venue and version) stays on show (`useCoverageField.ts`
  keeps it); it is let go of for a field of another id, venue or version, whose own is read, and
  one whose reading the gateway refused is read again as the field is computed again. The switch
  校准 asks the field with `?calibrated=true`, and the gateway answers it with the Calibration
  applied, so that switching the calibration on and off fits nothing again; the legend then names
  the field as the calibrated one and the tracer of the model under it. A venue with no walk is
  answered as not calibrated, the panel says 未校准 and offers no switch; each walk the venue ships
  is still fitted on its own for its chart, with the same errors per walk.
- **A place is opened at its newest version.** The store keeps a version of a venue, and the name
  of a scene, for the content each was first stored with, so a place stored again under a new
  version — the laboratory's walks marked as synthetic reference data — ships its scene under a
  name of its own, and a store seeded before keeps the earlier scene beside it. The console offers
  a place at the newest version the gateway stores for it (`venueChoices`, versions compared as
  numbers in `src/lib/version.ts`), and opens it with the scene that names that version
  (`newestSceneOf`), never with the one kept under the earlier name; where two scenes of a place
  share a name, the scene picker tells them apart by the version each names. The Calibration of a
  field is asked of the version the field's answer names.
- **A walk made by a program is marked so.** A walk whose `method` names what made it
  (`synthetic_reference`) is 合成参考数据 wherever the console names it — in the list of the
  venue's data, in the chart of the walks and in the word for what a calibration was made against
  (合成参考数据（未接入实测）) — and a recorded walk's `method` is empty. The card of a place on the
  places' overview says the same of what it ships: the laboratory's names its walks 3 次合成参考步行,
  and no card calls a walk a measurement. The engine's numbers are statistics and are called so:
  the inspectors' own descriptions say 接收质量与业务统计, never 测量.

## Testing

The tests drive the console the way a user does, with `@testing-library/react` in jsdom. No test
starts a real gateway: `src/testing/fakeGateway.ts` stands in for the network with the gateway's
documented answers, and later stages fake their own routes the same way
(`gateway.answer("GET", "/api/v1/jobs", () => ({ status: 200, body: [job] }))`).

The workbench's page tests run against `src/twin/workbench/workbenchStandIn.ts`, a stand-in for
the gateway's twin routes that keeps the state the gateway keeps — sessions and their edits, jobs,
venues stored, coverage fields — and holds the page to the gateway's rules. Among them: a coverage
field keeps one id for one ask, as the gateway's id is the digest of the field's values and of its
grid, so a field asked for again as the scene and the grid stand is answered as the same field; a
field asked for calibrated is kept under the computed field's id with `-calibrated`.

The routes whose answers depend on state and whose paths name a user or a token
(`/api/v1/users/{user_id}`, the access tokens, the audit records, the host status) do not fit a
fixed route table: `src/testing/fakeIdentityGateway.ts` wraps a `FakeGateway` and serves them
from state, implementing the gateway's own rules — an administrator's routes refuse an ordinary
user with 403, a user names only their own tokens, a taken username is 422, a short password is
400, an administrator never loses their own role, a password reset or a deactivation revokes that
user's tokens — and it appends audit records as the gateway does. Everything it does not serve it
delegates to the wrapped gateway, so its `down` switch and `latencyMs` still work.

The job and run pages test against the fixtures in `src/testing/jobFixtures.ts` — the jobs, run
manifests, metrics, chart data and control decisions in the exact JSON the gateway documents — and
`src/pages/jobs/testRoutes.tsx` renders one of those pages inside a router and a session, but
without the layout, so a page's own states are what the test sees. The 场景 page's routes are stood
up by `src/testing/fakeScenarioRoutes.ts`; the 试验 and 实测数据 pages use the fixtures in
`src/testing/experimentFixtures.ts` and the same kind of per-page `testRoutes.tsx`. A body the
console does not send as JSON — the measured-data upload's `FormData` — is kept by the stand-in as
it was handed over, so a test can read its parts back.

## The pages built so far

- **数字孪生工作区** (`/twin`, any signed-in user): the console's first page. The scene fills the
  window, drawn in three dimensions where the browser can or as a plan; the bar above it names
  the place (chosen there), the run on screen, the simulation time, the engine, the load of the
  host and what the scene simplifies. The panel at the right reads, from the gateway, the place's
  scenes with the way to open one in a session and compute it exactly, the runs the user has made
  with the way to play each, the engines this host can run, the architecture of the twin and the
  way to import a vocabulary of one's own. Opening a scene computes it exactly in a session, and
  from then on every change is an estimate at once and the engine's exact result after: the
  stations' switches and parameters, the terminals and their disturbances, the experiment's
  parameters, the obstacles and routes (edited on the plan), the coverage field and the measured
  walks, the scene's script on the timeline docked under the scene, and the drawers of the
  laboratory's workflow. A run played shows, in the window at the playhead, every station with its
  load, every terminal, the handovers as they happen, the curves of the run and its exports. Every
  number says where it comes from and how far it may be trusted. `/twin/high-speed` opens the
  high-speed corridor in the same screen: its preset drawn in the scene before any run, a run
  launched on either engine from the panel and followed, as a job, to the run it makes, which is
  then played in that scene; the comparison of two runs is a drawer over it. The five sheets the
  workspace gathers — the comparison of the algorithm engines, the job pipeline's orchestration,
  the run data centre, the live data of a Live Site and the factory's demonstrations — hold what
  their pages held.

- **计算主机** (`/host`, any signed-in user): the host's architecture and GPU model, the jobs
  pending and running, the jobs the host executes at once, and the GPU inference slots in use
  and in total, refreshed every couple of seconds. The four numbers stand on their tint under the
  heading; under them one card holds three short blocks side by side, set apart by hairlines — what
  the host is, what it is doing and what it allows at once — with the host's state on the card's
  line. It says plainly that the accelerator's own
  utilisation is not measured, so it is not shown.
- **审计记录** (`/audit`, an administrator): the records newest first as a table of the time,
  the operator, the action and the outcome, each record's detail one opening away; filters by
  operator and action, and paging through the older records. The two filters and the way to reload
  stand on the first line of the card the records sit in, and a record's way to its detail is a
  quiet word in its row, so a screen holds many rows. No export, and nothing that
  changes or removes a record.
- **用户** (`/users`, an administrator): the accounts as a table, the form that creates one beside
  it on a wide window with its main action at its foot on the right,
  and, per account, the actions that reset a password, deactivate or reactivate, and grant or
  revoke the administrator role — each behind a confirmation that says what else it does —
  plus the account's access tokens below the row.
- **访问令牌** (`/access-tokens`, any signed-in user): the signed-in user's own access tokens —
  created, shown once (the page names `WSIM_GATEWAY_TOKEN` for the command line), and revoked. The
  page leads with the list of tokens; the offer that creates one stands beside it from a window of
  1440px and follows it, at the same 24rem, on a narrower one. A token's name too long for its
  column folds inside the cell, so the 撤销 of its row stays in view.
- **场景** (`/scenarios`, any signed-in user): the ways to start a scenario — an empty one, one of
  the repository's three examples (shipped with the console as text, since the gateway serves no
  route that lists them), an uploaded YAML/JSON document, or a network generated from parameters —
  as cards in the reference pages' manner (a mark on the accent's tint, a name, a sentence, and the
  way in at the foot on the right) —
  then one editor for all of them: the
  topology canvas (a node's place on it is its horizontal position, its height is a field, a
  link's length is written on the link), the whole document as YAML/JSON text under it (a change
  on either side follows into the other, and the fields the forms do not cover — faults,
  interference pruning, data and plugin bindings, `remove_ids`, the output level — are edited
  there), the side panels for nodes, links, flows, jammers, the environment, the node profiles
  (a preset bundle's read-only profile can be copied into the user's own) and the Scenario Preset
  bundles (registered through POST /api/v1/presets and referenced by the scenario). The editor's
  heading carries, at its right, the state of the document's validation and what can be done about
  it, and says under it what the validation found; the canvas takes the whole width of the wide
  column under the heading and the side panels stand in a column of their own at the right, the
  scenario's own id and length first. The page
  validates through POST /api/v1/validate as the document changes, shows what is wrong in Chinese
  with the gateway's detail, submits the scenario as one single_run job through POST /api/v1/jobs
  and follows it to the job's page. The fourth way to start is the 按参数生成网络 card, which
  asks the platform's scenario generator for a network through POST /api/v1/scenarios/generate:
  the form offers the counts of clusters, terminals per cluster, gateways, monitors and bravo
  terminals, the duration, the base seed and the position jitter, and a 加入一个干扰机 choice
  (`with_jammer`); a parameter left empty uses the generator's own default, and the generated
  network opens in the same editor.
- **试验** (`/experiments`, any signed-in user): the user's experiments newest first — id, status,
  run count, succeeded count, created and finished time, and the way to the experiment's page —
  one page of fifty with the older ones behind 加载更多, refreshed every couple of seconds while an
  experiment is still running. The states the loaded experiments are in are counted in one compact
  row of numbers between the heading and the list, so the list stays what the page leads with.
  Submitting an experiment has the design's two ways beside the list:
  an experiment document, uploaded or edited as YAML/JSON text, submitted as one experiment job
  through POST /api/v1/jobs; or a scenario provided as a document (uploaded or edited, parsed by
  the 场景 page's model) with a form of the sweep — each swept parameter's dotted path into the
  scenario and its values, the seed list, and the CPU/GPU worker limits — out of which the page
  builds the `ExperimentSpec`, shows it as the document that will be submitted, has the gateway
  validate the scenario first (POST /api/v1/validate) and only then submits. A refusal shows its
  reason; a success follows the experiment to its own page.
- **试验详情** (`/experiments/:experimentId`, any signed-in user): the experiment's numbers on
  their tint directly under the heading, with its status, scenario and times as one strip of
  labelled values under them — no panel of their own — then
  the comparison of its runs — one row per variant with the swept values it got, its seed, its
  status, its main metrics in the shared formatting and the way to the run's page — and a line
  chart of one chosen metric against one chosen sweep parameter (both chosen by the user), drawn
  with the shared chart figure and readable as a table of the same values beside it; the axis of a
  share, the delivery ratio, runs from none of it to the whole of it, where another metric's starts
  where its numbers are. An experiment
  whose variants the gateway does not know (one archived without a gateway job) is said to have no
  comparison instead of showing an empty table. Another user's experiment is shown as not found,
  like an unknown one.
- **作业** (`/jobs`, any signed-in user): the user's jobs newest first — kind, status, scenario and
  the way to each job's page — one page of fifty with the older ones behind 加载更多, refreshed
  every couple of seconds while a job is pending or running; a failed job shows the error it
  stopped on beside its status. The states of the loaded jobs are counted in one compact row of
  numbers between the heading and the list, so the list stays what the page leads with. (The
  gateway's `JobResponse` carries no creation time yet, so the
  提交时间 column shows a dash until it does.)
- **作业详情** (`/jobs/:jobId`, any signed-in user): the job's kind, status, scenario and error as
  one strip of labelled values under the heading, and what it produced — a link to the run's page,
  or, for an experiment job, to the experiment's page — drawn as the action the page mainly
  offers, at the foot on the right. Beside it, on a wide window, a job whose run can be reproduced
  offers the two replay modes; submitting follows the
  new job to its own page. The page refreshes itself while the job is pending or running.
- **运行详情** (`/runs/:runId`, any signed-in user): the run's results lead — packets sent and
  delivered, the delivery ratio and the mean SINR on their tint directly under the heading, with
  the confidence level, the termination reason and the rest of the run's identity as one strip of
  labelled values under them, no panel of their own — then the
  two charts the host computed (failure reasons, SINR over time), the control policies' decisions
  as a paged table with the knobs they wrote and whether the batch fell back, and the run's raw
  files (packet trace, event trace, control log, run manifest, archive) offered for download on
  the gateway's own origin, each with its sha256 checksum. The packet records themselves are never
  shown: the downloads are what a user analyses offline. A run of another user is shown as not
  found, like an unknown one.
- **实测数据** (`/measured-data`, any signed-in user): the signed-in user's ingested assets as a
  table — id, version, kind, when it was ingested, whether a measured SINR trace can use it, and
  the download of its canonical Parquet file on the gateway's own origin — and the form that
  uploads one raw export. The page leads with the list; the form stands beside it in a column of
  its own from a window of 1536px, and follows the list, 48rem wide, on a narrower window, so it
  never fills the first screen ahead of the data. An id too long for the room its column has
  breaks inside its cell, so the table is never wider than its panel. The form asks for
  the file, the adapter (chosen from the gateway's names, each with a
  sentence on what it reads), the asset id and version, the Binding Map as JSON, and optionally an
  alignment policy. The upload is a multipart request, which the JSON-only gateway client cannot
  send, so the page's own `measuredDataApi.ts` speaks it with the same credentials, the same CSRF
  header and the same typed errors; the page states the gateway's 256 MiB limit and shows each
  refusal — a malformed export, a file too large, an id and version that already exist — in
  Chinese with the gateway's detail.
- **The shared result views** (`src/results/`): the two charts and the metric formatting the job
  pages use are components and functions of their own — `FailureReasonBarChart`,
  `SinrOverTimeLineChart` (each with a table of the same values), `EChartFigure` (ECharts, drawn
  into a canvas the library creates itself — the only thing the security policy allows), and
  `metrics.ts`'s `formatCount` / `formatRatio` / `formatDbm` / `formatDb` / `formatSeconds` /
  `formatUtcTime` / `formatMetric`. The 试验 page builds its comparison views on these.

