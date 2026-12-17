# ADR 0077 — The sign-in cookie holds its own key, not the instance token

- **Status:** Proposed
- **Date:** 2026-12-15
- **Decision owner:** base-image maintainers

## Context

The console's Open button loads the Instance Portal with the instance token in the URL
(`:1111/?token=<token>`). Caddy checks it and sets a sign-in cookie,
`<label>_auth_token`, whose value is the token itself, or `WEB_PASSWORD` after a Basic
sign-in. The portal also appends the cookie's value to every app link it returns from
`/get-applications`, so the token is in every link the page shows or copies.

The instance token is the instance's master credential. It works as a Bearer token, as
`?token=` and as the platform's Jupyter token, and it never changes for the life of the
instance. A browser cookie and a copyable link are both places a credential is stored
and passed around more widely than the user may intend: links are pasted into chats and
bookmarks, and cookies sit in the browser profile. The value in them should be a key of
its own: one that signs in to the portal and the apps behind Caddy, as the cookie does
today, but is not the platform's token, does not work as a Bearer token or for the
platform's Jupyter, and can be replaced without touching the platform's token.

The platform's Jupyter (the Jupyter launch mode that recommended templates use) runs on
its own port, not behind Caddy, and signs in only with the platform's token.

### Forces

- **No extra Caddy modules** (a build of the `ai-dock/caddy` fork on images built before late
  October 2026, upstream 2.11.7 built from source since):
  fixed-string comparisons, no HMAC, no JWT verifier, no extra process.
- **One portal release serves every image** at first boot; images already built keep
  their baked tests, among them `26-caddy-auth.sh`, which takes the cookie from a
  `?token=` request and expects it to open the first site in `/etc/Caddyfile`.
- **Non-root programs read `/etc/Caddyfile`.** Selkies (desktop images) runs as `user`
  and reads it to tell whether its site is served over TLS.

## Options considered

**A. Keep the token as the cookie's value.** Rejected: the cookie and every link would
go on carrying the master credential.

**B. A cookie-free portal: a key kept in the tab's `sessionStorage` and sent as a
header.** Rejected. It cost bookmarks, new browser sessions and Basic sign-in to the
portal, and added a portal page served without sign-in and changes to the page's router.

**C. JWTs.** Rejected. Stock Caddy cannot verify one, and the one thing a JWT adds,
expiry, can be had by replacing the key.

**D. A cached Basic login on every port instead of the cookie.** Prototyped and set
aside. Browsers keep a Basic login per origin, port included (measured in Chrome and
Firefox with Caddy 2.8.4). But an app whose own script sends `Authorization` (Open WebUI
sends a Bearer token on every API call) replaces the login on those requests, and Caddy
refuses them. Handling that means marking ports, and a missed mark breaks an app.

**E. A Basic login for the portal only, primed by a static sign-in page.** Rejected
after review. It protects the portal alone, while every app behind Caddy still uses the
cookie, and it costs a prompt after every browser restart, copied links that fail in
other browsers, a new route served without sign-in, and a sign-in step that leaves the
key in browser history.

**F. `SameSite=Strict`.** Rejected: it breaks the Open button's redirect and links into
apps from other sites.

**G. Write `/etc/Caddyfile` with mode `0600`.** Rejected: Selkies reads it as `user`, and
its HTTPS check then always answers no, on images already published, because the config
writer arrives with the portal.

## Decision

**The cookie key.** The config writer makes a value the first time it runs, 32 random
bytes in hex, in `/etc/vast-portal/cookie-key` (`0600`, directory `0700`), together with
the container label it was made for and a keyed hash of the credentials (web username,
web password, token). When the label does not match this container's, it makes a new
one, so a snapshot or a committed image never carries a working key into another
instance. When the credentials differ, it makes a new one too, so changing the web
password signs every browser out. Otherwise the key lasts for the container's life.
Deleting the file and restarting Caddy replaces it without touching the platform's
token.

**The cookie.** `<label>_auth_token=<cookie key>; Path=/; Max-Age=604800; HttpOnly;
SameSite=lax`, as before except for the value. Every signed-in site accepts the cookie
only with the cookie key. Every route that sets the cookie (`?token=`, a Basic sign-in)
sets the key, never the token or the password. A cookie holding the token or
`WEB_PASSWORD` opens nothing; the Open button sets a working one.

**What else signs in.** Unchanged: the token or `WEB_PASSWORD` as Bearer or as
`?token=`, and `WEB_PASSWORD` as the Basic password (the token, when `WEB_PASSWORD` is
not set). `?token=` also accepts the cookie key, for tunnel links;
Bearer does not.

**Credentials stay out of the Caddyfile.** Everything Caddy compares (the token,
`WEB_PASSWORD`, the cookie key, the Basic password hash) is written as named snippets to
`/etc/vast-portal/auth.caddy` (`0600`), which `/etc/Caddyfile` imports. The Caddyfile
stays readable and carries none of them. The password hash is made by passing the
password to `caddy hash-password` on stdin, not as an argument.

**Syncthing has a key of its own.** `syncthing.sh` makes a random API key at each start
and keeps it beside Syncthing's config, readable only by Syncthing's account and root,
for local tools such as the instance tests. `syncthing.sh` hands it to Syncthing through
its environment, not its command line (the legacy `launch.sh` path makes a random key
too, and passes it as before). The instance token is no longer Syncthing's API key.

**Links.**

- `/get-applications` returns every link plain, with `Cache-Control: no-store`. On the
  instance's address the cookie signs the browser in.
- The cookie belongs to one host name. A link to another host name than the page's (a
  tunnel, or the instance's address when the portal page is on a tunnel) needs the key
  to sign in there. `/get-applications` hands the page the cookie key only when the
  request already presents it, and the page adds `?token=<cookie key>` to such links
  when it opens them (the link, the Launch button and the portal's move to its own
  tunnel), and only for ports where Caddy asks for sign-in. "Copy URL" copies the plain
  link.
- The portal does not list the platform's Jupyter (launch mode). A link to it works only
  by carrying the platform's token in its URL, and the console already has its own
  button for it. The image's own Jupyter, behind Caddy, keeps its entry.

**Alongside.** The in-image agent guide says the cookie holds a key of its own and that
scripts should send Bearer. The log redactors read the key file (ADR 0074). ADR 0075
covers which origins may use the cookie.

## Binding conditions

- **Tests against real Caddy** (upstream 2.8.4 and 2.11.7 in CI, and the older images'
  fork build before release), in `portal-aio`:
  - every sign-in route sets the key, never the token or the password;
  - a cookie holding the token opens nothing; the key opens a site;
  - `?token=<key>` signs in, `Bearer <key>` does not;
  - the Caddyfile contains no token, password, key or hash, and imports the snippets
    file, which is root-only;
  - the key is kept, and replaced when the label or the credentials change.
- **Tests of the portal's list:** links carry no credential; the key goes only to a
  request that presents it, and never onto a link to a port without sign-in;
  launch-mode Jupyter is left out and the image's own Jupyter is kept.
- **Test 26** (images built from now on) fails if the cookie holds the token or the
  Caddyfile contains it, and leaves the user's cookie key as it found it. Images built
  before keep their baked test 26, which still passes: the cookie from `?token=` opens
  every site.
- **Test 67** reads Syncthing's API key from its file, and checks that the key works and
  another key is refused.
- **Before Accepted, on a staging build** with the production template's settings, in
  Chrome and Firefox: the Open button, a refresh, a new tab and the log stream; an app
  link on a tunnel; "Copy URL"; and the base and pytorch QA gates passing.

## Consequences

- The cookie and the portal's links no longer carry the instance token or the user's
  password. The cookie key does not work as a Bearer token or for the platform's
  Jupyter, and replacing it does not touch the platform's token.
- Changing the web password signs every browser out; the Open button signs it in again.
- Accepted: users of the platform's Jupyter open it from the console, not the portal.
- Accepted: a browser still holding an old cookie with the token is signed out once;
  the Open button signs it in again.

## What would reverse this

- A sign-in that no longer needs a cookie shared by the portal and the apps, such as
  one hostname per app in front of the instance.
- Evidence that the cookie key reaches somewhere the token did not.
