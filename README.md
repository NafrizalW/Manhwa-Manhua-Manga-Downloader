# Manhwa-Manhua-Manga-Downloader (KomikGrabber Studio)

Sebuah aplikasi untuk membantu para scanlation dan pembaca dalam mengunduh gambar **manhwa, manhua, dan manga** dari hampir semua situs baca komik, lengkap dengan kombinasi **Dashboard Web Lokal (Python)** dan **Ekstensi Browser (Chrome / Edge / Brave)**.

---

## Fitur Utama
- **Dual-Mode Scanner (Cepat + Browser Auto-Scroll)**: Mendeteksi gambar dari container reader populer (`#readerarea`, `.reading-content`, `.vung-doc`, `#_imageList`, array script `ts_reader`, dsb.) sekaligus memuat gambar **Lazy-Load** secara otomatis melalui auto-scroll.
- **Filter & Preview Pintar**: Otomatis menyaring ikon kecil, SVG, avatar, tombol sosial/donasi, serta banner iklan horizontal sebelum diunduh. Halaman tetap bisa dipilih/centang secara manual melalui preview interaktif.
- **Format Output Lengkap**:
  - **Folder Gambar Rapi** (`downloads/<Judul Komik>/<Chapter>/001.jpg ...`)
  - **ZIP** (`.zip`)
  - **CBZ** (`.cbz` lengkap dengan metadata `ComicInfo.xml` untuk Mihon / Tachiyomi / Komga / YACReader)
  - **PDF Siap Baca** (`.pdf` dengan pemotongan proporsional otomatis untuk strip Webtoon/Manhwa ekstra panjang agar tidak pecah atau berat dibuka)
- **Konversi Otomatis WebP → JPG / PNG**: Mengubah gambar `.webp` menjadi `.jpg` atau `.png` secara otomatis.
- **Batch Download Banyak Chapter**: Ambil daftar seluruh chapter dari halaman utama seri (TOC) atau tempel banyak link chapter sekaligus ke dalam antrean.
- **Ekstensi Browser Chrome / Edge / Brave (`extension/`)**:
  - Bekerja langsung pada tab komik yang sedang dibuka (mendukung `<canvas>`, `blob:`, lazy-load scroll, maupun situs yang memerlukan sesi login).
  - Bisa mengirim gambar langsung ke **Server Lokal** (untuk PDF/CBZ/ZIP/Folder) atau mengunduh **ZIP/CBZ secara mandiri** langsung dari browser tanpa server.

---

## Instalasi & Persiapan

Pastikan **Python 3.10+** sudah terpasang, lalu instal dependensi:

```powershell
pip install -r requirements.txt
playwright install chromium
```

---

## Cara Menjalankan Dashboard Web Lokal

1. Klik dua kali file **`run_app.bat`** (Windows), atau jalankan lewat terminal di folder proyek:
   ```powershell
   python -m uvicorn app.server:app --host 127.0.0.1 --port 8765
   ```
2. Buka browser ke **`http://127.0.0.1:8765`**.
3. Semua hasil unduhan tersimpan rapi di dalam folder **`downloads/`**.

---

## Cara Memasang Ekstensi Browser (Chrome / Edge / Brave)

1. Buka `chrome://extensions` (di Chrome/Brave) atau `edge://extensions` (di Microsoft Edge).
2. Aktifkan sakelar **Developer mode** (*Mode Pengembang*).
3. Klik tombol **Load unpacked** (*Muat yang belum dikemas*).
4. Pilih folder **`extension`** yang ada di dalam repositori ini.
5. Buka halaman chapter manga/manhwa mana saja, klik ikon **KG (KomikGrabber)** di toolbar browser, lalu klik **Auto-Scroll & Scan**!
