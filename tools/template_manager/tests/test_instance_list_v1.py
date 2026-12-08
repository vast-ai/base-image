"""The instance list is v1 and paged (L136).

Vast retired the v0 instance collection with HTTP 410 on 2026-12-07: the reaper died on
every sweep and the QA startup poll never saw an instance running. The v1 list returns
at most 25 rows a page, so a client that reads one page misses the rest without any
error, and a client that returns the pages it managed to read turns a failed page into
"instance destroyed".
"""
import json
import sys
import urllib.error
import urllib.parse

import pytest

import reap_orphans
import test_template as tt


def _orphan(id):
    return {"id": id, "label": "base-image-qa-comfyui", "image_uuid": "ns/comfyui:qa",
            "uptime_mins": 999.0, "actual_status": "running"}


# --- reaper -----------------------------------------------------------------

def test_reaper_reads_every_page_and_reaps_an_orphan_on_page_two(monkeypatch, capsys):
    pages = {None: {"instances": [_orphan(1)], "next_token": "t2"},
             "t2": {"instances": [_orphan(2)], "next_token": None}}
    gets, deletes = [], []

    def fake(method, path, key, body=None):
        if method == "DELETE":
            deletes.append(path)
            return {}
        url = urllib.parse.urlsplit(path)
        assert url.path == "/api/v1/instances/"
        q = dict(urllib.parse.parse_qsl(url.query))
        assert json.loads(q["limit"]) == 25
        gets.append(q.get("after_token"))
        return pages[q.get("after_token")]

    monkeypatch.setenv("VAST_API_KEY", "k")
    monkeypatch.setattr(reap_orphans, "_request", fake)
    monkeypatch.setattr(sys, "argv", ["reap_orphans.py", "--label", "base-image-qa", "--destroy"])
    reap_orphans.main()
    assert gets == [None, "t2"]
    assert deletes == ["/api/v0/instances/1/", "/api/v0/instances/2/"]
    assert "reaped: 2/2" in capsys.readouterr().out


def test_reaper_list_that_never_ends_raises_instead_of_returning_part(monkeypatch):
    monkeypatch.setattr(reap_orphans, "_request",
                        lambda *a, **k: {"instances": [_orphan(1)], "next_token": "again"})
    with pytest.raises(RuntimeError, match="still paging"):
        reap_orphans.list_instances("k")


# --- test_template launcher ---------------------------------------------------

def _paged_api(monkeypatch, page_two):
    def fake(self, method, path, body=None, query=None):
        assert path == tt.INSTANCE_LIST_PATH
        if not query.get("after_token"):
            return {"instances": [{"id": 1}], "next_token": "t2"}
        return page_two()
    monkeypatch.setattr(tt.VastAPI, "_do_request", fake)
    return tt.VastAPI("k")


def test_get_instance_finds_an_instance_on_page_two(monkeypatch):
    api = _paged_api(monkeypatch, lambda: {"instances": [{"id": 42, "ports": {}}],
                                           "next_token": None})
    assert api.get_instance(42, safe=True) == {"id": 42, "ports": {}}


def test_get_instance_failed_page_is_unknown_not_destroyed(monkeypatch):
    """``{}`` tells the caller the instance is gone; a page that failed tells it nothing."""
    def boom():
        raise urllib.error.HTTPError("http://x", 500, "err", None, None)
    api = _paged_api(monkeypatch, boom)
    assert api.get_instance(42, safe=True) is None
