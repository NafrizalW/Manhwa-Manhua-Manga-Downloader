import queue
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .downloader import DEFAULT_DOWNLOAD_DIR, download_and_package_chapter
from .extractor import scan_chapter


class QueueManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._order: List[str] = []
        self._task_queue: "queue.Queue[str]" = queue.Queue()
        self._drafts: Dict[str, Dict[str, Any]] = {}
        self._latest_draft_id: Optional[str] = None
        self.download_dir: Path = DEFAULT_DOWNLOAD_DIR

        self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self._worker_thread.start()

    def save_draft(self, payload: Dict[str, Any]) -> str:
        draft_id = uuid.uuid4().hex[:10]
        draft = {
            "id": draft_id,
            "created_at": time.time(),
            "source_url": payload.get("source_url") or "",
            "referer": payload.get("referer") or payload.get("source_url") or "",
            "series_title": payload.get("series_title") or "Komik",
            "chapter_title": payload.get("chapter_title") or "Chapter 1",
            "engine_used": payload.get("engine_used") or "extension",
            "cookies": payload.get("cookies") or {},
            "images": payload.get("images") or [],
        }
        with self._lock:
            self._drafts[draft_id] = draft
            self._latest_draft_id = draft_id
            if len(self._drafts) > 25:
                oldest = sorted(self._drafts.values(), key=lambda d: d["created_at"])[0]["id"]
                self._drafts.pop(oldest, None)
        return draft_id

    def get_draft(self, draft_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            target = draft_id or self._latest_draft_id
            if not target:
                return None
            return self._drafts.get(target)

    def add_job(
        self,
        series_title: str = "",
        chapter_title: str = "",
        chapter_url: str = "",
        image_urls: Optional[List[str]] = None,
        referer: Optional[str] = None,
        cookies: Optional[Dict[str, str]] = None,
        output_formats: Optional[List[str]] = None,
        convert_to: str = "original",
        scan_mode: str = "auto",
        min_width: int = 280,
        min_height: int = 180,
    ) -> Dict[str, Any]:
        job_id = uuid.uuid4().hex[:10]
        formats = output_formats or ["folder", "zip"]
        job = {
            "id": job_id,
            "created_at": time.time(),
            "series_title": series_title or "Menunggu Scan...",
            "chapter_title": chapter_title or (chapter_url[:60] if chapter_url else "Chapter"),
            "chapter_url": chapter_url,
            "image_urls": list(image_urls) if image_urls else [],
            "referer": referer or chapter_url,
            "cookies": cookies or {},
            "output_formats": formats,
            "convert_to": convert_to,
            "scan_mode": scan_mode,
            "min_width": min_width,
            "min_height": min_height,
            "status": "queued",
            "message": "Menunggu antrean...",
            "progress_current": 0,
            "progress_total": len(image_urls) if image_urls else 0,
            "outputs": {},
            "series_dir": "",
            "saved_pages": 0,
            "failed_pages": 0,
            "error": None,
        }
        with self._lock:
            self._jobs[job_id] = job
            self._order.insert(0, job_id)
            # Cap stored job history to 300 entries to prevent unbounded RAM growth
            if len(self._order) > 300:
                old_id = self._order.pop()
                if self._jobs.get(old_id, {}).get("status") in ("completed", "failed", "cancelled"):
                    self._jobs.pop(old_id, None)
        self._task_queue.put(job_id)
        return self._public_job(job)

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [self._public_job(self._jobs[jid]) for jid in self._order if jid in self._jobs]

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def cancel_or_remove(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return False
            if job["status"] == "queued":
                job["status"] = "cancelled"
            if job["status"] in ("queued", "cancelled", "completed", "failed"):
                self._jobs.pop(job_id, None)
                if job_id in self._order:
                    self._order.remove(job_id)
                return True
            return False

    def clear_finished(self) -> int:
        removed = 0
        with self._lock:
            to_delete = [
                jid
                for jid, j in self._jobs.items()
                if j["status"] in ("completed", "failed", "cancelled")
            ]
            for jid in to_delete:
                self._jobs.pop(jid, None)
                if jid in self._order:
                    self._order.remove(jid)
                removed += 1
        return removed

    def _public_job(self, job: Dict[str, Any]) -> Dict[str, Any]:
        copy = dict(job)
        copy["image_count"] = len(job.get("image_urls") or [])
        copy.pop("image_urls", None)
        copy.pop("cookies", None)
        return copy

    def _update_job(self, job_id: str, **updates: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.update(updates)

    def _worker_loop(self) -> None:
        while True:
            job_id = self._task_queue.get()
            try:
                self._process_job(job_id)
            except Exception as exc:
                self._update_job(
                    job_id,
                    status="failed",
                    message=str(exc),
                    error=str(exc),
                )
            finally:
                self._task_queue.task_done()

    def _process_job(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job["status"] == "cancelled":
                return
            job_snapshot = dict(job)

        image_urls: List[str] = list(job_snapshot.get("image_urls") or [])
        series_title = job_snapshot.get("series_title") or ""
        chapter_title = job_snapshot.get("chapter_title") or ""
        referer = job_snapshot.get("referer") or job_snapshot.get("chapter_url") or ""
        cookies = job_snapshot.get("cookies") or {}

        if not image_urls:
            chapter_url = job_snapshot.get("chapter_url") or ""
            if not chapter_url:
                raise ValueError("URL chapter maupun daftar gambar tidak tersedia.")

            self._update_job(
                job_id,
                status="scanning",
                message="Memindai halaman & memuat gambar lazy-load...",
            )
            scan_res = scan_chapter(
                url=chapter_url,
                mode=job_snapshot.get("scan_mode") or "auto",
                min_width=int(job_snapshot.get("min_width") or 280),
                min_height=int(job_snapshot.get("min_height") or 180),
            )
            if not series_title or series_title == "Menunggu Scan...":
                series_title = scan_res["series_title"]
            if not chapter_title or chapter_title.startswith("http"):
                chapter_title = scan_res["chapter_title"]
            referer = scan_res.get("referer") or chapter_url
            cookies = scan_res.get("cookies") or {}
            image_urls = [img["url"] for img in scan_res["images"] if img.get("selected")]

            if not image_urls:
                raise RuntimeError(
                    "Tidak ditemukan gambar komik yang lolos filter di URL tersebut. "
                    "Coba gunakan Preview Manual atau Ekstensi Browser."
                )

            self._update_job(
                job_id,
                series_title=series_title,
                chapter_title=chapter_title,
                progress_total=len(image_urls),
            )

        self._update_job(
            job_id,
            status="downloading",
            progress_total=len(image_urls),
            message=f"Mengunduh 0/{len(image_urls)} halaman...",
        )

        def _on_progress(curr: int, total: int, msg: str) -> None:
            st = "packaging" if (curr >= total and "Mengunduh" not in msg) else "downloading"
            self._update_job(
                job_id,
                status=st,
                progress_current=curr,
                progress_total=total,
                message=msg,
            )

        result = download_and_package_chapter(
            image_urls=image_urls,
            series_title=series_title,
            chapter_title=chapter_title,
            referer=referer,
            cookies=cookies,
            output_formats=job_snapshot.get("output_formats") or ["folder", "zip"],
            convert_to=job_snapshot.get("convert_to") or "original",
            download_root=self.download_dir,
            progress_callback=_on_progress,
        )

        self._update_job(
            job_id,
            status="completed",
            series_title=result["series_title"],
            chapter_title=result["chapter_title"],
            series_dir=result["series_dir"],
            outputs=result["outputs"],
            saved_pages=result["saved_pages"],
            failed_pages=result["failed_pages"],
            progress_current=result["requested_pages"],
            progress_total=result["requested_pages"],
            message=f"Selesai ({result['saved_pages']} halaman tersimpan)",
        )


queue_manager = QueueManager()
