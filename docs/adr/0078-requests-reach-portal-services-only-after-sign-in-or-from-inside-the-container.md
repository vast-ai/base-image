# ADR 0078 — Requests reach portal services only after sign-in, or from inside the container

- **Status:** Proposed
- **Date:** 2026-12-17
- **Decision owner:** base-image maintainers

## Context

Caddy is the front door for every application the Instance Portal lists. It asks for
sign-in (the Open-button token, the sign-in cookie, a Bearer header or Basic auth)
and passes signed-in requests to the application.

Browsers fetch a few well-known files without sending credentials: the web app
manifest (`/manifest.json`, `/manifest.webmanifest`, `/site.webmanifest`), and tools
read `/security.txt`, `/.well-known/security.txt` and
`/.well-known/change-password`. Answering those with a sign-in challenge has, in some
browsers, shown a sign-in prompt the user did not expect.

Behind Caddy, the portal's own services listen on loopback only: the portal API on
`127.0.0.1:11111` and the tunnel manager on `127.0.0.1:11112`. The provisioner route
accepts local callers only (ADR 0064). This ADR sets out which callers each portal
service accepts.

## Options considered

**Well-known files**

- *Pass them to the application without credentials.* Rejected: one rule
  (everything Caddy forwards has signed in) is simpler to state and test than a rule
  with exceptions.
- *Remove the exception, so they need sign-in like everything else.* Rejected: the
  sign-in challenge is what some browsers turn into an unexpected prompt.
- *Serve a generic file from Caddy.* Rejected: a generic manifest gives the
  application the wrong name and start page.
- *Caddy answers them itself, without a challenge, when there are no credentials.*
  Chosen.

**The portal API**

- *Local callers only on every route, as for the provisioner.* Rejected: the portal
  page is used through Caddy, so it would stop working.
- *The portal checks the sign-in credentials itself.* Rejected: it repeats Caddy's
  sign-in rules in a second place that has to be kept in step.
- *Caddy tells the portal that a request has signed in, with a key the portal can
  check.* Chosen.

**The tunnel manager**

Its only caller is the portal, which calls it directly. Local callers only.

## Decision

1. **Well-known files.** On every site that asks for sign-in, a request for one of
   the paths above that carries no credentials is answered by Caddy with 404 and
   no sign-in challenge. It is not passed to the application. A signed-in request
   for the same path reaches the application as before. `/portal-resolver` is
   answered by Caddy for everyone, as before.
2. **The portal API.** `caddy_config_manager.py` makes a random key once per
   container, in the same way as the sign-in cookie's key (ADR 0077), and stores it
   root-only in `/etc/vast-portal/edge-key`. Caddy sets it in the
   `X-Vast-Portal-Edge` header on the requests it forwards to the portal, from a
   snippet in the root-only `/etc/vast-portal/auth.caddy`, so the readable
   Caddyfile does not hold it. A value sent by the client is replaced, and no other
   application receives the key. On a site that asks for sign-in, Caddy forwards
   only signed-in requests; where sign-in is turned off for a site, Caddy forwards
   its requests as that setting says. The portal accepts a request
   that came through a proxy only if it carries that key; a caller inside the
   container is accepted as before. This covers HTTP and
   WebSocket requests on every route (`portal/access_check.py`, `AccessCheck`).
3. **The tunnel manager** accepts local callers only, on every route.

The provisioner route stays local-only (ADR 0064).

## Binding conditions

1. On a site that asks for sign-in, every route Caddy forwards to an application
   is a signed-in route. A new exception for files fetched without credentials is
   answered by Caddy, never forwarded.
2. The key goes to the portal's site only, and Caddy sets it rather than adding
   to a client's value.
3. The tests that prove this run against a real Caddy in CI
   (`tests/test_caddy_requests_real.py`), and the middleware's attachment to both
   apps is tested (`tests/test_access_check.py`,
   `tests/test_provision_route_wiring.py`).

## Consequences

- An application's web app manifest no longer loads for a browser that fetches it
  without credentials. A page that asks for it with credentials
  (`crossorigin="use-credentials"`) still gets it.
- Everything in the container that calls `127.0.0.1:11111` or `:11112` directly
  (the provisioner, `vast-capabilities`, on-box agents, the image tests) is
  unaffected.
- Tunnels to an application's port work as before. A tunnel for the portal itself
  points at the portal's Caddy port (`1111`).
- The key stays the same for the life of the container, and a container made from
  a snapshot of another gets a new one. The portal reads it on each request, so
  regenerating the Caddyfile or restarting either needs nothing else. When the portal
  is updated in place on a running instance, Caddy can still be running a
  configuration written by the older portal, which sends no key. Each time the
  portal starts, it checks for that once and restarts Caddy, which writes a new
  configuration.
- The log redactors withhold the key like the other credentials (ADR 0074).

## What would reverse this

A portal page that must work without going through Caddy, or a legitimate
in-container caller that the check refuses. Either would need its own,
explicit way in, not a relaxed check.
