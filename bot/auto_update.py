"""Auto-update + auto-restart untuk TTUtilities (Nadia) — 2 Des 2026.

Untuk versi yang di-upload ke GitHub (dipakai orang lain): bot mengecek
GitHub berkala, mengumumkan kalau ada versi baru, mengunduhnya sendiri,
lalu restart otomatis saat aman (tidak ada lagu yang sedang diputar).
Nadia di Istana Immortal (punya Emon) TETAP MANUAL — auto-update
dimatikan lewat variabel TT_AUTO_UPDATE=0 (Railway) atau config
[bot] auto_update=0; kalau mati, bot TIDAK PERNAH mengecek, mengunduh,
atau restart otomatis.

CARA KERJA
- Versi lokal: file VERSION (mis. "2.2.4") di folder bot; kalau file
  itu tidak ada, pakai `git rev-parse HEAD` (hasil clone git). Kalau
  dua-duanya tidak ada, versi dianggap tidak diketahui dan auto-update
  TIDAK jalan (aman: tidak menimpa instalasi yang tidak dikenal).
- Versi remote: GitHub API publik (tanpa token, baca saja) —
  isi file VERSION di master + commit terbaru master. Kalau lokal
  berupa angka versi, bandingkan angka versinya; kalau lokal berupa
  hash commit, bandingkan hash-nya. Tiap rilis kode HARUS menaikkan
  angka di file VERSION supaya pengguna unduhan ZIP ikut ter-update.
- Unduh: arsip ZIP master dari codeload.github.com, diekstrak ke
  folder sementara, diverifikasi (harus ada TTUtilities.py + bot/ +
  VERSION), baru disalin menimpa folder bot. File milik pengguna
  TIDAK PERNAH ditimpa: config.ini, cookies.txt, blacklist.txt,
  folder files/, .git/, __pycache__/, TTUtilities.zip, dan file state
  updater sendiri.
- Restart: os.execv(sys.executable, [sys.executable] + sys.argv) —
  proses yang sama jalan ulang dengan kode baru dari disk (pola yang
  sama seperti TTUtilities.reconnect()). Jalan di Railway (container
  tetap hidup, proses restart di tempat) maupun instalasi manual,
  TANPA butuh token Railway di dalam bot. Kalau execv gagal,
  fallback sys.exit(0) supaya pengelola proses me-restart bot.
- Aman dari lagu: restart HANYA kalau is_idle_fn() bilang idle
  (tidak ada lagu bunyi, tidak sedang ganti lagu, tidak ada TTS),
  dicek DUA KALI dengan jeda (jeda antar lagu autoplay cuma 1-2 detik,
  jadi kalau masih idle sesudah jeda, memang benar-benar sepi).

Modul ini HANYA memakai pustaka standar Python (tanpa TeamTalk,
tanpa requests) supaya bisa diuji terpisah tanpa menjalankan bot.
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

REPO = "depinna3-hue/TTUtilities-Indonesia"
# Cek tiap 6 jam + sekali saat bot baru masuk channel.
DEFAULT_CHECK_INTERVAL_SECS = 6 * 3600
VERSION_FILE = "VERSION"
STATE_FILE = ".auto_update_state.json"
# Jeda antar pengecekan "apakah bot lagi sepi" saat menunggu restart.
IDLE_POLL_SECS = 30
# Jeda konfirmasi: idle dicek dua kali, jeda ini diantaranya.
IDLE_CONFIRM_SECS = 10
_TIMEOUT_SECS = 15
_USER_AGENT = {"User-Agent": "TTUtilities-auto-update"}

# File/folder milik pengguna yang TIDAK PERNAH ditimpa saat update.
_PRESERVE = frozenset({
    "config.ini",
    "cookies.txt",
    "blacklist.txt",
    "TTUtilities.zip",
    ".git",
    "__pycache__",
    "files",
    STATE_FILE,
})


def parse_enabled(value, default=True):
    """Ubah nilai saklar (env/config) jadi boolean.

    "0", "false", "no", "off" (apa pun hurufnya) -> False.
    "1", "true", "yes", "on" -> True.
    None / kosong / tidak dikenal -> default.
    """
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in ("0", "false", "no", "off", "n", "f"):
        return False
    if text in ("1", "true", "yes", "on", "y", "t"):
        return True
    return default


def parse_version(text):
    """Ubah "2.2.4" -> (2, 2, 4). Awalan "v" dan akhiran "-beta"/"+..."
    diabaikan. Kembalikan None kalau tidak ada angka versi."""
    if text is None:
        return None
    text = str(text).strip()
    if text.startswith(("v", "V")):
        text = text[1:]
    for sep in ("-", "+"):
        if sep in text:
            text = text.split(sep, 1)[0]
    parts = text.split(".")
    numbers = []
    for part in parts:
        part = part.strip()
        if not part.isdigit():
            break
        numbers.append(int(part))
    if not numbers:
        return None
    return tuple(numbers)


def _looks_like_sha(text):
    """True kalau text berupa hash commit git (7-40 karakter heksa)."""
    if not text:
        return False
    text = str(text).strip()
    if not 7 <= len(text) <= 40:
        return False
    return all(c in "0123456789abcdef" for c in text.lower())


def is_newer(local_version, remote_version, remote_sha=""):
    """True kalau remote lebih baru dari lokal.

    - Lokal angka versi + remote angka versi -> bandingkan angkanya.
    - Lokal hash commit + remote hash -> beda hash berarti baru.
    - Lokal tidak diketahui / remote tidak bisa dibaca -> False (aman).
    """
    local = (local_version or "").strip()
    remote = (remote_version or "").strip()
    local_tuple = parse_version(local)
    remote_tuple = parse_version(remote)
    if local_tuple is not None and remote_tuple is not None:
        return remote_tuple > local_tuple
    if _looks_like_sha(local) and _looks_like_sha(remote_sha):
        return local.lower() != remote_sha.lower()
    return False


def read_local_version(bot_dir="."):
    """Versi yang sedang jalan: isi file VERSION, atau hash commit git
    kalau file VERSION tidak ada. Kembalikan "" kalau tidak diketahui."""
    version_path = os.path.join(bot_dir, VERSION_FILE)
    try:
        with open(version_path, "r", encoding="utf-8") as f:
            text = f.read().strip()
        if text:
            return text.split()[0]
    except (OSError, UnicodeDecodeError):
        pass
    git_dir = os.path.join(bot_dir, ".git")
    if os.path.isdir(git_dir):
        try:
            out = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=bot_dir, capture_output=True, text=True, timeout=5,
            )
            if out.returncode == 0:
                return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


def _default_http_get(url):
    """GET satu URL, kembalikan bytes. User-Agent wajib (GitHub API
    menolak request tanpa User-Agent)."""
    req = urllib.request.Request(url, headers=_USER_AGENT)
    with urllib.request.urlopen(req, timeout=_TIMEOUT_SECS) as resp:
        return resp.read()


def fetch_remote_info(http_get=None):
    """Ambil info versi terbaru dari GitHub API (publik, tanpa token).

    Kembalikan dict {"version", "sha", "message", "date", "url"} atau
    None kalau gagal (jaringan/API). `http_get` bisa diganti fake
    saat tes (callable url -> bytes)."""
    http_get = http_get or _default_http_get
    info = {"version": "", "sha": "", "message": "", "date": "", "url": ""}
    try:
        raw = http_get(
            "https://api.github.com/repos/%s/contents/%s"
            % (REPO, VERSION_FILE))
        data = json.loads(raw.decode("utf-8"))
        content = data.get("content", "")
        if content:
            info["version"] = base64.b64decode(content).decode(
                "utf-8").strip().split()[0]
    except Exception:
        pass
    try:
        raw = http_get(
            "https://api.github.com/repos/%s/commits/master" % REPO)
        data = json.loads(raw.decode("utf-8"))
        commit = data.get("commit", {}) or {}
        info["sha"] = (data.get("sha") or "").strip()
        info["message"] = (commit.get("message") or "").strip()
        info["date"] = ((commit.get("author") or {}).get("date") or "")
        info["url"] = (data.get("html_url") or "").strip()
    except Exception:
        pass
    if not info["version"] and not info["sha"]:
        return None
    return info


def build_announce_text(info):
    """Teks pengumuman update baru di channel (gaya Nadia imut,
    bahasa Indonesia, teks polos — emoji cuma satu di akhir)."""
    version = (info or {}).get("version") or ""
    message = ((info or {}).get("message") or "").strip().splitlines()
    headline = message[0].strip() if message else ""
    if version:
        text = "Hei hei, ada update baru nih, versi %s! " % version
    else:
        text = "Hei hei, ada update baru nih! "
    if headline:
        text += "Isinya: %s. " % headline
    text += "Nadia unduh dulu ya, terus restart sebentar buat pakai yang baru."
    return text


def _zip_top_dir(names):
    """Nama folder teratas di dalam arsip ZIP GitHub (mis.
    'depinna3-hue-TTUtilities-Indonesia-abc123/')."""
    tops = set()
    for name in names:
        if "/" in name:
            tops.add(name.split("/", 1)[0])
    if len(tops) != 1:
        return None
    return tops.pop()


def apply_update(zip_path, bot_dir="."):
    """Pasang update dari file ZIP (hasil unduhan) ke folder bot.

    Verifikasi dulu (harus ada TTUtilities.py + bot/ + VERSION di
    dalam ZIP); kalau gagal, kembalikan (False, alasan) dan folder
    bot TIDAK disentuh. Kalau berhasil, salin semua file kecuali
    yang ada di _PRESERVE, lalu tulis file state. Kembalikan
    (True, versi_baru)."""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                return (False, "arsip rusak di file %s" % bad)
            names = zf.namelist()
            top = _zip_top_dir(names)
            if top is None:
                return (False, "arsip tidak punya satu folder teratas")
            need = {"%s/TTUtilities.py" % top,
                    "%s/%s" % (top, VERSION_FILE)}
            if not need.issubset(set(names)):
                return (False, "arsip tidak berisi TTUtilities.py/VERSION")
            if not any(n.startswith(top + "/bot/") for n in names):
                return (False, "arsip tidak berisi folder bot/")
            tmpdir = tempfile.mkdtemp(prefix="ttutils-update-")
            try:
                zf.extractall(tmpdir)
                src_root = os.path.join(tmpdir, top)
                with open(os.path.join(src_root, VERSION_FILE),
                          "r", encoding="utf-8") as f:
                    new_version = f.read().strip().split()[0]
                for entry in sorted(os.listdir(src_root)):
                    if entry in _PRESERVE:
                        continue
                    src = os.path.join(src_root, entry)
                    dst = os.path.join(bot_dir, entry)
                    if os.path.isdir(src):
                        shutil.copytree(src, dst, dirs_exist_ok=True)
                    else:
                        shutil.copy2(src, dst)
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
    except zipfile.BadZipFile:
        return (False, "bukan file ZIP yang valid")
    except Exception as exc:
        return (False, "gagal memasang update: %s" % exc)
    try:
        state = {"version": new_version, "updated_at": time.time()}
        with open(os.path.join(bot_dir, STATE_FILE),
                  "w", encoding="utf-8") as f:
            json.dump(state, f)
    except OSError:
        pass
    return (True, new_version)


def download_update(http_get, dest_path):
    """Unduh arsip ZIP master ke dest_path. Kembalikan True kalau
    berhasil (file ada + ukuran > 0), False kalau gagal."""
    url = ("https://codeload.github.com/%s/zip/refs/heads/master" % REPO)
    try:
        data = (http_get or _default_http_get)(url)
        if not data:
            return False
        with open(dest_path, "wb") as f:
            f.write(data)
        return os.path.getsize(dest_path) > 0
    except Exception:
        try:
            if os.path.exists(dest_path):
                os.remove(dest_path)
        except OSError:
            pass
        return False


def default_restart():
    """Restart proses bot dengan kode baru dari disk (pola yang sama
    seperti TTUtilities.reconnect): execv ganti proses ini dengan
    Python baru yang menjalankan perintah yang sama. Kalau execv
    gagal, keluar supaya pengelola proses me-restart bot."""
    try:
        sys.stdout.flush()
    except Exception:
        pass
    try:
        os.execv(sys.executable, [sys.executable] + sys.argv)
    except Exception:
        pass
    os._exit(0)


class AutoUpdater:
    """Orkestrasi auto-update: cek berkala -> umumkan -> unduh ->
    tunggu sepi -> restart. Semua efek samping (umumkan, cek sepi,
    restart, HTTP, tidur) bisa diganti fake saat tes."""

    def __init__(self, bot_dir=".", enabled=True,
                 check_interval_secs=DEFAULT_CHECK_INTERVAL_SECS,
                 announce_fn=None, is_idle_fn=None, restart_fn=None,
                 http_get=None, sleep_fn=time.sleep, log=print):
        self.bot_dir = bot_dir
        self.enabled = bool(enabled)
        self.check_interval_secs = check_interval_secs
        self.announce_fn = announce_fn
        self.is_idle_fn = is_idle_fn
        self.restart_fn = restart_fn or default_restart
        self.http_get = http_get
        self._sleep = sleep_fn
        self._log = log or (lambda *a, **k: None)

    def _announce(self, text):
        if self.announce_fn is None:
            self._log("[auto-update] %s" % text)
            return
        try:
            self.announce_fn(text)
        except Exception as exc:
            self._log("[auto-update] gagal umumkan: %s" % exc)

    def _is_idle(self):
        if self.is_idle_fn is None:
            return True
        try:
            return bool(self.is_idle_fn())
        except Exception as exc:
            self._log("[auto-update] cek idle gagal: %s" % exc)
            return False

    def _wait_idle_and_restart(self):
        """Tunggu sampai bot sepi, lalu restart. Idle dicek dua kali
        dengan jeda IDLE_CONFIRM_SECS supaya jeda antar lagu autoplay
        (1-2 detik) tidak disangka sepi."""
        while True:
            if not self._is_idle():
                self._sleep(IDLE_POLL_SECS)
                continue
            self._sleep(IDLE_CONFIRM_SECS)
            if not self._is_idle():
                continue
            self._log("[auto-update] bot sepi, restart pakai versi baru")
            self.restart_fn()
            return

    def check_once(self):
        """Satu siklus cek. Kembalikan status: 'disabled',
        'unknown-version', 'fetch-failed', 'up-to-date',
        'download-failed', 'apply-failed', atau 'updated' (sesudah
        restart_fn dipanggil)."""
        if not self.enabled:
            return "disabled"
        local = read_local_version(self.bot_dir)
        if not local:
            self._log("[auto-update] versi lokal tidak diketahui, lewati")
            return "unknown-version"
        info = fetch_remote_info(self.http_get)
        if info is None:
            self._log("[auto-update] gagal hubungi GitHub")
            return "fetch-failed"
        if not is_newer(local, info.get("version", ""),
                        info.get("sha", "")):
            return "up-to-date"
        self._log("[auto-update] update baru: %s (lokal %s)"
                  % (info.get("version") or info.get("sha"), local))
        self._announce(build_announce_text(info))
        tmp_zip = os.path.join(
            tempfile.gettempdir(), "TTUtilities-update.zip")
        try:
            if not download_update(self.http_get, tmp_zip):
                self._log("[auto-update] gagal unduh update")
                return "download-failed"
            ok, detail = apply_update(tmp_zip, self.bot_dir)
            if not ok:
                self._log("[auto-update] gagal pasang update: %s" % detail)
                return "apply-failed"
        finally:
            try:
                if os.path.exists(tmp_zip):
                    os.remove(tmp_zip)
            except OSError:
                pass
        self._announce(
            "Update versi %s sudah keunduh. Nadia restart sebentar ya, "
            "terus balik lagi pakai yang baru." % detail)
        self._wait_idle_and_restart()
        return "updated"

    def run_loop(self):
        """Loop selamanya (jalan di thread daemon): cek, tidur
        interval, cek lagi. Error apa pun ditangkap supaya bot tidak
        mati gara-gara updater."""
        while True:
            try:
                self.check_once()
            except Exception as exc:
                self._log("[auto-update] error: %s" % exc)
            self._sleep(self.check_interval_secs)
