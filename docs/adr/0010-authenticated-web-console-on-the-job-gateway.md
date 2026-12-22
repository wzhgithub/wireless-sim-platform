---
status: accepted
---

# Authenticated Web Console served by the Remote Job Gateway

The platform gains a browser interface that submits simulations, not only a read-only report: the `Web Console` is served by the `Remote Job Gateway` itself, on the same port and through the same `/api/v1` routes the command line uses, and the compute host keeps exactly one process that opens the authoritative store. Every request to the gateway is made by an identified `User`; a `User` sees only the `Experiments`, `Runs` and `Jobs` they submitted, and an append-only `Audit Record` is written for every security-relevant action.

## Considered Options

- **Web Console inside the gateway, with users and an audit trail (chosen)**: keeps ADR-0003 and ADR-0009 intact — one authority, one store, one port — while letting researchers who do not use the command line submit and compare experiments. Compute capacity stays first come, first served: the gateway's existing `--max-job-workers` and `--gpu-worker-slots` bound the host, and no per-user quota or priority queue is introduced.
- **A read-only Web report, as the design document first proposed**: rejected because the team's need is to submit scenarios and parameter sweeps from the browser and to compare the results there.
- **A separate front-end process or a reverse proxy in front of the gateway**: rejected because it adds a second service to operate and a cross-origin boundary, and gives no benefit while the gateway remains the only entrance to the compute host.
- **A shared submission password instead of user accounts**: rejected because it cannot separate one `User`'s experiments from another's, nor name the actor in an `Audit Record`.
- **Self-registration and per-user resource quotas**: rejected for a team on a local network — accounts are created by an `Administrator`, and the team coordinates its use of the compute host itself.

## Consequences

- The gateway's HTTP surface grows beyond job submission: sessions, user administration, listings, result reading, downloads, data ingest and audit queries. The frozen gateway API and store schema change to carry them, and a `Job` records the `User` who submitted it.
- No request reaches the gateway without a `User` behind it. The command line identifies its `User` with an access token that the `User` creates for themselves in the `Web Console` and supplies through `WSIM_GATEWAY_TOKEN`; the gateway refuses a request that carries neither a session nor a token, so the rule that a `User` sees only their own `Jobs` holds for every entrance.
- The gateway serves HTTPS only, so that passwords and access tokens never cross the network in the clear. On the compute host the certificate comes from one of three places: the gateway generates a self-signed one when none is configured, or the `Administrator` configures one issued by the organisation's certificate authority or by a public one. A self-signed certificate makes every browser warn the first time it opens the `Web Console`; which source to use is the deployer's decision, so the platform imposes none.
- The `Administrator` created first on the command line owns the `Jobs`, `Experiments` and `Runs` the store held before any `User` existed.
- Records are never deleted through the gateway: not by a `User`, and not by an `Administrator`. Compute capacity is reclaimed on the host itself, outside the platform, by whoever administers it.
- The repository gains a front end built with Node.js, and its build products are committed so that installing the platform needs no Node.js.
- This supersedes the "lightweight read-only Web report / topology replay is optional" entry-point priority of the design document for the Web entry; the Python SDK, the CLI and the controlled tool interface keep their priority.
