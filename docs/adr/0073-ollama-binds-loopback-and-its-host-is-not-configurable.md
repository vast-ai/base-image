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
4. **Ignore the host and keep the port at runtime, and have the linter check that every
   assignment of the variable in the image is a loopback value.** Built second. The runtime
   half is kept. The lint half was rejected after five review rounds each produced another
   shell string that passed it: a space inside quotes, a substituted port, `+=`, `printf -v`,
   a nameref. A pattern over shell text cannot decide what a word expands to, and an
   independent design review found the same and more. It also found that the checks actually
   carrying the guarantee, that the launcher corrects the value before starting the server,
   were weaker than the value check: a line inserted between the two, a second start later
   in the file, or an emptied normaliser all passed.
5. **A wrapper program that normalises and then execs the server.** Leaves nothing between
   the two by construction. Not chosen: with the normaliser pinned and nothing allowed
   between it and the server line, it adds protection only against image content written to
   defeat the launcher, at the cost of changing how both live-tested images start Ollama.
6. **Ignore the host and keep the port at runtime, and have the linter check structure
   (chosen).**

## Decision

On an image that runs Ollama:

- The Dockerfile's final stage sets `ENV OLLAMA_HOST=127.0.0.1:<port>`, once, as a literal,
  overriding upstream. The name appears in no other Dockerfile instruction.
- The image ships one sourced file, `/opt/instance-tools/lib/ollama-loopback.sh`. It reads
  `OLLAMA_HOST`, keeps only its port (falling back to the image's default when there is
  none or it is outside 1 to 65535), and exports `127.0.0.1:<port>` and `OLLAMA_PORT`. It
  does not inspect the host. If it cannot set the variable it returns failure.
- The launcher starts the server with a pinned pair of lines: it sources that file with
  `|| exit 1`, and the next statement is `ollama serve`. Nothing runs between them, so
  whatever reached the launcher from the launch environment, `/etc/environment` or the
  workspace `.env` is corrected, and nothing else in the image can decide the bind. The
  boot stage sources the file as well, for the port.
- No other code line in the image's overlay names `OLLAMA_HOST`. Other scripts use
  `OLLAMA_PORT`.

Linter rule L138 enforces all four on any image whose overlay starts Ollama, whose
Dockerfile takes Ollama from upstream, or that ships the file. It holds the file's exact
text, with only the default port varying, and requires that port to equal the ENV port. It
reads no assignment's value: it checks one literal, one file, one pair of lines, and where
a name appears. Mutation tests break each of those on both real images, and a test runs
both real copies of the file over the spellings above.

## Binding conditions

1. The rule states what is allowed, not what is forbidden, and it checks structure, not
   values. A change that reintroduces a list of public addresses to reject reopens option
   3; one that reintroduces judging what an assignment evaluates to reopens option 4.
2. The image environment is loopback before any boot stage runs. The boot stage is the
   second line, for a value set at launch.
3. No environment variable, template setting or flag on these images binds Ollama to
   anything but loopback when the instance boots. A need for direct access is met by an
   authenticated proxy, not by an exception here.
4. **The guarantee covers every start of Ollama by the image's own launcher.** It holds for
   the image environment, a value set at launch, and a value that reaches the launcher later
   from `/etc/environment` or `$WORKSPACE/.env`. Beyond the launcher the renter is on their
   own: running `ollama serve` by hand, or editing the launcher or the normaliser, is their
   change.
5. **The lint guards against honest regression in what the image ships.** Anything that
   changes the bind must either name `OLLAMA_HOST`, which is allowed in two pinned places,
   or sit beside the server line, which is pinned. Shell written to hide the name (`eval`,
   a constructed variable name, a renamed binary) is a matter for review, not for the rule.
   A string that gets past the fourth check is a missed tripwire, not a public API, because
   the pinned pair still decides the bind.
6. **The live test is the correctness check.** The lint is a fast gate (ADR 0001). The
   proof is an instance launched with a public `OLLAMA_HOST` on which Ollama's listener is
   `127.0.0.1` only.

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
- An image added later that runs Ollama fails the lint until it ships the same file and
  the same pair of lines.
- **Accepted: the launcher's shape is fixed.** A different way of starting Ollama, or a
  change to the normaliser, needs the linter changed with it. Other overlay scripts cannot
  read `OLLAMA_HOST`; they use `OLLAMA_PORT`.
- A provisioning script in this repo that installs and starts Ollama on a base image is not
  an image and is outside this record. It honours whatever `OLLAMA_HOST` is set and needs
  its own decision.
- Open WebUI, the Model UI and the supervisor readiness checks already reach Ollama over
  localhost, so they are unaffected. This is confirmed by the image builds and their
  automated tests, not by this record.

## What would reverse this

- Ollama gaining authentication that these images turn on by default, which would remove the
  reason the bind must be private.
- A supported use that needs Ollama reachable without Caddy and cannot be served by an
  authenticated proxy. That would need its own decision and an explicit, named opt-in, not a
  return to honouring the host part.
