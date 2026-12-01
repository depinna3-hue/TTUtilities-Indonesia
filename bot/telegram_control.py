"""Kontrol Telegram (Kontrol Istana) — kendalikan 6 robot lewat tombol.

Bot Telegram privat "Kontrol Istana" (username kontrol_istana_bot)
untuk mengendalikan keenam robot TeamTalk Emon dari Telegram, TANPA
perlu mengetik: semua aksi lewat TOMBOL (inline keyboard). Bot ini
BUKAN untuk memutar lagu — hanya untuk KONTROL: Restart, Nyalakan,
Matikan, Status, Log.

Diadaptasi dari bot/telegram_control.py Nadia Security v1.8.0 ke
Nadia TTUtilities (1 Des 2026): Nadia Security sudah dipensiunkan,
jadi kontrol ini dibangun ulang DI DALAM Nadia TTUtilities — tanpa
slot/biaya Railway baru (thread di dalam service Nadia yang sama).

Cara pakai (di Telegram): kirim /start atau /kontrol ke bot, ketuk
nama robotnya, terus ketuk aksinya. Panelnya dua tingkat supaya
tombolnya tidak menumpuk dan gampang dibaca screen reader:
- Tingkat 1: daftar 6 robot (satu tombol per robot).
- Tingkat 2: panel satu robot, tombol Restart / Nyalakan / Matikan /
  Status / Log + tombol kembali ke daftar robot.

Keenam robot (nama -> akun Railway, project, environment, service).
ID terverifikasi via Railway GraphQL 1 Des 2026 (sebelum ditulis):
- Nadia (TTUtilities): token 2, project pemeriksa, service nadia.
- Destri Nabila: token DIVA (akun Diva), project mediastreamer,
  service destri.
- Bela: token 1, project Nadia, service mediastreamer-ratu.
- Nazipa Aurel (MediaStreamer): token 2, project nazipa, service
  mediastreamer.
- Player Publik: token 2, project nazipa, service player-publik.
- Pengawas (checker): token 2, project nazipa, service pemeriksa.
Clara TIDAK dimasukkan (mati, proyek dihapus 28 Nov 2026).

Aksi tombol memanggil Railway GraphQL API (POST
https://backboard.railway.app/graphql/v2). Bentuk query/mutasi yang
dipakai SUDAH TERBUKTI di aplikasi Kontrol Bot (MainActivity /
index.html):
- Status: query { service(id) { deployments(first: 1) { edges {
  node { id status deploymentStopped } } } } }
- Restart / Nyalakan: mutation { serviceInstanceRedeploy(
  environmentId, serviceId) } — membuat deployment baru; ini JUGA
  cara menyalakan service yang sedang STOPPED (tidak ada mutasi
  "start" yang lebih tepat; redeploy selalu membuat deployment baru
  yang jalan). Jadi Restart dan Nyalakan memakai mutasi yang sama,
  bedanya hanya di pesan balasan.
- Matikan: mutation { deploymentStop(id) } — id deployment diambil
  dulu dari query status. Kalau deployment sudah berhenti / tidak
  ada, tidak ada yang dimatikan (balasan menjelaskan).
- Log: CLI `railway logs -p <project> -e <env> -s <service> -n 15`
  (deploymentLogs GraphQL terbukti tidak bisa diandalkan — sering
  0 edges). CLI harus terpasang di image (lihat Dockerfile) dan
  butuh RAILWAY_API_TOKEN di environment subprocess. Kalau CLI
  tidak ada / gagal, tombol Log membalas pesan ramah (bukan error
  mentah) dan menyarankan aplikasi Kontrol Bot.

Token (TIDAK PERNAH ditulis/dicetak/dilog):
- Token Telegram: environment TELEGRAM_BOT_TOKEN (produksi).
  Cadangan lokal (dev/tes): file .telegram_bot_token di root repo.
  Kalau tidak ada token, thread Telegram tidak jalan dan bot
  TeamTalk tetap jalan normal (kontrol Telegram mati saja).
- Token Railway (token 1, token 2, token Diva): environment
  RAILWAY_TOKEN_1, RAILWAY_TOKEN_2, RAILWAY_TOKEN_DIVA (produksi —
  dipasang sebagai variabel di service Nadia saat deploy).
  Cadangan lokal: file token di home (~/workspace/.railway-token1,
  ~/workspace/.railway-token2, ~/workspace/.diva-railway-token).
  Kalau tidak ada token Railway, aksi membalas pesan ramah
  "kontrol Railway belum diatur".

Privasi: bot ini privat karena tautannya hanya disebar Emon ke
beberapa admin — TIDAK ADA whitelist/batasan ID (perintah Emon
2026-11-25). Bot merespons siapa saja yang chat. Jaga tautan bot
jangan tersebar; kalau bocor, ganti token bot di BotFather.

Keamanan thread: thread daemon "telegram-control", long-polling
getUpdates. Semua error ditangkap (Telegram mati / jaringan putus /
Railway error) — thread retry dengan backoff, TIDAK PERNAH membuat
bot TeamTalk crash. stop() menghentikan thread dengan bersih.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import threading

import requests

# ---------------------------------------------------------------------------
# Konstanta
# ---------------------------------------------------------------------------

TELEGRAM_API_BASE = "https://api.telegram.org/bot"
RAILWAY_GRAPHQL_URL = "https://backboard.railway.app/graphql/v2"

# Long-poll getUpdates: Telegram menahan request sampai ada update
# (maksimal POLL_TIMEOUT detik). Respons tombol tetap cepat karena
# long-poll kembali seketika begitu ada update.
POLL_TIMEOUT = 15  # detik (parameter timeout Telegram)
POLL_HTTP_TIMEOUT = 20  # detik (timeout HTTP, harus > POLL_TIMEOUT)
RAILWAY_TIMEOUT = 30  # detik (GraphQL)
LOG_TIMEOUT = 30  # detik (CLI railway logs)
LOG_FETCH_LINES = 15  # baris yang diambil dari CLI
LOG_TAIL_LINES = 12  # baris terakhir yang ditampilkan
LOG_MAX_CHARS = 1500  # batas panjang teks log di balasan
STOP_JOIN_TIMEOUT = 25  # detik (menunggu thread berhenti)

# ---------------------------------------------------------------------------
# Daftar robot
# ---------------------------------------------------------------------------
# kunci -> {name, token ("1", "2" atau "diva"), project, env, service}
# ID project/environment/service dicatat di sini (bukan rahasia —
# ID saja tidak cukup untuk mengendalikan apa pun tanpa token).
# Semua ID terverifikasi via Railway GraphQL 1 Des 2026.
ROBOTS = {
    "nadia": {
        "name": "Nadia",
        "token": "2",
        "project": "39d88fe2-1c61-40e6-9186-1d14c8eafb3b",
        "env": "c27ffeda-4e67-4cbb-ad78-353f6d4c3c63",
        "service": "7bdb76b0-7384-45c1-b470-cb80354560ed",
    },
    "destri": {
        "name": "Destri Nabila",
        "token": "diva",
        "project": "db1187e6-8b0e-44b8-82c4-609c719d905a",
        "env": "4e1f8346-79d6-4c1f-939b-682b96f8ba31",
        "service": "137cb432-6c33-45b5-a299-0fb852d27c20",
    },
    "bela": {
        "name": "Bela",
        "token": "1",
        "project": "3dc3f96a-4697-4e8a-ad33-717efdeb9e1a",
        "env": "fc4ff8aa-4138-46bb-9f1c-1962700dbaea",
        "service": "53f2eded-0197-4f90-a28c-33d0a4755cdf",
    },
    "nazipa": {
        "name": "Nazipa Aurel",
        "token": "2",
        "project": "80707a78-86db-4fa9-a488-de00d9fed65f",
        "env": "083a302b-1943-4a22-a8c2-76e3804cc087",
        "service": "5c1b09c9-f10c-4fef-8770-1de0aee037bb",
    },
    "publik": {
        "name": "Player Publik",
        "token": "2",
        "project": "80707a78-86db-4fa9-a488-de00d9fed65f",
        "env": "083a302b-1943-4a22-a8c2-76e3804cc087",
        "service": "9f48a788-4375-40ba-8796-bfb39617e13f",
    },
    "pengawas": {
        "name": "Pengawas",
        "token": "2",
        "project": "80707a78-86db-4fa9-a488-de00d9fed65f",
        "env": "083a302b-1943-4a22-a8c2-76e3804cc087",
        "service": "76933820-a0bb-4de2-a9a4-1bb8ef65682b",
    },
}

ACTIONS = ("restart", "nyalakan", "matikan", "status", "log")

# ---------------------------------------------------------------------------
# Token (tidak pernah dicetak / dilog)
# ---------------------------------------------------------------------------

# File token Telegram lokal (dev): root repo (sejajar folder bot/).
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TELEGRAM_TOKEN_FILE = os.path.join(_REPO_ROOT, ".telegram_bot_token")

# File token Railway lokal (dev): token disimpan di home (chmod 600).
# Di produksi (Railway) file-file ini tidak ada — token dibaca dari
# environment RAILWAY_TOKEN_1 / RAILWAY_TOKEN_2 / RAILWAY_TOKEN_DIVA.
_HOME = os.path.expanduser("~")
RAILWAY_TOKEN_FILES = {
    "1": os.path.join(_HOME, "workspace", ".railway-token1"),
    "2": os.path.join(_HOME, "workspace", ".railway-token2"),
    "diva": os.path.join(_HOME, "workspace", ".diva-railway-token"),
}


def get_telegram_token(file_path=None):
    """Baca token bot Telegram. Urutan: environment
    TELEGRAM_BOT_TOKEN, lalu file .telegram_bot_token di root repo
    (cadangan lokal). Kembalikan str token atau None. Token TIDAK
    pernah dicetak / dilog."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if token:
        return token
    path = file_path or TELEGRAM_TOKEN_FILE
    try:
        with open(path, "r", encoding="utf-8") as handle:
            token = handle.read().strip()
        return token or None
    except Exception:
        return None


def _read_token_file(path):
    """Baca satu file token (satu baris). Kembalikan str atau None."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            token = handle.read().strip()
        return token or None
    except Exception:
        return None


def get_railway_tokens():
    """Baca token Railway (token 1, token 2, token Diva). Urutan per
    token: environment RAILWAY_TOKEN_1 / RAILWAY_TOKEN_2 /
    RAILWAY_TOKEN_DIVA, lalu file token lokal di home (cadangan
    lokal). Kembalikan (token1, token2, token_diva); tiap unsur bisa
    None. Token TIDAK pernah dicetak / dilog."""
    token1 = os.environ.get("RAILWAY_TOKEN_1", "").strip() or None
    token2 = os.environ.get("RAILWAY_TOKEN_2", "").strip() or None
    token_diva = os.environ.get("RAILWAY_TOKEN_DIVA", "").strip() or None
    if not token1:
        token1 = _read_token_file(RAILWAY_TOKEN_FILES["1"])
    if not token2:
        token2 = _read_token_file(RAILWAY_TOKEN_FILES["2"])
    if not token_diva:
        token_diva = _read_token_file(RAILWAY_TOKEN_FILES["diva"])
    return (token1, token2, token_diva)


# ---------------------------------------------------------------------------
# Klien Railway GraphQL + CLI logs
# ---------------------------------------------------------------------------

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _strip_ansi(text):
    """Hapus kode warna ANSI dari keluaran CLI."""
    return _ANSI_RE.sub("", text or "")


class RailwayClient:
    """Panggil Railway GraphQL API + CLI logs. Semua metode TIDAK
    pernah raise dan TIDAK pernah mencatat token (token hanya di
    header Authorization / env subprocess, tidak pernah dilog)."""

    def __init__(self, token1=None, token2=None, token_diva=None):
        self._tokens = {"1": token1, "2": token2, "diva": token_diva}

    def has_token(self, robot):
        """True kalau token Railway untuk akun robot ini tersedia."""
        return bool(self._tokens.get(robot.get("token")))

    def _token_for(self, robot):
        return self._tokens.get(robot.get("token"))

    def graphql(self, token, query, timeout=RAILWAY_TIMEOUT):
        """POST satu query/mutasi GraphQL. Kembalikan dict `data`
        atau None kalau gagal (HTTP bukan 200 / JSON rusak / ada
        `errors`). Tidak pernah raise, tidak pernah log token."""
        if not token:
            return None
        try:
            resp = requests.post(
                RAILWAY_GRAPHQL_URL,
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                },
                json={"query": query},
                timeout=timeout,
            )
        except Exception:
            logging.debug("Railway: GraphQL gagal", exc_info=True)
            return None
        if resp.status_code != 200:
            logging.debug("Railway: GraphQL HTTP %s", resp.status_code)
            return None
        try:
            data = resp.json()
        except Exception:
            return None
        if not isinstance(data, dict) or data.get("errors"):
            logging.debug("Railway: GraphQL error")
            return None
        return data.get("data")

    def get_status(self, robot):
        """Status deployment terbaru sebuah service. Kembalikan:
        - dict {id, status, deploymentStopped} kalau ada deployment.
        - {} kalau query berhasil tapi service belum pernah di-deploy.
        - None kalau query gagal / tidak ada token.
        (Bentuk query sama seperti aplikasi Kontrol Bot.)"""
        token = self._token_for(robot)
        if not token:
            return None
        query = (
            'query { service(id: "%s") { deployments(first: 1) { '
            'edges { node { id status deploymentStopped } } } } }'
            % robot["service"]
        )
        data = self.graphql(token, query)
        if not data:
            return None
        try:
            edges = data["service"]["deployments"]["edges"]
        except Exception:
            return None
        if not edges:
            return {}
        node = edges[0].get("node") or {}
        return {
            "id": node.get("id") or "",
            "status": node.get("status") or "",
            "deploymentStopped": bool(node.get("deploymentStopped")),
        }

    def redeploy(self, robot):
        """Buat deployment baru (Restart DAN Nyalakan). Membuat
        deployment baru selalu menyalakan service — termasuk service
        yang sedang STOPPED (terbukti di aplikasi Kontrol Bot).
        Kembalikan True kalau mutasi berhasil."""
        token = self._token_for(robot)
        if not token:
            return False
        query = (
            'mutation { serviceInstanceRedeploy(environmentId: "%s", '
            'serviceId: "%s") }' % (robot["env"], robot["service"])
        )
        data = self.graphql(token, query)
        return bool(data and data.get("serviceInstanceRedeploy") is True)

    def stop(self, robot):
        """Matikan deployment yang sedang jalan. Kembalikan salah satu:
        "stopped" (berhasil dimatikan), "already_stopped" (deployment
        sudah berhenti), "no_deployment" (service belum pernah
        di-deploy), "failed" (gagal / tidak bisa memastikan)."""
        node = self.get_status(robot)
        if node is None:
            return "failed"
        if not node:
            return "no_deployment"
        if node.get("deploymentStopped"):
            return "already_stopped"
        dep_id = node.get("id") or ""
        if not dep_id:
            return "failed"
        token = self._token_for(robot)
        if not token:
            return "failed"
        query = 'mutation { deploymentStop(id: "%s") }' % dep_id
        data = self.graphql(token, query)
        if data and data.get("deploymentStop") is True:
            return "stopped"
        return "failed"

    def fetch_logs(self, robot, lines=LOG_FETCH_LINES,
                   timeout=LOG_TIMEOUT):
        """Ambil log terakhir sebuah service lewat CLI `railway logs`
        (deploymentLogs GraphQL tidak bisa diandalkan). Kembalikan
        str (baris terakhir, sudah dibersihkan dari ANSI, dibatasi
        panjangnya) atau None kalau CLI tidak ada / gagal / kosong.
        Token diteruskan lewat env subprocess (bukan argumen)."""
        token = self._token_for(robot)
        if not token:
            return None
        cmd = [
            "railway", "logs",
            "-p", robot["project"],
            "-e", robot["env"],
            "-s", robot["service"],
            "-n", str(lines),
        ]
        env = dict(os.environ)
        env["RAILWAY_API_TOKEN"] = token
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=timeout, env=env,
            )
        except FileNotFoundError:
            logging.debug("Railway: CLI railway tidak ditemukan")
            return None
        except subprocess.TimeoutExpired:
            logging.debug("Railway: railway logs timeout")
            return None
        except Exception:
            logging.debug("Railway: railway logs gagal", exc_info=True)
            return None
        if proc.returncode != 0:
            logging.debug(
                "Railway: railway logs exit %s", proc.returncode
            )
            return None
        text = _strip_ansi(proc.stdout or "")
        out_lines = [ln for ln in text.splitlines() if ln.strip()]
        if not out_lines:
            return None
        joined = "\n".join(out_lines[-LOG_TAIL_LINES:])
        if len(joined) > LOG_MAX_CHARS:
            joined = joined[-LOG_MAX_CHARS:]
        return joined


# ---------------------------------------------------------------------------
# Klien Bot API Telegram
# ---------------------------------------------------------------------------

class TelegramClient:
    """Panggil Bot API Telegram. Semua metode TIDAK pernah raise dan
    TIDAK pernah mencatat token (token ada di URL, tidak pernah
    dilog — hanya nama metode + kode HTTP yang dicatat)."""

    def __init__(self, token, timeout=POLL_HTTP_TIMEOUT):
        self._token = token
        self._timeout = timeout

    def _post(self, method, payload, timeout=None):
        try:
            resp = requests.post(
                TELEGRAM_API_BASE + self._token + "/" + method,
                json=payload,
                timeout=timeout or self._timeout,
            )
        except Exception:
            logging.debug("Telegram: %s gagal", method, exc_info=True)
            return None
        if resp.status_code != 200:
            logging.debug(
                "Telegram: %s HTTP %s", method, resp.status_code
            )
            return None
        try:
            data = resp.json()
        except Exception:
            return None
        if not isinstance(data, dict) or not data.get("ok"):
            return None
        return data.get("result")

    def get_updates(self, offset=None, timeout=POLL_TIMEOUT):
        """Long-poll getUpdates. Kembalikan list update atau None
        kalau gagal. Tidak pernah raise."""
        payload = {"timeout": timeout}
        if offset is not None:
            payload["offset"] = offset
        result = self._post(
            "getUpdates", payload, timeout=timeout + 5
        )
        return result if isinstance(result, list) else None

    def send_message(self, chat_id, text, reply_markup=None):
        """Kirim pesan. Kembalikan result atau None."""
        payload = {"chat_id": chat_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return self._post("sendMessage", payload)

    def edit_message_text(self, chat_id, message_id, text,
                          reply_markup=None):
        """Ubah teks + keyboard pesan yang sudah dikirim (untuk
        navigasi panel). Kembalikan result atau None."""
        payload = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return self._post("editMessageText", payload)

    def answer_callback_query(self, callback_query_id, text=None):
        """Jawab callback query (menghilangkan putaran loading di
        tombol; text tampil sebagai toast singkat)."""
        payload = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
        return self._post("answerCallbackQuery", payload)


# ---------------------------------------------------------------------------
# Panel (teks + inline keyboard)
# ---------------------------------------------------------------------------

def build_main_text():
    """Teks pesan panel utama (/start, /kontrol)."""
    return (
        "Kontrol Istana — pilih robot yang mau lo atur.\n"
        "Ketuk nama robotnya, terus pilih aksinya "
        "(Restart, Nyalakan, Matikan, Status, Log)."
    )


def build_main_keyboard():
    """Keyboard panel utama: satu tombol per robot (6 tombol)."""
    rows = []
    for key, robot in ROBOTS.items():
        rows.append([{
            "text": robot["name"],
            "callback_data": "panel:" + key,
        }])
    return {"inline_keyboard": rows}


def build_robot_text(robot_key):
    """Teks pesan panel satu robot."""
    name = ROBOTS[robot_key]["name"]
    return "%s — mau diapain? Pilih aksinya di bawah." % name


def build_robot_keyboard(robot_key):
    """Keyboard panel satu robot: 5 tombol aksi + kembali.
    Teks tombol memakai nama robot supaya jelas di screen reader."""
    name = ROBOTS[robot_key]["name"]
    return {"inline_keyboard": [
        [
            {"text": "Restart " + name,
             "callback_data": "restart:" + robot_key},
            {"text": "Nyalakan " + name,
             "callback_data": "nyalakan:" + robot_key},
        ],
        [
            {"text": "Matikan " + name,
             "callback_data": "matikan:" + robot_key},
            {"text": "Status " + name,
             "callback_data": "status:" + robot_key},
        ],
        [
            {"text": "Log " + name,
             "callback_data": "log:" + robot_key},
        ],
        [
            {"text": "‹ Kembali ke daftar robot",
             "callback_data": "panel:main"},
        ],
    ]}


def parse_callback(data):
    """Urai callback_data Telegram. Kembalikan (aksi, kunci_robot):
    aksi bisa "panel" (navigasi) atau salah satu ACTIONS. Kalau
    tidak dikenal, kembalikan (None, None)."""
    if not isinstance(data, str) or ":" not in data:
        return (None, None)
    action, _, key = data.partition(":")
    action = action.strip().lower()
    key = key.strip().lower()
    if action == "panel" and (key == "main" or key in ROBOTS):
        return ("panel", key)
    if action in ACTIONS and key in ROBOTS:
        return (action, key)
    return (None, None)


# ---------------------------------------------------------------------------
# Balasan aksi (Bahasa Indonesia gaul, tanpa detail error mentah)
# ---------------------------------------------------------------------------

def _status_reply(name, node):
    """Balasan perintah Status dari satu node deployment."""
    status = (node.get("status") or "").upper()
    stopped = bool(node.get("deploymentStopped"))
    dep = (node.get("id") or "")[:8]
    if status == "SUCCESS" and not stopped:
        if dep:
            return "%s lagi jalan, deployment %s." % (name, dep)
        return "%s lagi jalan." % name
    if status == "SUCCESS" and stopped:
        return "%s lagi mati." % name
    if status in ("BUILDING", "DEPLOYING", "QUEUED", "WAITING",
                  "INITIALIZING"):
        return "%s lagi di-deploy, tunggu sebentar ya." % name
    if status in ("CRASHED", "FAILED"):
        return "%s lagi error. Coba cek log ya." % name
    if status in ("REMOVED", "SKIPPED", "SLEEPING"):
        return "%s lagi mati." % name
    if status:
        return "%s: %s." % (name, status.lower())
    return (
        "Status %s nggak bisa dicek sekarang, coba lagi nanti ya."
        % name
    )


def _toast_text(action, robot_key):
    """Teks toast singkat untuk answerCallbackQuery (umpan balik
    seketika saat tombol diketuk)."""
    name = ROBOTS[robot_key]["name"]
    return {
        "restart": "%s lagi restart..." % name,
        "nyalakan": "%s lagi dinyalakan..." % name,
        "matikan": "%s lagi dimatikan..." % name,
        "status": "Cek status %s..." % name,
        "log": "Ambil log %s..." % name,
    }.get(action, "")


# ---------------------------------------------------------------------------
# Kontrol Telegram (thread + penanganan update)
# ---------------------------------------------------------------------------

class TelegramControl:
    """Thread latar belakang: long-polling Bot API Telegram dan
    menjalankan aksi Railway untuk tombol yang diketuk. Dipasang di
    bot lewat _get_telegram_control(bot) dan dimulai di __main__
    TTUtilities.py (pola yang sama seperti MusicScheduler di Nadia
    Security)."""

    def __init__(self, bot=None, telegram=None, railway=None):
        self._bot = bot
        self._telegram = telegram  # TelegramClient (atau None)
        self._railway = railway  # RailwayClient (atau None)
        self._thread = None
        self._stop_event = threading.Event()
        self._offset = None

    # ---------- klien ----------
    def _ensure_clients(self):
        """Buat klien dari token kalau belum ada. RailwayClient
        selalu dibuat (token boleh kosong — aksinya gagal ramah).
        TelegramClient hanya dibuat kalau ada token Telegram."""
        if self._telegram is None:
            token = get_telegram_token()
            if token:
                self._telegram = TelegramClient(token)
        if self._railway is None:
            token1, token2, token_diva = get_railway_tokens()
            self._railway = RailwayClient(token1, token2, token_diva)
        return self._telegram is not None

    # ---------- aksi ----------
    def _do_action(self, action, robot_key):
        """Jalankan satu aksi tombol, kembalikan teks balasan
        (Bahasa Indonesia gaul). Tidak pernah raise."""
        robot = ROBOTS[robot_key]
        name = robot["name"]
        try:
            if not self._railway.has_token(robot):
                return (
                    "Kontrol Railway buat %s belum diatur. "
                    "Kabari Emon ya." % name
                )
            if action == "restart":
                ok = self._railway.redeploy(robot)
                if ok:
                    return "%s lagi restart, tunggu sebentar ya." % name
                return "%s gagal restart. Coba lagi nanti ya." % name
            if action == "nyalakan":
                ok = self._railway.redeploy(robot)
                if ok:
                    return (
                        "%s lagi dinyalakan, tunggu sebentar ya." % name
                    )
                return "%s gagal dinyalakan. Coba lagi nanti ya." % name
            if action == "matikan":
                result = self._railway.stop(robot)
                if result == "stopped":
                    return "%s udah dimatikan." % name
                if result == "already_stopped":
                    return (
                        "%s udah mati dari tadi, "
                        "nggak ada yang dimatikan." % name
                    )
                if result == "no_deployment":
                    return (
                        "%s belum pernah di-deploy, jadi nggak ada "
                        "yang dimatikan." % name
                    )
                return "%s gagal dimatikan. Coba lagi nanti ya." % name
            if action == "status":
                node = self._railway.get_status(robot)
                if node is None:
                    return (
                        "Status %s nggak bisa dicek sekarang, "
                        "coba lagi nanti ya." % name
                    )
                if not node:
                    return "%s belum pernah di-deploy." % name
                return _status_reply(name, node)
            if action == "log":
                text = self._railway.fetch_logs(robot)
                if text is None:
                    return (
                        "Log %s belum bisa diambil dari sini. "
                        "Coba lihat lognya dari aplikasi Kontrol Bot ya."
                        % name
                    )
                return "Log %s (terakhir):\n%s" % (name, text)
        except Exception:
            logging.debug(
                "Kontrol Telegram: aksi %s %s gagal",
                action, robot_key, exc_info=True,
            )
        return "Aduh, gagal. Coba lagi nanti ya."

    # ---------- penanganan update ----------
    def _handle_message(self, message):
        """Pesan masuk: /start atau /kontrol -> kirim panel utama.
        Pesan lain diabaikan (tidak spam)."""
        text = (message.get("text") or "").strip()
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if chat_id is None or not text:
            return
        cmd = text.split()[0].lower().split("@")[0]
        if cmd in ("/start", "/kontrol"):
            self._telegram.send_message(
                chat_id, build_main_text(),
                reply_markup=build_main_keyboard(),
            )

    def _handle_callback(self, query):
        """Callback query (tombol diketuk): navigasi panel atau
        jalankan aksi + kirim hasil sebagai pesan baru."""
        query_id = query.get("id")
        action, robot_key = parse_callback(query.get("data") or "")
        message = query.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        message_id = message.get("message_id")
        if action == "panel":
            if robot_key == "main":
                text = build_main_text()
                markup = build_main_keyboard()
            else:
                text = build_robot_text(robot_key)
                markup = build_robot_keyboard(robot_key)
            if chat_id is not None and message_id is not None:
                self._telegram.edit_message_text(
                    chat_id, message_id, text, reply_markup=markup,
                )
            if query_id is not None:
                self._telegram.answer_callback_query(query_id)
            return
        if action in ACTIONS and robot_key in ROBOTS:
            if query_id is not None:
                self._telegram.answer_callback_query(
                    query_id, text=_toast_text(action, robot_key),
                )
            result = self._do_action(action, robot_key)
            if chat_id is not None:
                self._telegram.send_message(chat_id, result)
            return
        if query_id is not None:
            self._telegram.answer_callback_query(
                query_id, text="Perintah tidak dikenal.",
            )

    def _handle_update(self, update):
        """Satu update Telegram: pesan atau callback query. Update
        lain diabaikan."""
        if not isinstance(update, dict):
            return
        if "message" in update:
            self._handle_message(update["message"])
        elif "callback_query" in update:
            self._handle_callback(update["callback_query"])

    # ---------- thread ----------
    def _poll_once(self):
        """Satu putaran long-poll getUpdates + proses semua update.
        Kembalikan True kalau putaran berhasil (tidak perlu backoff),
        False kalau getUpdates gagal. Tidak pernah raise."""
        try:
            updates = self._telegram.get_updates(
                offset=self._offset, timeout=POLL_TIMEOUT,
            )
        except Exception:
            logging.debug(
                "Kontrol Telegram: getUpdates gagal", exc_info=True
            )
            return False
        if updates is None:
            return False
        for update in updates:
            if self._stop_event.is_set():
                break
            try:
                self._handle_update(update)
            except Exception:
                logging.debug(
                    "Kontrol Telegram: gagal proses update",
                    exc_info=True,
                )
            try:
                uid = int(update.get("update_id", 0))
            except Exception:
                continue
            if self._offset is None or uid + 1 > self._offset:
                self._offset = uid + 1
        return True

    def _run_loop(self):
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                ok = self._poll_once()
            except Exception:
                # Jangan matikan bot kalau thread Telegram error.
                logging.debug(
                    "Kontrol Telegram: thread error", exc_info=True,
                )
                ok = False
            if ok:
                backoff = 1.0
                continue
            # Telegram mati / jaringan putus: backoff, tapi tetap
            # responsif terhadap stop.
            self._stop_event.wait(min(backoff, 30.0))
            backoff = min(backoff * 2, 30.0)

    def start(self):
        """Jalankan thread daemon. Jangan dipanggil dua kali.
        Kalau tidak ada token Telegram, thread TIDAK jalan (bot
        TeamTalk tetap jalan normal) — hanya dicatat di log."""
        if self._thread is not None and self._thread.is_alive():
            return
        if not self._ensure_clients():
            logging.warning(
                "Kontrol Telegram: TELEGRAM_BOT_TOKEN tidak ada, "
                "kontrol Telegram mati (bot TeamTalk tetap jalan)."
            )
            return
        self._stop_event.clear()
        self._offset = None
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True,
            name="telegram-control",
        )
        self._thread.start()
        logging.info("Kontrol Telegram aktif (Kontrol Istana).")

    def stop(self):
        """Hentikan thread latar belakang (untuk tes / shutdown).
        Menunggu maksimal STOP_JOIN_TIMEOUT detik; thread juga
        daemon, jadi proses tetap bisa keluar."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=STOP_JOIN_TIMEOUT)


def _get_telegram_control(bot):
    """Ambil (atau buat) TelegramControl yang menempel di bot.
    Pola yang sama seperti _get_scheduler di Nadia Security."""
    control = getattr(bot, "telegram_control", None)
    if control is None:
        control = TelegramControl(bot)
        bot.telegram_control = control
    return control
