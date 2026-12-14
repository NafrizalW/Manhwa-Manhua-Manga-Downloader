const SERVER_URL = "http://127.0.0.1:8765";

let serverOnline = false;
let currentTabId = null;
let currentScan = null;
let tocData = null;

function setMsg(text) {
  const el = document.getElementById("statusMsg");
  if (!text) {
    el.classList.add("hidden");
    return;
  }
  el.textContent = text;
  el.classList.remove("hidden");
}

function escapeXml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

function isSafePreviewSrc(url) {
  return typeof url === "string" && /^(https?:\/\/|data:image\/(jpeg|png|webp|gif|bmp)|blob:)/i.test(url);
}

async function checkServer() {
  const badge = document.getElementById("serverStatus");
  try {
    const res = await fetch(`${SERVER_URL}/api/health`);
    const json = await res.json();
    serverOnline = Boolean(json && json.ok);
  } catch (_) {
    serverOnline = false;
  }

  if (serverOnline) {
    badge.textContent = "● Server Lokal Terhubung";
    badge.className = "status online";
  } else {
    badge.textContent = "● Mode Mandiri (Server belum aktif)";
    badge.className = "status offline";
  }
}

async function ensureContentScript() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) {
    throw new Error("Tidak ada tab aktif yang terdeteksi.");
  }
  if (tab.url && !tab.url.startsWith("http://") && !tab.url.startsWith("https://")) {
    throw new Error("Buka tab situs manga/manhwa (http/https) terlebih dahulu.");
  }
  currentTabId = tab.id;
  await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    files: ["content.js"],
  });
  return tab.id;
}

async function runTabAction(action) {
  setMsg(action === "AUTO_SCROLL_AND_SCAN" ? "Auto-scroll & memindai gambar di tab..." : "Memindai halaman...");
  try {
    const tabId = await ensureContentScript();
    const resp = await chrome.tabs.sendMessage(tabId, { action, minWidth: 260 });
    if (!resp || !resp.ok) {
      throw new Error((resp && resp.error) || "Gagal membaca halaman.");
    }
    setMsg("");
    return resp.data;
  } catch (err) {
    setMsg(`Info: ${err.message}`);
    return null;
  }
}

function renderImagesPanel(data) {
  currentScan = data;
  document.getElementById("chaptersSection").classList.add("hidden");
  document.getElementById("imagesSection").classList.remove("hidden");

  document.getElementById("seriesInput").value = data.series_title || "Komik";
  document.getElementById("chapterInput").value = data.chapter_title || "Chapter 1";
  refreshThumbList();
}

function refreshThumbList() {
  const list = document.getElementById("thumbList");
  list.textContent = "";
  if (!currentScan) return;

  let selCount = 0;
  currentScan.images.forEach((img, idx) => {
    if (img.selected) selCount++;
    const row = document.createElement("div");
    row.className = `thumb-item ${img.selected ? "active" : ""}`;
    const dim = img.width && img.height ? `${img.width}×${img.height}` : "Auto";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = Boolean(img.selected);

    const thumb = document.createElement("img");
    thumb.loading = "lazy";
    if (isSafePreviewSrc(img.url)) {
      thumb.src = img.url;
    }

    const info = document.createElement("div");
    info.className = "thumb-info";

    const title = document.createElement("div");
    title.className = "thumb-title";
    title.textContent = `#${String(idx + 1).padStart(2, "0")} • ${dim} • ${img.format || "IMG"}`;

    const sub = document.createElement("div");
    sub.className = `thumb-sub ${img.filter_reason ? "warn" : ""}`;
    sub.textContent = img.filter_reason ? `Disaring: ${img.filter_reason}` : String(img.url || "");

    info.appendChild(title);
    info.appendChild(sub);

    row.appendChild(cb);
    row.appendChild(thumb);
    row.appendChild(info);

    row.addEventListener("click", () => {
      img.selected = !img.selected;
      refreshThumbList();
    });
    list.appendChild(row);
  });

  document.getElementById("countInfo").textContent = `${selCount} / ${currentScan.images.length} gambar dipilih`;
}

async function resolveImagesForServer(selectedItems) {
  const forceTabFetch = document.getElementById("chkFetchInTab")?.checked;
  const urls = [];
  for (let idx = 0; idx < selectedItems.length; idx++) {
    const item = selectedItems[idx];
    if (item.url.startsWith("blob:") || (forceTabFetch && !item.url.startsWith("data:"))) {
      setMsg(`Mengambil halaman ${idx + 1}/${selectedItems.length} dari sesi tab...`);
      const resp = await chrome.tabs.sendMessage(currentTabId, {
        action: "FETCH_IMAGE_DATA_URL",
        url: item.url,
      });
      if (resp && resp.ok && resp.dataUrl) {
        urls.push(resp.dataUrl);
        continue;
      }
    }
    urls.push(item.url);
  }
  return urls;
}

async function handleSendToQueue() {
  if (!currentScan) return;
  await checkServer();
  if (!serverOnline) {
    setMsg("Server lokal belum jalan. Jalankan run_app.bat dulu, atau klik 'ZIP/CBZ Langsung' di bawah!");
    return;
  }

  const chosen = currentScan.images.filter((i) => i.selected);
  if (chosen.length === 0) {
    setMsg("Pilih minimal 1 gambar.");
    return;
  }

  const formats = Array.from(document.querySelectorAll('input[name="fmt"]:checked')).map((e) => e.value);
  if (formats.length === 0) {
    setMsg("Centang minimal 1 format output (Folder/ZIP/CBZ/PDF).");
    return;
  }

  setMsg("Mengirim daftar halaman ke Server Lokal...");
  const imageUrls = await resolveImagesForServer(chosen);

  const res = await fetch(`${SERVER_URL}/api/queue/add`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      series_title: document.getElementById("seriesInput").value.trim() || "Komik",
      chapter_title: document.getElementById("chapterInput").value.trim() || "Chapter 1",
      chapter_url: currentScan.source_url,
      referer: currentScan.referer,
      image_urls: imageUrls,
      output_formats: formats,
      convert_to: document.getElementById("convertSelect").value,
    }),
  });
  const json = await res.json();
  if (json.ok) {
    setMsg("✅ Berhasil masuk antrean download! Klik tombol Dashboard di kanan atas untuk melihat progres.");
  } else {
    setMsg(`Gagal: ${json.error}`);
  }
}

async function handleSendPreview() {
  if (!currentScan) return;
  await checkServer();
  if (!serverOnline) {
    setMsg("Jalankan run_app.bat terlebih dahulu untuk membuka Dashboard Web Lokal.");
    return;
  }
  setMsg("Membuka Preview di Dashboard...");
  const res = await fetch(`${SERVER_URL}/api/bridge/draft`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      source_url: currentScan.source_url,
      referer: currentScan.referer,
      series_title: document.getElementById("seriesInput").value.trim() || "Komik",
      chapter_title: document.getElementById("chapterInput").value.trim() || "Chapter 1",
      images: currentScan.images,
    }),
  });
  const json = await res.json();
  if (json.ok && json.dashboard_url) {
    chrome.tabs.create({ url: json.dashboard_url });
  }
}

async function convertDataUrl(dataUrl, convertTo) {
  if (convertTo === "original") {
    const resp = await fetch(dataUrl);
    const buf = new Uint8Array(await resp.arrayBuffer());
    let ext = "jpg";
    if (dataUrl.startsWith("data:image/png")) ext = "png";
    else if (dataUrl.startsWith("data:image/webp")) ext = "webp";
    return { bytes: buf, ext };
  }

  const imgBlob = await (await fetch(dataUrl)).blob();
  const bitmap = await createImageBitmap(imgBlob);
  const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
  const ctx = canvas.getContext("2d");
  if (convertTo === "jpg") {
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, bitmap.width, bitmap.height);
  }
  ctx.drawImage(bitmap, 0, 0);
  bitmap.close();

  const mime = convertTo === "png" ? "image/png" : "image/jpeg";
  const outBlob = await canvas.convertToBlob({ type: mime, quality: 0.92 });
  return {
    bytes: new Uint8Array(await outBlob.arrayBuffer()),
    ext: convertTo === "png" ? "png" : "jpg",
  };
}

async function handleStandaloneZip() {
  if (!currentScan) return;
  const chosen = currentScan.images.filter((i) => i.selected);
  if (chosen.length === 0) {
    setMsg("Pilih minimal 1 gambar.");
    return;
  }

  const convertTo = document.getElementById("convertSelect").value;
  const formats = Array.from(document.querySelectorAll('input[name="fmt"]:checked')).map((e) => e.value);
  const useCbz = formats.includes("cbz") && !formats.includes("zip");

  const series = (document.getElementById("seriesInput").value.trim() || "Komik").replace(/[<>:"/\\|?*]/g, " ").trim();
  const chapter = (document.getElementById("chapterInput").value.trim() || "Chapter 1").replace(/[<>:"/\\|?*]/g, " ").trim();
  const digits = Math.max(3, String(chosen.length).length);

  const zipEntries = [];
  for (let i = 0; i < chosen.length; i++) {
    setMsg(`Mengambil & memproses halaman ${i + 1}/${chosen.length}...`);
    const item = chosen[i];
    let dataUrl = item.url;
    if (!dataUrl.startsWith("data:")) {
      const tabResp = await chrome.tabs.sendMessage(currentTabId, {
        action: "FETCH_IMAGE_DATA_URL",
        url: item.url,
      });
      if (!tabResp || !tabResp.ok) {
        continue;
      }
      dataUrl = tabResp.dataUrl;
    }
    const { bytes, ext } = await convertDataUrl(dataUrl, convertTo);
    const filename = `${String(i + 1).padStart(digits, "0")}.${ext}`;
    zipEntries.push({ name: filename, data: bytes });
  }

  if (zipEntries.length === 0) {
    setMsg("Gagal mengambil gambar dari tab.");
    return;
  }

  if (useCbz) {
    const xml =
      `<?xml version="1.0" encoding="utf-8"?>\n` +
      `<ComicInfo><Series>${escapeXml(series)}</Series><Title>${escapeXml(chapter)}</Title>` +
      `<PageCount>${zipEntries.length}</PageCount><Manga>Yes</Manga></ComicInfo>`;
    zipEntries.push({ name: "ComicInfo.xml", data: xml });
  }

  setMsg("Menyusun file arsip...");
  const archiveBlob = window.buildZipBlob(zipEntries);
  const blobUrl = URL.createObjectURL(archiveBlob);
  const extOut = useCbz ? "cbz" : "zip";

  await chrome.downloads.download({
    url: blobUrl,
    filename: `${series} - ${chapter}.${extOut}`,
    saveAs: false,
  });
  setMsg(`✅ Selesai! ${series} - ${chapter}.${extOut} berhasil diunduh.`);
}

function renderTocPanel(data) {
  tocData = {
    series_title: data.series_title || "Komik",
    chapters: (data.chapters || []).map((c) => ({ ...c, selected: true })),
  };
  document.getElementById("imagesSection").classList.add("hidden");
  document.getElementById("chaptersSection").classList.remove("hidden");
  document.getElementById("tocSeriesInput").value = tocData.series_title;
  refreshTocList();
}

function refreshTocList() {
  const list = document.getElementById("tocList");
  list.textContent = "";
  if (!tocData) return;

  let count = 0;
  tocData.chapters.forEach((ch) => {
    if (ch.selected) count++;
    const row = document.createElement("label");
    row.className = "toc-item";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = Boolean(ch.selected);
    cb.addEventListener("change", (e) => {
      ch.selected = e.target.checked;
      refreshTocList();
    });

    const span = document.createElement("span");
    span.textContent = String(ch.title || "");

    row.appendChild(cb);
    row.appendChild(span);
    list.appendChild(row);
  });
  document.getElementById("tocCountInfo").textContent = `${count} / ${tocData.chapters.length} chapter dipilih`;
}

document.getElementById("btnAutoScrollScan").addEventListener("click", async () => {
  const data = await runTabAction("AUTO_SCROLL_AND_SCAN");
  if (data) renderImagesPanel(data);
});
document.getElementById("btnFastScan").addEventListener("click", async () => {
  const data = await runTabAction("SCAN_FAST");
  if (data) renderImagesPanel(data);
});
document.getElementById("btnScanChapters").addEventListener("click", async () => {
  const data = await runTabAction("SCAN_CHAPTER_LIST");
  if (data) {
    if (!data.chapters || data.chapters.length === 0) {
      setMsg("Tidak ditemukan daftar link chapter di halaman ini.");
      return;
    }
    renderTocPanel(data);
  }
});

document.getElementById("btnAll").addEventListener("click", () => {
  if (!currentScan) return;
  currentScan.images.forEach((i) => {
    if (!i.filter_reason) i.selected = true;
  });
  refreshThumbList();
});
document.getElementById("btnNone").addEventListener("click", () => {
  if (!currentScan) return;
  currentScan.images.forEach((i) => (i.selected = false));
  refreshThumbList();
});

document.getElementById("btnSendQueue").addEventListener("click", handleSendToQueue);
document.getElementById("btnSendPreview").addEventListener("click", handleSendPreview);
document.getElementById("btnStandaloneZip").addEventListener("click", handleStandaloneZip);

document.getElementById("btnTocAll").addEventListener("click", () => {
  if (!tocData) return;
  tocData.chapters.forEach((c) => (c.selected = true));
  refreshTocList();
});
document.getElementById("btnTocNone").addEventListener("click", () => {
  if (!tocData) return;
  tocData.chapters.forEach((c) => (c.selected = false));
  refreshTocList();
});
document.getElementById("btnQueueBatchServer").addEventListener("click", async () => {
  if (!tocData) return;
  await checkServer();
  if (!serverOnline) {
    setMsg("Server lokal belum aktif. Jalankan run_app.bat terlebih dahulu untuk Batch Download.");
    return;
  }
  const chosen = tocData.chapters.filter((c) => c.selected);
  if (chosen.length === 0) {
    setMsg("Pilih minimal 1 chapter.");
    return;
  }
  const series = document.getElementById("tocSeriesInput").value.trim() || "Komik";
  const res = await fetch(`${SERVER_URL}/api/queue/add`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      output_formats: ["folder", "zip", "pdf"],
      convert_to: "jpg",
      jobs: chosen.map((c) => ({
        series_title: series,
        chapter_title: c.title,
        chapter_url: c.url,
      })),
    }),
  });
  const json = await res.json();
  if (json.ok) {
    setMsg(`✅ ${json.added_count} chapter berhasil masuk antrean Server Lokal!`);
  }
});

document.getElementById("btnOpenDashboard").addEventListener("click", () => {
  chrome.tabs.create({ url: SERVER_URL });
});

(async () => {
  await checkServer();
  const data = await runTabAction("SCAN_FAST");
  if (data && data.images && data.images.length > 0) {
    renderImagesPanel(data);
  }
})();
