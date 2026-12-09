"""State stores: where committed chunks live.

The rest of the system only needs ``put`` / ``get`` / ``list``.  The local
store is the default; the S3 store is what makes recovery meaningful when a
whole VM is reclaimed (local disk dies with the instance).  Keys are
``f0001/t000_000/s00000.pfm`` and friends.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol

from .paths import atomic_write_bytes


class StateStore(Protocol):
    def put(self, key: str, data: bytes) -> None: ...

    def get(self, key: str) -> bytes | None: ...

    def list(self, prefix: str = "") -> list[str]: ...

    def exists(self, key: str) -> bool: ...

    def put_if_absent(self, key: str, data: bytes) -> bool: ...

    def delete(self, key: str) -> None: ...


class LocalStore:
    """Chunk state on a local (or mounted) filesystem.

    Note: this survives process kills, not machine loss.  Use S3Store when
    the point of the experiment is spot VM reclamation.
    """

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        key = key.replace("\\", "/").lstrip("/")
        path = (self.root / key).resolve()
        root = self.root.resolve()
        if path != root and root not in path.parents:
            raise ValueError(f"state key escapes store root: {key!r}")
        return path

    def put(self, key: str, data: bytes) -> None:
        atomic_write_bytes(self._path(key), data)

    def put_if_absent(self, key: str, data: bytes) -> bool:
        """Atomically create ``key``; False if it already exists.

        Used for task claims: two workers racing for the same chunk can
        both call this and exactly one wins.
        """
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            return False
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        return True

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def get(self, key: str) -> bytes | None:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError:
            return None

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def list(self, prefix: str = "") -> list[str]:
        root = self.root
        keys: list[str] = []
        for dirpath, _dirnames, filenames in os.walk(root / prefix):
            base = Path(dirpath)
            for name in filenames:
                keys.append((base / name).relative_to(root).as_posix())
        keys.sort()
        return keys

    def clear(self) -> None:
        import shutil

        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)


class S3Store:
    """Chunk state in an object store; object PUT is atomic per key."""

    def __init__(
        self,
        bucket: str,
        prefix: str = "",
        endpoint_url: str | None = None,
    ) -> None:
        import boto3  # optional dependency, only needed for this store

        self.bucket = bucket
        self.prefix = prefix.rstrip("/") + "/" if prefix else ""
        self._client = boto3.client(
            "s3", endpoint_url=endpoint_url or os.environ.get("S3_ENDPOINT_URL")
        )

    def _key(self, key: str) -> str:
        return self.prefix + key.lstrip("/")

    def put(self, key: str, data: bytes) -> None:
        self._client.put_object(Bucket=self.bucket, Key=self._key(key), Body=data)

    def put_if_absent(self, key: str, data: bytes) -> bool:
        from botocore.exceptions import ClientError

        try:
            self._client.put_object(
                Bucket=self.bucket,
                Key=self._key(key),
                Body=data,
                IfNoneMatch="*",
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("PreconditionFailed", "412", "ConditionalRequestConflict"):
                return False
            raise
        return True

    def delete(self, key: str) -> None:
        self._client.delete_object(Bucket=self.bucket, Key=self._key(key))

    def get(self, key: str) -> bytes | None:
        from botocore.exceptions import ClientError

        try:
            response = self._client.get_object(Bucket=self.bucket, Key=self._key(key))
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404", "NotFound"):
                return None
            raise
        return response["Body"].read()

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self._client.head_object(Bucket=self.bucket, Key=self._key(key))
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                return False
            raise
        return True

    def list(self, prefix: str = "") -> list[str]:
        paginator = self._client.get_paginator("list_objects_v2")
        keys: list[str] = []
        for page in paginator.paginate(Bucket=self.bucket, Prefix=self._key(prefix)):
            for item in page.get("Contents", []):
                keys.append(item["Key"][len(self.prefix) :])
        keys.sort()
        return keys

    def clear(self) -> None:
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=self.prefix):
            batch = [{"Key": item["Key"]} for item in page.get("Contents", [])]
            if batch:
                self._client.delete_objects(
                    Bucket=self.bucket, Delete={"Objects": batch}
                )


def make_store(spec) -> StateStore:
    if spec.state_kind == "s3":
        assert spec.s3_bucket is not None
        return S3Store(spec.s3_bucket, spec.s3_prefix or "")
    return LocalStore(spec.state_root_path())
