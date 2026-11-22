"""Explicit local and S3 adapters. No network clients are created at import."""

from __future__ import annotations

import json
import mimetypes
import os
import stat
from contextlib import contextmanager
from datetime import datetime
from pathlib import PurePosixPath

from .contracts import ListingPage, SourceEntry, fingerprint


class SourceUnavailable(RuntimeError):
    pass


class SourceChanged(SourceUnavailable):
    pass


def _parts(key):
    if not key:
        return ()
    parts = PurePosixPath(key).parts
    if any(p in ("..", "/", ".") for p in parts) or key.startswith("/"):
        raise ValueError("Source key leaves registered root")
    return parts


class FilesystemConnector:
    revision = "filesystem-v1"
    capabilities = {"version_pinning": False, "end_user_acl_sync": False, "snapshot_listing": False}

    def __init__(self, registration):
        self.registration = registration

    @contextmanager
    def _open(self, key="", *, directory=False):
        # Open every path component relative to a retained directory descriptor.
        # Resolving then opening an absolute path would permit symlink-swap races.
        flags = os.O_RDONLY | os.O_NOFOLLOW
        parent = os.open("/", flags | os.O_DIRECTORY)
        descriptors = [parent]
        try:
            try:
                for part in PurePosixPath(self.registration.location).parts[1:]:
                    parent = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
                    descriptors.append(parent)
            except FileNotFoundError:
                raise SourceUnavailable("Registered source root is unavailable") from None
            parts = _parts(key)
            for i, part in enumerate(parts):
                is_directory = directory or i < len(parts) - 1
                parent = os.open(
                    part,
                    flags | (os.O_DIRECTORY if is_directory else os.O_NONBLOCK),
                    dir_fd=parent,
                )
                descriptors.append(parent)
            yield parent
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)

    def list_page(self, cursor, *, limit, directory=""):
        offset = int(cursor or 0)
        entries: list[SourceEntry] = []
        directories: list[str] = []
        consumed = 0
        with self._open(directory, directory=True) as descriptor, os.scandir(descriptor) as items:
            for index, item in enumerate(items):
                if index < offset:
                    continue
                if consumed == limit:
                    return ListingPage(
                        entries=tuple(entries),
                        directories=tuple(directories),
                        cursor=str(offset + consumed),
                        complete=False,
                    )
                consumed += 1
                key = "/".join(filter(None, (directory, item.name)))
                info = item.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    directories.append(key)
                elif stat.S_ISREG(info.st_mode):
                    entries.append(self._entry(key, info))
        return ListingPage(entries=tuple(entries), directories=tuple(directories))

    @staticmethod
    def _entry(key, info):
        return SourceEntry(
            key=key,
            revision=fingerprint(
                [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
            ),
            size_bytes=info.st_size,
            media_type=mimetypes.guess_type(key)[0],
        )

    def capture(self, entry):
        with self._open(entry.key) as descriptor:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or self._entry(entry.key, before).revision != entry.revision
            ):
                raise SourceChanged("Source changed before capture")
            while chunk := os.read(descriptor, 64 * 1024):
                yield chunk
            if self._entry(entry.key, os.fstat(descriptor)).revision != entry.revision:
                raise SourceChanged("Source changed during capture")

    def exists(self, key):
        try:
            with self._open(key):
                return True
        except FileNotFoundError:
            return False
        # A symlink, changed directory, denied read or root failure is uncertainty.


class S3Connector:
    revision = "s3-v1"
    capabilities = {"version_pinning": True, "end_user_acl_sync": False, "snapshot_listing": False}

    def __init__(self, registration, *, client):
        self.registration, self.client = registration, client

    def _key(self, key):
        if not key.startswith(self.registration.prefix):
            raise ValueError("Object key leaves registered prefix")
        return key

    def list_page(self, cursor, *, limit, directory=""):
        request = {
            "Bucket": self.registration.location,
            "Prefix": self.registration.prefix,
            "MaxKeys": limit,
        }
        if cursor:
            request["ContinuationToken"] = cursor
        response = self.client.list_objects_v2(**request)
        entries = tuple(
            SourceEntry(
                key=self._key(item["Key"]),
                revision=json.dumps(
                    [item.get("ETag"), str(item.get("LastModified")), item["Size"]]
                ),
                size_bytes=item["Size"],
                media_type=mimetypes.guess_type(item["Key"])[0],
            )
            for item in response.get("Contents", ())
        )
        token = response.get("NextContinuationToken")
        if response.get("IsTruncated") and not token:
            raise SourceUnavailable("Truncated listing without continuation")
        return ListingPage(
            entries=entries, cursor=token, complete=not response.get("IsTruncated", False)
        )

    def prepare_capture(self, entry):
        key = self._key(entry.key)
        bucket = self.registration.location
        head = self.client.head_object(Bucket=bucket, Key=key)
        expected_etag, modified, size = json.loads(entry.revision)
        # HTTP Last-Modified rounds to seconds, whereas listings may retain
        # milliseconds. ETag/size plus pinned/conditional GET protect the body.
        listed_time = datetime.fromisoformat(modified).replace(microsecond=0)
        actual_time = head["LastModified"].replace(microsecond=0)
        if (head.get("ETag"), actual_time, head["ContentLength"]) != (
            expected_etag,
            listed_time,
            size,
        ):
            raise SourceChanged("Object changed after listing")
        return entry.model_copy(update={"version_id": head.get("VersionId")})

    def capture(self, entry):
        entry = self.prepare_capture(entry) if entry.version_id is None else entry
        key = self._key(entry.key)
        bucket = self.registration.location
        expected_etag, _, size = json.loads(entry.revision)
        request = {"Bucket": bucket, "Key": key, "IfMatch": expected_etag}
        if entry.version_id and entry.version_id != "null":
            request["VersionId"] = entry.version_id
        response = self.client.get_object(**request)
        body = response["Body"]
        try:
            if response.get("ETag") != expected_etag:
                raise SourceChanged("Conditional object capture mismatch")
            if "VersionId" in request and response.get("VersionId") != request["VersionId"]:
                raise SourceChanged("Object version capture mismatch")
            count = 0
            while chunk := body.read(64 * 1024):
                count += len(chunk)
                yield chunk
            if count != size:
                raise SourceChanged("Object capture length mismatch")
        finally:
            body.close()

    def exists(self, key):
        key = self._key(key)
        try:
            self.client.head_object(Bucket=self.registration.location, Key=key)
            return True
        except Exception as error:
            response = getattr(error, "response", {})
            if response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 404:
                return False
            raise SourceUnavailable("Object absence could not be established") from None
