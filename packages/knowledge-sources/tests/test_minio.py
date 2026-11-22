"""Explicit disposable bucket qualification; never writes existing bucket keys."""

import os
from uuid import uuid4

import pytest


@pytest.mark.integration
def test_actual_minio_versions_updates_deletion_and_restart(tmp_path, postgres_engine):
    if os.getenv("KDOCS_SOURCE_S3_INTEGRATION") != "1":
        pytest.skip("Set KDOCS_SOURCE_S3_INTEGRATION=1 for disposable MinIO bucket tests")
    import boto3
    from botocore.config import Config
    from knowledge_sources import (
        FileArtifactStore,
        S3Connector,
        SourceRegistration,
        SyncClient,
        SyncContext,
        SyncLimits,
    )
    from knowledge_sources.postgres import PostgresSyncStore

    remote = boto3.client(
        "s3",
        endpoint_url=os.getenv("KDOCS_TEST_S3_ENDPOINT", "http://127.0.0.1:19000"),
        aws_access_key_id=os.environ["KDOCS_TEST_S3_KEY"],
        aws_secret_access_key=os.environ["KDOCS_TEST_S3_SECRET"],
        region_name="us-east-1",
        config=Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 1}),
    )
    bucket = "source-sync-test-" + uuid4().hex
    remote.create_bucket(Bucket=bucket)
    try:
        remote.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        registration = SourceRegistration(id="s3", kind="s3", location=bucket, prefix="docs/")
        context = SyncContext(tenant_id="tenant", actor_id="operator")
        store = PostgresSyncStore(postgres_engine)
        store.initialize()
        artifacts = FileArtifactStore(tmp_path / "captured")

        def fresh():
            return SyncClient(
                store=PostgresSyncStore(postgres_engine),
                artifact_store=artifacts,
                connectors={"s3": S3Connector(registration, client=remote)},
            )

        client = fresh()
        client.register(registration, context=context)
        remote.put_object(Bucket=bucket, Key="docs/a.txt", Body=b"first")
        remote.put_object(Bucket=bucket, Key="docs/b.txt", Body=b"second")

        def finish():
            events = []
            for _ in range(20):
                report = fresh().sync_once("s3", context=context, limits=SyncLimits(max_entries=1))
                events.extend(report.events)
                if not report.continuation:
                    return events
            raise AssertionError("scan did not finish")

        added = finish()
        assert len(added) == 2
        assert finish() == []
        remote.put_object(Bucket=bucket, Key="docs/a.txt", Body=b"edited")
        edited = finish()
        assert len(edited) == 1 and edited[0].action == "updated"
        assert artifacts.read(edited[0].artifact, tenant_id="tenant") == b"edited"
        remote.delete_object(Bucket=bucket, Key="docs/a.txt")
        removed = finish()
        assert len(removed) == 1 and removed[0].action == "deleted"
    finally:
        versions = remote.list_object_versions(Bucket=bucket)
        keys = [
            {"Key": item["Key"], "VersionId": item["VersionId"]}
            for item in versions.get("Versions", []) + versions.get("DeleteMarkers", [])
        ]
        if keys:
            remote.delete_objects(Bucket=bucket, Delete={"Objects": keys})
        remote.delete_bucket(Bucket=bucket)
