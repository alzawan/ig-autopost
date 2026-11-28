"""Posting otomatis ke Instagram lewat Instagram API (Instagram Login).

Mengambil folder paling awal di queue/ yang tanggalnya sudah tiba (WIB),
memposting gambar di dalamnya (1 gambar = post biasa, 2-10 = carousel),
lalu memindahkan folder itu ke posted/.

Pemakaian:
  python scripts/post.py           posting folder berikutnya
  python scripts/post.py --check   hanya validasi SEMUA folder di queue/

Env wajib  : IG_USER_ID, IG_ACCESS_TOKEN, GITHUB_REPOSITORY (tidak perlu untuk --check)
Env opsional: GITHUB_REF_NAME (default main), API_VERSION (default v25.0),
              DRY_RUN=1 (validasi folder berikutnya, tidak memposting)
"""
import json
import os
import re
import shutil
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUEUE = os.path.join(ROOT, "queue")
POSTED = os.path.join(ROOT, "posted")
WIB = timezone(timedelta(hours=7))
IMAGE_EXT = (".jpg", ".jpeg")
FOLDER_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[-_ ].*)?$")

# Batas dari dokumentasi Instagram Content Publishing
MAX_BYTES = 8 * 1024 * 1024
MIN_RATIO, MAX_RATIO = 4 / 5, 1.91
MIN_WIDTH, MAX_WIDTH = 320, 1440
MAX_CAPTION = 2200
MAX_HASHTAGS = 30
MAX_MENTIONS = 20
MAX_CAROUSEL = 10


class Invalid(Exception):
    pass


# ---------------------------------------------------------------- validasi

def jpeg_size(path):
    """Kembalikan (lebar, tinggi) dari file JPEG tanpa library luar."""
    with open(path, "rb") as f:
        if f.read(2) != b"\xff\xd8":
            raise Invalid("bukan file JPEG asli (mungkin PNG/WebP yang diganti nama)")
        while True:
            byte = f.read(1)
            while byte and byte != b"\xff":
                byte = f.read(1)
            while byte == b"\xff":
                byte = f.read(1)
            if not byte:
                raise Invalid("JPEG rusak: ukuran gambar tidak ditemukan")
            marker = byte[0]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                continue
            length_bytes = f.read(2)
            if len(length_bytes) < 2:
                raise Invalid("JPEG rusak")
            length = struct.unpack(">H", length_bytes)[0]
            # SOF0..SOF15 kecuali DHT(C4), JPG(C8), DAC(CC)
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                _, height, width = struct.unpack(">BHH", f.read(5))
                return width, height
            f.seek(length - 2, 1)


def folder_date(name):
    m = FOLDER_RE.match(name)
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(1))
    except ValueError:
        return None


def load_folder(folder):
    """Validasi satu folder. Kembalikan (daftar gambar, caption) atau raise Invalid."""
    path = os.path.join(QUEUE, folder)
    files = sorted(os.listdir(path))
    images = [f for f in files if f.lower().endswith(IMAGE_EXT)]
    others = [f for f in files
              if f.lower().endswith((".png", ".webp", ".heic", ".gif", ".mp4", ".mov"))]

    errors = []
    if others:
        errors.append(f"format tidak didukung (hanya JPG): {', '.join(others)}")
    if not images:
        errors.append("tidak ada gambar .jpg")
    if len(images) > MAX_CAROUSEL:
        errors.append(f"maksimal {MAX_CAROUSEL} gambar per carousel, ada {len(images)}")

    for img in images:
        p = os.path.join(path, img)
        size = os.path.getsize(p)
        if size > MAX_BYTES:
            errors.append(f"{img}: {size / 1048576:.1f} MB, maksimal 8 MB")
        try:
            w, h = jpeg_size(p)
        except Invalid as e:
            errors.append(f"{img}: {e}")
            continue
        ratio = w / h
        if not (MIN_RATIO - 0.01 <= ratio <= MAX_RATIO + 0.01):
            errors.append(f"{img}: {w}x{h} (rasio {ratio:.2f}); Instagram hanya menerima "
                          f"rasio 4:5 (0.80) sampai 1.91:1. Saran: 1080x1350")
        elif not (MIN_WIDTH <= w <= MAX_WIDTH):
            print(f"  peringatan: {img} lebar {w}px, akan diubah ukurannya oleh Instagram")

    caption_file = os.path.join(path, "caption.txt")
    caption = ""
    if os.path.exists(caption_file):
        with open(caption_file, encoding="utf-8-sig") as f:
            caption = f.read().strip()
    else:
        print("  peringatan: caption.txt tidak ada, posting tanpa caption")

    if len(caption) > MAX_CAPTION:
        errors.append(f"caption {len(caption)} karakter, maksimal {MAX_CAPTION}")
    hashtags = re.findall(r"(?<!\w)#\w+", caption)
    if len(hashtags) > MAX_HASHTAGS:
        errors.append(f"caption berisi {len(hashtags)} hashtag, maksimal {MAX_HASHTAGS}")
    mentions = re.findall(r"(?<!\w)@[\w.]+", caption)
    if len(mentions) > MAX_MENTIONS:
        errors.append(f"caption berisi {len(mentions)} mention, maksimal {MAX_MENTIONS}")

    if errors:
        raise Invalid("\n".join(f"  - {e}" for e in errors))
    return images, caption


def queue_folders():
    """Semua folder di queue/, dipisah jadi (valid bertanggal, nama tak dikenal)."""
    dated, unknown = [], []
    for d in sorted(os.listdir(QUEUE)):
        if not os.path.isdir(os.path.join(QUEUE, d)) or d.startswith("."):
            continue
        (dated if folder_date(d) else unknown).append(d)
    return dated, unknown


def next_folder():
    today = datetime.now(WIB).date()
    dated, _ = queue_folders()
    due = [d for d in dated if folder_date(d) <= today]
    return due[0] if due else None


def check_all():
    dated, unknown = queue_folders()
    ok = True
    for d in unknown:
        print(f"✗ {d}: nama folder harus diawali tanggal YYYY-MM-DD (contoh 2026-12-01)")
        ok = False
    for d in dated:
        try:
            images, caption = load_folder(d)
            kind = "carousel" if len(images) > 1 else "post biasa"
            print(f"✓ {d}: {len(images)} gambar ({kind}), caption {len(caption)} karakter")
        except Invalid as e:
            print(f"✗ {d}:\n{e}")
            ok = False
    if not dated and not unknown:
        print("Antrean kosong.")
    else:
        today = datetime.now(WIB).date()
        upcoming = [d for d in dated if folder_date(d) >= today]
        last = folder_date(dated[-1]) if dated else None
        print(f"\n{len(dated)} folder di antrean, {len(upcoming)} terjadwal mulai hari ini"
              + (f", terakhir {last}" if last else ""))
    return ok


# ---------------------------------------------------------------- API

def api(method, path, params, retries=3):
    base = f"https://graph.instagram.com/{os.environ.get('API_VERSION', 'v25.0')}"
    params = dict(params, access_token=os.environ["IG_ACCESS_TOKEN"])
    data = urllib.parse.urlencode(params).encode()
    for attempt in range(1, retries + 1):
        if method == "GET":
            req = urllib.request.Request(f"{base}/{path}?{data.decode()}")
        else:
            req = urllib.request.Request(f"{base}/{path}", data=data, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            if e.code >= 500 and attempt < retries:
                print(f"  server error {e.code} pada {path}, coba lagi ({attempt}/{retries})")
                time.sleep(10 * attempt)
                continue
            # body dari Instagram tidak berisi token, aman ditampilkan
            raise SystemExit(f"API error {e.code} pada {path}: {body}\n{hint(body)}")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < retries:
                print(f"  gangguan jaringan pada {path}, coba lagi ({attempt}/{retries})")
                time.sleep(10 * attempt)
                continue
            raise SystemExit(f"Gagal menghubungi Instagram pada {path}: {getattr(e, 'reason', e)}")


def hint(body):
    try:
        err = json.loads(body).get("error", {})
    except ValueError:
        return ""
    code = err.get("code")
    if code == 190:
        return ("Petunjuk: token kedaluwarsa/tidak valid. Buat token baru di Meta "
                "lalu perbarui secret IG_ACCESS_TOKEN.")
    if code in (4, 9, 17, 32, 613):
        return "Petunjuk: batas pemakaian API tercapai, coba lagi nanti."
    if code == 9004 or err.get("error_subcode") in (2207003, 2207052):
        return ("Petunjuk: Instagram gagal mengambil gambar. Pastikan repo public dan "
                "gambar sudah ada di branch yang dipakai.")
    return ""


def wait_ready(container_id):
    for _ in range(36):
        res = api("GET", container_id, {"fields": "status_code,status"})
        status = res.get("status_code")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise SystemExit(f"Container {container_id} gagal: {status} {res.get('status', '')}")
        time.sleep(5)
    raise SystemExit(f"Container {container_id} belum siap setelah 3 menit")


# ---------------------------------------------------------------- main

def main():
    if "--check" in sys.argv:
        sys.exit(0 if check_all() else 1)

    folder = next_folder()
    if not folder:
        print("Antrean kosong / belum ada yang jadwalnya hari ini. Selesai.")
        _, unknown = queue_folders()
        if unknown:
            print(f"Catatan: folder diabaikan karena nama bukan tanggal: {', '.join(unknown)}")
        return

    print(f"Folder : {folder}")
    try:
        images, caption = load_folder(folder)
    except Invalid as e:
        raise SystemExit(f"{folder} tidak valid:\n{e}")

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    urls = [
        f"https://raw.githubusercontent.com/{repo}/{branch}/queue/"
        f"{urllib.parse.quote(folder)}/{urllib.parse.quote(img)}"
        for img in images
    ]

    print(f"Gambar : {len(images)} ({'carousel' if len(images) > 1 else 'post biasa'})")
    print(f"Caption: {caption[:80]}{'...' if len(caption) > 80 else ''}")

    if os.environ.get("DRY_RUN") == "1":
        print("DRY_RUN aktif: tidak memposting.")
        return

    if not repo:
        raise SystemExit("GITHUB_REPOSITORY belum diisi")
    user = os.environ["IG_USER_ID"]

    if len(urls) == 1:
        container = api("POST", f"{user}/media", {"image_url": urls[0], "caption": caption})["id"]
    else:
        children = []
        for url in urls:
            cid = api("POST", f"{user}/media", {"image_url": url, "is_carousel_item": "true"})["id"]
            children.append(cid)
        for cid in children:
            wait_ready(cid)
        container = api("POST", f"{user}/media", {
            "media_type": "CAROUSEL", "children": ",".join(children), "caption": caption,
        })["id"]

    wait_ready(container)
    # Satu container hanya bisa dipublikasikan sekali, jadi retry di sini aman.
    media_id = api("POST", f"{user}/media_publish", {"creation_id": container}).get("id")
    print(f"Terposting! media id: {media_id}")

    os.makedirs(POSTED, exist_ok=True)
    dest = os.path.join(POSTED, folder)
    if os.path.exists(dest):
        dest += datetime.now(WIB).strftime("_%H%M%S")
    shutil.move(os.path.join(QUEUE, folder), dest)
    with open(os.path.join(dest, "media_id.txt"), "w") as f:
        f.write(f"{media_id}\n{datetime.now(WIB).isoformat(timespec='seconds')}\n")

    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"folder={folder}\nmedia_id={media_id}\n")


if __name__ == "__main__":
    main()
