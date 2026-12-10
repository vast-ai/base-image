# ADR 0073 — Ollama binds loopback and its host is not configurable

- **Status:** Accepted (2026-12-10)
- **Date:** 2026-12-10
- **Decision owner:** Rob Ballantyne

## Context

Two images run `ollama serve`: `ollama` (wrapping upstream `ollama/ollama`) and `openwebui`
(which bundles Ollama behind Open WebUI). Ollama's API has no authentication. On these images
it is meant to be reached only through the Caddy edge, which authenticates and proxies to it
over localhost.

Neither image held to that from the image environment on.

- Upstream `ollama/ollama` bakes `OLLAMA_HOST=0.0.0.0:11434` and `EXPOSE 11434`. The `ollama`
  image left that in its environment and relied on a boot stage to rewrite it to loopback.
  A start that skips that stage, or a boot that loads a saved `/etc/environment` over the
  stage's result, serves the API on every interface. A review of an unrelated boot change
  found a sequence that does the second.
- The `openwebui` boot stage defaulted the bundled Ollama to `0.0.0.0:21434` on every boot.
  The template does not map that port, so it was not reachable by default, but anyone who
  mapped it got the API with no authentication.

Both stages also honoured a host set at launch, and the documentation said so.

`OLLAMA_HOST` is parsed liberally by Ollama. An all-interfaces bind can be written as
`0.0.0.0`, `0.0.0.0:` with an empty port, with a scheme (`http://0.0.0.0:11434`), with a
trailing path, as `[::]`, or as bare `::`.

Related: the invariant that services behind Caddy bind loopback
([docs/invariants.md](../invariants.md)), and ADR 0064, which holds the portal's control
routes to localhost for the same reason.

## Options considered

1. **Leave the upstream bind and rely on the port not being mapped.** This is what
   `openwebui` did. Rejected: whether a port is mapped is the renter's choice at launch, not
   the image's, and upstream's `EXPOSE` invites it. The image cannot see the mapping, so it
   cannot know the bind is private.
2. **Correct the bind in a boot stage only.** This is what `ollama` did. Rejected: the image
   environment stays public, so the correction holds only while every start runs that stage
   and nothing reloads an older environment afterwards. Both of those have exceptions.
3. **Set a loopback default, and rewrite a public host when one is recognised, keeping any
   other host the operator sets.** Built first on this change. Rejected after two review
   rounds each found more spellings of an all-interfaces address that the stage and the lint
   rule let through. A list of forbidden values has to match Ollama's parser exactly and keep
   matching it across upstream releases; a miss is an unauthenticated public API.
4. **Ignore the host, keep the port (chosen).**

## Decision

On an image that runs `ollama serve`:

- The Dockerfile's final stage sets `ENV OLLAMA_HOST=127.0.0.1:<port>`, overriding upstream.
- One sourced file per image, `ollama-loopback.sh`, reads `OLLAMA_HOST`, keeps only its port
  (falling back to the image's default port when there is none or it is not a number), and
  exports `127.0.0.1:<port>`. It does not inspect the host.
- The boot stage sources it. The launcher sources it again, after its last environment load
  and immediately before `ollama serve`, because `/etc/environment` and the workspace
  `.env` are loaded there and either can carry a different value.
- Nothing in the Dockerfile or the overlay assigns or defaults `OLLAMA_HOST` to a value that
  does not begin with a loopback address.

Linter rule L138 enforces the Dockerfile value, the launcher's ordering and the
assignment rule on any image whose overlay runs `ollama serve`, with mutation tests on
both real images, and a test runs both real normalisers over the spellings above.

## Binding conditions

1. The rule states what is allowed, not what is forbidden. A change that reintroduces a list
   of public addresses to reject reopens option 3.
2. The image environment is loopback before any boot stage runs. The boot stage is the
   second line, for a value set at launch.
3. No environment variable, template setting or flag on these images binds Ollama to
   anything but loopback when the instance boots. A need for direct access is met by an
   authenticated proxy, not by an exception here.
4. **The guarantee covers every start of Ollama by the image's own launcher.** It holds for
   the image environment, a value set at launch, and a value that reaches the launcher later
   from `/etc/environment` or `$WORKSPACE/.env`. It was first drawn at the end of the first
   boot; review showed the launcher's own environment load could undo the boot stage, and
   normalising there costs one line. Beyond the launcher the renter is on their own: running
   `ollama serve` by hand, or editing the launcher or the normaliser, is their change.

## Consequences

- The image's launcher does not start an unauthenticated Ollama listener on a public
  interface: not through the upstream default, not through a variable set at launch, and
  not through a saved environment file.
- A public value written into `/etc/environment` or the workspace `.env` after boot no
  longer changes the bind on the next start of the service.
- **Accepted: an operator can no longer choose the bind host.** Someone who set
  `OLLAMA_HOST` to a specific interface, or to `0.0.0.0` on purpose to reach Ollama directly
  on a mapped port, now gets loopback and must go through Caddy. The port they set is still
  honoured. The READMEs and the agent guide say this.
- A scheme in `OLLAMA_HOST` is dropped, since the exported value is always `host:port`.
- An image added later that runs `ollama serve` fails the lint until it does the same.
- Open WebUI, the Model UI and the supervisor readiness checks already reach Ollama over
  localhost, so they are unaffected. This is confirmed by the image builds and their
  automated tests, not by this record.

## What would reverse this

- Ollama gaining authentication that these images turn on by default, which would remove the
  reason the bind must be private.
- A supported use that needs Ollama reachable without Caddy and cannot be served by an
  authenticated proxy. That would need its own decision and an explicit, named opt-in, not a
  return to honouring the host part.
