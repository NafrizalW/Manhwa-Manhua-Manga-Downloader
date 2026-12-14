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
from urllib.parse import urljoin, urlparse
from xml.sax.saxutils import escape as xml_escape

import requests
from PIL import Image

from .extractor import DEFAULT_USER_AGENT
from .security import (
    MAX_IMAGE_BYTES,
    MAX_IMAGES_PER_CHAPTER,
    MAX_REDIRECTS,
    SecurityError,
    ensure_path_within,
    safe_filename,
    validate_public_http_url,
)

# Allow tall Webtoon strips while blocking multi-gigabyte decompression bombs
Image.MAX_IMAGE_PIXELS = 85_000_000

ALLOWED_PIL_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP"}

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DOWNLOAD_DIR = BASE_DIR / "downloads"
DEFAULT_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)


def _verify_and_detect_image(raw_bytes: bytes) -> str:
    """
    Verify downloaded bytes are a genuine, safe raster image via Pillow header & structure check.
    Prevents malicious servers from dropping executables (.exe/.bat), HTML, or SVG scripts disguised as .jpg.
    Returns canonical extension ('jpg', 'png', 'webp', 'gif', 'bmp').
    """
    if not raw_bytes:
        raise ValueError("Data gambar kosong (0 byte).")
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("Ukuran file gambar melebihi batas aman (maks 35 MB).")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as im:
            fmt = (im.format or "").upper()
            if fmt not in ALLOWED_PIL_FORMATS:
                raise SecurityError(f"Format file '{fmt or 'UNKNOWN'}' ditolak (bukan gambar bitmap valid).")
            if im.width * im.height > Image.MAX_IMAGE_PIXELS:
                raise SecurityError("Resolusi gambar melebihi batas aman (proteksi Decompression Bomb).")
            im.verify()
    except SecurityError:
        raise
    except Exception as exc:
        raise ValueError(f"File bukan gambar valid atau rusak: {exc}") from exc

    ext_map = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif", "BMP": "bmp"}
    return ext_map[fmt]


def fetch_image_bytes(
    url: str,
    referer: Optional[str] = None,
    user_agent: Optional[str] = None,
    cookies: Optional[Dict[str, str]] = None,
    timeout: int = 25,
) -> Tuple[bytes, str]:
    """Download single image bytes with SSRF check, streaming size cap, magic-byte verification, and retry."""
    if url.startswith("data:image/"):
        if len(url) > int(MAX_IMAGE_BYTES * 1.4):
            raise SecurityError("Data URI gambar melebihi batas ukuran aman.")
        header, encoded = url.split(",", 1)
        if "svg" in header.lower():
            raise SecurityError("Gambar SVG ditolak demi keamanan.")
        raw = base64.b64decode(encoded) if ";base64" in header else encoded.encode("utf-8")
        ext = _verify_and_detect_image(raw)
        return raw, ext

    validated_start_url = validate_public_http_url(url)
    ua = user_agent or DEFAULT_USER_AGENT
    parsed_ref = urlparse(referer) if referer else None
    origin_ref = (
        f"{parsed_ref.scheme}://{parsed_ref.netloc}/"
        if (parsed_ref and parsed_ref.scheme in ("http", "https") and parsed_ref.netloc)
        else None
    )

    referer_attempts: List[Optional[str]] = []
    for candidate in (referer, origin_ref, None):
        if candidate not in referer_attempts:
            referer_attempts.append(candidate)

    last_err: Optional[Exception] = None
    for attempt_idx in range(3):
        ref_to_use = referer_attempts[min(attempt_idx, len(referer_attempts) - 1)]
        headers = {
            "User-Agent": ua,
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }
        if ref_to_use:
            headers["Referer"] = ref_to_use

        try:
            current_url = validated_start_url
            raw_bytes: Optional[bytes] = None

            for _ in range(MAX_REDIRECTS + 1):
                with requests.get(
                    current_url,
                    headers=headers,
                    cookies=cookies or None,
                    timeout=timeout,
                    allow_redirects=False,
                    stream=True,
                ) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("Location")
                        if not loc:
                            break
                        current_url = validate_public_http_url(urljoin(current_url, loc))
                        continue

                    if resp.status_code in (403, 401) and attempt_idx < len(referer_attempts) - 1:
                        last_err = RuntimeError(f"HTTP {resp.status_code} saat mengambil gambar")
                        break

                    resp.raise_for_status()

                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit() and int(cl) > MAX_IMAGE_BYTES:
                        raise SecurityError("Ukuran gambar dari server melebihi batas aman (35 MB).")

                    chunks: List[bytes] = []
                    total_read = 0
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        total_read += len(chunk)
                        if total_read > MAX_IMAGE_BYTES:
                            raise SecurityError("Stream gambar dihentikan karena melebihi batas aman (35 MB).")
                        chunks.append(chunk)
                    raw_bytes = b"".join(chunks)
                    break

            if raw_bytes is None:
                continue

            ext = _verify_and_detect_image(raw_bytes)
            return raw_bytes, ext
        except SecurityError:
            raise
        except Exception as exc:
            last_err = exc
            time.sleep(0.4 * (attempt_idx + 1))

    raise RuntimeError(f"Gagal mengunduh gambar: {last_err}")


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
        out_path = ensure_path_within(dest_dir / f"{prefix}.{detected_ext}", dest_dir)
        out_path.write_bytes(raw_bytes)
        return [out_path]

    with Image.open(io.BytesIO(raw_bytes)) as im:
        im.load()
        if target_fmt == "png":
            out_path = ensure_path_within(dest_dir / f"{prefix}.png", dest_dir)
            im.save(out_path, format="PNG", optimize=True)
            return [out_path]

        rgb = _to_rgb(im)
        segments = _slice_tall_image(rgb, max_height=60000)
        saved_paths: List[Path] = []
        if len(segments) == 1:
            out_path = ensure_path_within(dest_dir / f"{prefix}.jpg", dest_dir)
            segments[0].save(out_path, format="JPEG", quality=jpg_quality, optimize=True)
            saved_paths.append(out_path)
        else:
            for s_idx, seg in enumerate(segments, start=1):
                suffix = chr(ord("a") + s_idx - 1) if s_idx <= 26 else f"p{s_idx}"
                out_path = ensure_path_within(dest_dir / f"{prefix}_{suffix}.jpg", dest_dir)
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
    if len(image_urls) > MAX_IMAGES_PER_CHAPTER:
        raise SecurityError(f"Jumlah halaman melebihi batas maksimum ({MAX_IMAGES_PER_CHAPTER} halaman per chapter).")

    allowed_formats = {"folder", "zip", "cbz", "pdf"}
    formats = [f.lower() for f in (output_formats or ["folder", "zip"]) if f.lower() in allowed_formats]
    if not formats:
        formats = ["folder", "zip"]
    keep_folder = "folder" in formats

    safe_series = safe_filename(series_title, "Komik")
    safe_chapter = safe_filename(chapter_title, "Chapter")

    root_dir = (Path(download_root) if download_root else DEFAULT_DOWNLOAD_DIR).resolve()
    root_dir.mkdir(parents=True, exist_ok=True)

    series_dir = ensure_path_within(root_dir / safe_series, root_dir)
    series_dir.mkdir(parents=True, exist_ok=True)

    chapter_dir = ensure_path_within(series_dir / safe_chapter, series_dir)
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
            idx, _ = future_map[fut]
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

    base_archive_name = safe_filename(f"{safe_series} - {safe_chapter}", "Chapter")
    outputs: Dict[str, str] = {}

    if "zip" in formats:
        if progress_callback:
            progress_callback(total, total, "Membuat arsip ZIP...")
        zip_path = ensure_path_within(series_dir / f"{base_archive_name}.zip", series_dir)
        create_zip_archive(ordered_files, zip_path)
        outputs["zip"] = str(zip_path)

    if "cbz" in formats:
        if progress_callback:
            progress_callback(total, total, "Membuat file komik CBZ...")
        cbz_path = ensure_path_within(series_dir / f"{base_archive_name}.cbz", series_dir)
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
        pdf_path = ensure_path_within(series_dir / f"{base_archive_name}.pdf", series_dir)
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
