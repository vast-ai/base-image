# ADR 0074 — Logs never carry a credential

- **Status:** Proposed
- **Date:** 2026-12-10
- **Decision owner:** base-image maintainers

## Context

The Instance Portal shows logs in two places: a live stream (`/ws-logs`, which replays
the last 750 lines and then follows every file in `/var/log/portal`) and a download
(`/download-logs`, a zip of `/var/log`). The Vast console shows a third copy, the
container's stdout, which `log-tee` writes alongside the files.

Programs print credentials: a server that prints its own URL with `?token=`, or a
library that echoes its configuration. A log is read by more people, and through more
paths, than a credential should be, and it is kept for as long as the files exist.

Anyone with a shell on the instance can read every credential from the environment
(`echo $OPEN_BUTTON_TOKEN`), so nothing is lost by keeping them out of the logs.

### Forces

- **Two delivery paths.** `log-tee` is baked into the image (`/usr/local/bin`). The
  first-boot portal update replaces only `/opt/portal-aio`, so a change to `log-tee`
  reaches new image builds only, while a change to the portal reaches every image on
  its next first boot (ADR 0062).
- **Not every writer goes through `log-tee`.** The provisioner writes its own log
  file, and several scripts append with `tee -a`. A control that lives only in
  `log-tee` does not cover everything the portal streams.
- **`log-tee` starts before some environment is loaded.** `logging.sh` starts it
  before `environment.sh` is sourced, so values that exist only in `/etc/environment`
  or `$WORKSPACE/.env` are not in its process environment. A value changed in either
  file after start is the one later services print, not the one `log-tee` inherited.
- **Reads are arbitrary pieces.** `log-tee` reads 8 KiB at a time and the portal tails
  files incrementally; a value can be split across two reads (the same problem the
  clean-log invariant already solves for escape sequences).
- **Colour can split a value.** A program may colour part of a credential, or move the
  cursor inside it. The clean log and the console strip every escape sequence, which
  joins the pieces again, so a value with escapes between its characters is still that
  value, however long the escapes are.
- **Short values are not credentials.** Templates set placeholders such as
  `OPEN_BUTTON_TOKEN="1"`, and some flag names end in a credential-like suffix.
  Replacing every occurrence of `1` would destroy the logs.
- **One credential is not in any environment.** When neither `WEB_PASSWORD` nor
  `OPEN_BUTTON_TOKEN` is set, `caddy_config_manager.py` generates a password. Today the
  log is the only place the user can read it.

## Options considered

**A. Remove the credential lines from the Caddy banner only.** Fixes the one known
writer. Rejected as the whole answer: it does nothing for applications that print
their own credentials, and the next print statement reintroduces the problem.

**B. Redact in `log-tee` only.** Covers the files and the console for every service
that uses `logging.sh`. Rejected as the whole answer: it reaches new builds only, and
writers that bypass `log-tee` still reach the portal's stream and download.

**C. Redact in the portal's readers only** (`/ws-logs`, `/download-logs`). Covers
everything the portal serves, whoever wrote it, and reaches every image through the
portal update. Rejected as the whole answer: the files on disk and the console copy
still carry the credential.

**D. Keep credentials on the console but out of the files.** Rejected by the owner:
the console is another log, and the environment is the place to read a credential.

## Decision

Redact at both ends, with one shared rule, and stop printing credentials:

1. **The rule.** A credential is the value of an environment variable that is either
   named in a fixed list (`OPEN_BUTTON_TOKEN`, `WEB_PASSWORD`, `JUPYTER_TOKEN`,
   `CONTAINER_API_KEY`, `CF_TUNNEL_TOKEN`, `HF_TOKEN`, `HUGGING_FACE_HUB_TOKEN`,
   `CIVITAI_TOKEN`) or whose name is `API_KEY` or ends in `_TOKEN`, `_API_KEY`,
   `_PASSWORD`, `_PASS`, `_SECRET`, `_SECRET_KEY`, `_ACCESS_KEY` or `_AUTHKEY` (except
   `INSTANCE_TEST_REQUIRE_PASS`, a list of tests), and whose value is at least 8
   characters long. Values are read from the process environment, `/etc/environment`
   and `$WORKSPACE/.env`, and every value a name has in any of them counts; a file's
   value is read as the shell reads it when services source the file, without running
   it. So does any credential the portal itself makes (the generated password of item 5
   and the sign-in cookie key of ADR 0077); those files are readable only by root.
   The `.env` of a `WORKSPACE` that `/etc/environment` names is read too, since
   services source that file first.
   A value is found in the text as it stands, and in
   the text with its escape sequences taken out exactly as `log-tee` takes them out
   for the clean log and the console; in the second case the escapes it contained are
   kept after the replacement. Each occurrence is replaced by `$NAME`, so the reader learns where to find it; when
   several names share a value, the first in the fixed list wins.
2. **The portal's readers redact** every line they serve from `/ws-logs` (including the
   replayed buffer) and every file they put in `/download-logs`. A line the stream
   shows is also checked whole as it will be shown, after cursor movement has placed
   its text and with the control characters the page does not display removed. This
   is the part that reaches every image.
3. **`log-tee` redacts** all three of its outputs: the portal file, the clean file and
   stdout. The console therefore shows `$OPEN_BUTTON_TOKEN`, not the token.
   Both ends withhold text the redactor fails on, with a line saying so, rather than
   pass it on unchecked; so does `log-tee` when the redactor is installed but cannot
   be loaded (it retries every minute). With no redactor installed (an older portal),
   `log-tee` passes text through as before.
4. **The Caddy banner prints no credential.** It says which variable holds the password
   and the token, and how to send them (`Authorization: Bearer $OPEN_BUTTON_TOKEN`).
5. **A generated password goes to the console only.** When the portal generates the
   password, it writes that one line to the console channel that `logging.sh` keeps
   for the purpose, bypassing `log-tee`, so `log-tee` writes it to no log file. Only `caddy.sh` asks
   for the channel, hands it to the configurator alone and closes it before Caddy
   starts; `log-tee` itself does not get it. No service holds a way past the
   redactors. The legacy `launch.sh` opens
   the same channel for the configurator. It also records the
   value in a root-only file under `/run` that both redactors read, so any other copy
   is removed. On an image whose `logging.sh` has no console channel, the line is
   printed as today and the readers' redaction keeps it out of the stream and the
   download.

## Binding conditions

- **Split reads.** Tests feed text through the shared redactor split at every position
  across two reads: plain values, values with escapes between their characters, and
  malformed escapes around them. They assert that the output equals redacting the
  whole text at once and carries no value, as it stands or as `log-tee` cleans the
  whole text.
  `log-tee` and the portal's tail are each tested with a value cut by a read.
- **Failure withholds.** Tests make the redactor fail, or fail to load in `log-tee`,
  and assert that `log-tee`, the live stream and the download carry the notice, not
  the text.
- **Short values pass through.** A test sets `OPEN_BUTTON_TOKEN=1` and asserts that the
  log is unchanged.
- **Every source is read.** Tests set a credential only in a scratch
  `/etc/environment`, only in a scratch `$WORKSPACE/.env`, and with a different value
  in the file than in the process, and assert that each value is redacted. A test
  builds the cookie key file with the portal's own writer and asserts that the key is
  redacted.
- **Escapes inside a value.** A test feeds a credential with colour, cursor-save and
  over-long escape sequences between its characters, split at every position, and
  asserts that the clean text carries no part of it. A `log-tee` test checks the
  same against `log-tee`'s own cleaning.
- **The replay is redacted.** A test fills the replay buffer before a client connects
  and asserts that the replayed lines carry no credential.
- **The banner is clean.** A test runs `caddy_config_manager.py` with each credential
  combination (neither set, token only, password only, both) and asserts that stdout
  carries no credential value.
- **Before Accepted, on a staging build** with the production template's settings:
  `/var/log/portal/caddy.log`, `/var/log/caddy.log`, the console log, the live log
  stream and the log download carry no credential value.
- **Linter.** A rule flags a print or `echo` whose argument expands a variable with a
  credential name, in `portal-aio` and in `ROOT/` shell, so the banner cannot regress.

## Consequences

- Users no longer read the token from the console log. It remains on the Open button
  and in the environment over SSH.
- Redaction costs two passes per read (the text as it stands, then its plain reading);
  the hold-back adds latency only when a read ends inside what could be the start of a
  credential.
- Redaction is a backstop, not a boundary. The rule is: do not print credentials;
  redaction catches the cases we do not control.
- Running instances keep their current portal and `log-tee` until they are recreated
  or run `update-portal`.

## What would reverse this

- Evidence that a common log line is mangled because a non-credential value matches the
  rule (tighten the name rule or the length floor, do not drop redaction).
- The platform taking over credential display, so that nothing in the image prints
  credentials at all; redaction would remain as a backstop.
