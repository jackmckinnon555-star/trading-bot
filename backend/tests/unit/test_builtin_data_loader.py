"""P.49 — built-in Alpaca DATA-only key loader.

The loader resolves the bundled paper data key from env vars (dev) or a
gitignored JSON file (frozen build). It must NEVER raise and must return
(None, None) unless BOTH a key and secret are present.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import app.defaults.builtin_data as bd


def test_returns_none_when_nothing_set(monkeypatch, tmp_path):
    monkeypatch.delenv(bd._ENV_KEY, raising=False)
    monkeypatch.delenv(bd._ENV_SECRET, raising=False)
    # Point candidate paths at an empty dir so no stray file is found.
    monkeypatch.setattr(bd, "_candidate_json_paths", lambda: [tmp_path / "none.json"])
    assert bd.builtin_data_credentials() == (None, None)


def test_env_vars_take_priority(monkeypatch, tmp_path):
    monkeypatch.setenv(bd._ENV_KEY, "PKENVKEY")
    monkeypatch.setenv(bd._ENV_SECRET, "envsecret")
    # Even with a JSON file present, env wins.
    f = tmp_path / "builtin_data_key.json"
    f.write_text(json.dumps({"key": "FILEKEY", "secret": "filesecret"}))
    monkeypatch.setattr(bd, "_candidate_json_paths", lambda: [f])
    assert bd.builtin_data_credentials() == ("PKENVKEY", "envsecret")


def test_reads_bundled_json(monkeypatch, tmp_path):
    monkeypatch.delenv(bd._ENV_KEY, raising=False)
    monkeypatch.delenv(bd._ENV_SECRET, raising=False)
    f = tmp_path / "builtin_data_key.json"
    f.write_text(json.dumps({"key": "PKFILE", "secret": "filesecret"}))
    monkeypatch.setattr(bd, "_candidate_json_paths", lambda: [f])
    assert bd.builtin_data_credentials() == ("PKFILE", "filesecret")


def test_blank_json_returns_none(monkeypatch, tmp_path):
    monkeypatch.delenv(bd._ENV_KEY, raising=False)
    monkeypatch.delenv(bd._ENV_SECRET, raising=False)
    f = tmp_path / "builtin_data_key.json"
    f.write_text(json.dumps({"key": "", "secret": ""}))
    monkeypatch.setattr(bd, "_candidate_json_paths", lambda: [f])
    assert bd.builtin_data_credentials() == (None, None)


def test_malformed_json_returns_none(monkeypatch, tmp_path):
    monkeypatch.delenv(bd._ENV_KEY, raising=False)
    monkeypatch.delenv(bd._ENV_SECRET, raising=False)
    f = tmp_path / "builtin_data_key.json"
    f.write_text("{ this is not valid json ")
    monkeypatch.setattr(bd, "_candidate_json_paths", lambda: [f])
    # Must not raise; degrades to (None, None).
    assert bd.builtin_data_credentials() == (None, None)


def test_meipass_path_is_probed(monkeypatch, tmp_path):
    # Simulate a frozen build: _MEIPASS/app/defaults/builtin_data_key.json
    meipass = tmp_path / "mei"
    target = meipass / "app" / "defaults" / bd._JSON_NAME
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"key": "PKMEI", "secret": "meisecret"}))
    monkeypatch.delenv(bd._ENV_KEY, raising=False)
    monkeypatch.delenv(bd._ENV_SECRET, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    paths = bd._candidate_json_paths()
    assert Path(target) in paths
    assert bd.builtin_data_credentials() == ("PKMEI", "meisecret")
