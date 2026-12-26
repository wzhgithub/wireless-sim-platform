---
status: superseded by ADR-0014
---

# The Web Console's look follows shadcn/ui

The Web Console (`web/`) is built on a design system in the manner of shadcn/ui (github.com/shadcn-ui/ui, MIT), drawn with Tailwind CSS (MIT). A near-black (in the dark scheme a near-white) carries the interface and the one thing a page mainly offers to do; a surface is set off from the page by a hairline and the faintest of shadows; a state is a word in a soft tag with a dot of its colour; and the typefaces are the system's. Ant Design, on which the console's first restyle was built, is no longer a dependency.

The design system is `web/src/index.css`: it names every value once for the light scheme and once for the dark one, and the stylesheet tool makes each a utility for the parts. The console's parts are under `web/src/ui` — a button, the fields a form is made of, a card and a named panel, a page's heading, a table, the fields of one record, the numbers a page leads with, a status tag, a badge, a refusal and a notice of success, a page that waits and one with nothing to list — and a page takes its parts from there. The page follows the system's scheme by default; a person may choose light or dark in the header, and the console remembers the choice on that machine.

## Considered Options

- **A design system in the manner of shadcn/ui (chosen)**: the owner looked at the console on Ant Design and found it still ugly, and asked for the look of a project that is admired on GitHub. shadcn/ui is the most-starred interface project there, and its manner — quiet, set off by hairlines, with colour kept for what it means — is what the owner asked for by name.
- **Ant Design with another theme (rejected)**: it is what the console had, and the owner had seen it.
- **A component library of another make (Mantine, HeroUI; not taken)**: each would have given the console its own look, where what was asked for was shadcn/ui's.
- **The components of shadcn/ui as its tool installs them (not taken)**: they bring a set of dependencies and their own structure of menus and dialogs, where the console's tests address a page through the browser's own controls. The parts were written to the same manner on the browser's own controls.

## Consequences

- A page is built from the parts under `web/src/ui`, takes its colours from the design system, and loads nothing from another site: the gateway's security policy is unchanged, and the typefaces are the system's.
- A drop-down list, a check box and a radio are the browser's own controls, drawn to the manner: their options and states are addressed by their values, as a keyboard and a test do.
- The console's tests run in about thirty seconds, where they took ninety to a hundred and twenty on Ant Design; the settings that had made room for a slow test are gone.
- ADR-0010's decision — a Web Console served by the Remote Job Gateway, for users who sign in — is unchanged. What changes is only how the console looks.
- The page's one script holds the charts and the topology canvas as well as the console; it was not split.
