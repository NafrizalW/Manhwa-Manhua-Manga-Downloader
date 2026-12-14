import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .downloader import BASE_DIR, DEFAULT_DOWNLOAD_DIR, fetch_image_bytes
from .extractor import classify_image, extract_series_chapters, scan_chapter
from .queue_manager import queue_manager
from .security import (
    ALLOWED_ORIGIN_RE,
    MAX_API_BODY_BYTES,
    MAX_IMAGES_PER_CHAPTER,
    MAX_JOBS_PER_BATCH,
    SecurityError,
    ensure_path_within,
    rate_limiter,
    verify_request_security,
)

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "X-Permitted-Cross-Domain-Policies": "none",
    "Content-Security-Policy": (
        "default-src 'self'; "
        "img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'none'"
    ),
}


class SecurityShieldMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Any) -> Response:
        # 1. DNS Rebinding & Cross-Site Origin/CSRF Protection
        block_reason = verify_request_security(
            host_header=request.headers.get("host", ""),
            origin_header=request.headers.get("origin"),
            sec_fetch_site=request.headers.get("sec-fetch-site"),
            method=request.method,
            path=request.url.path,
        )
        if block_reason:
            return JSONResponse({"ok": False, "error": block_reason}, status_code=403, headers=SECURITY_HEADERS)

        # 2. Request Payload Size Cap (prevents memory exhaustion DoS)
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_API_BODY_BYTES:
            return JSONResponse(
                {"ok": False, "error": "Ukuran request melebihi batas aman (maks 30 MB)."},
                status_code=413,
                headers=SECURITY_HEADERS,
            )

        # 3. Anti-Brute-Force / Anti-Flood Rate Limiter
        client_ip = (request.client.host if request.client else "127.0.0.1")
        path = request.url.path
        if path in ("/api/scan", "/api/chapters", "/api/queue/add", "/api/open-folder", "/api/bridge/draft"):
            allowed = rate_limiter.allow(client_ip, "heavy_mutation", max_requests=30, window_seconds=60.0)
        elif path.startswith("/api/"):
            allowed = rate_limiter.allow(client_ip, "api_read", max_requests=360, window_seconds=60.0)
        else:
            allowed = rate_limiter.allow(client_ip, "static", max_requests=300, window_seconds=60.0)

        if not allowed:
            return JSONResponse(
                {"ok": False, "error": "Terlalu banyak permintaan dalam waktu singkat (Rate Limit Aktif). Tunggu beberapa detik."},
                status_code=429,
                headers=SECURITY_HEADERS,
            )

        response = await call_next(request)
        for hdr_key, hdr_val in SECURITY_HEADERS.items():
            response.headers.setdefault(hdr_key, hdr_val)
        return response


async def index_page(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "index.html")


async def api_health(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "ok": True,
            "app": "KomikGrabber Studio",
            "version": "1.1.0-hardened",
            "download_dir": str(queue_manager.download_dir),
        }
    )


async def api_scan(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Payload JSON tidak valid."}, status_code=400)

    url = (body.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return JSONResponse({"ok": False, "error": "Masukkan URL chapter yang valid (diawali http:// atau https://)."}, status_code=400)

    mode = (body.get("mode") or "auto").lower()
    if mode not in ("auto", "fast", "browser"):
        mode = "auto"
    min_width = max(50, min(2000, int(body.get("min_width") or 280)))
    min_height = max(50, min(2000, int(body.get("min_height") or 180)))

    try:
        data = await run_in_threadpool(
            scan_chapter,
            url=url,
            mode=mode,
            min_width=min_width,
            min_height=min_height,
        )
        return JSONResponse({"ok": True, "data": data})
    except SecurityError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=403)
    except PermissionError as exc:
        return JSONResponse({"ok": False, "challenge_blocked": True, "error": str(exc)}, status_code=403)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Gagal memindai halaman: {exc}"}, status_code=500)


async def api_chapters(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Payload JSON tidak valid."}, status_code=400)

    url = (body.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return JSONResponse({"ok": False, "error": "Masukkan URL halaman seri komik yang valid."}, status_code=400)

    mode = (body.get("mode") or "auto").lower()
    if mode not in ("auto", "fast", "browser"):
        mode = "auto"
    try:
        data = await run_in_threadpool(extract_series_chapters, url=url, mode=mode)
        return JSONResponse({"ok": True, "data": data})
    except SecurityError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=403)
    except PermissionError as exc:
        return JSONResponse({"ok": False, "challenge_blocked": True, "error": str(exc)}, status_code=403)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Gagal mengambil daftar chapter: {exc}"}, status_code=500)


async def api_proxy_image(request: Request) -> Response:
    url = (request.query_params.get("url") or "").strip()
    referer = (request.query_params.get("referer") or "").strip() or None
    if not url.startswith(("http://", "https://", "data:image/")):
        return JSONResponse({"ok": False, "error": "URL gambar tidak valid"}, status_code=400)

    try:
        raw_bytes, ext = await run_in_threadpool(fetch_image_bytes, url=url, referer=referer, timeout=20)
        mime_map = {
            "jpg": "image/jpeg",
            "png": "image/png",
            "webp": "image/webp",
            "gif": "image/gif",
            "bmp": "image/bmp",
        }
        media_type = mime_map.get(ext, "image/jpeg")
        return Response(
            content=raw_bytes,
            media_type=media_type,
            headers={"Cache-Control": "private, max-age=3600"},
        )
    except SecurityError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=403)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)


async def api_queue_list(request: Request) -> JSONResponse:
    jobs = queue_manager.list_jobs()
    return JSONResponse(
        {
            "ok": True,
            "download_dir": str(queue_manager.download_dir),
            "jobs": jobs,
        }
    )


async def api_queue_add(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Payload JSON tidak valid."}, status_code=400)

    # Lock download_dir strictly to DEFAULT_DOWNLOAD_DIR (no external path override via HTTP!)
    queue_manager.download_dir = DEFAULT_DOWNLOAD_DIR

    items: List[Dict[str, Any]] = body.get("jobs") if isinstance(body.get("jobs"), list) else [body]
    if len(items) > MAX_JOBS_PER_BATCH:
        return JSONResponse(
            {"ok": False, "error": f"Maksimal {MAX_JOBS_PER_BATCH} chapter dalam satu kali antrean batch."},
            status_code=400,
        )

    created: List[Dict[str, Any]] = []
    default_formats = body.get("output_formats") or ["folder", "zip"]
    default_convert = body.get("convert_to") or "original"
    default_mode = body.get("scan_mode") or "auto"

    for item in items:
        if not isinstance(item, dict):
            continue
        raw_imgs = item.get("image_urls") or []
        if not isinstance(raw_imgs, list) or len(raw_imgs) > MAX_IMAGES_PER_CHAPTER:
            return JSONResponse(
                {"ok": False, "error": f"Jumlah gambar per chapter maksimal {MAX_IMAGES_PER_CHAPTER}."},
                status_code=400,
            )
        image_urls = [
            str(u).strip()
            for u in raw_imgs
            if isinstance(u, str) and u.strip().startswith(("http://", "https://", "data:image/"))
        ]
        chapter_url = (item.get("chapter_url") or item.get("url") or "").strip()
        if chapter_url and not chapter_url.startswith(("http://", "https://")):
            continue
        if not image_urls and not chapter_url:
            continue

        job = queue_manager.add_job(
            series_title=str(item.get("series_title") or body.get("series_title") or "").strip()[:120],
            chapter_title=str(item.get("chapter_title") or "").strip()[:120],
            chapter_url=chapter_url,
            image_urls=image_urls,
            referer=str(item.get("referer") or chapter_url)[:500],
            cookies=item.get("cookies") if isinstance(item.get("cookies"), dict) else {},
            output_formats=item.get("output_formats") or default_formats,
            convert_to=item.get("convert_to") or default_convert,
            scan_mode=item.get("scan_mode") or default_mode,
            min_width=max(50, min(2000, int(item.get("min_width") or body.get("min_width") or 280))),
            min_height=max(50, min(2000, int(item.get("min_height") or body.get("min_height") or 180))),
        )
        created.append(job)

    if not created:
        return JSONResponse({"ok": False, "error": "Tidak ada chapter atau gambar valid untuk ditambahkan."}, status_code=400)

    return JSONResponse({"ok": True, "added_count": len(created), "jobs": created})


async def api_queue_clear(request: Request) -> JSONResponse:
    removed = queue_manager.clear_finished()
    return JSONResponse({"ok": True, "removed": removed})


async def api_queue_delete(request: Request) -> JSONResponse:
    job_id = request.path_params.get("job_id", "")
    removed = queue_manager.cancel_or_remove(job_id)
    return JSONResponse({"ok": removed})


async def api_download_file(request: Request) -> Response:
    job_id = (request.query_params.get("job_id") or "").strip()
    fmt = (request.query_params.get("fmt") or "").strip().lower()
    if fmt not in ("zip", "cbz", "pdf"):
        return JSONResponse({"ok": False, "error": "Format unduhan tidak valid."}, status_code=400)

    job = queue_manager.get_job(job_id)
    if not job:
        return JSONResponse({"ok": False, "error": "Job tidak ditemukan."}, status_code=404)

    outputs = job.get("outputs") or {}
    file_str = outputs.get(fmt)
    if not file_str:
        return JSONResponse({"ok": False, "error": f"Format {fmt} tidak tersedia untuk job ini."}, status_code=404)

    try:
        file_path = ensure_path_within(Path(file_str), DEFAULT_DOWNLOAD_DIR)
    except SecurityError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=403)

    if not file_path.is_file():
        return JSONResponse({"ok": False, "error": "File tidak ditemukan di disk."}, status_code=404)

    return FileResponse(
        path=file_path,
        filename=file_path.name,
        media_type="application/octet-stream",
    )


async def api_open_folder(request: Request) -> JSONResponse:
    """Safely open only verified directories located strictly inside BASE_DIR (never executes files or UNC paths)."""
    try:
        body = await request.json()
    except Exception:
        body = {}

    target_str = str(body.get("path") or "").strip()
    if target_str.startswith("\\\\"):
        return JSONResponse({"ok": False, "error": "Path jaringan (UNC) ditolak demi keamanan."}, status_code=403)

    candidate = Path(target_str) if target_str else DEFAULT_DOWNLOAD_DIR
    try:
        safe_target = ensure_path_within(candidate, BASE_DIR)
    except SecurityError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=403)

    if safe_target.is_file():
        safe_target = ensure_path_within(safe_target.parent, BASE_DIR)

    if not safe_target.is_dir():
        safe_target = DEFAULT_DOWNLOAD_DIR
        safe_target.mkdir(parents=True, exist_ok=True)

    try:
        if os.name == "nt":
            subprocess.Popen(["explorer.exe", str(safe_target)])
        else:
            subprocess.Popen(["xdg-open", str(safe_target)])
        return JSONResponse({"ok": True, "opened": str(safe_target)})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


async def api_bridge_save_draft(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Payload JSON tidak valid."}, status_code=400)

    raw_images = body.get("images") or []
    if not isinstance(raw_images, list) or len(raw_images) > MAX_IMAGES_PER_CHAPTER:
        return JSONResponse(
            {"ok": False, "error": f"Jumlah gambar melebihi batas aman ({MAX_IMAGES_PER_CHAPTER})."},
            status_code=400,
        )

    min_width = max(50, min(2000, int(body.get("min_width") or 280)))
    min_height = max(50, min(2000, int(body.get("min_height") or 180)))

    normalized_images = []
    for idx, item in enumerate(raw_images, start=1):
        if isinstance(item, str):
            url = item.strip()
            w, h, alt, pre_selected = None, None, "", None
        elif isinstance(item, dict):
            url = str(item.get("url") or "").strip()
            w = item.get("width") if isinstance(item.get("width"), int) else None
            h = item.get("height") if isinstance(item.get("height"), int) else None
            alt = str(item.get("alt") or "")[:200]
            pre_selected = item.get("selected")
        else:
            continue

        if not url.startswith(("http://", "https://", "data:image/")):
            continue

        auto_sel, reason = classify_image(url, width=w, height=h, alt=alt, min_width=min_width, min_height=min_height)
        selected = pre_selected if isinstance(pre_selected, bool) else auto_sel
        raw_fmt = str(item.get("format") if isinstance(item, dict) else "IMG")
        fmt = raw_fmt.upper()[:6] if raw_fmt.isalnum() else "IMG"
        normalized_images.append(
            {
                "index": idx,
                "url": url,
                "width": w,
                "height": h,
                "format": fmt,
                "selected": selected,
                "filter_reason": None if selected else (reason or "Difilter dari ekstensi"),
            }
        )

    source_url = str(body.get("source_url") or "")[:500]
    if source_url and not source_url.startswith(("http://", "https://")):
        source_url = ""

    draft_id = queue_manager.save_draft(
        {
            "source_url": source_url,
            "referer": source_url,
            "series_title": str(body.get("series_title") or "Komik")[:120],
            "chapter_title": str(body.get("chapter_title") or "Chapter 1")[:120],
            "engine_used": "extension",
            "images": normalized_images,
        }
    )
    return JSONResponse(
        {
            "ok": True,
            "draft_id": draft_id,
            "dashboard_url": f"http://127.0.0.1:8765/?draft={draft_id}",
        }
    )


async def api_bridge_get_draft(request: Request) -> JSONResponse:
    draft_id = request.path_params.get("draft_id", "")
    if not draft_id.isalnum():
        return JSONResponse({"ok": False, "error": "ID draft tidak valid."}, status_code=400)
    draft = queue_manager.get_draft(draft_id)
    if not draft:
        return JSONResponse({"ok": False, "error": "Draft tidak ditemukan."}, status_code=404)
    return JSONResponse({"ok": True, "data": draft})


routes = [
    Route("/", index_page, methods=["GET"]),
    Route("/api/health", api_health, methods=["GET"]),
    Route("/api/scan", api_scan, methods=["POST"]),
    Route("/api/chapters", api_chapters, methods=["POST"]),
    Route("/api/proxy-image", api_proxy_image, methods=["GET"]),
    Route("/api/queue", api_queue_list, methods=["GET"]),
    Route("/api/queue/add", api_queue_add, methods=["POST"]),
    Route("/api/queue/clear", api_queue_clear, methods=["POST"]),
    Route("/api/queue/{job_id}", api_queue_delete, methods=["DELETE"]),
    Route("/api/download-file", api_download_file, methods=["GET"]),
    Route("/api/open-folder", api_open_folder, methods=["POST"]),
    Route("/api/bridge/draft", api_bridge_save_draft, methods=["POST"]),
    Route("/api/bridge/draft/{draft_id}", api_bridge_get_draft, methods=["GET"]),
    Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static"),
]

middleware = [
    Middleware(SecurityShieldMiddleware),
    Middleware(
        CORSMiddleware,
        allow_origin_regex=ALLOWED_ORIGIN_RE.pattern,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type"],
    ),
]

app = Starlette(debug=False, routes=routes, middleware=middleware)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.server:app", host="127.0.0.1", port=8765, reload=False)
