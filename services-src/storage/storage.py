"""storage: the only service that keeps state.

Saves the original upload, the 224x224 model input, and the prediction record
under DATA_DIR, using the layout from the M1 report §5:

    originals/<yyyy>/<mm>/<dd>/<imageId>.<ext>
    processed/<yyyy>/<mm>/<dd>/<imageId>.jpg
    results/<imageId>.json
    index/manifest.jsonl          one line per new result, append-only

In Milestone 2 DATA_DIR is an emptyDir, so data is lost when the pod goes away.
Milestone 3 mounts a PersistentVolumeClaim at the same path; nothing here changes.
Storage runs as a single replica, so this process is the only writer.
"""
import json
import os
import re
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from kv_common import ApiError, create_app

DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
MAX_OBJECT_BYTES = 9 * 1024 * 1024  # Uploads are capped at 8 MB by the gateway; leave headroom.
# How far back a filtered listing (GET /results?source=...) searches: about 1 MB of index.
# The evidence scripts add ~130 test uploads per run, so real uploads stay listed through
# dozens of runs, while one request can never read more than this.
MAX_SCAN_LINES = 10_000
# Bounds that hold even if the index was written by something other than save_result: index
# lines are ~100 bytes, so a longer one is skipped, and one listing reads at most 8 MB.
MAX_INDEX_LINE_BYTES = 4 * 1024
MAX_SCAN_BYTES = 8 * 1024 * 1024
MAX_RESULT_BYTES = 64 * 1024  # A prediction record is ~1-2 KB.
SOURCES = ("user", "test")

IMAGE_ID = re.compile(r"^img_[A-Za-z0-9]{1,40}$")  # Also prevents path traversal via the ID.
VARIANTS = {"original": "originals", "processed": "processed"}
EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png"}
CONTENT_TYPES = {f".{ext}": ctype for ctype, ext in EXTENSIONS.items()}

_index_lock = threading.Lock()
_object_paths: dict[tuple[str, str], Path] = {}


def _check_id(image_id: str) -> None:
    if not IMAGE_ID.match(image_id):
        raise ApiError(400, "BAD_REQUEST", "Invalid imageId")


def _variant_dir(variant: str) -> str:
    if variant not in VARIANTS:
        raise ApiError(400, "BAD_REQUEST", "variant must be 'original' or 'processed'")
    return VARIANTS[variant]


def _atomic_write(path: Path, data: bytes) -> None:
    """Write via a temp file and rename, so a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _find_object(image_id: str, variant: str) -> Path | None:
    cached = _object_paths.get((image_id, variant))
    if cached and cached.exists():
        return cached
    # Not written by this process (e.g. after a restart with a persistent volume): search for it.
    for path in (DATA_DIR / _variant_dir(variant)).glob(f"*/*/*/{image_id}.*"):
        if not path.name.endswith(".tmp"):
            _object_paths[(image_id, variant)] = path
            return path
    return None


def save_object(image_id: str, variant: str, data: bytes, content_type: str) -> Path:
    ext = EXTENSIONS.get(content_type)
    if ext is None:
        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Objects must be image/jpeg or image/png")
    day = datetime.now(timezone.utc).strftime("%Y/%m/%d")
    existing = _find_object(image_id, variant)
    path = existing if existing and existing.suffix == f".{ext}" else \
        DATA_DIR / _variant_dir(variant) / day / f"{image_id}.{ext}"
    _atomic_write(path, data)
    _object_paths[(image_id, variant)] = path
    return path


def save_result(image_id: str, record: dict) -> bool:
    """Save a prediction record; returns True if it is new. Saving an ID again overwrites it."""
    path = DATA_DIR / "results" / f"{image_id}.json"
    is_new = not path.exists()
    _atomic_write(path, json.dumps(record).encode())
    if is_new:
        with _index_lock:
            index = DATA_DIR / "index" / "manifest.jsonl"
            index.parent.mkdir(parents=True, exist_ok=True)
            # Only short, checked values go into the shared index, so every line stays small.
            saved_at = record.get("createdAt")
            source = record.get("source")
            line = {"imageId": image_id,
                    "savedAt": saved_at if isinstance(saved_at, str) and len(saved_at) <= 40 else None,
                    "source": source if source in SOURCES else "user"}
            with index.open("a") as f:
                f.write(json.dumps(line) + "\n")
    return is_new


def load_result(image_id: str) -> dict | None:
    path = DATA_DIR / "results" / f"{image_id}.json"
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return None


def _newest_lines(path: Path, max_lines: int, chunk: int = 64 * 1024,
                  max_line_bytes: int = MAX_INDEX_LINE_BYTES, max_bytes: int = MAX_SCAN_BYTES):
    """Yield up to ``max_lines`` lines of ``path``, last line first, reading backwards in fixed
    chunks. Bounded however the file looks: memory stays near ``chunk + max_line_bytes`` (a
    longer line is skipped without being buffered) and at most ``max_bytes`` are read."""
    with path.open("rb") as f:
        pos = f.seek(0, os.SEEK_END)
        tail = b""         # The partial line at the start of what has been read so far.
        skipping = False   # Inside an over-long line: drop bytes until its start is found.
        produced = read = 0
        while pos > 0 and produced < max_lines and read < max_bytes:
            step = min(chunk, pos)
            pos -= step
            f.seek(pos)
            parts = (f.read(step) + tail).split(b"\n")
            read += step
            if skipping:
                if len(parts) == 1:
                    continue          # Still inside the over-long line (tail stays empty).
                parts.pop()           # Its first bytes; the line is now fully skipped.
                skipping = False
            tail = parts.pop(0)  # May be cut off at the chunk boundary: finish it next round.
            if len(tail) > max_line_bytes:
                tail, skipping = b"", True
            for line in reversed(parts):
                if line and len(line) <= max_line_bytes and produced < max_lines:
                    produced += 1
                    yield line
        if tail and not skipping and pos == 0 and produced < max_lines:
            yield tail


def list_results(limit: int, source: str | None = None) -> list[dict]:
    """The newest ``limit`` results, optionally only those whose ``source`` matches.

    With a source filter the index is searched newest first, so real uploads are found however
    many test uploads came after them, up to the newest MAX_SCAN_LINES uploads. The cap bounds
    the work one public request can cause (the index grows with every upload). A record without
    a source predates the field and counts as "user" (the gateway's default).
    """
    index = DATA_DIR / "index" / "manifest.jsonl"
    if not index.exists():
        return []
    results = []
    for line in _newest_lines(index, MAX_SCAN_LINES if source else limit):
        try:
            entry = json.loads(line)
            image_id = entry["imageId"]
        except (ValueError, KeyError, TypeError):
            continue
        # Index lines written since the source field was added carry it, so test uploads are
        # skipped without opening their record; older lines need the record to tell.
        if source and entry.get("source", source) != source:
            continue
        record = load_result(image_id)
        if record is None or (source and record.get("source", "user") != source):
            continue
        results.append(record)
        if len(results) == limit:
            break
    return results


@asynccontextmanager
async def lifespan(app):
    for sub in ("originals", "processed", "results", "index"):
        (DATA_DIR / sub).mkdir(parents=True, exist_ok=True)
    app.state.ready = True
    yield


app = create_app("storage", lifespan=lifespan, ready=False)


@app.put("/objects/{image_id}/{variant}", status_code=201)
async def put_object(image_id: str, variant: str, request: Request):
    _check_id(image_id)
    _variant_dir(variant)
    data = await request.body()
    if not data:
        raise ApiError(400, "EMPTY_UPLOAD", "Object body is empty")
    if len(data) > MAX_OBJECT_BYTES:
        raise ApiError(413, "PAYLOAD_TOO_LARGE", "Object is too large")
    content_type = request.headers.get("content-type", "").split(";")[0].strip()
    path = await run_in_threadpool(save_object, image_id, variant, data, content_type)
    return {"imageId": image_id, "variant": variant, "bytes": len(data),
            "path": str(path.relative_to(DATA_DIR))}


@app.get("/objects/{image_id}/{variant}")
async def get_object(image_id: str, variant: str):
    _check_id(image_id)
    _variant_dir(variant)
    path = await run_in_threadpool(_find_object, image_id, variant)
    if path is None:
        raise ApiError(404, "NOT_FOUND", f"No {variant} image for {image_id}")
    data = await run_in_threadpool(path.read_bytes)
    return Response(content=data, media_type=CONTENT_TYPES.get(path.suffix, "application/octet-stream"))


@app.put("/results/{image_id}")
async def put_result(image_id: str, request: Request):
    _check_id(image_id)
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_RESULT_BYTES:  # Refuse before reading the body.
        raise ApiError(413, "PAYLOAD_TOO_LARGE", "Result record is too large")
    body = await request.body()
    if len(body) > MAX_RESULT_BYTES:
        raise ApiError(413, "PAYLOAD_TOO_LARGE", "Result record is too large")
    try:
        record = json.loads(body)
    except ValueError:
        raise ApiError(400, "BAD_REQUEST", "Body must be JSON")
    if not isinstance(record, dict):
        raise ApiError(400, "BAD_REQUEST", "Body must be a JSON object")
    record["imageId"] = image_id
    created = await run_in_threadpool(save_result, image_id, record)
    return Response(status_code=201 if created else 200, content=json.dumps(record),
                    media_type="application/json")


@app.get("/results/{image_id}")
async def get_result(image_id: str):
    _check_id(image_id)
    record = await run_in_threadpool(load_result, image_id)
    if record is None:
        raise ApiError(404, "NOT_FOUND", f"No result for {image_id}")
    return record


@app.get("/results")
async def get_results(limit: int = Query(default=20, ge=1, le=100),
                      source: str | None = Query(default=None, pattern="^(user|test)$")):
    return {"results": await run_in_threadpool(list_results, limit, source)}
