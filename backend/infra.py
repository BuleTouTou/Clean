"""Idempotent initialization of this application's private storage bucket."""
from backend.storage import MinioStorage, get_storage


def main() -> None:
    storage = get_storage()
    if not isinstance(storage, MinioStorage) or storage.bucket != "clean":
        raise RuntimeError("ECS 初始化要求 MinIO bucket 为 clean")
    if not storage.client.bucket_exists(storage.bucket):
        storage.client.make_bucket(storage.bucket)
        print("Created MinIO bucket clean")
    else:
        print("MinIO bucket clean already exists; retained")


if __name__ == "__main__":
    main()
