# ADR 0073 — A desktop's VNC server is bound to loopback

Status: Proposed
Date: 2026-12-14

## Context

The convention in these images is that a service listens on loopback and is reached
through Caddy, which carries the instance's authentication and TLS, or over SSH. Two
images run `x11vnc` beside their browser desktop: `linux-desktop`, where the in-container
Guacamole connects to it, and `aio-studio`, through its base. Both launched it on every
interface and documented port 5900 as one a template maps for a native VNC client. That
made x11vnc the one desktop service outside the convention.

ADR 0006 used `5900/tcp raw VNC` as its example of a listener a derivative declares in
an exposure allowlist, and ADR 0028 expected `linux-desktop` to declare it that way.

## Decision

Every `x11vnc` server an image launches is bound to loopback (`-localhost`), so VNC
follows the same convention as the rest of the image.

- The browser routes do not change. Selkies and Guacamole stay behind Caddy, and
  Guacamole names `127.0.0.1` rather than `localhost`.
- A native VNC client reaches the display through an SSH tunnel
  (`ssh -L 5900:127.0.0.1:5900`), which gives it SSH's authentication and encryption.
  The READMEs and the agent guide say so.
- Templates need no change. One that maps 5900 keeps working; the mapping is unused.
- Linter rule L137 holds the flag on every launch in the repo, and an in-image test in
  each of the two images holds the bind on a running instance.

This supersedes ADR 0028's binding condition 4 as far as x11vnc is concerned, and ADR
0006's example: 5900 is no longer a listener to declare. coturn in
`UnrealPixelStreaming` is untouched and stays as ADR 0028 has it.

## Consequences

- A user who connected a native VNC client straight to the mapped port opens an SSH
  tunnel first. This applies to instances created from a rebuilt image; a running
  instance keeps the image it was created with.
- An instance launched in a mode with no SSH has no route for a native VNC client. The
  browser desktop is unaffected.
- `VNC_PASSWORD` keeps working as before, across the tunnel and for Guacamole.

## Rejected alternatives

- **Remove port 5900 from the templates and leave the bind.** It would cover only
  instances created from the edited templates, and it puts the convention in a place
  the image cannot test.
- **Keep the direct port and add TLS to x11vnc.** It needs a VNC client that speaks it
  and a certificate for it. SSH already provides both encryption and authentication
  with nothing new to maintain.
- **Declare 5900 in an exposure allowlist, as ADR 0006 and ADR 0028 anticipated.** That
  keeps VNC as a standing exception where bringing it into line is simple.
- **Drop x11vnc.** Guacamole depends on it in `linux-desktop`, and it costs nothing on
  loopback.
