import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .downloader import DEFAULT_DOWNLOAD_DIR, fetch_image_bytes
from .extractor import classify_image, extract_series_chapters, scan_chapter
from .queue_manager import queue_manager

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)


async def index_page(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "index.html")


async def api_health(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "ok": True,
            "app": "KomikGrabber Studio",
            "version": "1.0.0",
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
    min_width = int(body.get("min_width") or 280)
    min_height = int(body.get("min_height") or 180)

    try:
        data = await run_in_threadpool(
            scan_chapter,
            url=url,
            mode=mode,
            min_width=min_width,
            min_height=min_height,
        )
        return JSONResponse({"ok": True, "data": data})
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
    try:
        data = await run_in_threadpool(extract_series_chapters, url=url, mode=mode)
        return JSONResponse({"ok": True, "data": data})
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
            headers={"Cache-Control": "public, max-age=3600"},
        )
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

    custom_dir = (body.get("download_dir") or "").strip()
    if custom_dir:
        p = Path(custom_dir)
        try:
            p.mkdir(parents=True, exist_ok=True)
            queue_manager.download_dir = p
        except Exception as exc:
            return JSONResponse({"ok": False, "error": f"Folder simpan tidak valid: {exc}"}, status_code=400)

    items: List[Dict[str, Any]] = body.get("jobs") if isinstance(body.get("jobs"), list) else [body]
    created: List[Dict[str, Any]] = []

    default_formats = body.get("output_formats") or ["folder", "zip"]
    default_convert = body.get("convert_to") or "original"
    default_mode = body.get("scan_mode") or "auto"

    for item in items:
        image_urls = item.get("image_urls") or []
        chapter_url = (item.get("chapter_url") or item.get("url") or "").strip()
        if not image_urls and not chapter_url:
            continue

        job = queue_manager.add_job(
            series_title=(item.get("series_title") or body.get("series_title") or "").strip(),
            chapter_title=(item.get("chapter_title") or "").strip(),
            chapter_url=chapter_url,
            image_urls=image_urls,
            referer=item.get("referer") or chapter_url,
            cookies=item.get("cookies") or {},
            output_formats=item.get("output_formats") or default_formats,
            convert_to=item.get("convert_to") or default_convert,
            scan_mode=item.get("scan_mode") or default_mode,
            min_width=int(item.get("min_width") or body.get("min_width") or 280),
            min_height=int(item.get("min_height") or body.get("min_height") or 180),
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
    job = queue_manager.get_job(job_id)
    if not job:
        return JSONResponse({"ok": False, "error": "Job tidak ditemukan."}, status_code=404)

    outputs = job.get("outputs") or {}
    file_str = outputs.get(fmt)
    if not file_str or fmt == "folder":
        return JSONResponse({"ok": False, "error": f"Format {fmt} tidak tersedia untuk job ini."}, status_code=404)

    file_path = Path(file_str)
    if not file_path.is_file():
        return JSONResponse({"ok": False, "error": "File tidak ditemukan di disk."}, status_code=404)

    return FileResponse(
        path=file_path,
        filename=file_path.name,
        media_type="application/octet-stream",
    )


async def api_open_folder(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        body = {}

    target_str = (body.get("path") or "").strip()
    target = Path(target_str) if target_str else queue_manager.download_dir
    if target.is_file():
        target = target.parent
    if not target.exists():
        target = DEFAULT_DOWNLOAD_DIR
        target.mkdir(parents=True, exist_ok=True)

    try:
        if os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(target)])
        return JSONResponse({"ok": True, "opened": str(target)})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


async def api_bridge_save_draft(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Payload JSON tidak valid."}, status_code=400)

    raw_images = body.get("images") or []
    min_width = int(body.get("min_width") or 280)
    min_height = int(body.get("min_height") or 180)

    normalized_images = []
    for idx, item in enumerate(raw_images, start=1):
        if isinstance(item, str):
            url = item
            w, h, alt, pre_selected = None, None, "", None
        else:
            url = (item.get("url") or "").strip()
            w = item.get("width")
            h = item.get("height")
            alt = item.get("alt") or ""
            pre_selected = item.get("selected")

        if not url:
            continue

        auto_sel, reason = classify_image(url, width=w, height=h, alt=alt, min_width=min_width, min_height=min_height)
        selected = pre_selected if isinstance(pre_selected, bool) else auto_sel
        fmt = (item.get("format") if isinstance(item, dict) else None) or "IMG"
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

    draft_id = queue_manager.save_draft(
        {
            "source_url": body.get("source_url") or "",
            "referer": body.get("referer") or body.get("source_url") or "",
            "series_title": body.get("series_title") or "Komik",
            "chapter_title": body.get("chapter_title") or "Chapter 1",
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
    draft_id = request.path_params.get("draft_id")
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
    Middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
]

app = Starlette(debug=False, routes=routes, middleware=middleware)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.server:app", host="127.0.0.1", port=8765, reload=False)
