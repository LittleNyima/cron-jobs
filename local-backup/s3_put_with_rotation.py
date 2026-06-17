import argparse
import re
from datetime import datetime

import boto3
from botocore.config import Config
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

    timestamp = datetime.now().strftime(r"%Y%m%d%H%M%S")
    key_with_timestamp = f"{args.key}.{timestamp}"
    print(f"uploading {args.local_path} to {settings.tencentcloud_s3_bucket}/{key_with_timestamp}")
    s3_client.upload_file(args.local_path, settings.tencentcloud_s3_bucket, key_with_timestamp)
    print("upload successful")

    response = s3_client.list_objects_v2(
        Bucket=settings.tencentcloud_s3_bucket,
        Prefix=f"{args.key}.",
    )
    contents = response.get("Contents", [])
    objects = sorted(
        (o for o in contents if is_rotatable_backup_key(o["Key"], args.key)),
        key=lambda o: o["Key"],
        reverse=True,
    )

    if len(objects) > settings.rotation_max_keep:
        to_delete = objects[settings.rotation_max_keep :]
        print(f"rotation: will delete {len(to_delete)} old backup(s):")
        for o in to_delete:
            print(f" - {o['Key']}")
        s3_client.delete_objects(
            Bucket=settings.tencentcloud_s3_bucket,
            Delete={"Objects": [{"Key": o["Key"]} for o in to_delete]},
        )
        print(f"rotation: deleted {len(to_delete)} old backup(s)")
    else:
        print("rotation: nothing to delete")


if __name__ == "__main__":
    main()
