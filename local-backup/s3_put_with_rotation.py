import argparse
import hashlib
import re
import sys
from base64 import b64encode
from datetime import datetime
from itertools import batched

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    tencentcloud_s3_bucket: str
    tencentcloud_s3_region: str
    tencentcloud_s3_endpoint: str
    tencentcloud_s3_access_key_id: str
    tencentcloud_s3_secret_access_key: str

    rotation_max_keep: int


class Arguments(BaseModel):
    local_path: str
    key: str


def is_rotatable_backup_key(key: str, prefix: str) -> bool:
    return re.fullmatch(rf"{re.escape(prefix)}\.\d{{14}}", key) is not None


def add_delete_objects_content_md5(params, **_kwargs):
    # COS requires Content-MD5 for the serialized DeleteObjects XML.
    digest = hashlib.md5(params["body"], usedforsecurity=False).digest()
    params["headers"]["Content-MD5"] = b64encode(digest).decode("ascii")


def rotate_backups(s3_client, bucket: str, key: str, max_keep: int):
    pages = s3_client.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=f"{key}."
    )
    keys = sorted(
        (
            obj["Key"]
            for page in pages
            for obj in page.get("Contents", [])
            if is_rotatable_backup_key(obj["Key"], key)
        ),
        reverse=True,
    )
    to_delete = keys[max_keep:]
    if not to_delete:
        print("rotation: nothing to delete")
        return

    print(f"rotation: will delete {len(to_delete)} old backup(s):")
    for old_key in to_delete:
        print(f" - {old_key}")

    deleted = 0
    for batch in batched(to_delete, 1000):
        response = s3_client.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": old_key} for old_key in batch]},
        )
        errors = response.get("Errors", [])
        for error in errors:
            print(
                f"warning: rotation failed to delete {error['Key']}: "
                f"{error.get('Code', 'UnknownError')} {error.get('Message', '')}",
                file=sys.stderr,
            )
        deleted += len(batch) - len(errors)
    print(f"rotation: deleted {deleted} of {len(to_delete)} old backup(s)")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("local_path", help="本地文件路径")
    parser.add_argument("key", help="S3 object key")
    args = Arguments.model_validate(vars(parser.parse_args()))
    print(f"local_path: {args.local_path}, key: {args.key}")

    settings = Settings()

    s3_client = boto3.client(
        "s3",
        region_name=settings.tencentcloud_s3_region,
        endpoint_url=settings.tencentcloud_s3_endpoint,
        aws_access_key_id=settings.tencentcloud_s3_access_key_id,
        aws_secret_access_key=settings.tencentcloud_s3_secret_access_key,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "virtual"},
        ),
    )
    s3_client.meta.events.register(
        "before-call.s3.DeleteObjects", add_delete_objects_content_md5
    )

    timestamp = datetime.now().strftime(r"%Y%m%d%H%M%S")
    key_with_timestamp = f"{args.key}.{timestamp}"
    print(f"uploading {args.local_path} to {settings.tencentcloud_s3_bucket}/{key_with_timestamp}")
    s3_client.upload_file(args.local_path, settings.tencentcloud_s3_bucket, key_with_timestamp)
    print("upload successful")

    try:
        rotate_backups(
            s3_client, settings.tencentcloud_s3_bucket, args.key, settings.rotation_max_keep
        )
    except (BotoCoreError, ClientError) as error:
        print(
            f"warning: rotation failed for {args.key} after successful upload: {error}",
            file=sys.stderr,
        )


if __name__ == "__main__":
    main()
