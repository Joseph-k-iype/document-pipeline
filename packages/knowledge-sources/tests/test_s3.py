from datetime import UTC, datetime
from io import BytesIO

import pytest
from knowledge_sources import S3Connector, SourceRegistration
from knowledge_sources.connectors import SourceChanged, SourceUnavailable


class S3Error(Exception):
    def __init__(self, status):
        self.response = {"ResponseMetadata": {"HTTPStatusCode": status}}


class Bucket:
    def __init__(self):
        self.data = b"source"
        self.modified = datetime(2026, 1, 1, microsecond=123000, tzinfo=UTC)
        self.status = 200
        self.requests = []

    def list_objects_v2(self, **kwargs):
        return {
            "Contents": [
                {
                    "Key": "docs/a.txt",
                    "ETag": '"multipart-2"',
                    "LastModified": self.modified,
                    "Size": len(self.data),
                }
            ],
            "IsTruncated": False,
        }

    def head_object(self, **kwargs):
        if self.status != 200:
            raise S3Error(self.status)
        return {
            "ETag": '"multipart-2"',
            "VersionId": "version-1",
            "ContentLength": len(self.data),
            "LastModified": self.modified.replace(microsecond=0),
        }

    def get_object(self, **kwargs):
        self.requests.append(kwargs)
        return {"ETag": '"multipart-2"', "VersionId": "version-1", "Body": BytesIO(self.data)}


def connector():
    bucket = Bucket()
    return S3Connector(
        SourceRegistration(id="s3", kind="s3", location="bucket", prefix="docs/"), client=bucket
    ), bucket


def test_pinned_version_conditional_read_and_raw_byte_capture():
    adapter, bucket = connector()
    entry = adapter.list_page(None, limit=10).entries[0]
    assert b"".join(adapter.capture(entry)) == bucket.data
    assert bucket.requests[0]["VersionId"] == "version-1"
    assert bucket.requests[0]["IfMatch"] == '"multipart-2"'


def test_changed_listing_rejects_capture():
    adapter, bucket = connector()
    entry = adapter.list_page(None, limit=10).entries[0]
    bucket.data += b"edit"
    with pytest.raises(SourceChanged):
        b"".join(adapter.capture(entry))


def test_forbidden_is_not_missing_and_prefix_is_enforced():
    adapter, bucket = connector()
    bucket.status = 403
    with pytest.raises(SourceUnavailable):
        adapter.exists("docs/a.txt")
    bucket.status = 404
    assert adapter.exists("docs/a.txt") is False
    with pytest.raises(ValueError):
        adapter.exists("other/a.txt")


def test_new_s3_version_with_identical_listing_and_bytes_is_an_update(monkeypatch):
    from knowledge_sources import SyncClient, SyncContext

    adapter, bucket = connector()
    version = ["version-1"]
    head, get = bucket.head_object, bucket.get_object
    monkeypatch.setattr(bucket, "head_object", lambda **kw: {**head(**kw), "VersionId": version[0]})
    monkeypatch.setattr(bucket, "get_object", lambda **kw: {**get(**kw), "VersionId": version[0]})
    sources = SyncClient(connectors={"s3": adapter})
    context = SyncContext(tenant_id="tenant", actor_id="operator")
    sources.register(adapter.registration, context=context)
    first = sources.sync_once("s3", context=context).events[0]
    version[0] = "version-2"
    changed = sources.sync_once("s3", context=context).events
    assert len(changed) == 1 and not changed[0].content_changed
    assert changed[0].document_id == first.document_id
    assert changed[0].upstream_revision == "version-2"
