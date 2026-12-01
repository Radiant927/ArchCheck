"""OBS input download and artifact upload with signed links."""
import hashlib
import mimetypes
import shutil
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import quote, urljoin, urlparse

import requests

from . import config, security


class ObsError(RuntimeError):
    pass


def configured() -> bool:
    return bool(config.OBS_BUCKET and config.OBS_ENDPOINT and config.OBS_AK and config.OBS_SK)


def _client():
    try:
        from obs import ObsClient
    except ImportError as exc:  # pragma: no cover - depends on image
        raise ObsError("esdk-obs-python is not installed") from exc
    endpoint = config.OBS_ENDPOINT
    if "://" in endpoint:
        endpoint = endpoint.split("://", 1)[1]
    return ObsClient(access_key_id=config.OBS_AK,
                     secret_access_key=config.OBS_SK,
                     server=endpoint)


def _cache_key(url: str) -> str:
    parsed = urlparse(url)
    raw = f"{parsed.hostname}{parsed.path}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _looks_local(value: str) -> bool:
    if value.startswith("file://"):
        return True
    try:
        return Path(value).is_file()
    except OSError:
        return False


def download_ifc(url: str, dest_dir: Path, session_id: str, store,
                 progress=None) -> Tuple[Path, str, int]:
    """Download an IFC into ``dest_dir`` and return (path, sha256, bytes)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "input.ifc"

    if _looks_local(url):
        security.validate_local_path(url)
        src = Path(url[7:]) if url.startswith("file://") else Path(url)
        if src.resolve() != dest.resolve():
            shutil.copyfile(src, dest)
        sha = _sha256(dest)
        return dest, sha, dest.stat().st_size

    url = security.validate_ifc_url(url)

    key = _cache_key(url)
    cached = store.get_download(session_id, key)
    if cached:
        cached_path = Path(cached.get("path", ""))
        if cached_path.is_file():
            if progress:
                progress("download", {"cached": True, "bytes": cached_path.stat().st_size})
            # Same-session retry: the recorded cache path may already be dest
            # (workdir/models/input.ifc); copying a file onto itself raises
            # SameFileError, so only copy when the paths differ.
            if cached_path.resolve() != dest.resolve():
                shutil.copyfile(cached_path, dest)
            return dest, cached["sha256"], dest.stat().st_size

    current = url
    for _ in range(3):
        current = security.validate_ifc_url(current)
        with requests.get(
            current,
            stream=True,
            allow_redirects=False,
            timeout=(10, config.DOWNLOAD_TIMEOUT_S),
            headers={"User-Agent": "ArchCheck-Agent/1.0"},
        ) as resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location")
                if not location:
                    raise ObsError("redirect without Location")
                current = urljoin(current, location)
                continue
            if resp.status_code != 200:
                raise ObsError(f"download failed: HTTP {resp.status_code}")
            declared = int(resp.headers.get("Content-Length") or 0)
            if declared and declared > config.MAX_IFC_BYTES:
                raise ObsError(
                    f"IFC is {declared / 1048576:.1f} MB, limit is {config.MAX_IFC_MB} MB"
                )
            hasher = hashlib.sha256()
            written = 0
            with dest.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > config.MAX_IFC_BYTES:
                        raise ObsError(f"IFC exceeds {config.MAX_IFC_MB} MB limit")
                    fh.write(chunk)
                    hasher.update(chunk)
            if written == 0:
                raise ObsError("downloaded IFC is empty")
            sha = hasher.hexdigest()
            store.set_download(session_id, key, str(dest), sha)
            if progress:
                progress("download", {"cached": False, "bytes": written})
            return dest, sha, written
    raise ObsError("too many redirects")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _guess_type(key: str) -> str:
    if key.endswith(".wasm"):
        return "application/wasm"
    return mimetypes.guess_type(key)[0] or "application/octet-stream"


def put_file(local: Path, key: str, content_type: Optional[str] = None) -> None:
    client = _client()
    resp = client.putFile(
        config.OBS_BUCKET, key, str(local),
        headers={"Content-Type": content_type or _guess_type(key)},
    )
    if getattr(resp, "status", 200) >= 300:
        raise ObsError(f"OBS upload failed for {key}: {resp.status}")


def put_bytes(data: bytes, key: str, content_type: str) -> None:
    client = _client()
    resp = client.putContent(
        config.OBS_BUCKET, key, data,
        headers={"Content-Type": content_type},
    )
    if getattr(resp, "status", 200) >= 300:
        raise ObsError(f"OBS upload failed for {key}: {resp.status}")


def sign(key: str, expires: Optional[int] = None) -> Optional[str]:
    if not configured():
        return None
    client = _client()
    resp = client.createSignedUrl(
        "GET", config.OBS_BUCKET, key,
        expires=expires or config.OBS_LINK_EXPIRES,
    )
    return getattr(resp, "signedUrl", None)


def viewer_url(ifc_signed_url: Optional[str]) -> Optional[str]:
    if not ifc_signed_url or not config.OBS_STATIC_BASE:
        return None
    return (f"{config.OBS_STATIC_BASE}/{config.OBS_VIEWER_PREFIX}/index.html"
            f"?ifc={quote(ifc_signed_url, safe='')}")


def run_prefix(session_id: str, job_id: str) -> str:
    sid = security.session_dir_name(session_id)
    return f"archcheck/{sid}/{job_id}"


def upload_run(session_id: str, job_id: str, workdir: Path,
               images: Dict[str, object], report_html: str,
               ifc_path: Path, result_json: bytes) -> Dict[str, object]:
    """Upload artifacts and return ``{"links": ..., "keys": ...}``.

    Never raises: a missing OBS configuration degrades to local-only output.
    """
    prefix = run_prefix(session_id, job_id)
    keys: Dict[str, object] = {}
    links: Dict[str, object] = {}
    if not configured():
        return {"links": links, "keys": keys, "enabled": False}

    try:
        report_key = f"{prefix}/report.html"
        put_bytes(report_html.encode("utf-8"), report_key, "text/html; charset=utf-8")
        keys["report"] = report_key

        ifc_key = f"{prefix}/input.ifc"
        put_file(ifc_path, ifc_key, "application/octet-stream")
        keys["ifc"] = ifc_key

        result_key = f"{prefix}/result.json"
        put_bytes(result_json, result_key, "application/json; charset=utf-8")
        keys["result"] = result_key

        plan_keys = []
        for name, img in images.items():
            safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
            key = f"{prefix}/annotated/{safe}.png"
            local = workdir / "artifacts" / f"plan_{safe}.png"
            if local.is_file():
                put_file(local, key, "image/png")
                plan_keys.append(key)
        keys["plans"] = plan_keys

        links["report"] = sign(report_key)
        links["ifc"] = sign(ifc_key)
        links["result"] = sign(result_key)
        links["plans"] = [u for u in (sign(k) for k in plan_keys) if u]
        links["viewer"] = viewer_url(links.get("ifc"))
        return {"links": links, "keys": keys, "enabled": True}
    except Exception as exc:  # pragma: no cover - network dependent
        return {"links": {}, "keys": keys, "enabled": False, "error": str(exc)}


def re_sign(keys: Dict[str, object]) -> Dict[str, object]:
    if not configured() or not keys:
        return {}
    links: Dict[str, object] = {}
    if keys.get("report"):
        links["report"] = sign(keys["report"])
    if keys.get("ifc"):
        links["ifc"] = sign(keys["ifc"])
    if keys.get("result"):
        links["result"] = sign(keys["result"])
    plans = keys.get("plans") or []
    links["plans"] = [u for u in (sign(k) for k in plans) if u]
    links["viewer"] = viewer_url(links.get("ifc"))
    return links


def upload_viewer_dir(local_dir: Path, prefix: Optional[str] = None) -> int:
    """Upload the static 3D viewer tree (deployment helper)."""
    client = _client()
    base = (prefix or config.OBS_VIEWER_PREFIX).strip("/")
    count = 0
    for path in local_dir.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix == ".bak":
            continue
        key = f"{base}/{path.relative_to(local_dir).as_posix()}"
        resp = client.putFile(
            config.OBS_BUCKET, key, str(path),
            headers={"Content-Type": _guess_type(key)},
        )
        if getattr(resp, "status", 200) >= 300:
            raise ObsError(f"OBS upload failed for {key}: {resp.status}")
        count += 1
    return count
