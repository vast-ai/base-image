# ADR 0075 — Caddy refuses WebSockets and state-changing requests from other sites' pages

- **Status:** Proposed
- **Date:** 2026-12-15 (rewritten; first drafted 2026-12-10 as a check inside the portal)
- **Decision owner:** base-image maintainers

## Context

Caddy signs a browser in on every port it fronts. Two of the credentials it accepts are
ones the browser adds to a request by itself, whichever page started the request: the
sign-in cookie and a cached Basic login. The standard protection for credentials like
these is to refuse, from pages of other origins, the requests that act rather than
read: WebSocket handshakes, which the browser's same-origin read restriction does not
cover, and state-changing methods (POST, PUT, PATCH, DELETE and the rest).

The cookie's `SameSite=lax` does part of this. A cached Basic login is not governed by
`SameSite`.

The first draft of this ADR put an `Origin` check inside the portal. Review chose to
enforce it in Caddy instead, for every signed-in site.

### Forces

- **Several apps rely on Caddy's sign-in alone**, and some images rewrite `Origin`
  on the way to their app (`CADDY_HEADER_UP_LOCALHOST`, ADR 0042, 0043, 0050), so a
  check made by each app would not see the browser's own `Origin`.
- **The portal sees rewritten headers.** Behind Caddy it sees `Host: localhost:<port>`.
  Caddy's matchers, which run before the proxy step, see the browser's own `Host` and
  `Origin`.
- **Tunnels.** Through cloudflared the browser uses HTTPS while Caddy sees HTTP. The
  browser's scheme comes from `Cf-Visitor`, which the generated config already maps to
  a placeholder.
- **Non-browser clients send no `Origin`.** `curl`, API clients with
  `Authorization: Bearer` and the console's readiness check must keep working, and the
  Open button arrives as a cross-site page load that must keep working.
- **No extra Caddy modules.** Images built before late October 2026 run a Caddy built from
  the `ai-dock/caddy` fork; images built since run upstream 2.11.7, built from source.
  The rule must use what both already have: a CEL expression matcher.
- **A CEL expression that fails to evaluate.** Measured on upstream 2.8.4 and 2.11.7
  and on the fork's build: the
  matcher's error ends the request with `500` before any handler runs.

## Options considered

**A. A check inside the portal (the first draft).** Covers the portal's own routes.
Rejected: it leaves every app behind Caddy out.
The portal also sees only the rewritten `Host`, so it has to trust `X-Forwarded-Host`.

**B. `Sec-Fetch-Site` only.** Browsers send it, and it answers "same origin or not"
directly. Rejected as the only signal: older browsers do not send it. Not needed
alongside `Origin`, which every current browser sends on WebSockets and cross-origin
POSTs.

**C. `SameSite=Strict` on the cookie.** Rejected. It would break the Open button, whose
cross-site navigation must carry the cookie after a redirect, and links into apps from
chat or email.

**D. Check every request that carries an `Origin`, Bearer and `?token=` included.**
Rejected: a page cannot send a Bearer header or a `?token=` without already knowing the
token, so checking them adds nothing and would refuse legitimate cross-origin API use.

**E. Check reads too.** Rejected: page loads, links and images arrive with or without an
`Origin` from many legitimate places, the Open button among them.

**F. Cover only the portal's port at first, and the apps after a QA cycle.** Not
chosen. The same rule applies identically to every signed-in site, and the QA test
below runs on the base and pytorch images before release. It stays the fallback if
that QA finds a break.

## Decision

On every site where Caddy asks for sign-in, a request that relies on the cookie or on a
cached Basic login passes only when one of these holds:

1. It has no `Origin` header.
2. Its `Origin` equals the origin it arrived on: the browser's scheme (the
   `forwarded_protocol` placeholder, from `Cf-Visitor` through a tunnel, else the
   connection's), `://`, and `{http.request.hostport}` as received.
3. Its `Origin` is listed in `CADDY_CORS_ALLOWED_ORIGINS` (`null` is never taken from
   that list).
4. Its method is GET, HEAD or OPTIONS and it has no `Upgrade` header.

Anything else gets `403` with a fixed body, `Cache-Control: no-store` and
`X-Vast-Refused: origin`, so it can be told apart from an app's own refusal.

How it is built:

- The config writer emits one `@same_origin` expression matcher per site. The
  expression states when a request is **allowed**; refusal is what happens when nothing
  matched, so an expression that fails to evaluate refuses instead of letting
  everything through.
- The routes for Bearer and `?token=` are placed before the cookie route and are not
  subject to the rule.
- Inside the cookie route and the Basic route, a nested `route @same_origin` proxies
  the request, and the refusal follows it inside the same route. Every block is a
  `route`, so Caddy keeps them in the written order. (A site-level `respond` would be
  sorted after the routes and never run.)
- `CADDY_CORS_ALLOWED_ORIGINS` containing `*` turns the rule off for that instance, and
  the config writer logs that once.
- Ports with sign-in turned off (`ENABLE_AUTH=false`, `AUTH_EXCLUDE`) are unchanged.
- It ships in the portal release, like the rest of the config writer.

## Binding conditions

- **Tests against real Caddy** (upstream 2.8.4 and 2.11.7, both in CI): each case in the decision
  is a request through the generated config to a test backend, including Firefox's
  `Connection: keep-alive, Upgrade`, `Origin: null`, Basic, Bearer, `?token=`, a tunnel's
  `Cf-Visitor`, a listed origin, `*`, and sites without sign-in. A mutation test turns
  the rule off and shows the refused requests then get through, and a test with an
  expression that errors shows nothing reaches the backend.
- **The older images' Caddy.** The same suite, and the generated config, pass against
  the Caddy binary taken from a base image built before the move to upstream; run
  again before the portal release.
- **An in-image QA test**, `base/29-caddy-origin-rule`, which the base and pytorch QA
  gates require by name. On the portal's port, signed in with the cookie, a `/ws-logs`
  WebSocket and a POST from the port's own origin pass; the same requests from another
  port's origin get `403` with `X-Vast-Refused: origin`.
- **Before Accepted, on a staging build** with the production template's settings: the
  portal's log stream in the browser, and a WebSocket and a POST through a tunnel from
  the tunnel's own origin.
- **An invariant in `docs/invariants.md`**: on a signed-in port, a request that relies
  on the cookie or Basic and is a WebSocket or not a read is refused unless it comes
  from the instance's own origin or a listed one.
- **The release PR states the way back:** `PORTAL_VERSION` per template to pin the
  previous portal at once, and a revert released as the next version for everyone.

## Consequences

- A page on another origin can no longer open WebSockets or send state-changing requests
  to the portal or an app with the user's cookie or Basic login.
- One rule protects the portal and every app behind Caddy, including apps whose own
  check is off or rewritten.
- Accepted: a front end on one port that makes WebSockets or POSTs to another port on
  purpose is now refused until its origin is listed in `CADDY_CORS_ALLOWED_ORIGINS`.
  None was found in the repo.

## What would reverse this

- A legitimate cross-origin caller that cannot be listed in `CADDY_CORS_ALLOWED_ORIGINS`.
- A browser or proxy that changes `Origin` or `Host` between the browser and Caddy, so
  that same-origin requests are refused.
- One hostname per app in front of the instance, under which the browser no longer
  treats the apps as one site; the rule would then matter only for Basic logins.
