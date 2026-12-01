import glob
import mpv
import os
import re
import threading
import time
from collections import deque
from bot.config_handler import ConfigHandler
import yt_dlp

# Kata pengisi yang dihapus saat membandingkan judul lagu, supaya lagu yang
# SAMA dari pengunggah berbeda tetap dikenali sebagai satu lagu walau
# judulnya beda-beda ("Merayu Tuhan", "Merayu Tuhan - Gisella (Official
# Video)", "Putri Gisella - WASIAT CINTAKU ... MERAYU TUHAN ...",
# "BENCI - KARAOKE DANGDUT JADUL MANTUL - NADA CEWE").
_FILLER_WORDS = {
    "feat", "ft", "featuring", "cover", "official", "lyrics", "lyric",
    "video", "music", "audio", "hd", "4k", "remix", "live", "version",
    "trending", "populer", "terpopuler", "lagu", "viral", "terbaru",
    "full", "album", "single", "clip", "mv", "hq", "sd", "remaster",
    "remastered", "acoustic", "akustik", "karaoke", "lirik", "terjemahan",
    "dangdut", "koplo", "jadul", "mantul", "nada", "cewe", "cewek",
    "cowo", "cowok", "pria", "wanita", "instrumental", "minus",
}

# Kata-kata di judul yang menandakan video BUKAN lagu — contoh dari
# Alpha Music Bot (fungsi _songlike di netfix.py, file apk-extract/
# assets/netfix.py dari aplikasi Alpha): "full movie, episode, full
# album, compilation, non-stop, jam-an, podcast, trailer, reaction"
# + durasi 45-900 detik. Ditambah kata Indonesia: berita, tutorial,
# vlog, wawancara, dokumenter, ceramah, kompilasi, dll. Dipakai buat
# menyaring hasil pencarian DAN rekomendasi autoplay supaya video
# berita/tutorial/vlog tidak ikut diputar (bukti: cari "poppy mercury
# surat undangan" lalu pencet N malah dapat video berita "Mengenang
# Perjalanan Karier dan Kepergian Cepat Poppy Mercury || Mega Musik
# Dalam Berita").
_BAD_TITLE_WORDS = re.compile(
    r"(?i)\b(full\s*movie|episode|full\s*album|kompilasi|compilation|"
    r"non[\s-]?stop|\d+\s*(hour|hr|jam|menit)s?|podcast|trailer|reaction|"
    r"berita|news|tutorial|vlog|wawancara|interview|dokumenter|documentary|"
    r"ceramah|khutbah|pengajian|live\s*streaming)\b"
)

def _looks_like_song(title, duration=None):
    """Apakah hasil ini kelihatan seperti SATU lagu (cara Alpha Music
    Bot: _songlike)? Tolak judul yang menandakan video bukan-musik
    dan durasi di luar 45-900 detik (tolak Shorts dan video panjang).
    Durasi None = tidak diketahui, cuma pakai filter judul."""
    if not title:
        return False
    if _BAD_TITLE_WORDS.search(title):
        return False
    if duration is not None:
        try:
            d = float(duration)
        except (TypeError, ValueError):
            d = None
        if d is not None and not (45 <= d <= 900):
            return False
    return True

def _song_key(title):
    """Judul inti lagu: huruf kecil, tanpa tanda baca, tanpa isi kurung,
    tanpa kata pengisi, dan tanpa akhiran milik (-ku/-mu/-nya) supaya
    'Harga Diri' dan 'Harga Diriku' dikenali sebagai lagu yang sama.
    Dipakai untuk mengenali lagu yang sama dari pengunggah berbeda
    walau judul lengkapnya beda."""
    t = (title or "").lower()
    # Hapus isi dalam kurung / kurung siku (biasanya "official video", "lyrics").
    t = re.sub(r"\([^)]*\)", " ", t)
    t = re.sub(r"\[[^\]]*\]", " ", t)
    t = "".join(c for c in t if c.isalnum() or c.isspace())
    words = []
    for w in t.split():
        if w in _FILLER_WORDS:
            continue
        # Lepas akhiran milik (-ku/-mu/-nya) kalau batangnya masih >= 3
        # huruf, supaya 'diriku'/'dirimu'/'dirinya' jadi 'diri' (lagu
        # yang sama), tapi 'aku'/'buku'/'ilmu' tidak rusak (batang < 3).
        for suffix in ("nya", "ku", "mu"):
            if w.endswith(suffix) and len(w) - len(suffix) >= 3:
                w = w[:-len(suffix)]
                break
        words.append(w)
    return " ".join(words)

def _same_song(title_a, title_b):
    """Apakah dua judul itu lagu yang sama (walau pengunggahnya beda)?
    Sama kalau judul intinya sama persis, atau salah satu judul inti
    terkandung di judul inti lainnya (minimal 8 karakter), atau keduanya
    berbagi frasa 2 kata berurutan (mis. 'merayu tuhan' ada di 'Merayu
    Tuhan - Gisella' maupun di kompilasi '... MERAYU TUHAN ...', dan
    'semua tentang kita' ada di versi Peterpan maupun Ariel Noah).
    Frasa bersama dipakai karena judul lagu spesifik sering muncul dalam
    bentuk berbeda: artis di tengah judul, kompilasi multi-lagu, atau
    dinyanyikan ulang artis lain."""
    ka = _song_key(title_a)
    kb = _song_key(title_b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    if len(ka) >= 8 and ka in kb:
        return True
    if len(kb) >= 8 and kb in ka:
        return True
    wa = ka.split()
    wb = kb.split()
    if len(wa) < 2 or len(wb) < 2:
        # Salah satu judul intinya cuma SATU kata (mis. "Benci"):
        # tidak ada frasa 2 kata untuk dibandingkan. Anggap sama kalau
        # kata tunggal itu (>= 4 huruf) muncul di judul lainnya —
        # "Benci" vs "BENCI - KARAOKE DANGDUT" itu lagu yang sama,
        # walau versi karaoke. (Risiko kecil: "Cinta" vs "Cinta Tak
        # Berujung" ikut dianggap sama — masih lebih baik daripada
        # lagu yang sama diputar berulang-ulang.)
        if len(wa) == 1 and len(wa[0]) >= 4 and wa[0] in wb:
            return True
        if len(wb) == 1 and len(wb[0]) >= 4 and wb[0] in wa:
            return True
        return False
    bigrams_b = set(zip(wb, wb[1:]))
    return any(pair in bigrams_b for pair in zip(wa, wa[1:]))

# Cookies YouTube (file cookies.txt di root proyek, TIDAK ikut ke GitHub).
# Tanpa cookies, YouTube memblokir ekstraksi stream dari IP Railway dengan
# "Sign in to confirm you're not a bot". Kalau file tidak ada, yt-dlp jalan
# tanpa cookies (pencarian tetap jalan, pemutaran bisa kena bot-check).
_COOKIES_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cookies.txt")
_YDL_COOKIES = {"cookiefile": _COOKIES_PATH} if os.path.exists(_COOKIES_PATH) else {}

class Player(mpv.MPV):
    config_handler = ConfigHandler()
    def __init__(self, *args, **kwargs):
        super().__init__(ytdl=False, vo='null', video=False, *args, **kwargs)
        self.playback_config = self.config_handler.get_playback_config()
        self.is_playing=False
        self.volume=self.playback_config['default_volume']
        self.current_link=None
        self.search_results = {}
        self.current_search_index = 0
        self.recent_history = {}
        # Riwayat videoId lagu yang sudah diputar (maks 50) — dipakai
        # validasi rekomendasi autoplay supaya lagu yang sama tidak
        # diputar berulang-ulang.
        self._played_video_ids = deque(maxlen=50)
        self.end_callback = None
        self.set_output_device()
        # Tanpa login OAuth2: plugin yt-dlp-youtube-oauth2 (username "oauth2")
        # memulai alur device-code interaktif dan macet menunggu kode, jadi
        # lagu tidak pernah diputar. Ekstraksi memakai cookies (kalau ada)
        # supaya YouTube tidak memblokir dengan bot-check.
        self.ydl = yt_dlp.YoutubeDL({
            # Utamakan format file langsung (http/https, mis. m4a itag 140)
            # supaya mpv menerima URL-nya; HLS (m3u8) jadi pilihan terakhir
            # karena mpv pernah menolak URL manifest YouTube.
            'format': 'bestaudio[ext=m4a][protocol^=http]/bestaudio[protocol^=http]/bestaudio/best',
            'noplaylist': True,
            'extract-audio': True,
            'audio-format': 'm4a',
            **_YDL_COOKIES,
        })
        # Downloader untuk fallback: kalau mpv menolak memutar URL stream
        # langsung (pernah terjadi: "Invalid value for mpv parameter" untuk
        # URL YouTube), unduh dulu audionya ke file lokal lalu putar file
        # itu — cara yang dipakai MediaStreamer dan terbukti jalan.
        self.download_ydl = yt_dlp.YoutubeDL({
            'format': 'bestaudio[ext=m4a]/bestaudio/best',
            'noplaylist': True,
            'quiet': True,
            'outtmpl': '/tmp/ttutils-audio-%(id)s.%(ext)s',
            **_YDL_COOKIES,
        })
        # Ekstraktor rekomendasi (Mix YouTube): tanpa noplaylist supaya
        # playlist Mix bisa diambil utuh, extract_flat supaya cepat (cuma
        # daftar entri, tanpa info per video).
        self.recommend_ydl = yt_dlp.YoutubeDL({
            'quiet': True,
            'extract_flat': True,
            'skip_download': True,
            **_YDL_COOKIES,
        })
        self._downloaded_file = None
        # Lightweight client used only for searching (flat extraction: no
        # per-video info fetch). youtube-search-python is unmaintained and
        # broken, so search goes through yt-dlp's ytsearch instead.
        self.search_ydl = yt_dlp.YoutubeDL({
            'quiet': True,
            'noplaylist': True,
            'extract_flat': True,
            'skip_download': True,
            **_YDL_COOKIES,
        })

    def search_youtube(self, query, callback=None):
        """Searches YouTube in a separate thread (via yt-dlp ytsearch)."""
        def search_thread():
            results = []
            seen_titles = set()
            # Hasil yang ditolak filter lagu (bukan-musik) — dipakai
            # sebagai cadangan kalau SEMUA hasil ditolak, supaya
            # pengguna tetap dapat sesuatu (cara Alpha: kalau tidak ada
            # yang kelihatan seperti lagu, pakai hasil pertama).
            rejected = []
            # Aturan Alpha (_songlike): kalau kata yang dicari sendiri
            # mengandung kata penanda bukan-musik (mis. pengguna memang
            # cari "podcast"), jangan saring judulnya.
            filter_titles = not _BAD_TITLE_WORDS.search(query or "")
            try:
                # Cari di YouTube MUSIC dulu supaya hasilnya cuma lagu —
                # ytsearch biasa sering mengembalikan video bukan-musik
                # (mis. cari "bertahan sakit berkulit" malah dapat video
                # dokter "Penyakit Autoimun" / "Herpes", atau cari "benci"
                # dapat video motivasi "Move On" yang ikut diputar dan
                # bikin Emon bingung).
                # CARA: buka URL pencarian music.youtube.com langsung —
                # awalan ytmsearch TIDAK ADA di yt-dlp (tidak ada
                # extractor YoutubeMusicSearchIE; yang ada cuma
                # YoutubeMusicSearchURLIE untuk URL music.youtube.com).
                # Kalau YouTube Music kosong/gagal, jatuh ke ytsearch biasa.
                def _tambah_hasil(entries):
                    # Masukkan entri pencarian ke results (lewati channel
                    # & playlist, buang duplikat lagu yang sama).
                    for entry in (entries or []):
                        if not entry:
                            continue
                        # Lewati channel & playlist: hanya video yang bisa diputar.
                        # ytsearch kadang mengembalikan channel sebagai hasil pertama
                        # (mis. "putri gisella" -> channel PUTRIGISELLA); kalau
                        # channel yang diputar, bot malah mengekstrak 42 video
                        # satu-satu (7 menit) dan tetap tidak bunyi.
                        if entry.get("_type") in ("channel", "playlist"):
                            continue
                        video_id = entry.get("id", "")
                        link = (entry.get("webpage_url") or entry.get("url") or
                                (f"https://www.youtube.com/watch?v={video_id}" if video_id else ""))
                        if not link or "watch?v=" not in link:
                            continue
                        title = entry.get("title") or ""
                        if link:
                            # Saring video bukan-musik (cara Alpha Music
                            # Bot: _songlike) — tolak judul berita /
                            # tutorial / vlog / podcast / trailer /
                            # reaction / film panjang, dan durasi di luar
                            # 45-900 detik. Video berita "Mengenang
                            # Perjalanan Karier ... Poppy Mercury ||
                            # Mega Musik Dalam Berita" tertolak di sini.
                            if filter_titles and not _looks_like_song(title, entry.get("duration")):
                                rejected.append({"title": title, "link": link})
                                continue
                            # Hapus duplikat lagu: pencarian lagu spesifik sering
                            # mengembalikan lagu YANG SAMA dari banyak pengunggah
                            # dengan judul beda-beda ("Merayu Tuhan", "Merayu
                            # Tuhan - Gisella (Official Video)", kompilasi
                            # "WASIAT CINTAKU ... MERAYU TUHAN ...") — kalau
                            # ikut semua, autoplay muter lagu yang sama
                            # berulang-ulang. Bandingkan judul inti (tanpa kata
                            # pengisi & isi kurung); lagu dianggap sama kalau
                            # judul intinya sama atau saling terkandung.
                            key = _song_key(title)
                            if key and any(_same_song(title, prev) for prev in seen_titles):
                                continue
                            seen_titles.add(title)
                            results.append({"title": title, "link": link})
                info = None
                try:
                    from urllib.parse import quote_plus
                    ytm_url = f"https://music.youtube.com/search?q={quote_plus(query)}"
                    info = self.search_ydl.extract_info(ytm_url, download=False)
                except Exception as ytm_err:
                    print(f"[search] YouTube Music gagal ({ytm_err}); fallback ke ytsearch")
                    info = None
                if info and info.get("entries"):
                    _tambah_hasil(info.get("entries"))
                # YouTube Music cuma mengembalikan sedikit hasil (kadang
                # cuma 6) — lagu aslinya bisa tidak masuk daftar (mis.
                # cari "luruh cintaku sonia" cuma dapat 6, yang pertama
                # malah cover Amanda Atilla, bukan lagu aslinya).
                # Kalau hasilnya kurang dari 10, lengkapi dengan ytsearch
                # biasa (20 hasil) supaya lagu aslinya punya peluang
                # muncul; hasil YouTube Music tetap di depan, hasil
                # ytsearch cuma tambahan di belakang.
                if len(results) < 10:
                    try:
                        info2 = self.search_ydl.extract_info(f"ytsearch20:{query}", download=False)
                        if info2 and info2.get("entries"):
                            _tambah_hasil(info2.get("entries"))
                    except Exception as yt_err:
                        print(f"[search] ytsearch tambahan gagal ({yt_err})")
            except Exception as e:
                print(f"Error searching YouTube: {e}")
            # Kalau SEMUA hasil ditolak filter lagu, pakai hasil yang
            # ditolak itu (cara Alpha: kalau tidak ada yang kelihatan
            # seperti lagu, pakai hasil pertama) — supaya pengguna tetap
            # dapat sesuatu, bukan "tidak ditemukan".
            if not results and rejected:
                print(f"[search] semua {len(rejected)} hasil ditolak filter lagu; pakai hasil apa adanya")
                results = rejected[:10]
            if callback:
                callback(results)

        threading.Thread(target=search_thread).start()  # Run search in a new thread

    def fetch_recommendations(self, video_id, callback=None):
        """Ambil rekomendasi lagu mirip untuk autoplay — cara autoplay
        Rocky/MediaStreamer: daftar lagu terus diisi lagu baru supaya
        musik tidak pernah habis dan tidak mengulang lagu yang sama.
        Jalan di thread latar, hasilnya dikirim ke callback sebagai
        list {"title": ..., "link": ...} (maks 15).
        CARA BARU (riset internet 1 Des 2026): pakai library ytmusicapi
        (YouTube Music radio: get_watch_playlist(videoId, radio=True))
        buat MILIH lagu berikutnya satu per satu, lalu tiap calon
        Divalidasi dulu — harus ada artisnya, durasi 60-600 detik,
        belum pernah diputar, dan artisnya dirotasi supaya ganti-ganti.
        Baru lagu yang lolos yang masuk daftar. Jangan pernah putar
        playlist Mix langsung: Mix YouTube biasa (RD) pool-nya semua
        video YouTube (bisa kecampur vlog/tutorial/video polisi), dan
        Mix YouTube Musik (RDAMVM) pun tidak ada jaminan 100% lagu.
        Kalau ytmusicapi gagal / tidak ada lagu yang lolos, jatuh ke
        cara lama (Mix yt-dlp RDAMVM lalu RD) supaya autoplay tetap
        dapat lagu baru. Jumlah hasilnya memang acak — tergantung lagu
        apa saja yang dikembalikan YouTube untuk video itu."""
        def fetch_thread():
            results = []
            try:
                results = self._fetch_radio_ytmusic(video_id)
            except Exception as ytm_err:
                print(f"[autoplay] ytmusicapi gagal ({ytm_err}); fallback ke Mix yt-dlp")
                results = []
            if not results:
                results = self._fetch_mix_ytdlp(video_id)
            if callback:
                callback(results)

        threading.Thread(target=fetch_thread, daemon=True).start()

    def _fetch_radio_ytmusic(self, video_id):
        """Radio YouTube Musik via ytmusicapi: ambil daftar lagu mirip
        untuk satu lagu, validasi tiap calon, kembalikan maks 15 lagu
        yang lolos (artis dirotasi supaya ganti-ganti). List kosong
        kalau ytmusicapi tidak terpasang / gagal / tidak ada yang lolos."""
        try:
            from ytmusicapi import YTMusic
        except ImportError:
            print("[autoplay] ytmusicapi tidak terpasang; fallback ke Mix yt-dlp")
            return []
        try:
            ytm = YTMusic()
            data = ytm.get_watch_playlist(videoId=video_id, limit=25, radio=True)
        except Exception as e:
            print(f"[autoplay] get_watch_playlist gagal ({e})")
            return []
        tracks = (data or {}).get("tracks") or []
        # Validasi tiap calon lagu.
        validated = []
        seen_ids = set()
        for track in tracks:
            if not isinstance(track, dict):
                continue
            vid = track.get("videoId") or ""
            if not vid:
                continue
            if vid in self._played_video_ids or vid in seen_ids:
                continue
            seen_ids.add(vid)
            title = (track.get("title") or "").strip()
            if not title:
                continue
            # Saring judul bukan-musik (cara Alpha: _songlike) — radio
            # YouTube Musik pun bisa kecampur video berita/tutorial.
            if _BAD_TITLE_WORDS.search(title):
                continue
            artists = track.get("artists") or []
            artist_names = [ (a or {}).get("name", "") for a in artists if isinstance(a, dict) ]
            artist_names = [ n for n in artist_names if n ]
            # Harus ada artisnya — video bukan-musik (vlog/tutorial)
            # tidak punya metadata artis di YouTube Musik.
            if not artist_names:
                continue
            # Durasi wajar 60-600 detik: tolak Shorts/klip (<60 dtk)
            # dan DJ set/podcast/ceramah (>600 dtk).
            dur = track.get("duration_seconds")
            if dur is None:
                dur_str = track.get("duration") or ""
                try:
                    parts = [int(p) for p in str(dur_str).split(":")]
                    dur = 0
                    for p in parts:
                        dur = dur * 60 + p
                except (ValueError, TypeError):
                    dur = None
            if dur is None or dur < 60 or dur > 600:
                continue
            link = f"https://music.youtube.com/watch?v={vid}"
            validated.append({
                "title": title,
                "link": link,
                "videoId": vid,
                "artist": artist_names[0],
            })
        if not validated:
            return []
        # Rotasi artis: susun supaya lagu berturut-turut dari artis
        # yang berbeda (ambil satu dari tiap artis bergiliran) — ini
        # yang bikin autoplay ganti-ganti artis kayak MediaStreamer.
        by_artist = {}
        order = []
        for song in validated:
            key = (song["artist"] or "").lower()
            if key not in by_artist:
                by_artist[key] = []
                order.append(key)
            by_artist[key].append(song)
        rotated = []
        idx = 0
        while len(rotated) < 15:
            added_this_round = False
            for key in order:
                songs = by_artist[key]
                if idx < len(songs):
                    rotated.append(songs[idx])
                    added_this_round = True
                    if len(rotated) >= 15:
                        break
            if not added_this_round:
                break
            idx += 1
        print(f"[autoplay] radio YouTube Musik: {len(rotated)} lagu lolos validasi (dari {len(tracks)} calon)")
        return [{"title": s["title"], "link": s["link"]} for s in rotated]

    def _fetch_mix_ytdlp(self, video_id):
        """Cara lama: ambil Mix lewat yt-dlp (RDAMVM dulu, lalu RD).
        Dipakai kalau ytmusicapi gagal / tidak ada lagu yang lolos."""
        results = []
        try:
            # Mix YouTube MUSIK dulu (RDAMVM) supaya rekomendasinya
            # cuma lagu — Mix YouTube biasa (RD) bisa kecampur video
            # bukan-musik (vlog, video reaksi, dll.) yang ikut
            # diputar autoplay dan bikin Emon bingung. Kalau Mix
            # YouTube Musik kosong/gagal, jatuh ke Mix biasa (RD)
            # supaya autoplay tetap dapat lagu baru.
            mix_url = f"https://music.youtube.com/watch?v={video_id}&list=RDAMVM{video_id}"
            info = self.recommend_ydl.extract_info(mix_url, download=False)
            entries = info.get("entries") or []
            if not entries:
                print(f"[autoplay] Mix YouTube Musik kosong; fallback ke Mix biasa")
                mix_url = f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}"
                info = self.recommend_ydl.extract_info(mix_url, download=False)
                entries = info.get("entries") or []
            for entry in entries:
                if not entry:
                    continue
                if entry.get("_type") in ("channel", "playlist"):
                    continue
                entry_id = entry.get("id", "")
                link = (entry.get("webpage_url") or entry.get("url") or
                        (f"https://www.youtube.com/watch?v={entry_id}" if entry_id else ""))
                if not link or "watch?v=" not in link:
                    continue
                title = entry.get("title") or ""
                # Saring video bukan-musik (cara Alpha: _songlike) —
                # Mix biasa bisa kecampur berita/tutorial/vlog.
                if title and not _looks_like_song(title, entry.get("duration")):
                    continue
                if title:
                    results.append({"title": title, "link": link})
                if len(results) >= 20:
                    break
        except Exception as e:
            print(f"Error fetching recommendations: {e}")
        return results

    def play_stream(self, link):
        """Plays the audio stream using yt_dlp."""
        try:
            print(f"[player] play_stream mulai: {link}")
            info = self.ydl.extract_info(link, download=False)
            # Pengaman: kalau yang diekstrak ternyata playlist/channel (mis.
            # lewat /u dengan tautan channel), ambil video pertamanya saja
            # supaya tidak mengekstrak puluhan video dan tidak bunyi.
            if info.get('_type') == 'playlist' and info.get('entries'):
                first = next((e for e in info['entries'] if e), None)
                if first:
                    info = first
            direct_link = info['url']
            self._media_title = info['title']
            print(f"[player] stream URL len={len(direct_link) if direct_link else 0} proto={info.get('protocol')} ext={info.get('ext')}")
            self.is_playing = True
            # Catat waktu mulai + info lagu supaya kalau mpv gagal memuat
            # stream-nya diam-diam (mis. YouTube 403 karena mpv tidak
            # mengirim cookies), _on_idle_active bisa mencoba fallback
            # unduh-dulu. Tanpa ini, lagu gagal tanpa suara dan tanpa error.
            self._play_start_time = time.time()
            self._current_info = info
            self._download_fallback_tried = False
            try:
                print(f"[player] mpv.play mulai")
                self.play(direct_link)
                print(f"[player] mpv.play kembali (tidak blokir)")
            except Exception as stream_err:
                # mpv menolak URL stream-nya (mis. URL manifest/HLS YouTube):
                # fallback ke unduh-dulu-putar-file-lokal.
                print(f"[player] stream play gagal ({stream_err}); fallback: unduh dulu")
                self._play_downloaded(link, info)
            self.current_link = link
            # Catat videoId lagu yang diputar supaya rekomendasi autoplay
            # tidak mengulang lagu yang sama.
            try:
                if "watch?v=" in link:
                    _vid = link.split("watch?v=", 1)[1].split("&")[0].split("#")[0]
                    if _vid and _vid not in self._played_video_ids:
                        self._played_video_ids.append(_vid)
            except (AttributeError, TypeError, IndexError):
                pass
            print(f"[player] observe idle-active mulai")
            self.observe_property('idle-active', self._on_idle_active)
            print(f"[player] observe idle-active selesai")
            self.add_to_recent_history(self._media_title, link)
            print(f"[player] play_stream selesai: {self._media_title}")

        except Exception as e:
            print(f"Error playing stream: {e}")

    def _play_downloaded(self, link, info):
        """Unduh audio ke file lokal lalu putar file itu (fallback)."""
        # Hapus file unduhan lagu sebelumnya supaya /tmp tidak penuh.
        if self._downloaded_file and os.path.exists(self._downloaded_file):
            try:
                os.remove(self._downloaded_file)
            except OSError:
                pass
            self._downloaded_file = None
        self.download_ydl.download([link])
        # Cari file hasil unduhan (ekstensi mengikuti format yang didapat).
        video_id = info.get('id') or ''
        candidates = sorted(glob.glob(f'/tmp/ttutils-audio-{video_id}.*'))
        if not candidates:
            candidates = sorted(glob.glob('/tmp/ttutils-audio-*'))
        if not candidates:
            raise RuntimeError('file audio hasil unduhan tidak ketemu')
        local_file = candidates[-1]
        self._downloaded_file = local_file
        print(f"[player] memutar file lokal: {local_file}")
        # Reset waktu mulai supaya kalau file lokal ini selesai diputar,
        # _on_idle_active menghitung durasi dari file ini (bukan dari
        # percobaan stream yang gagal), jadi tidak memicu fallback lagi.
        self._play_start_time = time.time()
        self.play(local_file)

    def pause_stream(self):
        self.pause=True

    def seek_forward(self, amount):
        self.seek(amount, reference="relative")

    def seek_back(self, amount):
        try:
            amount=-amount
            self.seek(amount)
        except:
            raise(ValueError)

    def _on_idle_active(self, name, value):
        """Callback function for 'idle-active' property change."""
        if value is True and self.is_playing:
            # Kalau lagu berhenti dalam < 10 detik sesudah mulai, itu
            # hampir pasti mpv gagal memuat stream-nya diam-diam (mis.
            # YouTube 403 — mpv tidak mengirim cookies seperti yt-dlp).
            # Coba sekali dengan fallback unduh-dulu-putar-file-lokal
            # (cara MediaStreamer, terbukti jalan) sebelum menyerah.
            played = time.time() - getattr(self, '_play_start_time', 0)
            if played < 10 and not getattr(self, '_download_fallback_tried', False):
                self._download_fallback_tried = True
                print(f"[player] lagu berhenti setelah {played:.1f} detik (gagal muat stream?); fallback: unduh dulu")
                try:
                    self._play_downloaded(self.current_link, getattr(self, '_current_info', None) or {})
                    return
                except Exception as e:
                    print(f"[player] fallback unduh gagal: {e}")
            self.is_playing = False

            # Stop observing idle-active to prevent further triggers 
            self.unobserve_property('idle-active', self._on_idle_active)

            if self.end_callback: 
                self.end_callback()

    def set_output_device(self):
        """Sets the output device based on the config file index."""
        output_device_index = self.config_handler.get_playback_config().get("output_device")
        if output_device_index is not None:
            try:
                output_device_index = int(output_device_index)  # Convert from string to int
                output_devices = self.audio_device_list
                if 0 <= output_device_index < len(output_devices):
                    device_name = output_devices[output_device_index]['name']
                    self.audio_device = device_name
                    print(f"Output device set to: {device_name}")
                else:
                    print("Invalid output device index in config file.")
            except (ValueError, IndexError) as e:
                print(f"Error setting output device: {e}")

    def format_time(self, seconds):
        minutes = int(seconds // 60)
        hours = minutes // 60

        sec = round(seconds % 60, 2)

        if sec == 60:
            sec = 0
            minutes += 1

        if minutes == 60:
            minutes = 0
            hours += 1

        minutes %= 60  # Equivalent to minutes = minutes % 60
        return f"{hours:02d}:{minutes:02d}:{sec:05.2f}" 

    def add_to_recent_history(self, title, link):
        """Adds a played video to the recent history."""
        if len(self.recent_history) >= 32:
            self.recent_history.pop(next(iter(self.recent_history)))
        self.recent_history[title] = link

    def get_recent_history(self):
        """Returns the recent history as a formatted string."""
        if not self.recent_history:
            return "Riwayat masih kosong."

        history_str = "Riwayat Terakhir:\n"
        for i, (title, link) in enumerate(self.recent_history.items()):
            history_str += f"{i+1}: {title}\n"
        return history_str

    def play_from_history(self, index):
        """Plays a video from the recent history based on its index."""
        if 1 <= index <= len(self.recent_history):
            title = list(self.recent_history.keys())[index - 1]
            link = self.recent_history[title]
            self.play_stream(link)
            return f"Memutar: {title}"
        else:
            return "Nomor riwayat tidak valid."