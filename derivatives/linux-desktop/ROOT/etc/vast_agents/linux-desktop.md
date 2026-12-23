## Linux desktop (this image)

A full **KDE Plasma** desktop running on a virtual X display, reachable from a
browser. It shows up as a desktop service in `/capabilities/services` — open it
via that entry's `direct_url` + token (base.md §5). It is **not** an OpenAI/web-API
endpoint; it's an interactive GUI to drive visually or automate. Built on the
**base image** (not pytorch) — base.md applies; there is no `/venv/main` torch stack here.

**Browser delivery paths** (both arches):
- **Selkies** (internal port 16100): low-latency streaming with audio. Over HTTPS it
  streams over a WebSocket on that port; over plain HTTP it streams over WebRTC through
  the in-image TURN server (`coturn`), which needs ports 73478 (TCP) and 73479/udp
  mapped. The choice is logged at launch as `selkies: transport=...`; `SELKIES_MODE`
  overrides it.
  Encoding is NVENC where it works and software otherwise; the chosen encoder is logged
  as `Encoder: ...` in `/var/log/selkies.log`.
  The browser's microphone is the desktop's default input (`SelkiesVirtualMic`) and its
  camera is `/dev/video0` for applications started in the KDE session (through an
  interposer, so it does not exist in an SSH shell). Both are requested only while an
  application records.
- **Guacamole** HTML5 VNC (Tomcat, internal 16200).

Either way `x11vnc` also serves the raw display on `127.0.0.1:5900` for a native VNC
client. It is bound to loopback, so a native client connects by SSH-forwarding 5900
(base.md §7). The VNC password is **`VNC_PASSWORD`**
if set at launch, otherwise **`OPEN_BUTTON_TOKEN`** (the instance token). The
in-browser Guacamole path applies this for you; you only need it for a direct
client over that tunnel.

### Driving the desktop headlessly (no browser)

The session is `DISPLAY=:20`, owned by the unprivileged user **`user`**. From an SSH
shell (usually root) run GUI tools **as `user`** so they share the session bus —
`runuser -u user -- env DISPLAY=:20 <cmd>`. The loop is **see → act → launch**:

- **See the screen.** `ffmpeg` is installed and can grab the display straight to a
  PNG you can pull back over SSH:
  ```
  runuser -u user -- env DISPLAY=:20 ffmpeg -y -f x11grab -video_size 1920x1080 -i :20 -frames:v 1 /tmp/screen.png
  ```
  (`xwd -root` from `x11-apps` also captures, but ffmpeg gives a normal image — there
  is no ImageMagick on the box to convert an `.xwd`.)
- **Act.** `xdotool` injects keys/mouse and `wmctrl` lists/activates windows (both
  preinstalled):
  ```
  runuser -u user -- env DISPLAY=:20 wmctrl -l                       # list windows
  runuser -u user -- env DISPLAY=:20 xdotool type "hello"            # type into focused window
  runuser -u user -- env DISPLAY=:20 xdotool key Return
  ```
- **Launch GPU apps with `vglrun`.** This is a GPU desktop: menu-launched apps are
  auto-wrapped by the `vgl-desktop-patcher` service (it rewrites the `Exec=` lines in
  `/usr/share/applications/*.desktop`). An app you start **directly from a shell skips
  that**, so prefix `vglrun` yourself to get hardware GL:
  ```
  runuser -u user -- env DISPLAY=:20 vglrun blender &
  ```
  (No GPU on the instance, or `DISABLE_VGL=true`, and the patcher no-ops — apps still
  run on software GL.)

**Resolution** is `DISPLAY_SIZEW`×`DISPLAY_SIZEH` (default **1920×1080**), chosen at
launch; the live size is whatever `xrandr` reports on `:20` (use it in the ffmpeg
`-video_size` above if you changed it).

### Apps & services

**Preinstalled GUI apps:** Firefox (all arches), Google Chrome (amd64 only), Blender,
VLC, LibreOffice, and the KDE Plasma application set. Optional launchers come via the
provisioner (base.md §10): **Pinokio** (`provisioning_scripts/pinokio.sh`) and **Tari
Universe** (`tari-universe.sh`), each dropped as a `~/Desktop/*.desktop` entry.

Desktop-stack `supervisor` services: `x-server` (Xvfb on `:20`), `kde`, `x11vnc`,
`tomcat` + `guacd` (Guacamole), `vgl-desktop-patcher`, the PipeWire audio stack, and
`selkies` and `coturn` (which exits at once unless WebRTC needs it). `supervisorctl
status` is the quick health check before you
assume the GUI is up.
