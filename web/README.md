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
`static/` matches the sources; never edit anything in `static/` by hand.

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
  adding one entry there.
- **Never an empty page.** While the session is being determined, the console says so; while the
  gateway cannot be reached, every page says so and offers to try again; an unknown address has a
  notice and a way back; a page not yet implemented says 此页面尚未实现.
- **Accessibility.** Every control is reachable with the keyboard, every field has a label, errors
  are reported in text (`role="alert"`), and colour is never the only sign of a state.

## Testing

The tests drive the console the way a user does, with `@testing-library/react` in jsdom. No test
starts a real gateway: `src/testing/fakeGateway.ts` stands in for the network with the gateway's
documented answers, and later stages fake their own routes the same way
(`gateway.answer("GET", "/api/v1/jobs", () => ({ status: 200, body: [job] }))`).
