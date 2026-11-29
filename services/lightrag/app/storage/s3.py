"""Read-only access to the knowledge bucket on Garage (S3 API, path-style)."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from ..core.config import get_settings
from ..core.errors import (
    document_too_large,
    object_not_found,
    storage_access_denied,
    storage_unavailable,
)

_NOT_FOUND_CODES = {"NoSuchKey", "404", "NotFound"}
_DENIED_CODES = {"AccessDenied", "403", "Forbidden", "InvalidAccessKeyId", "SignatureDoesNotMatch"}


@lru_cache(maxsize=1)
def _client() -> Any:
    s = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=s.s3_endpoint,
        region_name=s.s3_region,
        aws_access_key_id=s.s3_access_key_id,
        aws_secret_access_key=s.s3_secret_access_key,
        config=Config(
            s3={"addressing_style": "path"},
            signature_version="s3v4",
            connect_timeout=5,
            read_timeout=30,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )


def get_object(key: str) -> bytes:
    s = get_settings()
    try:
        head = _client().head_object(Bucket=s.s3_bucket, Key=key)
        if int(head.get("ContentLength", 0)) > s.max_document_bytes:
            raise document_too_large(s.max_document_bytes)
        response = _client().get_object(Bucket=s.s3_bucket, Key=key)
        return response["Body"].read()
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in _NOT_FOUND_CODES:
            raise object_not_found(key) from exc
        if code in _DENIED_CODES:
            raise storage_access_denied() from exc
        raise storage_unavailable() from exc
    except (BotoCoreError, OSError) as exc:
        raise storage_unavailable() from exc


def check() -> bool:
    try:
        _client().head_bucket(Bucket=get_settings().s3_bucket)
        return True
    except Exception:  # noqa: BLE001 - health probe only
        return False
