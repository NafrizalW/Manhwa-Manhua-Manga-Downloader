(() => {
  if (window.__komikGrabberInjected) return;
  window.__komikGrabberInjected = true;

  const READER_SELECTORS = [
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
    ".entry-content",
    "article",
    "main"
  ];

  const LAZY_ATTRS = [
    "data-lazy-src",
    "data-src",
    "data-original",
    "data-url",
    "data-cfsrc",
    "data-echo",
    "data-img",
    "data-full-url",
    "src"
  ];

  const NOISE_RE = /(?:^|[/_.-])(logo|favicon|avatar|gravatar|icon|iklan|ads?|adserver|banner[-_]?ad|doubleclick|googlesyndication|histats|analytics|pixel|spinner|loader|loading|placeholder|blank\.gif|discord|saweria|trakteer|traktir|ko-fi|patreon|paypal|donate|telegram|whatsapp|facebook|twitter|wp-emoji|smilies|emoji|badge|rating)(?:[/_.-]|$)/i;

  function detectTitleAndChapter() {
    let seriesCandidate = "";
    const seriesSels = [".allc a", ".breadcrumb li:nth-last-child(2) a", ".chapter-header a", "a.series-link"];
    for (const sel of seriesSels) {
      const el = document.querySelector(sel);
      if (el && el.textContent.trim()) {
        const t = el.textContent.trim();
        if (!/^(home|beranda|manga|manhwa|manhua|komik)$/i.test(t)) {
          seriesCandidate = t;
          break;
        }
      }
    }

    let heading = "";
    for (const sel of ["h1.entry-title", ".headpost h1", "#chapter-heading", "h1"]) {
      const el = document.querySelector(sel);
      if (el && el.textContent.trim()) {
        heading = el.textContent.trim();
        break;
      }
    }
    if (!heading) heading = document.title || "";

    let cleaned = heading
      .replace(/\s*[|\-–—]\s*[^|\-–—]{2,40}$/, "")
      .replace(/^(baca\s+(komik|manga|manhwa|manhua)\s+)/i, "")
      .replace(/\s+(bahasa\s+indonesia|sub\s+indo|indo|indonesia)$/i, "")
      .trim();

    const m = cleaned.match(/\b(chapter|ch\.?|episode|ep\.?)\s*([0-9]+(?:\.[0-9]+)?)/i);
    let seriesTitle = seriesCandidate || cleaned || location.hostname;
    let chapterTitle = "Chapter 1";

    if (m) {
      const prefix = cleaned.slice(0, m.index).replace(/[-–—:|,\s]+$/, "").trim();
      seriesTitle = seriesCandidate || prefix || seriesTitle;
      chapterTitle = `Chapter ${m[2]}`;
    } else {
      const slug = location.pathname.split("/").filter(Boolean).pop() || "";
      const sm = slug.match(/^(.*?)[-_]?(?:chapter|ch|ep|episode)[-_]?([0-9]+(?:\.[0-9]+)?)/i);
      if (sm) {
        seriesTitle = seriesCandidate || sm[1].replace(/[-_]+/g, " ").trim() || seriesTitle;
        chapterTitle = `Chapter ${sm[2]}`;
      }
    }

    return {
      series_title: seriesTitle.slice(0, 100),
      chapter_title: chapterTitle.slice(0, 60)
    };
  }

  function unlockLazyAttributes() {
    document.querySelectorAll("img").forEach((img) => {
      for (const attr of LAZY_ATTRS) {
        if (attr === "src") continue;
        const val = img.getAttribute(attr);
        if (val && (!img.src || img.src.startsWith("data:image/svg") || img.src.length < 120)) {
          img.src = val.trim();
          break;
        }
      }
      img.loading = "eager";
    });
  }

  async function runAutoScroll() {
    let stopRequested = false;
    const badge = document.createElement("div");
    badge.style.cssText =
      "position:fixed;bottom:20px;right:20px;z-index:2147483647;background:#151a24;color:#e8ecf4;" +
      "border:1px solid #5b7cfa;border-radius:10px;padding:10px 14px;font:600 13px system-ui,sans-serif;" +
      "box-shadow:0 8px 24px rgba(0,0,0,0.45);display:flex;align-items:center;gap:10px;";
    const textSpan = document.createElement("span");
    textSpan.textContent = "KomikGrabber: Auto-Scroll memuat gambar...";
    const stopBtn = document.createElement("button");
    stopBtn.textContent = "Stop";
    stopBtn.style.cssText =
      "background:#ef4444;color:#fff;border:none;border-radius:6px;padding:4px 9px;cursor:pointer;font-weight:700;font-size:12px;";
    stopBtn.onclick = () => {
      stopRequested = true;
    };
    badge.appendChild(textSpan);
    badge.appendChild(stopBtn);
    document.body.appendChild(badge);

    const startY = window.scrollY;
    const delay = (ms) => new Promise((r) => setTimeout(r, ms));

    try {
      unlockLazyAttributes();
      let maxScroll = Math.min(document.documentElement.scrollHeight || document.body.scrollHeight || 30000, 220000);
      const step = Math.max(650, Math.floor(window.innerHeight * 0.85));

      for (let y = 0; y < maxScroll && !stopRequested; y += step) {
        window.scrollTo({ top: y, behavior: "instant" });
        const pct = Math.min(99, Math.round((y / Math.max(maxScroll, 1)) * 100));
        textSpan.textContent = `KomikGrabber: Memuat lazy-load (${pct}%)...`;
        await delay(95);
        unlockLazyAttributes();
        maxScroll = Math.min(document.documentElement.scrollHeight || document.body.scrollHeight || maxScroll, 220000);
      }
      if (!stopRequested) {
        window.scrollTo({ top: maxScroll, behavior: "instant" });
        await delay(650);
      }
      window.scrollTo({ top: startY, behavior: "instant" });
    } finally {
      badge.remove();
    }
  }

  function scanPageImages(minWidth = 280, minHeight = 180) {
    unlockLazyAttributes();

    let root = null;
    for (const sel of READER_SELECTORS) {
      const nodes = document.querySelectorAll(sel);
      if (nodes.length === 1 && nodes[0].querySelectorAll("img, canvas").length >= 2) {
        root = nodes[0];
        break;
      }
    }
    const target = root || document;
    const seen = new Set();
    const images = [];

    target.querySelectorAll("img, canvas").forEach((node) => {
      let url = "";
      let width = 0;
      let height = 0;
      let alt = "";

      if (node.tagName.toLowerCase() === "canvas") {
        width = node.width || node.clientWidth || 0;
        height = node.height || node.clientHeight || 0;
        if (width < minWidth || height < minHeight) return;
        try {
          url = node.toDataURL("image/jpeg", 0.92);
        } catch (_) {
          return;
        }
      } else {
        url = node.currentSrc || "";
        if (!url || url.startsWith("data:image/svg") || (url.startsWith("data:") && url.length < 2048)) {
          for (const attr of LAZY_ATTRS) {
            const v = node.getAttribute(attr);
            if (v && !v.trim().startsWith("data:image/svg")) {
              try {
                url = new URL(v.trim(), location.href).href;
                break;
              } catch (_) {}
            }
          }
        }
        const rect = node.getBoundingClientRect();
        width = node.naturalWidth || Math.round(rect.width) || 0;
        height = node.naturalHeight || Math.round(rect.height) || 0;
        alt = node.alt || "";
      }

      if (!url || url.startsWith("javascript:") || url.startsWith("about:")) return;
      if (url.startsWith("data:") && url.length < 2048) return;
      if (seen.has(url)) return;
      seen.add(url);

      let selected = true;
      let filterReason = null;
      const checkStr = `${url} ${alt}`;

      if (/\.svg(?:[?#]|$)/i.test(url)) {
        selected = false;
        filterReason = "Ikon SVG";
      } else if (NOISE_RE.test(checkStr)) {
        selected = false;
        filterReason = "Ikon / banner / sosial";
      } else if (width > 0 && height > 0) {
        if (width < minWidth && height < minHeight) {
          selected = false;
          filterReason = `Kecil (${width}×${height})`;
        } else if (width < 180 || height < 100) {
          selected = false;
          filterReason = `Strip kecil (${width}×${height})`;
        } else if (height <= 140 && width / Math.max(height, 1) >= 3.8) {
          selected = false;
          filterReason = `Banner iklan (${width}×${height})`;
        }
      }

      const extMatch = url.startsWith("data:image/jpeg")
        ? [null, "JPG"]
        : url.match(/\.(jpe?g|png|webp|avif|gif|bmp)(?:[?#].*)?$/i);
      let fmt = extMatch ? extMatch[1].toUpperCase() : "IMG";
      if (fmt === "JPEG") fmt = "JPG";

      images.push({
        index: images.length + 1,
        url,
        width: width || null,
        height: height || null,
        format: fmt,
        selected,
        filter_reason: filterReason
      });
    });

    const meta = detectTitleAndChapter();
    return {
      source_url: location.href,
      referer: location.href,
      series_title: meta.series_title,
      chapter_title: meta.chapter_title,
      images
    };
  }

  function scanChapterLinks() {
    const chapSels = [
      "#chapterlist a",
      ".eplister ul li a",
      ".wp-manga-chapter a",
      ".chapter-list a",
      ".list-chapter a",
      "#chapters a",
      "ul.main.version-chap li a"
    ];
    let anchors = [];
    for (const sel of chapSels) {
      const found = Array.from(document.querySelectorAll(sel));
      if (found.length >= 2) {
        anchors = found;
        break;
      }
    }
    if (anchors.length === 0) {
      anchors = Array.from(document.querySelectorAll("a[href]"));
    }

    const chapRe = /(?:chapter|ch\.?|episode|ep\.?)[\s\-_:/]*([0-9]+(?:\.[0-9]+)?)/i;
    const seen = new Set();
    const chapters = [];

    for (const a of anchors) {
      let fullUrl = "";
      try {
        fullUrl = new URL(a.getAttribute("href"), location.href).href;
      } catch (_) {
        continue;
      }
      if (!fullUrl.startsWith("http") || seen.has(fullUrl) || fullUrl.replace(/\/$/, "") === location.href.replace(/\/$/, "")) {
        continue;
      }
      const text = (a.textContent || "").replace(/\s+/g, " ").trim();
      const m = text.match(chapRe) || fullUrl.match(chapRe);
      if (!m) continue;

      seen.add(fullUrl);
      const num = parseFloat(m[1]) || 0;
      chapters.push({
        title: `Chapter ${m[1]}`,
        number: num,
        url: fullUrl
      });
    }

    chapters.sort((a, b) => a.number - b.number);
    const meta = detectTitleAndChapter();
    return {
      series_title: meta.series_title,
      series_url: location.href,
      chapters
    };
  }

  async function fetchInPageContext(url) {
    if (url.startsWith("data:")) return url;
    const resp = await fetch(url, { credentials: "include" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const blob = await resp.blob();
    return await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onloadend = () => resolve(reader.result);
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || !msg.action) return false;

    if (msg.action === "SCAN_FAST") {
      sendResponse({ ok: true, data: scanPageImages(msg.minWidth || 280, 180) });
      return false;
    }

    if (msg.action === "AUTO_SCROLL_AND_SCAN") {
      runAutoScroll()
        .then(() => {
          sendResponse({ ok: true, data: scanPageImages(msg.minWidth || 280, 180) });
        })
        .catch((err) => {
          sendResponse({ ok: false, error: err.message });
        });
      return true;
    }

    if (msg.action === "SCAN_CHAPTER_LIST") {
      sendResponse({ ok: true, data: scanChapterLinks() });
      return false;
    }

    if (msg.action === "FETCH_IMAGE_DATA_URL") {
      fetchInPageContext(msg.url)
        .then((dataUrl) => sendResponse({ ok: true, dataUrl }))
        .catch((err) => sendResponse({ ok: false, error: err.message }));
      return true;
    }

    return false;
  });
})();
