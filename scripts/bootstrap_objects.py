"""Create the configured development MinIO bucket. Reads secrets only from .env."""

from knowledge_docs.configuration import read_env


def main():
    import s3fs

    env = read_env()
    fs = s3fs.S3FileSystem(
        key=env.get("MINIO_ACCESS_KEY"),
        secret=env.get("MINIO_SECRET_KEY"),
        client_kwargs={
            "endpoint_url": env.get("MINIO_ENDPOINT_URL", "http://127.0.0.1:19000"),
            "region_name": "us-east-1",
        },
        config_kwargs={"retries": {"max_attempts": 2}, "connect_timeout": 5, "read_timeout": 15},
    )
    bucket = env.get("KDOCS_ARTIFACT_BUCKET", "knowledge-docs")
    if not fs.exists(bucket):
        fs.mkdir(bucket)
    print("Configured MinIO artifact bucket is ready.")


if __name__ == "__main__":
    main()
