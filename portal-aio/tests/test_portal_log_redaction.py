"""ADR 0074: the portal's log stream (live and replayed) and download carry no
credential, whoever wrote the file."""

import asyncio
import io
import zipfile

import pytest

# The fixture stubs httpx and friends in sys.modules for the rest of the session, so
# this file must sort after test_cloudflared_contract.py, as the wiring test does.
from test_provision_route_wiring import portal_app  # noqa: F401  (shared fixture)

TOKEN = "obt-0123456789abcdef"


class _AsyncFile:
    """aiofiles is stubbed out by the shared fixture; the tail only needs open/seek/read."""

    def __init__(self, path, mode):
        self._f = open(path, mode)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self._f.close()

    async def seek(self, pos):
        self._f.seek(pos)

    async def read(self):
        return self._f.read()


@pytest.fixture
def portal(portal_app, monkeypatch, tmp_path):
    import redact
    env_file = tmp_path / "environment"
    env_file.write_text("")
    monkeypatch.setattr(portal_app, "_log_credentials",
                        redact.Credentials(environ={"OPEN_BUTTON_TOKEN": TOKEN},
                                           env_file=str(env_file), extra_sources=()))
    for state in ("file_positions", "file_mtimes", "file_inodes", "_file_term_state",
                  "_file_redactors", "_file_block_sizes", "file_specific_buffers"):
        monkeypatch.setattr(portal_app, state, {})
    monkeypatch.setattr(portal_app, "aiofiles", type("aiofiles", (), {"open": staticmethod(_AsyncFile)}))
    monkeypatch.setattr(portal_app, "chronological_log_buffer",
                        type(portal_app.chronological_log_buffer)(maxlen=100))
    return portal_app


def test_the_replay_and_the_live_stream_are_redacted(portal, tmp_path, monkeypatch):
    sent = []

    async def record(message, msg_type="append", filename=""):
        sent.append(message)
    monkeypatch.setattr(portal, "broadcast_message", record)
    log = tmp_path / "app.log"
    # The token is cut across two reads.
    log.write_text(f"open http://x/?token={TOKEN[:9]}")
    asyncio.run(portal.tail_log_file(str(log)))
    with open(log, "a") as f:
        f.write(f"{TOKEN[9:]} now\nbye {TOKEN}\n")
    asyncio.run(portal.tail_log_file(str(log)))
    live = "\n".join(sent)
    replay = "\n".join(portal.chronological_log_buffer)
    assert "$OPEN_BUTTON_TOKEN now" in live and "bye $OPEN_BUTTON_TOKEN" in replay
    for text in (live, replay):
        assert TOKEN[:8] not in text


def test_a_value_joined_by_cursor_up_is_redacted(portal, tmp_path, monkeypatch):
    # The terminal handling puts text written after a cursor-up on the line above, so
    # two pieces that each passed the stream join into the token on one shown line.
    sent = []

    async def record(message, msg_type="append", filename=""):
        sent.append(message)

    async def record_block(client, message):
        sent.append(message)
    monkeypatch.setattr(portal, "broadcast_message", record)
    monkeypatch.setattr(portal, "send_to_client", record_block)
    monkeypatch.setattr(portal, "websocket_clients", {object()})
    log = tmp_path / "app.log"
    log.write_text(f"{TOKEN[:9]}\n\x1b[A{TOKEN[9:]}\n")
    asyncio.run(portal.tail_log_file(str(log)))
    with open(log, "a") as f:
        f.write("done\n")
    asyncio.run(portal.tail_log_file(str(log)))
    replay = list(portal.chronological_log_buffer)
    replay += [l for b in portal.file_specific_buffers.values() for l in b]
    for text in ("\n".join(sent), "\n".join(replay)):
        assert TOKEN[:9] + TOKEN[9:12] not in text, text


@pytest.mark.parametrize("ctrl", ["\x07", "\x0e", "\x0f", "\x00", "\x7f"])
def test_a_value_joined_by_the_renderer_is_redacted(portal, tmp_path, monkeypatch, ctrl):
    # The HTML renderer drops control characters, which would join a value that a
    # control character split in the file.
    sent = []

    async def record(message, msg_type="append", filename=""):
        sent.append(portal.ansi_to_html(message))
    monkeypatch.setattr(portal, "broadcast_message", record)
    log = tmp_path / "app.log"
    log.write_text(f"key {TOKEN[:9]}{ctrl}{TOKEN[9:]}\n")
    asyncio.run(portal.tail_log_file(str(log)))
    replay = [portal.ansi_to_html(t) for t in portal.chronological_log_buffer]
    for text in ("\n".join(sent), "\n".join(replay)):
        assert TOKEN[:12] not in text and "$OPEN_BUTTON_TOKEN" in text, text


def test_a_line_still_being_written_holds_back_a_value_start(portal, tmp_path, monkeypatch):
    # The first preview of an unfinished line goes out as an append; it must still
    # hold back what could be the start of a value until the line is finished.
    sent = []

    async def record(message, msg_type="append", filename=""):
        sent.append(message)
    monkeypatch.setattr(portal, "broadcast_message", record)
    log = tmp_path / "app.log"
    log.write_text(f"key {TOKEN[:12]}\x07")
    asyncio.run(portal.tail_log_file(str(log)))
    with open(log, "a") as f:
        f.write(f"{TOKEN[12:]}\n")
    asyncio.run(portal.tail_log_file(str(log)))
    for text in ("\n".join(sent), "\n".join(portal.chronological_log_buffer)):
        assert TOKEN[:8] not in text, text
    assert "key $OPEN_BUTTON_TOKEN" in "\n".join(sent)


def test_a_rotation_check_keeps_a_held_value(portal, tmp_path, monkeypatch):
    # The monitor checks for rotation every 30 seconds, rotating or not; a value cut
    # across that check must still be caught when its end arrives.
    sent = []

    async def record(message, msg_type="append", filename=""):
        sent.append(message)
    monkeypatch.setattr(portal, "broadcast_message", record)
    log = tmp_path / "app.log"
    log.write_text(f"key {TOKEN[:9]}")
    asyncio.run(portal.tail_log_file(str(log)))
    portal._rotate_log_file(str(log))
    with open(log, "a") as f:
        f.write(f"{TOKEN[9:]}\n")
    asyncio.run(portal.tail_log_file(str(log)))
    assert TOKEN[9:] not in "\n".join(sent) and "key $OPEN_BUTTON_TOKEN" in "\n".join(sent)


def test_the_download_is_redacted(portal, tmp_path):
    log = tmp_path / "caddy.log"
    log.write_bytes(b"\x00binary\xff " + f"Bearer {TOKEN}\n".encode() * 3)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        portal._zip_redacted(z, str(log), "log/caddy.log")
    data = zipfile.ZipFile(buf).read("log/caddy.log")
    assert TOKEN.encode() not in data
    assert data == b"\x00binary\xff " + b"Bearer $OPEN_BUTTON_TOKEN\n" * 3


def test_text_the_redactor_fails_on_is_withheld(portal, tmp_path, monkeypatch):
    def broken(self, data, final=False):
        raise RuntimeError
    monkeypatch.setattr(portal.redact.StreamRedactor, "feed", broken)
    assert portal._redacted("svc.log", f"token {TOKEN}\n") == portal._WITHHELD
    log = tmp_path / "svc.log"
    log.write_bytes(f"token {TOKEN}\n".encode())
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        portal._zip_redacted(z, str(log), "log/svc.log")
    data = zipfile.ZipFile(buf).read("log/svc.log")
    assert TOKEN.encode() not in data and b"withheld" in data
