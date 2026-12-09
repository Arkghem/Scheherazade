from __future__ import annotations

import json
import os
import socket

import pytest

from daqs.paths import (
    LockError,
    RunLock,
    atomic_write_bytes,
    cleanup_temp_files,
    read_json,
    write_json,
)


def test_atomic_write_leaves_no_temp(tmp_path):
    target = tmp_path / "sub" / "file.bin"
    atomic_write_bytes(target, b"hello")
    assert target.read_bytes() == b"hello"
    assert list(tmp_path.rglob("*.tmp.*")) == []


def test_write_json_roundtrip(tmp_path):
    path = tmp_path / "a.json"
    write_json(path, {"b": 1, "a": [2, 3]})
    assert read_json(path) == {"a": [2, 3], "b": 1}


def test_cleanup_temp_files(tmp_path):
    (tmp_path / "x.pfm.tmp.123.abc").write_bytes(b"junk")
    (tmp_path / "keep.pfm").write_bytes(b"ok")
    assert cleanup_temp_files(tmp_path) == 1
    assert not (tmp_path / "x.pfm.tmp.123.abc").exists()
    assert (tmp_path / "keep.pfm").exists()


def test_lock_is_exclusive_and_released(tmp_path):
    path = tmp_path / ".lock"
    first = RunLock(path)
    first.acquire()
    second = RunLock(path)
    with pytest.raises(LockError):
        second.acquire()
    first.release()
    second.acquire()
    second.release()


def test_stale_lock_is_stolen(tmp_path):
    path = tmp_path / ".lock"
    path.write_text(
        json.dumps({"pid": 999_999_999, "host": socket.gethostname()}),
        encoding="utf-8",
    )
    lock = RunLock(path)
    lock.acquire()
    assert lock.held
    lock.release()
    assert not path.exists()


def test_foreign_host_lock_is_respected(tmp_path):
    path = tmp_path / ".lock"
    path.write_text(json.dumps({"pid": os.getpid(), "host": "some-other-box"}))
    with pytest.raises(LockError):
        RunLock(path).acquire()
