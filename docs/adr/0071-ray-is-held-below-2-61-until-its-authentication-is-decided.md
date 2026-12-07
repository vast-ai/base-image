# ADR 0071 — Ray is held below 2.61 until its authentication is decided

- **Status:** Accepted (temporary)
- **Date:** 2026-12-07
- **Decision owner:** base-image maintainers

## Context

The vllm and vllm-omni images run a single-container Ray head for vLLM's distributed
executor. `external/*/Dockerfile` adds `ray[default]` to `/venv/main`, constrained to the
engine's own freeze so it cannot replace the engine's packages (ADR 0048, L130), and
`ROOT/opt/supervisor-scripts/ray.sh` runs `ray start --head`. The engine (`vllm.sh`)
connects to that head as a Ray client on `127.0.0.1:6379`.

Upstream vLLM images ship no Ray, so the engine freeze holds no Ray version and the
install took whatever release was newest at build time.

Ray 2.61 (released 2026-12-05) changed three things at once:

- Token authentication is on by default. Every cluster runs with it unless
  `RAY_AUTH_MODE=disabled` is set, `ray start --head` requires a token, and `ray start`
  never creates one.
- A cluster with `RAY_AUTH_MODE=disabled` rejects requests that carry a token, so clients
  must use the same mode as the cluster.
- `RAY_AUTH_MODE` accepts only `token` and `disabled`; any other value, an empty one
  included, fails at startup.

The first builds after the release resolved Ray 2.61. `ray.sh` exits with "Token
authentication is enabled but no authentication token was found", `vllm.sh` waits for
the head and times out, and the engine crash-loops; the image's serving and contract
tests fail. This was seen on several hosts with different drivers. Builds with Ray 2.60
or older were unaffected, and nothing in this tree had changed.

Making the images work under 2.61 means choosing how Ray in the container
authenticates. That choice interacts with what these images already expose:

- The dashboard binds `127.0.0.1:28265` and is published only through Caddy (external
  8265), which authenticates.
- Ray's other services bind a public interface inside the container on ports Ray
  draws itself; `ray.sh` and the section "Ray's public listeners are an OPEN defect" in
  [docs/invariants.md](../invariants.md) record this. None of those ports is mapped
  by a template today (L074), so the gap is one of correctness, not an incident.
- The metrics export and agent endpoints are among those listeners.

That decision belongs to a wider security review and is not made here.

## Options considered

These are the options for Ray 2.61 and later. None is chosen; each lists what it would
have to settle.

- **Generate a token in `ray.sh`** (for example `ray get-auth-token --generate`) and
  keep token authentication on. Would need: how the engine and any user Ray client in
  the container obtain the token (environment, file, `/etc/environment`); what the
  Ray dashboard does behind Caddy when it asks for the token, and whether the portal
  should pass it; whether the metrics endpoints still serve their scrapers; and how much
  of the unmapped-listener gap the token actually closes.
- **Opt out explicitly with `ENV RAY_AUTH_MODE=disabled`** in both images, so the head,
  the engine, the CLI and the dashboard behave as on 2.60. Would need: a reviewed
  argument that Ray's listeners stay unreachable (no template maps them, and L074 keeps
  it so), given that the opt-out removes the only control Ray now offers on them; and
  the value must reach every Ray process, including user shells.
- **Keep Ray below 2.61.** Holds the 2.60 behaviour, but freezes Ray: security and
  compatibility fixes after 2.60 are not taken, and a future vLLM may require a newer
  Ray, at which point one of the two options above is forced anyway.

## Decision

As a temporary measure, both images install `"ray[default]<2.61"`, still constrained
to the engine's freeze. The authentication decision is deferred to a security review;
this ADR records the options and makes no recommendation among them.

Separately from the pin, an unbounded Ray install is now a lint error: every
`pip install`/`uv pip install` of `ray` or `ray[...]` in a Dockerfile must carry an
upper bound (`<`, `<=`, `==` or `~=`) and be quoted (**L132**). An upgrade of Ray changes
how the cluster authenticates and what it exposes, so it has to be a reviewed change and
not a side effect of a rebuild.

## Binding conditions

- The pin is not lifted, or raised to 2.61 or later, without first deciding how the head
  and the in-container vLLM client get a token, or an explicit, reviewed opt-out.
- Whatever replaces the pin keeps an upper bound on Ray (L132).

## Consequences

- vllm and vllm-omni build and serve again with Ray 2.60 behaviour.
- Ray stays at 2.60.x until the review. Fixes in later releases are not picked up.
- If a vLLM release requires Ray 2.61 or later, the constrained resolve fails the build
  rather than shipping a broken head. That failure is the prompt to make the decision.
- L132 reads only direct installs in Dockerfiles: Ray arriving through a requirements
  file, a constraint file or another package's dependency is not seen.

## What would reverse this

- The security review choosing an authentication model for Ray in these images. That
  decision supersedes this ADR and lifts or raises the pin.
- A vLLM release that needs Ray 2.61 or later, which forces the same decision.
