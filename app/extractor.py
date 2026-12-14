import json
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .security import (
    MAX_HTML_BYTES,
    MAX_IMAGES_PER_CHAPTER,
    MAX_REDIRECTS,
    SecurityError,
    safe_filename,
    validate_public_http_url,
)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

READER_SELECTORS = [
    "#readerarea",
    ".reading-content",
    "#chapter_imgs",
    ".chapter-content",
    ".container-chapter-reader",
    ".vung-doc",
    "#vungdoc",
    "#images",
    ".viewer_lst",
    "#_imageList",
    ".chapter_content",
    ".comic-images",
    ".read-content",
    ".main-reading-area",
    ".page-break",
    ".entry-content",
    "article",
    "main",
]

LAZY_IMG_ATTRS = [
    "data-lazy-src",
    "data-src",
    "data-original",
    "data-url",
    "data-cfsrc",
    "data-echo",
    "data-img",
    "data-full-url",
    "data-large-file",
    "src",
]

AD_OR_NOISE_PATTERNS = re.compile(
    r"(?:^|[/_.-])("
    r"logo|favicon|avatar|gravatar|icon|iklan|ads?|adserver|banner[-_]?ad|"
    r"doubleclick|googlesyndication|histats|analytics|pixel|tracker|"
    r"spinner|loader|loading|placeholder|blank\.gif|spacer|"
    r"discord|saweria|trakteer|traktir|ko-fi|kofi|patreon|paypal|donate|"
    r"telegram|whatsapp|facebook|twitter|instagram|tiktok|"
    r"wp-emoji|smilies|emoji|badge|button|rating|star"
    r")(?:[/_.-]|$)",
    re.IGNORECASE,
)

IMAGE_EXT_RE = re.compile(r"\.(jpe?g|png|webp|avif|gif|bmp)(?:[?#].*)?$", re.IGNORECASE)

CHALLENGE_SIGNATURES = [
    "cf-browser-verification",
    "challenge-platform",
    "cf-turnstile",
    "just a moment...",
    "attention required! | cloudflare",
    "enable javascript and cookies to continue",
]

sanitize_filename = safe_filename


def safe_fetch_html(
    session: requests.Session,
    url: str,
    headers: Dict[str, str],
    timeout: int = 20,
) -> Tuple[str, str, int]:
    """
    Fetch HTML while validating every redirect hop against SSRF and capping response size at MAX_HTML_BYTES.
    Returns (html_text, final_url, status_code).
    """
    current_url = validate_public_http_url(url)

    for _ in range(MAX_REDIRECTS + 1):
        with session.get(
            current_url,
            headers=headers,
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

            chunks: List[bytes] = []
            downloaded = 0
            for chunk in resp.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                downloaded += len(chunk)
                if downloaded > MAX_HTML_BYTES:
                    raise ValueError("Ukuran halaman web melebihi batas aman (maks 8 MB).")
                chunks.append(chunk)

            raw = b"".join(chunks)
            encoding = resp.encoding or "utf-8"
            html = raw.decode(encoding, errors="replace")
            return html, current_url, resp.status_code

    raise RuntimeError("Terlalu banyak pengalihan (redirect) URL.")


def parse_srcset_best(srcset: str) -> Optional[str]:
    if not srcset:
        return None
    candidates: List[Tuple[int, str]] = []
    for part in srcset.split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        url = tokens[0].strip()
        weight = 0
        if len(tokens) > 1:
            m = re.match(r"(\d+)(w|x)", tokens[1].lower())
            if m:
                weight = int(m.group(1)) * (1000 if m.group(2) == "x" else 1)
        candidates.append((weight, url))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def normalize_image_url(raw_url: str, base_url: str) -> Optional[str]:
    if not raw_url:
        return None
    cleaned = raw_url.strip().strip("\"'")
    if not cleaned or cleaned.startswith(("javascript:", "about:", "mailto:", "file:", "#")):
        return None
    if cleaned.startswith("data:image/"):
        if "svg+xml" in cleaned[:60] or len(cleaned) < 2048:
            return None
        return cleaned
    if cleaned.startswith("//"):
        parsed_base = urlparse(base_url)
        scheme = parsed_base.scheme if parsed_base.scheme in ("http", "https") else "https"
        return f"{scheme}:{cleaned}"
    joined = urljoin(base_url, cleaned)
    if not joined.startswith(("http://", "https://")):
        return None
    return joined


def classify_image(
    url: str,
    width: Optional[int] = None,
    height: Optional[int] = None,
    alt: str = "",
    min_width: int = 280,
    min_height: int = 180,
) -> Tuple[bool, Optional[str]]:
    parsed = urlparse(url)
    path_lower = (parsed.path or "").lower()
    full_check = f"{parsed.netloc}{path_lower} {(alt or '').lower()}"

    if path_lower.endswith(".svg"):
        return False, "File ikon vektor (.svg)"

    if AD_OR_NOISE_PATTERNS.search(full_check):
        return False, "Terdeteksi pola ikon / banner / sosial"

    if width and height:
        if width < min_width and height < min_height:
            return False, f"Ukuran terlalu kecil ({width}×{height})"
        if width < 180 or height < 100:
            return False, f"Dimensi ikon/strip kecil ({width}×{height})"
        aspect = width / max(height, 1)
        if height <= 140 and aspect >= 3.8:
            return False, f"Rasio banner iklan ({width}×{height})"

    return True, None


def extract_title_and_chapter(soup: BeautifulSoup, page_url: str) -> Tuple[str, str]:
    raw_heading = ""
    series_candidate = ""

    for sel in [".allc a", ".breadcrumb li:nth-last-child(2) a", ".chapter-header a", "a.series-link"]:
        node = soup.select_one(sel)
        if node and node.get_text(strip=True):
            txt = node.get_text(" ", strip=True)
            if txt.lower() not in ("home", "beranda", "manga", "manhwa", "manhua", "komik"):
                series_candidate = txt
                break

    for sel in ["h1.entry-title", ".headpost h1", "#chapter-heading", "h1", "meta[property='og:title']", "title"]:
        node = soup.select_one(sel)
        if not node:
            continue
        if node.name == "meta":
            raw_heading = (node.get("content") or "").strip()
        else:
            raw_heading = node.get_text(" ", strip=True)
        if raw_heading:
            break

    cleaned = re.sub(r"\s*[\|\-–—]\s*[^|\-–—]{2,40}$", "", raw_heading).strip()
    cleaned = re.sub(r"^(baca\s+(komik|manga|manhwa|manhua)\s+)", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s+(bahasa\s+indonesia|sub\s+indo|indo|indonesia|english\s+sub)$", "", cleaned, flags=re.IGNORECASE).strip()

    chap_match = re.search(
        r"\b(chapter|ch\.?|episode|ep\.?)\s*([0-9]+(?:\.[0-9]+)?(?:\s*[-–]\s*[0-9]+)?)\b",
        cleaned,
        flags=re.IGNORECASE,
    )

    if chap_match:
        prefix = cleaned[: chap_match.start()].strip(" -–—:|,")
        chap_num = chap_match.group(2).strip()
        chapter_title = f"Chapter {chap_num}"
        series_title = series_candidate or prefix
    else:
        path_parts = [p for p in urlparse(page_url).path.split("/") if p]
        slug = path_parts[-1] if path_parts else ""
        slug_match = re.search(r"^(.*?)[-_]?(?:chapter|ch|ep|episode)[-_]?([0-9]+(?:\.[0-9]+)?)", slug, re.IGNORECASE)
        if slug_match:
            series_from_slug = slug_match.group(1).replace("-", " ").replace("_", " ").strip().title()
            series_title = series_candidate or series_from_slug or cleaned
            chapter_title = f"Chapter {slug_match.group(2)}"
        else:
            series_title = series_candidate or cleaned or urlparse(page_url).netloc
            chapter_title = "Chapter 1"

    return (
        safe_filename(series_title, "Komik"),
        safe_filename(chapter_title, "Chapter"),
    )


def _extract_script_images(html: str, base_url: str) -> List[str]:
    found: List[str] = []
    ts_matches = re.findall(r"ts_reader\.run\(\s*(\{.*?\})\s*\)\s*;?", html, flags=re.DOTALL)
    for raw_json in ts_matches:
        try:
            data = json.loads(raw_json)
            sources = data.get("sources") or []
            if sources and isinstance(sources, list):
                imgs = sources[0].get("images") or []
                for u in imgs:
                    norm = normalize_image_url(str(u), base_url)
                    if norm:
                        found.append(norm)
        except Exception:
            pass

    if found:
        return found

    array_matches = re.findall(
        r'(?:images|chapter_?images|img_?list|page_?list|pages)\s*[:=]\s*\[([^\]]{40,})\]',
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    for block in array_matches:
        urls = re.findall(r'["\']((?:https?:)?//[^"\']+?\.(?:jpe?g|png|webp|avif)(?:\?[^"\']*)?)["\']', block, re.IGNORECASE)
        for raw_u in urls:
            raw_u = raw_u.replace("\\/", "/")
            norm = normalize_image_url(raw_u, base_url)
            if norm:
                found.append(norm)

    return found


def _extract_dom_images(soup: BeautifulSoup, base_url: str) -> List[Dict[str, Any]]:
    container = None
    for sel in READER_SELECTORS:
        nodes = soup.select(sel)
        if not nodes:
            continue
        img_count = sum(len(n.find_all(["img", "source"])) for n in nodes)
        if img_count >= 2:
            container = nodes[0] if len(nodes) == 1 else soup
            break

    search_root = container or soup
    raw_items: List[Dict[str, Any]] = []

    for img in search_root.find_all("img"):
        chosen_url = None
        for attr in LAZY_IMG_ATTRS:
            val = img.get(attr)
            if val:
                norm = normalize_image_url(val, base_url)
                if norm:
                    chosen_url = norm
                    break
        if not chosen_url and img.get("srcset"):
            best = parse_srcset_best(img.get("srcset", ""))
            chosen_url = normalize_image_url(best or "", base_url)

        if not chosen_url:
            parent = img.parent
            if parent and parent.name == "picture":
                for source in parent.find_all("source"):
                    best = parse_srcset_best(source.get("srcset") or source.get("data-srcset") or "")
                    norm = normalize_image_url(best or "", base_url)
                    if norm:
                        chosen_url = norm
                        break

        if not chosen_url:
            continue

        width = _parse_int(img.get("width"))
        height = _parse_int(img.get("height"))
        alt = (img.get("alt") or "").strip()
        raw_items.append({"url": chosen_url, "width": width, "height": height, "alt": alt})

    return raw_items


def _parse_int(val: Any) -> Optional[int]:
    if val is None:
        return None
    m = re.search(r"(\d+)", str(val))
    return int(m.group(1)) if m else None


def _looks_like_challenge_page(html: str, status_code: int) -> bool:
    if status_code not in (403, 429, 503):
        return False
    lower = (html or "")[:15000].lower()
    return any(sig in lower for sig in CHALLENGE_SIGNATURES)


def _dedupe_and_score(
    items: List[Dict[str, Any]],
    min_width: int = 280,
    min_height: int = 180,
) -> List[Dict[str, Any]]:
    seen = set()
    results: List[Dict[str, Any]] = []
    idx = 1
    for item in items:
        if len(results) >= MAX_IMAGES_PER_CHAPTER:
            break
        url = (item.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        width = item.get("width")
        height = item.get("height")
        alt = item.get("alt") or ""
        selected, reason = classify_image(
            url=url,
            width=width,
            height=height,
            alt=alt,
            min_width=min_width,
            min_height=min_height,
        )
        ext_match = IMAGE_EXT_RE.search(urlparse(url).path or "")
        fmt = ext_match.group(1).upper() if ext_match else "IMG"
        if fmt == "JPEG":
            fmt = "JPG"
        results.append(
            {
                "index": idx,
                "url": url,
                "width": width,
                "height": height,
                "format": fmt,
                "selected": selected,
                "filter_reason": reason,
            }
        )
        idx += 1
    return results


def _install_playwright_ssrf_guard(context: Any) -> None:
    """Intercept and abort any browser sub-request attempting to reach non-public / LAN / file URLs."""

    def _guard_route(route: Any) -> None:
        req_url = route.request.url
        if req_url.startswith(("data:", "blob:", "about:")):
            route.continue_()
            return
        try:
            validate_public_http_url(req_url)
            route.continue_()
        except Exception:
            route.abort()

    context.route("**/*", _guard_route)


def scan_chapter_fast(
    url: str,
    min_width: int = 280,
    min_height: int = 180,
    timeout: int = 20,
) -> Dict[str, Any]:
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    session = requests.Session()
    html, final_url, status_code = safe_fetch_html(session, url, headers=headers, timeout=timeout)

    if _looks_like_challenge_page(html, status_code):
        raise PermissionError(
            "Situs ini dilindungi halaman verifikasi anti-bot/Cloudflare. "
            "Buka halaman chapter tersebut di browser kamu, lalu klik ikon Ekstensi Browser KomikGrabber untuk mengirim/mendownload gambarnya langsung!"
        )
    if status_code >= 400:
        raise RuntimeError(f"Server tujuan mengembalikan HTTP {status_code}.")

    soup = BeautifulSoup(html, "lxml")
    series_title, chapter_title = extract_title_and_chapter(soup, final_url)

    script_urls = _extract_script_images(html, final_url)
    dom_items = _extract_dom_images(soup, final_url)

    combined: List[Dict[str, Any]] = [{"url": u, "width": None, "height": None, "alt": ""} for u in script_urls]
    combined.extend(dom_items)

    images = _dedupe_and_score(combined, min_width=min_width, min_height=min_height)
    cookies_dict = session.cookies.get_dict()

    return {
        "source_url": final_url,
        "referer": final_url,
        "user_agent": DEFAULT_USER_AGENT,
        "cookies": cookies_dict,
        "series_title": series_title,
        "chapter_title": chapter_title,
        "engine_used": "fast",
        "images": images,
    }


def scan_chapter_browser(
    url: str,
    min_width: int = 280,
    min_height: int = 180,
    auto_scroll: bool = True,
    timeout_ms: int = 35000,
) -> Dict[str, Any]:
    validated_url = validate_public_http_url(url)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = None
        for channel in (None, "chrome", "msedge"):
            try:
                browser = (
                    p.chromium.launch(headless=True, channel=channel)
                    if channel
                    else p.chromium.launch(headless=True)
                )
                break
            except Exception:
                continue
        if browser is None:
            raise RuntimeError("Playwright Chromium tidak ditemukan di sistem.")

        try:
            context = browser.new_context(
                user_agent=DEFAULT_USER_AGENT,
                viewport={"width": 1280, "height": 900},
                locale="id-ID",
                accept_downloads=False,
            )
            _install_playwright_ssrf_guard(context)
            page = context.new_page()
            response = page.goto(validated_url, wait_until="domcontentloaded", timeout=timeout_ms)
            status_code = response.status if response else 200
            page.wait_for_timeout(1200)

            html_head = page.content()
            if _looks_like_challenge_page(html_head, status_code):
                raise PermissionError(
                    "Situs ini menampilkan halaman verifikasi anti-bot/CAPTCHA. "
                    "Silakan buka chapter di browser Chrome/Edge kamu secara normal, lalu gunakan Ekstensi Browser KomikGrabber!"
                )

            if auto_scroll:
                page.evaluate(
                    """async () => {
                        const delay = (ms) => new Promise((res) => setTimeout(res, ms));
                        const lazyAttrs = ['data-lazy-src', 'data-src', 'data-original', 'data-url', 'data-cfsrc'];
                        document.querySelectorAll('img').forEach((img) => {
                            for (const attr of lazyAttrs) {
                                const val = img.getAttribute(attr);
                                if (val && (!img.src || img.src.startsWith('data:'))) {
                                    img.src = val.trim();
                                    break;
                                }
                            }
                            img.loading = 'eager';
                        });

                        let maxScroll = Math.min(document.body.scrollHeight || 30000, 180000);
                        const step = 850;
                        for (let y = 0; y < maxScroll; y += step) {
                            window.scrollTo(0, y);
                            await delay(90);
                            maxScroll = Math.min(document.body.scrollHeight || maxScroll, 180000);
                        }
                        window.scrollTo(0, document.body.scrollHeight);
                        await delay(800);
                        window.scrollTo(0, 0);
                    }"""
                )

            final_url = validate_public_http_url(page.url)
            final_html = page.content()
            dom_eval = page.evaluate(
                """(selectors) => {
                    let root = null;
                    for (const sel of selectors) {
                        const nodes = document.querySelectorAll(sel);
                        if (nodes.length === 1 && nodes[0].querySelectorAll('img').length >= 2) {
                            root = nodes[0];
                            break;
                        }
                    }
                    const target = root || document;
                    const lazyAttrs = ['data-lazy-src', 'data-src', 'data-original', 'data-url', 'data-cfsrc', 'src'];
                    const list = [];
                    target.querySelectorAll('img').forEach((img) => {
                        let u = img.currentSrc || '';
                        if (!u || u.startsWith('data:')) {
                            for (const a of lazyAttrs) {
                                const v = img.getAttribute(a);
                                if (v && !v.trim().startsWith('data:image/svg')) {
                                    u = v.trim();
                                    break;
                                }
                            }
                        }
                        const rect = img.getBoundingClientRect();
                        const w = img.naturalWidth || Math.round(rect.width) || 0;
                        const h = img.naturalHeight || Math.round(rect.height) || 0;
                        if (u) {
                            list.push({
                                url: u,
                                width: w || null,
                                height: h || null,
                                alt: img.alt || ''
                            });
                        }
                    });
                    return list;
                }""",
                READER_SELECTORS,
            )

            cookies_list = context.cookies()
            cookies_dict = {c["name"]: c["value"] for c in cookies_list if "name" in c and "value" in c}
        finally:
            browser.close()

    soup = BeautifulSoup(final_html, "lxml")
    series_title, chapter_title = extract_title_and_chapter(soup, final_url)

    script_urls = _extract_script_images(final_html, final_url)
    normalized_items: List[Dict[str, Any]] = [
        {"url": u, "width": None, "height": None, "alt": ""} for u in script_urls
    ]
    for entry in dom_eval:
        norm = normalize_image_url(entry.get("url") or "", final_url)
        if norm:
            normalized_items.append(
                {
                    "url": norm,
                    "width": entry.get("width"),
                    "height": entry.get("height"),
                    "alt": entry.get("alt") or "",
                }
            )

    images = _dedupe_and_score(normalized_items, min_width=min_width, min_height=min_height)
    return {
        "source_url": final_url,
        "referer": final_url,
        "user_agent": DEFAULT_USER_AGENT,
        "cookies": cookies_dict,
        "series_title": series_title,
        "chapter_title": chapter_title,
        "engine_used": "browser",
        "images": images,
    }


def scan_chapter(
    url: str,
    mode: str = "auto",
    min_width: int = 280,
    min_height: int = 180,
) -> Dict[str, Any]:
    validate_public_http_url(url)
    if mode == "browser":
        return scan_chapter_browser(url, min_width=min_width, min_height=min_height, auto_scroll=True)

    fast_result = scan_chapter_fast(url, min_width=min_width, min_height=min_height)
    selected_count = sum(1 for img in fast_result["images"] if img["selected"])

    if mode == "auto" and selected_count < 3:
        try:
            browser_result = scan_chapter_browser(
                url, min_width=min_width, min_height=min_height, auto_scroll=True
            )
            browser_selected = sum(1 for img in browser_result["images"] if img["selected"])
            if browser_selected >= selected_count:
                return browser_result
        except (PermissionError, SecurityError):
            raise
        except Exception:
            pass

    return fast_result


def extract_series_chapters(url: str, mode: str = "auto") -> Dict[str, Any]:
    validated_url = validate_public_http_url(url)
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8",
    }
    html = ""
    final_url = validated_url

    if mode != "browser":
        session = requests.Session()
        html, final_url, status_code = safe_fetch_html(session, validated_url, headers=headers, timeout=20)
        if _looks_like_challenge_page(html, status_code):
            raise PermissionError(
                "Halaman daftar chapter dilindungi verifikasi anti-bot. "
                "Buka halaman seri tersebut di browser dan gunakan fitur 'Batch TOC' pada Ekstensi KomikGrabber!"
            )
        if status_code >= 400:
            raise RuntimeError(f"Server tujuan mengembalikan HTTP {status_code}.")

    chapters = _parse_chapter_links(html, final_url) if html else []

    if mode == "browser" or (mode == "auto" and len(chapters) < 2):
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                try:
                    context = browser.new_context(user_agent=DEFAULT_USER_AGENT, accept_downloads=False)
                    _install_playwright_ssrf_guard(context)
                    page = context.new_page()
                    page.goto(validated_url, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(1500)
                    final_url = validate_public_http_url(page.url)
                    html = page.content()
                finally:
                    browser.close()
            chapters = _parse_chapter_links(html, final_url)
        except SecurityError:
            raise
        except Exception:
            if not chapters and mode == "browser":
                raise

    soup = BeautifulSoup(html, "lxml") if html else BeautifulSoup("", "lxml")
    series_title, _ = extract_title_and_chapter(soup, final_url)
    return {
        "series_url": final_url,
        "series_title": series_title,
        "chapters": chapters,
    }


def _parse_chapter_links(html: str, base_url: str) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(html, "lxml")
    chapter_selectors = [
        "#chapterlist a",
        ".eplister ul li a",
        ".wp-manga-chapter a",
        ".chapter-list a",
        ".list-chapter a",
        "#chapters a",
        "ul.main.version-chap li a",
    ]

    anchors = []
    for sel in chapter_selectors:
        found = soup.select(sel)
        if len(found) >= 2:
            anchors = found
            break

    if not anchors:
        anchors = soup.find_all("a", href=True)

    chap_re = re.compile(
        r"(?:chapter|ch\.?|episode|ep\.?)[\s\-_:/]*([0-9]+(?:\.[0-9]+)?)",
        re.IGNORECASE,
    )
    base_host = urlparse(base_url).netloc.lower()
    seen_urls = set()
    extracted: List[Dict[str, Any]] = []

    for a in anchors:
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)
        if parsed.scheme not in ("http", "https") or parsed.netloc.lower() != base_host:
            continue
        if full_url in seen_urls or full_url.rstrip("/") == base_url.rstrip("/"):
            continue

        text = a.get_text(" ", strip=True)
        m = chap_re.search(text) or chap_re.search(parsed.path)
        if not m:
            continue

        seen_urls.add(full_url)
        num_str = m.group(1)
        try:
            num_val = float(num_str)
        except ValueError:
            num_val = 0.0

        label = f"Chapter {num_str}"
        extracted.append(
            {
                "title": label,
                "raw_text": text[:90] or label,
                "number": num_val,
                "url": full_url,
            }
        )

    extracted.sort(key=lambda c: c["number"])
    return extracted
