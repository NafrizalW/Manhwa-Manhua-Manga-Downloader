import base64
import io
import re
import shutil
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from xml.sax.saxutils import escape as xml_escape

import requests
from PIL import Image

from .extractor import DEFAULT_USER_AGENT, sanitize_filename

Image.MAX_IMAGE_PIXELS = 250_000_000

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DOWNLOAD_DIR = BASE_DIR / "downloads"
DEFAULT_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)


def fetch_image_bytes(
    url: str,
    referer: Optional[str] = None,
    user_agent: Optional[str] = None,
    cookies: Optional[Dict[str, str]] = None,
    timeout: int = 25,
) -> Tuple[bytes, str]:
    if url.startswith("data:image/"):
        header, encoded = url.split(",", 1)
        mime_match = re.search(r"data:image/([a-zA-Z0-9+.-]+)", header)
        ext = (mime_match.group(1).lower() if mime_match else "png").replace("jpeg", "jpg")
        if ";base64" in header:
            return base64.b64decode(encoded), ext
        return encoded.encode("utf-8"), ext

    ua = user_agent or DEFAULT_USER_AGENT
    parsed_ref = urlparse(referer) if referer else None
    origin_ref = f"{parsed_ref.scheme}://{parsed_ref.netloc}/" if (parsed_ref and parsed_ref.scheme) else None

    referer_attempts: List[Optional[str]] = []
    for candidate in (referer, origin_ref, None):
        if candidate not in referer_attempts:
            referer_attempts.append(candidate)

    last_err: Optional[Exception] = None
    for attempt_idx in range(3):
        ref_to_use = referer_attempts[min(attempt_idx, len(referer_attempts) - 1)]
        headers = {
            "User-Agent": ua,
            "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
        }
        if ref_to_use:
            headers["Referer"] = ref_to_use

        try:
            resp = requests.get(
                url,
                headers=headers,
                cookies=cookies or None,
                timeout=timeout,
            )
            if resp.status_code in (403, 401) and attempt_idx < len(referer_attempts) - 1:
                last_err = RuntimeError(f"HTTP {resp.status_code} saat mengambil gambar")
                continue
            resp.raise_for_status()
            content = resp.content
            if not content:
                raise RuntimeError("File gambar kosong (0 byte)")

            ctype = (resp.headers.get("Content-Type") or "").lower()
            ext = _detect_ext(content, ctype, url)
            return content, ext
        except Exception as exc:
            last_err = exc
            time.sleep(0.4 * (attempt_idx + 1))

    raise RuntimeError(f"Gagal mengunduh gambar {url}: {last_err}")


def _detect_ext(data: bytes, content_type: str, url: str) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"

    for token, mapped in (("jpeg", "jpg"), ("jpg", "jpg"), ("png", "png"), ("webp", "webp"), ("gif", "gif")):
        if token in content_type:
            return mapped

    path_lower = (urlparse(url).path or "").lower()
    for ext in ("jpg", "jpeg", "png", "webp", "gif", "bmp"):
        if path_lower.endswith(f".{ext}"):
            return "jpg" if ext == "jpeg" else ext
    return "jpg"


def _to_rgb(img: Image.Image) -> Image.Image:
    if img.mode == "RGB":
        return img
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    return img.convert("RGB")


def _slice_tall_image(img: Image.Image, max_height: int) -> List[Image.Image]:
    if img.height <= max_height:
        return [img]
    slices: List[Image.Image] = []
    y = 0
    while y < img.height:
        bottom = min(y + max_height, img.height)
        slices.append(img.crop((0, y, img.width, bottom)))
        y = bottom
    return slices


def convert_and_save_page(
    raw_bytes: bytes,
    detected_ext: str,
    dest_dir: Path,
    page_num: int,
    total_digits: int,
    convert_to: str = "original",
    jpg_quality: int = 92,
) -> List[Path]:
    target_fmt = (convert_to or "original").lower()
    prefix = str(page_num).zfill(max(3, total_digits))

    if target_fmt == "original":
        out_path = dest_dir / f"{prefix}.{detected_ext}"
        out_path.write_bytes(raw_bytes)
        return [out_path]

    with Image.open(io.BytesIO(raw_bytes)) as im:
        im.load()
        if target_fmt == "png":
            out_path = dest_dir / f"{prefix}.png"
            im.save(out_path, format="PNG", optimize=True)
            return [out_path]

        rgb = _to_rgb(im)
        segments = _slice_tall_image(rgb, max_height=60000)
        saved_paths: List[Path] = []
        if len(segments) == 1:
            out_path = dest_dir / f"{prefix}.jpg"
            segments[0].save(out_path, format="JPEG", quality=jpg_quality, optimize=True)
            saved_paths.append(out_path)
        else:
            for s_idx, seg in enumerate(segments, start=1):
                suffix = chr(ord("a") + s_idx - 1) if s_idx <= 26 else f"p{s_idx}"
                out_path = dest_dir / f"{prefix}_{suffix}.jpg"
                seg.save(out_path, format="JPEG", quality=jpg_quality, optimize=True)
                saved_paths.append(out_path)
        return saved_paths


def build_comic_info_xml(series_title: str, chapter_title: str, page_count: int, source_url: str = "") -> str:
    num_match = re.search(r"([0-9]+(?:\.[0-9]+)?)", chapter_title or "")
    chap_num = num_match.group(1) if num_match else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ComicInfo xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
        f"  <Series>{xml_escape(series_title)}</Series>\n"
        f"  <Title>{xml_escape(chapter_title)}</Title>\n"
        f"  <Number>{xml_escape(chap_num)}</Number>\n"
        f"  <PageCount>{page_count}</PageCount>\n"
        f"  <Web>{xml_escape(source_url)}</Web>\n"
        "  <Manga>Yes</Manga>\n"
        "</ComicInfo>\n"
    )


def create_zip_archive(image_files: List[Path], output_zip: Path, comic_info_xml: Optional[str] = None) -> Path:
    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_STORED) as zf:
        for file_path in image_files:
            zf.write(file_path, arcname=file_path.name)
        if comic_info_xml:
            zf.writestr("ComicInfo.xml", comic_info_xml.encode("utf-8"))
    return output_zip


def create_pdf_document(image_files: List[Path], output_pdf: Path, max_slice_height: int = 8000) -> Path:
    loaded_images: List[Image.Image] = []
    widths: List[int] = []

    for p in image_files:
        with Image.open(p) as im:
            rgb = _to_rgb(im)
            widths.append(rgb.width)
            for seg in _slice_tall_image(rgb, max_height=max_slice_height):
                loaded_images.append(seg.copy())

    if not loaded_images:
        raise RuntimeError("Tidak ada halaman valid untuk dibuat PDF.")

    widths_sorted = sorted(widths)
    target_width = min(1200, widths_sorted[len(widths_sorted) // 2])
    target_width = max(600, target_width)

    normalized_pages: List[Image.Image] = []
    for page in loaded_images:
        if page.width != target_width and page.width > 0:
            new_h = max(1, int(round(page.height * (target_width / page.width))))
            resized = page.resize((target_width, new_h), Image.Resampling.LANCZOS)
            page.close()
            normalized_pages.append(resized)
        else:
            normalized_pages.append(page)

    first, rest = normalized_pages[0], normalized_pages[1:]
    try:
        first.save(
            output_pdf,
            format="PDF",
            resolution=100.0,
            save_all=True,
            append_images=rest,
        )
    finally:
        for im in normalized_pages:
            try:
                im.close()
            except Exception:
                pass

    return output_pdf


def download_and_package_chapter(
    image_urls: List[str],
    series_title: str,
    chapter_title: str,
    referer: Optional[str] = None,
    user_agent: Optional[str] = None,
    cookies: Optional[Dict[str, str]] = None,
    output_formats: Optional[List[str]] = None,
    convert_to: str = "original",
    download_root: Optional[Path] = None,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    if not image_urls:
        raise ValueError("Daftar gambar yang dipilih kosong.")

    formats = [f.lower() for f in (output_formats or ["folder", "zip"])]
    keep_folder = "folder" in formats

    safe_series = sanitize_filename(series_title, "Komik")
    safe_chapter = sanitize_filename(chapter_title, "Chapter")
    root_dir = Path(download_root) if download_root else DEFAULT_DOWNLOAD_DIR
    series_dir = root_dir / safe_series
    series_dir.mkdir(parents=True, exist_ok=True)

    chapter_dir = series_dir / safe_chapter
    if chapter_dir.exists():
        shutil.rmtree(chapter_dir, ignore_errors=True)
    chapter_dir.mkdir(parents=True, exist_ok=True)

    total = len(image_urls)
    digits = len(str(total))
    downloaded_raw: Dict[int, Tuple[bytes, str]] = {}
    errors: List[str] = []
    lock = threading.Lock()
    done_count = 0

    if progress_callback:
        progress_callback(0, total, "Mengunduh halaman gambar...")

    def _worker(idx_1based: int, img_url: str) -> Tuple[int, bytes, str]:
        data, ext = fetch_image_bytes(
            url=img_url,
            referer=referer,
            user_agent=user_agent,
            cookies=cookies,
        )
        return idx_1based, data, ext

    with ThreadPoolExecutor(max_workers=6) as pool:
        future_map = {
            pool.submit(_worker, idx, u): (idx, u)
            for idx, u in enumerate(image_urls, start=1)
        }
        for fut in as_completed(future_map):
            idx, u = future_map[fut]
            try:
                page_idx, raw_bytes, ext = fut.result()
                with lock:
                    downloaded_raw[page_idx] = (raw_bytes, ext)
                    done_count += 1
                    if progress_callback:
                        progress_callback(done_count, total, f"Mengunduh halaman {done_count}/{total}")
            except Exception as exc:
                with lock:
                    errors.append(f"Halaman {idx}: {exc}")
                    done_count += 1
                    if progress_callback:
                        progress_callback(done_count, total, f"Gagal halaman {idx}, lanjut...")

    if not downloaded_raw:
        shutil.rmtree(chapter_dir, ignore_errors=True)
        detail = errors[0] if errors else "Semua gambar gagal diunduh."
        raise RuntimeError(f"Tidak ada gambar yang berhasil diunduh. {detail}")

    if progress_callback:
        progress_callback(total, total, "Menyimpan & mengonversi format gambar...")

    ordered_files: List[Path] = []
    for idx in sorted(downloaded_raw.keys()):
        raw_bytes, ext = downloaded_raw[idx]
        saved = convert_and_save_page(
            raw_bytes=raw_bytes,
            detected_ext=ext,
            dest_dir=chapter_dir,
            page_num=idx,
            total_digits=digits,
            convert_to=convert_to,
        )
        ordered_files.extend(saved)

    base_archive_name = f"{safe_series} - {safe_chapter}"
    outputs: Dict[str, str] = {}

    if "zip" in formats:
        if progress_callback:
            progress_callback(total, total, "Membuat arsip ZIP...")
        zip_path = series_dir / f"{base_archive_name}.zip"
        create_zip_archive(ordered_files, zip_path)
        outputs["zip"] = str(zip_path)

    if "cbz" in formats:
        if progress_callback:
            progress_callback(total, total, "Membuat file komik CBZ...")
        cbz_path = series_dir / f"{base_archive_name}.cbz"
        xml_str = build_comic_info_xml(
            series_title=safe_series,
            chapter_title=safe_chapter,
            page_count=len(ordered_files),
            source_url=referer or "",
        )
        create_zip_archive(ordered_files, cbz_path, comic_info_xml=xml_str)
        outputs["cbz"] = str(cbz_path)

    if "pdf" in formats:
        if progress_callback:
            progress_callback(total, total, "Menyusun dokumen PDF...")
        pdf_path = series_dir / f"{base_archive_name}.pdf"
        create_pdf_document(ordered_files, pdf_path)
        outputs["pdf"] = str(pdf_path)

    if keep_folder or not outputs:
        outputs["folder"] = str(chapter_dir)
    else:
        shutil.rmtree(chapter_dir, ignore_errors=True)

    return {
        "series_title": safe_series,
        "chapter_title": safe_chapter,
        "series_dir": str(series_dir),
        "saved_pages": len(ordered_files),
        "requested_pages": total,
        "failed_pages": len(errors),
        "errors": errors[:10],
        "outputs": outputs,
    }
