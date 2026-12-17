"""Remove credentials from log text (ADR 0074).

One rule for every reader and writer of the logs: the portal's live stream and
download, and `log-tee`, which loads this file from /opt/portal-aio. It must stay
importable by the image's system Python (log-tee itself needs 3.10) with the
standard library only, and its interface (Credentials, StreamRedactor) must stay stable: log-tee is
baked into images, while this file arrives with every portal update.

A credential is the value of an environment variable named in FIXED_NAMES, or named
`API_KEY` or ending in one of CREDENTIAL_SUFFIXES, at least MIN_LENGTH characters
long. Values come from the process environment, /etc/environment and
$WORKSPACE/.env, for the WORKSPACE either of the first two gives (services source both
files, but log-tee starts before them, and a value may change in them after start),
every value of a name counting, plus the
credentials the portal makes itself (EXTRA_SOURCES). Each occurrence becomes `$NAME`,
so the reader learns where to find it.
"""

import bisect
import codecs
import os
import re

FIXED_NAMES = (
    "OPEN_BUTTON_TOKEN",
    "WEB_PASSWORD",
    "JUPYTER_TOKEN",
    "CONTAINER_API_KEY",
    "CF_TUNNEL_TOKEN",
    "HF_TOKEN",
    "HUGGING_FACE_HUB_TOKEN",
    "CIVITAI_TOKEN",
)
CREDENTIAL_SUFFIXES = ("_TOKEN", "_API_KEY", "_PASSWORD", "_PASS", "_SECRET", "_SECRET_KEY",
                       "_ACCESS_KEY", "_AUTHKEY")
# Names the suffix rule would take that hold no secret.
NOT_CREDENTIALS = frozenset((
    "INSTANCE_TEST_REQUIRE_PASS",  # the instance tests that must pass
))
# Templates set placeholders such as OPEN_BUTTON_TOKEN=1; replacing every "1" would
# destroy the logs.
MIN_LENGTH = 8
ENV_FILE = "/etc/environment"
# Credentials in no environment: (file, replacement, line). The value is the file's
# line with that index, or its last non-empty line for -1. The cookie-key file holds
# the container label, the key and a hash binding it to the credentials (ADR 0077);
# the edge-key file has the same layout (ADR 0078).
EXTRA_SOURCES = (
    ("/run/vast-portal/generated-password", "[generated password]", -1),
    ("/etc/vast-portal/cookie-key", "[sign-in cookie key]", 1),
    ("/etc/vast-portal/edge-key", "[portal key]", 1),
)

_ENV_LINE_RE = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)")


def is_credential_name(name):
    if name in NOT_CREDENTIALS:
        return False
    return name in FIXED_NAMES or name == "API_KEY" or name.endswith(CREDENTIAL_SUFFIXES)


def _bash_words(raw):
    """The words of a line's right-hand side as bash reads them when it sources the
    file, without running anything: quotes joined, backslash escapes undone (inside
    double quotes only before $ ` " and backslash), a backslash before a newline
    removed with it outside single quotes, $'...' decoded, a comment dropped. `$NAME`
    is kept as written (ADR 0052). None when it cannot be read, or when it ends in a
    backslash that continues it on the next line."""
    words, cur, i, n = [], None, 0, len(raw)
    while i < n:
        c = raw[i]
        if c in " \t":
            if cur is not None:
                words.append(cur)
                cur = None
            i += 1
            continue
        if c == "#" and cur is None:
            break
        cur = cur or ""
        if c == "\\":
            if i + 1 == n:
                return None
            if raw[i + 1] != "\n":
                cur += raw[i + 1]
            i += 2
        elif c == "'":
            j = raw.find("'", i + 1)
            if j < 0:
                return None
            cur += raw[i + 1:j]
            i = j + 1
        elif c == "$" and raw[i + 1:i + 2] == "'":
            j, body = i + 2, ""
            while j < n and raw[j] != "'":
                step = 2 if raw[j] == "\\" else 1
                # bash keeps a backslash and newline here; the decoder would drop both.
                body += "\\\\\n" if raw[j:j + 2] == "\\\n" else raw[j:j + step]
                j += step
            if j >= n:
                return None
            try:
                cur += (codecs.escape_decode(body.encode("utf-8"))[0]
                        .decode("utf-8", errors="replace"))
            except ValueError:
                return None
            i = j + 1
        elif c == '"':
            j = i + 1
            while j < n and raw[j] != '"':
                if raw[j] == "\\" and raw[j + 1:j + 2] in ("$", "`", '"', "\\", "\n"):
                    cur += raw[j + 1] if raw[j + 1] != "\n" else ""
                    j += 2
                else:
                    cur += raw[j]
                    j += 1
            if j >= n:
                return None
            i = j + 1
        else:
            cur += c
            i += 1
    if cur is not None:
        words.append(cur)
    return words


def _shell_values(raw):
    """The values a line's right-hand side can stand for: as bash reads it, and with
    only its outer quotes removed. Both are kept; an extra candidate only redacts
    more."""
    raw = raw.strip()
    words = _bash_words(raw)
    if words is None and raw.endswith("\\"):
        words = _bash_words(raw[:-1])  # continued onto a last line that is empty
    found = [words[0]] if words and len(words) == 1 else []
    plain = raw
    if len(plain) >= 2 and plain[0] == plain[-1] and plain[0] in "\"'":
        plain = plain[1:-1]
    if plain not in found:
        found.append(plain)
    return found


# How many following lines a quoted value may run on for (a PEM key is about 30).
_MAX_VALUE_LINES = 200


def _read_env_file(path):
    """(name, value) for every value an assignment in the file can give a name. A quoted
    value may run on over following lines, as bash reads it, newlines included, and so
    may a line ending in a backslash."""
    found = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return found
    i = 0
    while i < len(lines):
        m = _ENV_LINE_RE.match(lines[i])
        i += 1
        if not m:
            continue
        rhs = m.group(2)
        if _bash_words(rhs.lstrip()) is None:
            # An open quote or a closing backslash: join the following lines until
            # the value ends.
            joined, j = rhs, i
            while j < len(lines) and j - i < _MAX_VALUE_LINES:
                joined += "\n" + lines[j]
                j += 1
                if _bash_words(joined.lstrip()) is not None:
                    rhs, i = joined, j
                    break
        found += [(m.group(1), v) for v in _shell_values(rhs)]
    return found


def _read_line(path, index):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().split("\n")
    except OSError:
        return ""
    if index == -1:
        lines = [l.strip() for l in lines if l.strip()]
        return lines[-1] if lines else ""
    return lines[index].strip() if index < len(lines) else ""


# Terminal escapes, read exactly as log-tee reads them when it cleans text for the
# console and the clean log: a control sequence (colour, cursor), a two-character
# escape (cursor save and restore, ...), and any other ESC on its own. One reading,
# left to right, so the redactor sees the same plain text log-tee writes. Programs
# colour parts of a line, so an escape can fall between the characters of a
# credential; once it is stripped, the pieces join again.
_ESC = r"\x1b\[\??[0-9;]*[A-Za-z]|\x1b[^\[]|\x1b"
_ESC_RE = {False: re.compile(_ESC), True: re.compile(_ESC.encode())}
# What may follow a lone ESC at the end of a read and still become one escape with
# it: the rest of a control sequence may arrive in the next read.
_ESC_OPEN_TAIL = {False: re.compile(r"(?:\[\??[0-9;]*)?"), True: re.compile(rb"(?:\[\??[0-9;]*)?")}


class _Plain:
    """A text with its escapes taken out, and the way back: where each run of plain
    characters sits in the text."""

    def __init__(self, esc, raw, end):
        self.raw = raw
        self.escapes = []      # (start, end) of each escape in raw[:end]
        self.runs = []         # (plain start, raw start, length)
        parts, pos, plain_len = [], 0, 0
        for e in esc.finditer(raw, 0, end):
            if e.start() > pos:
                self.runs.append((plain_len, pos, e.start() - pos))
                parts.append(raw[pos:e.start()])
                plain_len += e.start() - pos
            self.escapes.append(e.span())
            pos = e.end()
        if end > pos:
            self.runs.append((plain_len, pos, end - pos))
            parts.append(raw[pos:end])
        self.text = raw[:0].join(parts)
        self._starts = [r[0] for r in self.runs]
        self._esc_starts = [e[0] for e in self.escapes]

    def to_raw(self, i):
        """Where plain character i sits in the raw text."""
        k = bisect.bisect_right(self._starts, i) - 1
        plain_start, raw_start, _ = self.runs[k]
        return raw_start + i - plain_start

    def escapes_between(self, a, b):
        """The escapes inside raw[a:b], joined."""
        k = bisect.bisect_left(self._esc_starts, a)
        out = []
        while k < len(self.escapes) and self.escapes[k][1] <= b:
            out.append(self.raw[self.escapes[k][0]:self.escapes[k][1]])
            k += 1
        return self.raw[:0].join(out)


class _Table:
    """The credentials as one pattern, for str or for bytes. With read_escapes it is
    matched against the text with its escapes taken out, and the escapes a credential
    contained are kept after its replacement so the colours stay right; without, it
    is matched against the text as it stands."""

    def __init__(self, pairs, binary, read_escapes):
        conv = (lambda s: s.encode("utf-8")) if binary else (lambda s: s)
        self.binary = binary
        self.replacement = {}
        for value, repl in pairs:
            self.replacement.setdefault(conv(value), conv(repl))
        self.values = sorted(self.replacement, key=len, reverse=True)
        self.esc = _ESC_RE[binary] if read_escapes else re.compile(b"(?!)" if binary else "(?!)")
        self.read_escapes = read_escapes
        self.pattern = re.compile((b"|" if binary else "|").join(re.escape(v) for v in self.values)) \
            if self.values else None

    def redact(self, buf, final):
        """(redacted text, how much of buf's end is held back for the next read).
        What is held is the longest end of buf that may still become a credential, or
        an unfinished escape; the next read settles it."""
        end = len(buf)
        if not final and self.read_escapes:
            # The last escape as the whole reading sees it: a lone ESC with nothing
            # after it but the start of a control sequence is unfinished.
            last = None
            for last in self.esc.finditer(buf):
                pass
            if (last is not None and last.end() - last.start() == 1
                    and _ESC_OPEN_TAIL[self.binary].fullmatch(buf, last.end())):
                end = last.start()
        plain = _Plain(self.esc, buf, end)
        text = plain.text
        hold_from = len(buf) if final else self.hold_from(plain, end)
        out, pos = [], 0
        for m in self.pattern.finditer(text):
            a = plain.to_raw(m.start())
            if a >= hold_from:
                break
            b = plain.to_raw(m.end() - 1) + 1
            out.append(buf[pos:a])
            out.append(self.replacement[m.group(0)] + plain.escapes_between(a, b))
            pos = b
        hold_from = max(hold_from, pos)
        out.append(buf[pos:hold_from])
        return buf[:0].join(out), len(buf) - hold_from

    def hold_from(self, plain, end):
        """Where the held end of the text starts: the start of the longest end of the
        plain text that is the start of a credential, or the unfinished escape at
        `end`, whichever is earlier."""
        text, hold = plain.text, end
        for v in self.values:
            for k in range(min(len(v) - 1, len(text)), 0, -1):
                if text.endswith(v[:k]):
                    hold = min(hold, plain.to_raw(len(text) - k))
                    break
        return hold


def _stat(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


class Credentials:
    """The current credentials. Re-read when an environment file or an extra source
    changes, so a token added or changed after start is still caught."""

    def __init__(self, environ=None, env_file=ENV_FILE, extra_sources=EXTRA_SOURCES,
                 workspace_env_file=None):
        self._environ = dict(os.environ if environ is None else environ)
        if workspace_env_file is None:
            workspace_env_file = os.path.join(self._environ.get("WORKSPACE") or "/workspace", ".env")
        self._env_files = tuple(f for f in (env_file, workspace_env_file) if f)
        self._env_file = env_file
        self._env_file_stat = False  # not read yet
        self._extra = tuple((src + (-1,))[:3] for src in extra_sources)
        self._stamp = None
        self._tables = {}
        # Every value seen in a file, kept after the file changes: a service started
        # before the change still runs with the old one.
        self._seen = {}
        self._seen_extra = []

    def _follow_workspace(self):
        """Watch the .env of every WORKSPACE /etc/environment names as well: services
        source that file first, so it decides which .env they read, and it may name
        another workspace than the one this process started with."""
        if not self._env_file:
            return
        stat = _stat(self._env_file)
        if stat == self._env_file_stat:
            return
        self._env_file_stat = stat
        for name, value in _read_env_file(self._env_file):
            path = os.path.join(value, ".env")
            if name == "WORKSPACE" and value.startswith("/") and path not in self._env_files:
                self._env_files += (path,)

    def _files_stamp(self):
        self._follow_workspace()
        return tuple(_stat(p) for p in self._env_files + tuple(src[0] for src in self._extra))

    def pairs(self):
        """(value, replacement) for every credential, the fixed names first."""
        # Every value a name has anywhere: a service may run with the file's value while
        # this process still has the one it started with.
        values = self._seen
        sources = [list(self._environ.items())] + [_read_env_file(f) for f in self._env_files]
        for source in sources:
            for name, value in source:
                if value not in values.setdefault(name, []):
                    values[name].append(value)
        names = [n for n in FIXED_NAMES if n in values]
        names += sorted(n for n in values if n not in FIXED_NAMES and is_credential_name(n))
        pairs = [(v, "$" + n) for n in names for v in values[n] if len(v) >= MIN_LENGTH]
        for path, repl, index in self._extra:
            value = _read_line(path, index)
            if len(value) >= MIN_LENGTH and (value, repl) not in self._seen_extra:
                self._seen_extra.append((value, repl))
        pairs += self._seen_extra
        # A program run on a terminal prints a value's newlines as \r\n (or \r), and
        # log-tee turns either back into \n: those spellings are the same credential.
        pairs += [(v.replace("\n", nl), r) for v, r in pairs if "\n" in v for nl in ("\r\n", "\r")]
        return pairs

    def table(self, binary=False):
        stamp = self._files_stamp()
        if stamp != self._stamp:
            pairs = self.pairs()
            # Two readings, in order: the text as it stands (a file read raw, the
            # download), then the text as the console and the clean log show it.
            self._tables = {b: (_Table(pairs, b, False), _Table(pairs, b, True)) for b in (False, True)}
            self._stamp = stamp
        return self._tables[binary]


class StreamRedactor:
    """Redact a stream that arrives in arbitrary pieces.

    However the input is cut, the joined output is the same as redacting the whole
    text at once: the end of a piece that could be the start of a credential (or of
    an escape) is held until the next piece, or flush, decides. Nothing else is held,
    so a line that ends in a newline is passed on whole. The whole text carries no
    credential as it stands, nor once its escapes are stripped as log-tee strips a
    whole text.
    """

    def __init__(self, credentials, binary=False):
        self._credentials = credentials
        self._binary = binary
        empty = b"" if binary else ""
        self._held = [empty, empty]

    def feed(self, data, final=False):
        tables = self._credentials.table(self._binary)
        for stage, table in enumerate(tables):
            buf = self._held[stage] + data
            if table.pattern is None:
                self._held[stage], data = buf[:0], buf
                continue
            data, held = table.redact(buf, final)
            self._held[stage] = buf[len(buf) - held:]
        return data

    def flush(self):
        return self.feed(b"" if self._binary else "", final=True)


def redact(text, credentials=None):
    """Redact a whole text (str or bytes) at once."""
    r = StreamRedactor(credentials or Credentials(), binary=isinstance(text, bytes))
    return r.feed(text, final=True)


def redact_display(text, credentials, complete=True):
    """Redact a line as a terminal shows it. Cursor movement can join, on one line,
    pieces the stream passed separately, so a line built that way is checked whole.
    A line still being written loses the end that could be the start of a value,
    until the rest arrives."""
    return StreamRedactor(credentials).feed(text, final=complete)
