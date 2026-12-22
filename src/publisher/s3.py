from __future__ import annotations

import logging
import secrets
from pathlib import Path, PurePosixPath

import boto3

logger = logging.getLogger(__name__)

# Only veille-techno/* is publicly readable (bucket policy): Alexa fetches the
# MP3 anonymously. Briefings and radio journals share it but never each other's
# cleanup prefix.
PUBLIC_PREFIX = "veille-techno/"
BRIEFING_PREFIX = f"{PUBLIC_PREFIX}briefing-"


def _get_bucket_region(s3_client: object, bucket: str) -> str:
    """Get the actual region of an S3 bucket."""
    try:
        response = s3_client.get_bucket_location(Bucket=bucket)
        location = response.get("LocationConstraint")
        # AWS returns None for us-east-1
        return location or "us-east-1"
    except Exception:
        return s3_client.meta.region_name or "us-east-1"


def upload_to_s3(mp3_path: Path, bucket: str, key: str | None = None) -> str:
    """Upload MP3 to S3 and return the public URL.

    A random suffix is added to the key, so that a URL cannot be derived from the date.
    """
    s3 = boto3.client("s3")
    base = PurePosixPath(key or f"{PUBLIC_PREFIX}{mp3_path.name}")
    s3_key = str(base.with_name(f"{base.stem}-{secrets.token_urlsafe(16)}{base.suffix}"))

    s3.upload_file(
        str(mp3_path),
        bucket,
        s3_key,
        ExtraArgs={"ContentType": "audio/mpeg"},
    )

    region = _get_bucket_region(s3, bucket)
    url = f"https://{bucket}.s3.{region}.amazonaws.com/{s3_key}"
    logger.info("Uploaded %s to %s", mp3_path.name, url)
    return url


def cleanup_s3(bucket: str, prefix: str = BRIEFING_PREFIX, keep_latest: int = 7) -> None:
    """Remove old briefings from S3, keeping the latest N."""
    s3 = boto3.client("s3")
    response = s3.list_objects_v2(Bucket=bucket, Prefix=prefix)
    objects = response.get("Contents", [])

    if len(objects) <= keep_latest:
        return

    sorted_objects = sorted(objects, key=lambda o: o["LastModified"], reverse=True)
    to_delete = sorted_objects[keep_latest:]

    for obj in to_delete:
        s3.delete_object(Bucket=bucket, Key=obj["Key"])
        logger.info("Deleted old S3 object: %s", obj["Key"])
