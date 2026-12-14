@echo off
title KomikGrabber Studio — Server Lokal
cd /d "%~dp0"
echo ==========================================================
echo   KomikGrabber Studio - Manga / Manhwa / Manhua Downloader
echo   Membuka Dashboard di http://127.0.0.1:8765 ...
echo ==========================================================
start "" "http://127.0.0.1:8765"
python -m uvicorn app.server:app --host 127.0.0.1 --port 8765
pause
