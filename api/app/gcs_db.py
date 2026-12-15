from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import quote

import httpx

logger = logging.getLogger("geez.gcs_db")

_METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
)


def parse_gcs_uri(uri: str) -> Tuple[str, str]:
    """Parse a `gs://bucket/object` URI into `(bucket, object_name)`."""
    clean = uri.strip()
    if not clean.startswith("gs://"):
        raise ValueError(f"Invalid GCS URI (expected gs://...): {uri!r}")
    rest = clean[5:]
    if "/" not in rest:
        raise ValueError(f"GCS URI missing object path: {uri!r}")
    bucket, obj = rest.split("/", 1)
    bucket = bucket.strip()
    obj = obj.lstrip("/")
    if not bucket or not obj:
        raise ValueError(f"Invalid GCS URI (empty bucket or object): {uri!r}")
    return bucket, obj


def build_gcs_media_url(gcs_uri: str) -> str:
    """Build the GCS JSON API media download URL for a `gs://bucket/object` URI."""
    bucket, obj = parse_gcs_uri(gcs_uri)
    return (
        f"https://storage.googleapis.com/storage/v1/b/{quote(bucket, safe='')}"
        f"/o/{quote(obj, safe='')}?alt=media"
    )


async def fetch_metadata_access_token(client: httpx.AsyncClient) -> Optional[str]:
    """Fetch a GCP OAuth access token from the Cloud Run metadata server or `GCS_ACCESS_TOKEN`."""
    env_token = (os.getenv("GCS_ACCESS_TOKEN") or "").strip()
    if env_token:
        return env_token
    try:
        resp = await client.get(
            _METADATA_TOKEN_URL,
            headers={"Metadata-Flavor": "Google"},
            timeout=2.0,
        )
        if resp.status_code == 200:
            return resp.json().get("access_token")
    except Exception:
        return None
    return None


async def ensure_sqlite_db(
    sqlite_path: Path,
    gcs_db_uri: Optional[str],
    *,
    force_refresh: bool = False,
    http_client: Optional[httpx.AsyncClient] = None,
) -> bool:
    """Ensure `sqlite_path` exists locally, downloading atomically from `gcs_db_uri` if needed."""
    if sqlite_path.exists() and not force_refresh:
        return True
    if not gcs_db_uri:
        return sqlite_path.exists()

    media_url = build_gcs_media_url(gcs_db_uri)
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = sqlite_path.with_name(sqlite_path.name + ".tmp")

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0), follow_redirects=True)
    t0 = time.monotonic()
    total_bytes = 0
    try:
        token = await fetch_metadata_access_token(client)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with client.stream("GET", media_url, headers=headers) as resp:
            resp.raise_for_status()
            with tmp_path.open("wb") as out_f:
                async for chunk in resp.aiter_bytes(chunk_size=1024 * 1024):
                    if chunk:
                        out_f.write(chunk)
                        total_bytes += len(chunk)
        tmp_path.replace(sqlite_path)
        elapsed = time.monotonic() - t0
        logger.info(
            "Downloaded %s -> %s (%.2f MB in %.2fs)",
            gcs_db_uri,
            sqlite_path,
            total_bytes / (1024 * 1024),
            elapsed,
        )
        return True
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    finally:
        if owns_client:
            await client.aclose()
