const state = {
  currentScan: null,
  tocChapters: [],
  downloadDir: "",
};

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

function showAlert(elId, msg, isInfo = false) {
  const el = document.getElementById(elId);
  if (!msg) {
    el.classList.add("hidden");
    return;
  }
  el.textContent = msg;
  el.classList.toggle("info", isInfo);
  el.classList.remove("hidden");
}

function getCheckedValues(name) {
  return Array.from(document.querySelectorAll(`input[name="${name}"]:checked`)).map((el) => el.value);
}

function proxyImgUrl(url, referer) {
  if (url.startsWith("data:image/")) return url;
  const params = new URLSearchParams({ url, referer: referer || "" });
  return `/api/proxy-image?${params.toString()}`;
}

async function handleScanChapter() {
  const url = document.getElementById("chapterUrl").value.trim();
  const mode = document.getElementById("scanMode").value;
  const minWidth = parseInt(document.getElementById("minWidthInput").value || "280", 10);

  if (!url) {
    showAlert("scanAlert", "Tempel URL chapter komik terlebih dahulu.");
    return;
  }

  const btn = document.getElementById("btnScanChapter");
  btn.disabled = true;
  btn.textContent = "⏳ Memindai...";
  showAlert("scanAlert", "Sedang memindai halaman & memuat gambar lazy-load...", true);

  try {
    const res = await fetch("/api/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, mode, min_width: minWidth, min_height: 180 }),
    });
    const json = await res.json();
    if (!json.ok) {
      showAlert("scanAlert", json.error || "Gagal memindai halaman.");
      return;
    }
    showAlert("scanAlert", "");
    loadScanData(json.data);
  } catch (err) {
    showAlert("scanAlert", `Kesalahan koneksi server lokal: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "⚡ Scan Gambar";
  }
}

function loadScanData(data) {
  state.currentScan = data;
  document.getElementById("previewWorkspace").classList.remove("hidden");
  document.getElementById("seriesTitleInput").value = data.series_title || "Komik";
  document.getElementById("chapterTitleInput").value = data.chapter_title || "Chapter 1";
  if (data.source_url) {
    document.getElementById("chapterUrl").value = data.source_url;
  }

  const engineLabels = {
    fast: "Engine: Fast HTML/Script",
    browser: "Engine: Browser Auto-Scroll",
    extension: "Sumber: Ekstensi Browser",
  };
  document.getElementById("engineBadge").textContent = engineLabels[data.engine_used] || `Engine: ${data.engine_used}`;

  renderImageGrid();
}

function renderImageGrid() {
  const grid = document.getElementById("imageGrid");
  grid.innerHTML = "";
  if (!state.currentScan || !state.currentScan.images) return;

  const showFiltered = document.getElementById("toggleShowFiltered").checked;
  const images = state.currentScan.images;
  const referer = state.currentScan.referer || state.currentScan.source_url || "";

  let selectedCount = 0;
  let filteredOutCount = 0;

  images.forEach((img, idx) => {
    if (img.selected) selectedCount++;
    if (img.filter_reason) filteredOutCount++;

    if (!showFiltered && img.filter_reason && !img.selected) {
      return;
    }

    const card = document.createElement("div");
    card.className = `img-card ${img.selected ? "selected" : ""} ${img.filter_reason ? "filtered-out" : ""}`;

    const dimText = img.width && img.height ? `${img.width}×${img.height}` : "Auto";
    const srcUrl = proxyImgUrl(img.url, referer);

    card.innerHTML = `
      <div class="img-thumb-wrap">
        <img src="${srcUrl}" loading="lazy" alt="Page ${idx + 1}" />
        <div class="img-badge-top">
          <span class="page-num">#${String(idx + 1).padStart(2, "0")}</span>
          <button type="button" class="zoom-btn" title="Perbesar gambar">🔍</button>
        </div>
      </div>
      <div class="img-meta">
        <div class="img-meta-row">
          <span>${dimText} • ${img.format || "IMG"}</span>
          <input type="checkbox" ${img.selected ? "checked" : ""} />
        </div>
        ${img.filter_reason ? `<div class="filter-reason">⚠️ ${img.filter_reason}</div>` : ""}
      </div>
    `;

    card.addEventListener("click", (e) => {
      if (e.target.classList.contains("zoom-btn")) {
        openLightbox(srcUrl, `Halaman #${idx + 1} (${dimText})`);
        return;
      }
      img.selected = !img.selected;
      renderImageGrid();
    });

    grid.appendChild(card);
  });

  document.getElementById("statsSummary").textContent = `${selectedCount} dari ${images.length} gambar dipilih`;
  document.getElementById("filteredSummary").textContent =
    filteredOutCount > 0 ? `• ${filteredOutCount} iklan/ikon disaring otomatis` : "";
  document.getElementById("selectedCountBtn").textContent = String(selectedCount);
}

async function handleDownloadSelected() {
  if (!state.currentScan) return;
  const selectedUrls = state.currentScan.images.filter((i) => i.selected).map((i) => i.url);
  if (selectedUrls.length === 0) {
    alert("Pilih minimal 1 gambar komik untuk didownload.");
    return;
  }

  const formats = getCheckedValues("outFmt");
  if (formats.length === 0) {
    alert("Pilih minimal 1 format simpan (Folder, ZIP, CBZ, atau PDF).");
    return;
  }

  const payload = {
    series_title: document.getElementById("seriesTitleInput").value.trim() || "Komik",
    chapter_title: document.getElementById("chapterTitleInput").value.trim() || "Chapter 1",
    chapter_url: state.currentScan.source_url || "",
    referer: state.currentScan.referer || state.currentScan.source_url || "",
    cookies: state.currentScan.cookies || {},
    image_urls: selectedUrls,
    output_formats: formats,
    convert_to: document.getElementById("convertSelect").value,
  };

  const btn = document.getElementById("btnDownloadSelected");
  btn.disabled = true;
  try {
    const res = await fetch("/api/queue/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const json = await res.json();
    if (!json.ok) {
      alert(json.error || "Gagal menambahkan ke antrean.");
      return;
    }
    await refreshQueue();
  } finally {
    btn.disabled = false;
  }
}

function openLightbox(src, caption) {
  document.getElementById("lightboxImg").src = src;
  document.getElementById("lightboxCaption").textContent = caption;
  document.getElementById("lightboxModal").classList.remove("hidden");
}

document.getElementById("btnCloseModal").addEventListener("click", () => {
  document.getElementById("lightboxModal").classList.add("hidden");
});
document.getElementById("modalBackdrop").addEventListener("click", () => {
  document.getElementById("lightboxModal").classList.add("hidden");
});

async function handleFetchChapters() {
  const url = document.getElementById("seriesTocUrl").value.trim();
  if (!url) {
    showAlert("tocAlert", "Masukkan URL halaman utama seri komik.");
    return;
  }

  const btn = document.getElementById("btnFetchChapters");
  btn.disabled = true;
  btn.textContent = "⏳ Mengambil...";
  showAlert("tocAlert", "Mendeteksi daftar chapter...", true);

  try {
    const res = await fetch("/api/chapters", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, mode: document.getElementById("batchScanMode").value }),
    });
    const json = await res.json();
    if (!json.ok) {
      showAlert("tocAlert", json.error || "Gagal mengambil daftar chapter.");
      return;
    }
    const chapters = json.data.chapters || [];
    if (chapters.length === 0) {
      showAlert("tocAlert", "Tidak ditemukan daftar link chapter pada halaman tersebut.");
      return;
    }
    showAlert("tocAlert", "");
    state.tocChapters = chapters.map((c) => ({ ...c, selected: true }));
    document.getElementById("tocSeriesTitle").value = json.data.series_title || "Komik";
    document.getElementById("tocResults").classList.remove("hidden");
    renderTocList();
  } catch (err) {
    showAlert("tocAlert", `Kesalahan: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "📋 Ambil Daftar Chapter";
  }
}

function renderTocList() {
  const container = document.getElementById("chapterListGrid");
  container.innerHTML = "";

  state.tocChapters.forEach((ch) => {
    const label = document.createElement("label");
    label.className = "chap-item";
    label.innerHTML = `
      <input type="checkbox" ${ch.selected ? "checked" : ""} />
      <span>${ch.title}</span>
    `;
    label.querySelector("input").addEventListener("change", (e) => {
      ch.selected = e.target.checked;
      updateTocCount();
    });
    container.appendChild(label);
  });

  updateTocCount();
}

function updateTocCount() {
  const count = state.tocChapters.filter((c) => c.selected).length;
  document.getElementById("tocCountLabel").textContent = `${count} dari ${state.tocChapters.length} chapter dipilih`;
}

async function queueBatchJobs(jobsList) {
  const formats = getCheckedValues("batchFmt");
  if (formats.length === 0) {
    alert("Pilih minimal 1 format hasil simpan pada Pengaturan Output Batch.");
    return;
  }

  const res = await fetch("/api/queue/add", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      output_formats: formats,
      convert_to: document.getElementById("batchConvertSelect").value,
      scan_mode: document.getElementById("batchScanMode").value,
      jobs: jobsList,
    }),
  });
  const json = await res.json();
  if (!json.ok) {
    alert(json.error || "Gagal menambahkan antrean batch.");
    return;
  }
  await refreshQueue();
}

async function refreshQueue() {
  try {
    const res = await fetch("/api/queue");
    const json = await res.json();
    if (!json.ok) return;

    state.downloadDir = json.download_dir || "";
    document.getElementById("downloadDirLabel").textContent = state.downloadDir;

    const listEl = document.getElementById("queueList");
    const jobs = json.jobs || [];
    if (jobs.length === 0) {
      listEl.innerHTML = `<div class="empty-state">Belum ada antrean download. Scan chapter atau kirim dari Ekstensi Browser!</div>`;
      return;
    }

    listEl.innerHTML = "";
    jobs.forEach((job) => {
      const pct =
        job.progress_total > 0
          ? Math.min(100, Math.round((job.progress_current / job.progress_total) * 100))
          : job.status === "completed"
          ? 100
          : 12;

      const statusLabels = {
        queued: "Antre",
        scanning: "Scan",
        downloading: "Unduh",
        packaging: "Proses",
        completed: "Selesai",
        failed: "Gagal",
      };

      const card = document.createElement("div");
      card.className = "job-card";

      let actionButtons = "";
      if (job.status === "completed" && job.outputs) {
        if (job.series_dir || job.outputs.folder) {
          const targetPath = (job.outputs.folder || job.series_dir).replace(/\\/g, "\\\\");
          actionButtons += `<button class="dl-chip" onclick="openLocalPath('${targetPath}')">📂 Folder</button>`;
        }
        ["pdf", "cbz", "zip"].forEach((fmt) => {
          if (job.outputs[fmt]) {
            actionButtons += `<a class="dl-chip" href="/api/download-file?job_id=${job.id}&fmt=${fmt}">⬇️ ${fmt.toUpperCase()}</a>`;
          }
        });
      }
      if (["queued", "completed", "failed"].includes(job.status)) {
        actionButtons += `<button class="dl-chip" onclick="removeJob('${job.id}')">✕</button>`;
      }

      card.innerHTML = `
        <div class="job-top">
          <div>
            <div class="job-title">${escapeHtml(job.series_title)} — ${escapeHtml(job.chapter_title)}</div>
            <div class="job-sub">${escapeHtml(job.message || "")}</div>
          </div>
          <span class="job-status st-${job.status}">${statusLabels[job.status] || job.status}</span>
        </div>
        <div class="progress-track">
          <div class="progress-fill" style="width: ${pct}%"></div>
        </div>
        ${actionButtons ? `<div class="job-actions">${actionButtons}</div>` : ""}
      `;
      listEl.appendChild(card);
    });
  } catch (_) {}
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

window.openLocalPath = async function (pathStr) {
  await fetch("/api/open-folder", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: pathStr || "" }),
  });
};

window.removeJob = async function (jobId) {
  await fetch(`/api/queue/${jobId}`, { method: "DELETE" });
  await refreshQueue();
};

document.getElementById("btnScanChapter").addEventListener("click", handleScanChapter);
document.getElementById("chapterUrl").addEventListener("keydown", (e) => {
  if (e.key === "Enter") handleScanChapter();
});
document.getElementById("toggleShowFiltered").addEventListener("change", renderImageGrid);
document.getElementById("btnSelectAll").addEventListener("click", () => {
  if (!state.currentScan) return;
  const showFiltered = document.getElementById("toggleShowFiltered").checked;
  state.currentScan.images.forEach((img) => {
    if (showFiltered || !img.filter_reason) img.selected = true;
  });
  renderImageGrid();
});
document.getElementById("btnDeselectAll").addEventListener("click", () => {
  if (!state.currentScan) return;
  state.currentScan.images.forEach((img) => (img.selected = false));
  renderImageGrid();
});
document.getElementById("btnInvertSelection").addEventListener("click", () => {
  if (!state.currentScan) return;
  state.currentScan.images.forEach((img) => (img.selected = !img.selected));
  renderImageGrid();
});
document.getElementById("btnDownloadSelected").addEventListener("click", handleDownloadSelected);

document.getElementById("btnFetchChapters").addEventListener("click", handleFetchChapters);
document.getElementById("btnTocAll").addEventListener("click", () => {
  state.tocChapters.forEach((c) => (c.selected = true));
  renderTocList();
});
document.getElementById("btnTocNone").addEventListener("click", () => {
  state.tocChapters.forEach((c) => (c.selected = false));
  renderTocList();
});
document.getElementById("btnApplyRange").addEventListener("click", () => {
  const from = parseFloat(document.getElementById("rangeFrom").value);
  const to = parseFloat(document.getElementById("rangeTo").value);
  state.tocChapters.forEach((c) => {
    const okFrom = Number.isNaN(from) || c.number >= from;
    const okTo = Number.isNaN(to) || c.number <= to;
    c.selected = okFrom && okTo;
  });
  renderTocList();
});
document.getElementById("btnQueueTocChapters").addEventListener("click", async () => {
  const chosen = state.tocChapters.filter((c) => c.selected);
  if (chosen.length === 0) {
    alert("Pilih minimal 1 chapter terlebih dahulu.");
    return;
  }
  const seriesTitle = document.getElementById("tocSeriesTitle").value.trim() || "Komik";
  await queueBatchJobs(
    chosen.map((c) => ({
      series_title: seriesTitle,
      chapter_title: c.title,
      chapter_url: c.url,
    }))
  );
});

document.getElementById("btnQueueManualUrls").addEventListener("click", async () => {
  const raw = document.getElementById("batchUrlsTextarea").value;
  const seriesTitle = document.getElementById("manualBatchSeries").value.trim();
  const urls = raw
    .split(/\r?\n/)
    .map((u) => u.trim())
    .filter((u) => u.startsWith("http://") || u.startsWith("https://"));

  if (urls.length === 0) {
    alert("Masukkan minimal 1 URL chapter yang diawali http:// atau https://");
    return;
  }
  await queueBatchJobs(
    urls.map((u) => ({
      series_title: seriesTitle,
      chapter_url: u,
    }))
  );
  document.getElementById("batchUrlsTextarea").value = "";
});

document.getElementById("btnClearFinished").addEventListener("click", async () => {
  await fetch("/api/queue/clear", { method: "POST" });
  await refreshQueue();
});

document.getElementById("btnOpenRootFolder").addEventListener("click", () => window.openLocalPath(""));
document.getElementById("btnOpenExtensionFolder").addEventListener("click", async () => {
  const extDir = state.downloadDir ? state.downloadDir.replace(/[\\/]downloads$/i, "\\extension") : "";
  await window.openLocalPath(extDir);
});

async function initApp() {
  await refreshQueue();
  setInterval(refreshQueue, 1800);

  const params = new URLSearchParams(window.location.search);
  const draftId = params.get("draft");
  if (draftId) {
    try {
      const res = await fetch(`/api/bridge/draft/${encodeURIComponent(draftId)}`);
      const json = await res.json();
      if (json.ok && json.data) {
        loadScanData(json.data);
        window.history.replaceState({}, document.title, "/");
      }
    } catch (_) {}
  }
}

initApp();
