"""gateway: the only public entrypoint. Validates uploads and runs the pipeline.

POST /api/v1/images  ->  preprocess -> inference -> storage  ->  prediction
Downstream services are reached by Service DNS name, with the per-hop
timeouts and retry rules from the M1 report, Table 3.
"""
import base64
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from kv_common import REQUEST_ID_HEADER, ApiError, create_app, request_id

PREPROCESS_URL = os.getenv("PREPROCESS_URL", "http://preprocess-svc:8081")
INFERENCE_URL = os.getenv("INFERENCE_URL", "http://inference-svc:8082")
STORAGE_URL = os.getenv("STORAGE_URL", "http://storage-svc:8083")

# The React UI (gateway/ui/), compiled by the Dockerfile's Node stage into static/.
UI_DIR = Path(os.getenv("UI_DIR", str(Path(__file__).parent / "static")))

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MULTIPART_OVERHEAD = 64 * 1024
TOP_K = 3
# Connecting inside the cluster takes milliseconds. A Service with no ready endpoints may drop the
# connection attempt instead of refusing it, so cap the connect phase to fail fast with a 503.
CONNECT_TIMEOUT = 2.0

# httpx logs every outbound request at INFO; the request-ID middleware already logs each hop.
logging.getLogger("httpx").setLevel(logging.WARNING)

# (timeout seconds, retry once on a failed connection?) -- M1 report Table 3.
PREPROCESS_HOP = (5.0, True)
INFERENCE_HOP = (15.0, False)  # Never retry: re-sending to a slow tier makes it slower.
STORAGE_HOP = (5.0, True)

MAGIC = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}


def sniff_content_type(data: bytes) -> str | None:
    """Trust the file's first bytes, not its name or the client's Content-Type."""
    for magic, ctype in MAGIC.items():
        if data.startswith(magic):
            return ctype
    return None


def new_image_id() -> str:
    """Time-ordered ID: 12 hex digits of epoch milliseconds plus 8 random hex digits."""
    return f"img_{int(time.time() * 1000):012X}{secrets.token_hex(4).upper()}"


@asynccontextmanager
async def lifespan(app):
    # No keep-alive: kube-proxy balances per *connection*, so a pooled connection would pin every
    # request to one replica. A fresh connection per call lets the Service spread the load.
    app.state.client = httpx.AsyncClient(limits=httpx.Limits(max_keepalive_connections=0))
    yield
    await app.state.client.aclose()


# Obviously oversized uploads are refused from Content-Length alone, before the body is read.
app = create_app("gateway", lifespan=lifespan,
                 body_limits={"/api/v1/images": MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD})


async def call(request: Request, service: str, hop: tuple[float, bool], method: str, url: str,
               **kwargs) -> httpx.Response:
    """Call a downstream service, mapping network failures to 503/504 and errors to 502."""
    timeout, retry = hop
    headers = {REQUEST_ID_HEADER: request_id(request), **kwargs.pop("headers", {})}
    client: httpx.AsyncClient = request.app.state.client
    for attempt in (1, 2):
        try:
            response = await client.request(method, url, headers=headers, **kwargs,
                                            timeout=httpx.Timeout(timeout, connect=CONNECT_TIMEOUT))
        except (httpx.ConnectError, httpx.ConnectTimeout):
            # No ready endpoints behind the Service (e.g. scaled to 0) or pod just went away.
            if retry and attempt == 1:
                continue
            raise ApiError(503, "UPSTREAM_UNAVAILABLE", f"{service} is unavailable")
        except httpx.TimeoutException:
            raise ApiError(504, "UPSTREAM_TIMEOUT", f"{service} did not respond within {timeout:g} s")
        except httpx.HTTPError:
            raise ApiError(502, "UPSTREAM_FAILED", f"{service} connection failed")
        if response.status_code == 503:
            raise ApiError(503, "UPSTREAM_UNAVAILABLE", f"{service} is unavailable")
        return response
    raise AssertionError("unreachable")


def upstream_failed(service: str, response: httpx.Response) -> ApiError:
    return ApiError(502, "UPSTREAM_FAILED", f"{service} returned {response.status_code}")


@app.post("/api/v1/images")
async def upload_image(request: Request, file: UploadFile | None = File(default=None),
                       source: str = Form(default="user", pattern="^(user|test)$")):
    """``source=test`` marks uploads made by the test scripts, so the UI can leave them out."""
    started = time.perf_counter()

    # 1. Validate.
    if file is None:
        raise ApiError(400, "EMPTY_UPLOAD", "Missing multipart field 'file'")
    original = await file.read(MAX_UPLOAD_BYTES + 1)
    if not original:
        raise ApiError(400, "EMPTY_UPLOAD", "Uploaded file is empty")
    if len(original) > MAX_UPLOAD_BYTES:
        raise ApiError(413, "PAYLOAD_TOO_LARGE", "Upload exceeds 8 MB")
    content_type = sniff_content_type(original)
    if content_type is None:
        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Only JPEG and PNG images are accepted")

    timings = {}

    # 2. Preprocess.
    t = time.perf_counter()
    r = await call(request, "preprocess", PREPROCESS_HOP, "POST", f"{PREPROCESS_URL}/preprocess",
                   content=original, headers={"Content-Type": content_type})
    if r.status_code == 415:
        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Not a valid JPEG or PNG image")
    if r.status_code != 200:
        raise upstream_failed("preprocess", r)
    processed = r.json()
    timings["preprocessMs"] = round((time.perf_counter() - t) * 1000)

    # 3. Infer.
    t = time.perf_counter()
    r = await call(request, "inference", INFERENCE_HOP, "POST", f"{INFERENCE_URL}/predict",
                   json={"data": processed["data"], "topK": TOP_K})
    if r.status_code != 200:
        raise upstream_failed("inference", r)
    prediction = r.json()
    timings["inferenceMs"] = round((time.perf_counter() - t) * 1000)

    # 4. Store the original, the processed image, and the prediction record.
    image_id = new_image_id()
    t = time.perf_counter()
    for variant, body, ctype in (
        ("original", original, content_type),
        ("processed", base64.b64decode(processed["data"]), "image/jpeg"),
    ):
        r = await call(request, "storage", STORAGE_HOP, "PUT",
                       f"{STORAGE_URL}/objects/{image_id}/{variant}",
                       content=body, headers={"Content-Type": ctype})
        if r.status_code not in (200, 201):
            raise upstream_failed("storage", r)

    timings["storageMs"] = round((time.perf_counter() - t) * 1000)
    timings["totalMs"] = round((time.perf_counter() - started) * 1000)
    record = {
        "imageId": image_id,
        "label": prediction["label"],
        "confidence": prediction["confidence"],
        "topK": prediction["topK"],
        "modelVersion": prediction["modelVersion"],
        "mock": prediction["mock"],
        "filename": file.filename,
        "source": source,
        "originalSize": {"width": processed["originalWidth"], "height": processed["originalHeight"]},
        "servedBy": {"inferencePod": prediction.get("podName"),
                     "inferenceNode": prediction.get("nodeName")},
        "timings": timings,
        "createdAt": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "requestId": request_id(request),
    }
    r = await call(request, "storage", STORAGE_HOP, "PUT", f"{STORAGE_URL}/results/{image_id}",
                   json=record)
    if r.status_code not in (200, 201):
        raise upstream_failed("storage", r)
    return record


async def _from_storage(request: Request, path: str) -> httpx.Response:
    r = await call(request, "storage", STORAGE_HOP, "GET", f"{STORAGE_URL}{path}")
    if r.status_code in (400, 404):
        body = r.json().get("error", {})
        raise ApiError(r.status_code, body.get("code", "NOT_FOUND"), body.get("message", "Not found"))
    if r.status_code != 200:
        raise upstream_failed("storage", r)
    return r


@app.get("/api/v1/results/{image_id}")
async def get_result(image_id: str, request: Request):
    return (await _from_storage(request, f"/results/{image_id}")).json()


@app.get("/api/v1/results")
async def list_results(request: Request, limit: int = Query(default=20, ge=1, le=100),
                       source: str | None = Query(default=None, pattern="^(user|test)$")):
    """Newest results first. ``source=user`` leaves out the test scripts' uploads; storage
    searches its whole index, so real uploads stay listed however many tests came after them."""
    query = f"limit={limit}" + (f"&source={source}" if source else "")
    return (await _from_storage(request, f"/results?{query}")).json()


def download_name(label: str, image_id: str, variant: str, content_type: str) -> str:
    """e.g. golden-retriever-4db7ac-original.jpg or golden-retriever-4db7ac-model-input-224px.jpg.

    Named after the prediction; the end of the image ID keeps two photos with the same label apart.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "image"
    ext = {"image/jpeg": "jpg", "image/png": "png"}.get(content_type, "bin")
    kind = "original" if variant == "original" else "model-input-224px"
    return f"{slug}-{image_id[-6:].lower()}-{kind}.{ext}"


@app.get("/api/v1/images/{image_id}")
async def get_image(image_id: str, request: Request,
                    variant: str = Query(default="original", pattern="^(original|processed)$"),
                    download: bool = Query(default=False)):
    """``variant=processed`` is the 224x224 image the model saw. ``download=1`` makes the browser
    save it as a file named after the predicted label."""
    r = await _from_storage(request, f"/objects/{image_id}/{variant}")
    content_type = r.headers.get("content-type", "application/octet-stream")
    headers = {}
    if download:
        try:
            label = (await _from_storage(request, f"/results/{image_id}")).json().get("label", "")
        except ApiError:
            label = ""  # The image exists but its record does not; still offer the file.
        headers["Content-Disposition"] = \
            f'attachment; filename="{download_name(label, image_id, variant, content_type)}"'
    return Response(content=r.content, media_type=content_type, headers=headers)


# The upload page is served by the gateway, so the UI and the API share one origin and one Service.
class ImmutableAssets(StaticFiles):
    """Vite puts a content hash in every asset filename, so a given URL never changes."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


app.mount("/assets", ImmutableAssets(directory=UI_DIR / "assets", check_dir=False), name="assets")


@app.get("/", include_in_schema=False)
async def ui():
    index = UI_DIR / "index.html"
    if not index.is_file():
        raise ApiError(404, "NOT_FOUND", "The UI is not built into this image; the API is still available")
    # Always revalidate the page: after a redeploy it must point at the new hashed asset files.
    return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-cache"})
