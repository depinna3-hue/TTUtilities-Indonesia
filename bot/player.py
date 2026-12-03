import glob
import json
import math
import mpv
import os
import queue
import random
import re
import requests
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

# Kata-kata di judul yang menandakan video BUKAN lagu — daftar LENGKAP
# dari Alpha Music Bot (regex NOT_A_SONG versi Java di dex + media.py):
# reaction, karaoke, instrumental, cover, tutorial, podcast, live
# stream, shorts, slowed/reverb/sped up, 8d, nightcore, bass boost,
# best of, top N, hits 20xx, tiktok mix, dance practice, fancam,
# parody, review, documentary, full movie, episode, medley, mashup,
# dan kawan-kawan — ditambah kata Indonesia: berita, tutorial, vlog,
# wawancara, dokumenter, ceramah, kompilasi, dll. Dipakai buat
# menyaring hasil pencarian DAN kandidat picker autoplay supaya video
# berita/tutorial/vlog tidak ikut diputar (bukti: cari "poppy mercury
# surat undangan" lalu pencet N malah dapat video berita "Mengenang
# Perjalanan Karier dan Kepergian Cepat Poppy Mercury || Mega Musik
# Dalam Berita"). Catatan: kata "live" saja TIDAK masuk daftar — lagu
# versi live itu lagu beneran (cuma kena penalti skor di picker);
# yang ditolak cuma "live stream/livestream". DITAMBAH "ngamen" (1 Des
# 2026, perintah Emon "samain kayak Parekoy/Alfia"): versi Live Ngamen
# ditolak keras — Emon terus dapat "(Live Ngamen)" berurutan dan harus
# skip tiap beberapa detik. "live" saja tetap TIDAK masuk daftar
# (konser live resmi itu lagu beneran, cuma kena penalti skor).
# Pengecualian ala Alpha: kalau query mengandung "ngamen" (pengguna
# memang mau ngamen) saringan mati (filter_titles), dan kalau semua
# hasil ditolak, hasil apa adanya dipakai (rejected).
_BAD_TITLE_WORDS = re.compile(
    r"(?i)\b(?:reaction|reacts|reacting|karaoke|instrumental|minus\s+one|"
    r"backing\s+track|tutorial|lesson|chords|how\s+to\s+play|drum\s+cover|"
    r"guitar\s+cover|piano\s+cover|cover|\d+\s*(?:hours?|hrs?|jam|menit)s?|"
    r"loop(?:ed)?|non[\s-]?stop|playlist|compilation|kompilasi|full\s+album|"
    r"album\s+mix|mega\s?mix|medley|mash[\s-]?up|podcast|interview|wawancara|"
    r"vlog|behind\s+the\s+scenes|making\s+of|teaser|trailer|shorts|slowed|"
    r"reverb|sped\s+up|speed\s+up|8d|nightcore|bass\s+boost(?:ed)?|best\s+of|"
    r"greatest\s+hits|top\s+\d+|hits\s+(?:of\s+)?(?:19|20)\d\d|\d+\s+songs|"
    r"love\s+songs\s+20\d*|tiktok\s+(?:mix|compilation)|dance\s+practice|"
    r"fancam|fan\s*cam|stage\s+mix|choreography|lyric\s+prank|parody|review|"
    r"explained|live\s*stream(?:ing)?|ngamen|24\s*/\s*7|radio\s+24|full\s+concert|"
    r"full\s+show|documentary|dokumenter|full\s+movie|movie|episode|"
    r"ep\.?\s*\d+|berita|news|ceramah|khutbah|pengajian|drama|sinetron|"
    r"drakor|sandiwara|polisi|police|penyidikan|penyidik|investigation)\b"
)

# Kategori YouTube yang jelas-jelas BUKAN musik — dipakai gerbang Topic
# sebagai penolak eksplisit. Cara MediaStreamer: podcast/talk itu
# layanan terpisah (Podcast RSS / Apple Podcasts), bukan musik; di sini
# dipakai sebagai jaring kedua supaya podcast/ceramah/berita tidak
# lolos gerbang walau judulnya bersih. "Music" selalu menang atas
# daftar ini (dicek dulu). Kategori lain (mis. "Entertainment",
# "People & Blogs") tidak masuk daftar — banyak video klip resmi
# berkategori itu, jadi tidak ditolak.
_TOPIC_NON_MUSIC_CATEGORIES = frozenset({
    "news & politics", "education", "science & technology",
    "howto & style", "comedy", "gaming", "sports",
    "autos & vehicles", "pets & animals", "travel & events",
    "nonprofits & activism", "podcasts", "shows", "movies",
})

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

def _jaccard_same(wa, wb):
    """Apakah dua daftar kata judul itu lagu yang sama menurut
    kemiripan kata (Jaccard)? Sama kalau berbagi >= 2 kata DAN
    Jaccard himpunan katanya >= 0.5 — mis. 'Cinta Berubah Benci'
    vs 'Cinta Jadi Benci' (berbagi 'cinta'+'benci', Jaccard 0.5)
    itu versi lagu yang sama walau satu kata di tengah beda dan
    tidak ada frasa 2 kata yang sama. Tidak kena kalau cuma berbagi
    1 kata ('Benci Tapi Rindu' vs 'Cinta Berubah Benci') atau
    Jaccard-nya rendah ('Cinta' vs 'Cinta Tak Berujung', 0.33)."""
    set_a = set(wa or [])
    set_b = set(wb or [])
    shared = set_a & set_b
    if len(shared) < 2:
        return False
    union = set_a | set_b
    if not union:
        return False
    return len(shared) / len(union) >= 0.5

def _segment_is_channel(seg_words, chan_words):
    """Apakah segmen judul itu nama channel/uploader (sama persis, atau
    salah satu berisi semua kata yang lain — mis. 'Rhoma Irama Official'
    vs 'Rhoma Irama')? Butuh >= 2 kata di sisi yang lebih pendek supaya
    nama channel 1 kata tidak menelan segmen judul yang kebetulan sama."""
    if not seg_words or not chan_words:
        return False
    if seg_words == chan_words:
        return True
    small, big = (seg_words, chan_words) if len(seg_words) <= len(chan_words) else (chan_words, seg_words)
    return len(small) >= 2 and all(w in big for w in small)


def _strip_channel_from_title(title, channel):
    """Hapus nama channel/uploader dari judul ('Lagu A - Rhoma Irama'
    atau 'Rhoma Irama - Lagu A' -> 'Lagu A') untuk keperluan dedup
    playlist: semua lagu satu artis berbagi bigram nama artisnya, dan
    tanpa ini dedup menganggap lagu-lagu beda dari artis yang sama itu
    lagu yang sama (playlist satu artis runtuh jadi 1 lagu). Judul yang
    disimpan tetap judul lengkap aslinya; yang dipangkas cuma salinan
    untuk perbandingan dedup."""
    if not title or not channel:
        return title
    chan_words = _song_key(channel).split()
    if not chan_words:
        return title
    parts = [p.strip() for p in title.split(" - ")]
    if len(parts) < 2:
        return title
    kept = []
    removed = False
    for p in parts:
        pw = _song_key(p).split()
        if pw and _segment_is_channel(pw, chan_words):
            removed = True
            continue
        kept.append(p)
    if removed and kept:
        return " - ".join(kept).strip()
    return title


def _same_song(title_a, title_b):
    """Apakah dua judul itu lagu yang sama (walau pengunggahnya beda)?
    Sama kalau judul intinya sama persis, atau salah satu judul inti
    terkandung di judul inti lainnya (minimal 8 karakter), atau keduanya
    berbagi frasa 2 kata berurutan (mis. 'merayu tuhan' ada di 'Merayu
    Tuhan - Gisella' maupun di kompilasi '... MERAYU TUHAN ...', dan
    'semua tentang kita' ada di versi Peterpan maupun Ariel Noah),
    atau kemiripan katanya tinggi (Jaccard >= 0.5 dengan >= 2 kata
    sama — mis. 'Cinta Berubah Benci' vs 'Cinta Jadi Benci' itu versi
    lagu yang sama walau satu kata di tengah beda).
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
    if any(pair in bigrams_b for pair in zip(wa, wa[1:])):
        return True
    # Kemiripan kata (Jaccard): judul yang kata-katanya kebanyakan
    # sama itu lagu yang sama walau satu kata di tengah beda — mis.
    # "Cinta Berubah Benci" vs "Cinta Jadi Benci" vs "Cinta Menjadi
    # Benci" vs "Cinta Dan Benci" (semuanya versi lagu yang sama).
    if _jaccard_same(wa, wb):
        return True
    # Kunci tambahan (songkeys Alpha + kunci 'w:' Parekoy): kunci huruf
    # diurutkan sama, kunci kata diurutkan sama, atau semua kata judul
    # yang lebih pendek ada di judul yang lebih panjang.
    core_a = _core_key(title_a)
    core_b = _core_key(title_b)
    if core_a is not None and core_a == core_b:
        return True
    wk_a = _word_key(title_a)
    wk_b = _word_key(title_b)
    if wk_a and wk_a == wk_b:
        return True
    return _same_song_parts(title_a, title_b)

# ---------------------------------------------------------------------------
# Pengenal identitas lagu (songkeys) — ditulis ulang dari pelajaran cara
# kerja Alpha Music Bot (songkeys) dan Parekoy (SongKey): normalisasi
# agresif, buang nama channel/feat/noise dari judul, kenali artis dari
# channel yang di-strip, dan bandingkan lagu lewat beberapa kunci
# sekaligus (kunci inti huruf-diurutkan, kunci kata-diurutkan, judul
# telanjang, dan part-containment). Dipakai dedup pencarian + picker
# autoplay. Bukan salinan kode mereka — ditulis ulang dengan kata-kata
# dan struktur sendiri.
# ---------------------------------------------------------------------------

def _squash(text):
    """Huruf kecil, hanya huruf/angka yang dipertahankan."""
    return "".join(c for c in (text or "").lower() if c.isalnum())

def _script_of(title):
    """Aksara dominan judul: latin, cyrillic, arabic, cjk, hangul,
    devanagari, thai, atau other. Dipakai penalti bahasa di picker:
    lagu yang aksaranya beda dari seed (mis. seed lagu Indonesia lalu
    calon berbahasa Rusia) kena penalti besar — cara Alpha menjaga
    'gaya sama' tanpa perlu API genre."""
    counts = {}
    for ch in (title or ""):
        o = ord(ch)
        if ("a" <= ch <= "z") or ("A" <= ch <= "Z") or 0x00C0 <= o <= 0x024F:
            name = "latin"
        elif 0x0400 <= o <= 0x04FF:
            name = "cyrillic"
        elif 0x0600 <= o <= 0x06FF:
            name = "arabic"
        elif 0x4E00 <= o <= 0x9FFF or 0x3040 <= o <= 0x30FF:
            name = "cjk"
        elif 0xAC00 <= o <= 0xD7AF:
            name = "hangul"
        elif 0x0900 <= o <= 0x097F:
            name = "devanagari"
        elif 0x0E00 <= o <= 0x0E7F:
            name = "thai"
        elif ch.isalpha():
            name = "other"
        else:
            continue
        counts[name] = counts.get(name, 0) + 1
    if not counts:
        return "latin"
    return max(counts.items(), key=lambda kv: kv[1])[0]

def _core_key(title):
    """Sidik jari judul: huruf-huruf judul inti yang diurutkan. Tidak
    peduli urutan kata/huruf — 'surat undangan' dan 'undangan surat'
    kuncinya sama. None kalau terlalu pendek."""
    q = _squash(_song_key(title))
    if len(q) < 3:
        return None
    return "".join(sorted(q))

def _artist_from_channel(channel):
    """Artis dari nama channel: buang akhiran '- Topic', VEVO,
    Official, Music, TV, Channel, Records, PH berulang kali."""
    name = (channel or "").strip()
    if not name:
        return ""
    name = re.sub(r"(?i)\s*-\s*topic\s*$", "", name).strip()
    changed = True
    while changed:
        changed = False
        m = re.search(r"(?i)\s+(vevo|official|music|tv|channel|records|ph)\s*$", name)
        if m and len(name[:m.start()].strip()) >= 2:
            name = name[:m.start()].strip()
            changed = True
    name = re.sub(r"\([^)]*\)", " ", name)
    name = "".join(c for c in name.lower() if c.isalnum() or c.isspace())
    return " ".join(name.split())

def _channel_artist_in_title(title, chan_artist):
    """Apakah nama artis channel muncul di judul (bentuk squash,
    minimal 4 huruf)? Dipakai gerbang Topic: video resmi artis
    biasanya mencantumkan nama artis di judul ('Hari Ini Engkau
    Disana - Putri Gisella' di channel 'Putri Gisella'). Bentuk
    squash membuat 'PUTRIGISELLA' (handle channel) tetap cocok
    dengan 'Putri Gisella' di judul."""
    sq_chan = _squash(chan_artist)
    if len(sq_chan) < 4:
        return False
    return sq_chan in _squash(title)

def _artist_from_title(title, channel=""):
    """Artis dari judul (4 tingkat, cara Parekoy): (1) artis channel
    muncul sebagai kata utuh di judul; (2) pola 'by <artis>' di ujung
    judul; (3) belahan 'Artis - Judul' kalau salah satu belahannya
    cocok dengan artis channel; (4) artis channel. Konservatif: kalau
    tidak yakin, kembalikan artis channel (atau kosong) daripada
    menebak artis yang salah."""
    chan_artist = _artist_from_channel(channel or "")
    norm_title = " ".join(
        "".join(c for c in (title or "").lower() if c.isalnum() or c.isspace()).split())
    if chan_artist:
        if re.search(r"(?<![a-z0-9])" + re.escape(chan_artist) + r"(?![a-z0-9])", norm_title):
            return chan_artist
    m = re.search(r"\bby\s+([a-z0-9][a-z0-9 ]*?)\s*$", norm_title)
    if m and len(m.group(1).split()) <= 4:
        return m.group(1).strip()
    for sep in (" - ", "|", " ~ "):
        if sep in (title or ""):
            for p in [x.strip() for x in title.split(sep)]:
                p_norm = " ".join(
                    "".join(c for c in p.lower() if c.isalnum() or c.isspace()).split())
                if chan_artist and p_norm == chan_artist:
                    return chan_artist
            break
    return chan_artist

def _same_artist_one(a, b):
    """Satu pasangan nama artis: sama persis, sama sesudah spasi
    dihapus, atau yang lebih pendek (>= 4 huruf) terkandung sebagai
    kata utuh di nama yang lebih panjang ('gisella' di 'putri gisella')."""
    na = _squash(a)
    nb = _squash(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if len(na) <= len(nb):
        short, long_name = a, b
    else:
        short, long_name = b, a
    short_words = "".join(c for c in short.lower() if c.isalnum() or c.isspace()).split()
    long_words = "".join(c for c in long_name.lower() if c.isalnum() or c.isspace()).split()
    short_joined = " ".join(short_words)
    long_joined = " ".join(long_words)
    if len("".join(short_words)) >= 4 and short_joined:
        idx = long_joined.find(short_joined)
        if idx >= 0:
            before_ok = idx == 0 or long_joined[idx - 1] == " "
            after_idx = idx + len(short_joined)
            after_ok = after_idx >= len(long_joined) or long_joined[after_idx] == " "
            if before_ok and after_ok:
                return True
    return False

def _same_artist(a, b):
    """Apakah dua nama artis itu sama? Mendukung multi-artis 'a|b'
    (bandingkan semua pasangan)."""
    if not a or not b:
        return False
    if _squash(a) == _squash(b):
        return True
    for x in str(a).split("|"):
        for y in str(b).split("|"):
            if _same_artist_one(x.strip(), y.strip()):
                return True
    return False

def _word_key(title, channel=""):
    """Kunci kata-diurutkan (cara Parekoy 'w:'): himpunan kata judul
    inti (+ kata artis dari channel) diurutkan. Tidak peduli urutan
    kata dan tahan terhadap kata tambahan. Kosong kalau < 2 kata."""
    words = set(_song_key(title).split())
    artist = _artist_from_channel(channel or "")
    if artist:
        words.update(artist.split())
    if len(words) < 2:
        return ""
    return " ".join(sorted(words))

def _bare(title, channel=""):
    """Judul telanjang: judul inti tanpa nama channel dan tanpa nama
    artis featured — supaya 'Surat Undangan - Poppy Mercury' dan
    'Poppy Mercury - Surat Undangan (Official)' dikenali sebagai lagu
    yang sama."""
    t = (title or "").lower()
    t = re.sub(r"\(?\b(?:feat\.?|ft\.?|featuring)\b[^)\]]*\)?", " ", t)
    core = _squash(_song_key(t))
    if not core:
        return ""
    chan = _squash(_artist_from_channel(channel or ""))
    if len(chan) >= 3 and len(core) - len(chan) >= 4 and chan in core:
        core = core.replace(chan, "", 1)
    return core

def _same_song_parts(a, b):
    """Part-containment (cara Alpha same_song): semua kata judul yang
    part-nya lebih sedikit harus ada di judul yang lebih banyak.
    Butuh minimal 2 kata di sisi yang lebih sedikit."""
    wa = _song_key(a).split()
    wb = _song_key(b).split()
    if not wa or not wb:
        return False
    small, big = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    if len(small) < 2:
        return False
    return all(w in big for w in small)

def _title_has(title, *words):
    """Apakah judul mengandung salah satu kata itu sebagai kata utuh?"""
    t = (title or "").lower()
    return any(
        re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", t)
        for w in words)

def _is_cover(title):
    return _title_has(title, "cover")

def _is_official(title):
    return _title_has(title, "official")

def _is_lyrics(title):
    return _title_has(title, "lyric", "lyrics", "lirik")

def _is_live_word(title):
    return _title_has(title, "live")

def _is_version(title):
    return _title_has(title, "version", "remix", "acoustic", "unplugged",
                      "remaster", "remastered", "extended", "radio edit", "edit")

# ---------------------------------------------------------------------------
# Rantai filter audio mpv (batch 2 overhaul: lirik + crossfade + EQ/efek;
# perbaikan audio: gain + limiter ala Parekoy supaya sekeras Alfia)
# — dibangun dinamis dari setting yang tersimpan. `af` di mpv sekarang
# loudnorm (cara Parekoy: semua lagu dipaksa ke -14 LUFS supaya
# kerasnya rata) + gain + limiter (selalu aktif, bukan setting).
# Rantai = loudnorm (selalu) + EQ (kalau preset bukan flat) + atempo
# (kalau kecepatan bukan 1.0) + afade (kalau crossfade > 0: fade-in 2
# detik di awal + fade-out di akhir lagu kalau durasinya diketahui) +
# gain +6 dB (selalu) + limiter (selalu, paling akhir). Urutan:
# loudnorm dulu (ratakan kerasnya), lalu EQ (bentuk suara), lalu
# atempo (kecepatan), lalu afade (memudar), lalu gain (naikkan ke skala
# penuh), lalu limiter (tahan puncak) — limiter di akhir supaya
# menangkap puncak sesudah semua filter lain.
# ---------------------------------------------------------------------------
_LOUDNORM = "loudnorm=I=-14:TP=-1.5:LRA=11"

# Gain + limiter (perbaikan audio — menyamai Alfia/Parekoy).
# _GAIN_DB: +10 dB sesudah loudnorm (maks Parekoy). BUKAN gain
# mentah: gain ini digabung dengan gain volume /v (lihat
# _volume_gain_db) jadi SATU filter `volume` di _build_audio_chain.
# _LIMITER: alimiter ceiling -1 dBFS (0,891, cara Parekoy).
# `level=false` WAJIB: bawaan alimiter `level=true` (auto level) memberi
# makeup gain yang mendorong puncak kembali ke 0 dBFS (terbukti di
# ffmpeg lokal 8.1.2: puncak +3 dB -> 0,00 dB dengan level=true,
# -1,00 dB dengan level=false) — jadi tanpa level=false, ceiling
# -1 dBFS tidak jalan dan limiter tidak menahan apa-apa.
# KENAPA volume /v TIDAK lewat properti volume mpv lagi (lapis 2,
# 1 Des 2026 — Emon: "Serius nggak ada lagi coba cek ke akar-akarnya"):
# properti volume mpv itu KURVA KUBIK, bukan linear — TERBUKTI dari
# render mpv langsung (libmpv 0.37, ao=pcm): volume 100 = 0 dB (unity),
# volume 50 = -18,1 dB (kubik (0,5)^3 = -18,06 dB; linear cuma -6 dB),
# volume 130 = +6,8 dB (kubik (1,3)^3 = +6,83 dB). Itulah akar "masih
# sama" sesudah gain +6 dB lapis 1: Nadia di vol 50 = loudnorm -14 +
# 6 - 18,06 = -26,06 LUFS, SAMA PERSIS dengan Alfia di vol 50
# (-14 + (0,5)^2 = -26,04 LUFS) — gain +6 dB persis dibatalkan
# selisih kurva kubik mpv vs kuadrat Alpha (6,02 dB). Volume /v
# sekarang diterapkan sebagai gain dB di rantai `af` dengan rumus
# volume Alpha, dan properti volume mpv DIPIN 100 (unity).
_GAIN_DB = 10.0
_LIMITER = "alimiter=limit=0.891:level=false"

# Preset EQ: daftar (frekuensi Hz, gain dB) per preset. Dipakai filter
# mpv `equalizer` (satu filter per band; width_type/width pakai bawaan
# mpv: 1 oktaf). flat = tanpa EQ (rantai cuma loudnorm).
_EQ_PRESETS = {
    "flat": [],
    "bass": [(60, 6), (230, 4), (1000, -2)],
    "vokal": [(100, -2), (1000, 3), (3000, 4), (8000, 2)],
    "treble": [(100, -2), (4000, 4), (8000, 5), (12000, 4)],
    "dance": [(60, 5), (1000, -2), (8000, 4)],
}

# Batas crossfade + kecepatan (sama dengan validasi di setter).
_CROSSFADE_MAX = 10
_SPEED_MIN = 0.5
_SPEED_MAX = 2.0

# CATATAN 8D/reverb (batch 2, dievaluasi lalu DILEWATI — jangan
# dipaksakan): mpv TIDAK punya filter reverb bawaan (aecho itu echo,
# bukan reverb; reverb konvolusi `afir` butuh file impulse-response
# yang tidak ada), dan 8D butuh pan yang berubah-ubah seiring waktu
# (filter `pan`/`stereotools` mpv itu statis; cara FFmpeg-nya
# `apulsator` lewat `lavfi` tidak bisa diverifikasi live dari VM —
# tidak ada mpv di sini dan dukungan lavfi di build mpv Railway belum
# terkonfirmasi). Jadi 8D/reverb tidak dibuat di batch ini.


def _volume_gain_db(volume):
    """Gain (dB) untuk nilai /v (0-130) — RUMUS VOLUME ALPHA.

    Terverifikasi langsung dari decompile jadx 1 Des 2026 atas
    AlphaMusicBot.apk (T/Q.java:318-327, method C(int)):
    v<=0 -> 0.0 (hening; di sini dikembalikan None supaya pemanggil
    bisa memakai filter `volume=0`); 1-100 -> (v/100)^2; 101-200 ->
    v/100. Faktor ini diterapkan Alpha ke PCM sebelum InsertAudioBlock
    (T/Q.java:3003: y02.f562m = min(f650s, 4.0); T/Q.java:4189/4239:
    f650s = C(volume); jalur file media: nGainLevel =
    round(C(volume)*1000), T/RunnableC0080s.java:42). Nilai kembalian
    None berarti hening; selain itu dB (mis. v=50 -> -12,04 dB,
    v=100 -> 0 dB, v=130 -> +2,28 dB). Nilai tidak valid (bukan angka)
    dianggap 50 (bawaan). Pure (gampang dites)."""
    try:
        v = int(volume)
    except (TypeError, ValueError):
        v = 50
    if v <= 0:
        return None
    if v > 100:
        gain = min(v, 200) / 100.0
    else:
        g = v / 100.0
        gain = g * g
    return 20.0 * math.log10(gain)


def _build_audio_chain(eq_preset="flat", speed=1.0, crossfade_secs=0,
                       duration=None, volume=50):
    """Bangun rantai `af` mpv dari setting sekarang. Pure (gampang
    dites): loudnorm selalu ada; EQ cuma kalau preset bukan flat;
    atempo cuma kalau kecepatan bukan 1.0; afade cuma kalau crossfade
    > 0 (fade-in 2 detik di awal; fade-out sepanjang crossfade di
    akhir lagu kalau durasinya diketahui dan lagunya cukup panjang —
    durasi harus > crossfade + 5 detik supaya fade-out tidak mulai
    sebelum lagu benar-benar berjalan). Volume /v (0-130, bawaan 50)
    digabung dengan gain +10 dB jadi SATU filter `volume` (dB) dengan
    rumus Alpha (lihat _volume_gain_db) — properti volume mpv DIPIN
    100 (unity) karena kurvanya kubik (vol 50 = -18,1 dB, terbukti
    render mpv langsung). Gain + limiter SELALU ada di akhir (bukan
    setting) — loudnorm meratakan ke -14 LUFS, gain menaikkan ke skala
    penuh (maks Parekoy), limiter menahan puncak di -1 dBFS supaya
    tidak distorsi."""
    parts = [_LOUDNORM]
    for freq, gain in _EQ_PRESETS.get(eq_preset or "flat", []):
        parts.append(f"equalizer=f={freq}:g={gain}")
    try:
        speed = float(speed)
    except (TypeError, ValueError):
        speed = 1.0
    if speed != 1.0:
        parts.append(f"atempo={speed:g}")
    try:
        crossfade_secs = int(crossfade_secs)
    except (TypeError, ValueError):
        crossfade_secs = 0
    if crossfade_secs > 0:
        parts.append("afade=t=in:st=0:d=2")
        try:
            dur = float(duration) if duration is not None else None
        except (TypeError, ValueError):
            dur = None
        if dur is not None and dur > crossfade_secs + 5:
            parts.append(
                f"afade=t=out:st={dur - crossfade_secs:g}:d={crossfade_secs}")
    # Volume /v + gain +10 dB digabung jadi SATU filter `volume` (dB)
    # — rumus Alpha, supaya angka /v Nadia artinya SAMA dengan angka
    # volume Alfia (v=50 -> -12,04 dB, v=100 -> 0 dB, v=130 -> +2,28 dB;
    # total di v=50: +10 - 12,04 = -2,04 dB; di v=100: +10 dB).
    # /v 0 = hening (filter volume=0). Limiter PALING AKHIR supaya
    # menangkap puncak sesudah semua filter lain (EQ/atempo/afade/gain).
    _gain_db = _volume_gain_db(volume)
    if _gain_db is None:
        parts.append("volume=0")
    else:
        parts.append(f"volume={_GAIN_DB + _gain_db:.2f}dB")
    parts.append(_LIMITER)
    return ",".join(parts)


# ---------------------------------------------------------------------------
# Lirik via lrclib (batch 2) — GRATIS, tanpa kunci, tanpa akun. lrclib
# itu sumber yang dipakai MediaStreamer buat lirik. Dua endpoint:
#   GET /api/get?artist_name=...&track_name=... (satu lagu, 404 kalau
#       tidak ada)
#   GET /api/search?q=... (daftar hasil; ambil yang pertama yang punya
#       plainLyrics)
# Lirik Indonesia tidak selalu ada di lrclib — itu wajar; kalau tidak
# ketemu, pemanggil membalas ramah (bukan error).
# ---------------------------------------------------------------------------
LRCLIB_BASE = "https://lrclib.net/api"
_LYRICS_TIMEOUT = 8  # detik (lrclib biasanya < 2 detik)


def fetch_lyrics(artist, title, timeout=_LYRICS_TIMEOUT):
    """Ambil lirik satu lagu dari lrclib (/api/get). Kembalikan dict
    {"lyrics", "artist", "title"} atau None kalau tidak ketemu /
    gagal. Tidak pernah raise."""
    artist = (artist or "").strip()
    title = (title or "").strip()
    if not artist or not title:
        return None
    try:
        resp = requests.get(
            LRCLIB_BASE + "/get",
            params={"artist_name": artist, "track_name": title},
            timeout=timeout)
    except Exception:
        return None
    if resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except Exception:
        return None
    lyrics = (data or {}).get("plainLyrics") or ""
    if not lyrics.strip():
        return None
    return {"lyrics": lyrics,
            "artist": data.get("artistName") or artist,
            "title": data.get("trackName") or title}


def search_lyrics(query, timeout=_LYRICS_TIMEOUT):
    """Cari lirik di lrclib (/api/search). Ambil hasil pertama yang
    punya plainLyrics. Kembalikan dict seperti fetch_lyrics atau
    None. Tidak pernah raise."""
    query = (query or "").strip()
    if not query:
        return None
    try:
        resp = requests.get(
            LRCLIB_BASE + "/search",
            params={"q": query}, timeout=timeout)
    except Exception:
        return None
    if resp.status_code != 200:
        return None
    try:
        results = resp.json()
    except Exception:
        return None
    for item in (results or []):
        if not isinstance(item, dict):
            continue
        lyrics = item.get("plainLyrics") or ""
        if lyrics.strip():
            return {"lyrics": lyrics,
                    "artist": item.get("artistName") or "",
                    "title": item.get("trackName") or query}
    return None


def split_lyrics_text(text, limit=1000):
    """Potong lirik jadi beberapa potongan (maks `limit` karakter per
    potongan) supaya muat di PM. Potong di batas baris supaya baris
    tidak terpotong di tengah; baris yang sendirian lebih panjang
    dari limit dipotong keras. Kembalikan list potongan (tanpa
    potongan kosong)."""
    if not (text or "").strip():
        return []
    chunks = []
    current = ""
    for line in (text or "").splitlines():
        if len(current) + len(line) + (1 if current else 0) > limit:
            if current:
                chunks.append(current)
                current = ""
            while len(line) > limit:
                chunks.append(line[:limit])
                line = line[limit:]
            current = line
        else:
            current = current + "\n" + line if current else line
    if current:
        chunks.append(current)
    return [c for c in chunks if c.strip()]


def parse_lyrics_query(query):
    """Urai query /lirik: 'Artis - Judul' -> (artis, judul); kalau
    tidak ada ' - ', (None, query)."""
    query = (query or "").strip()
    if " - " in query:
        artist, _, title = query.partition(" - ")
        return (artist.strip() or None, title.strip())
    return (None, query)


def track_lyrics_query(track):
    """Artis + judul dari lagu yang sedang diputar (dict _current_track:
    {id, title, channel, artist}). Kalau judulnya 'Artis - Judul',
    pakai itu; kalau tidak, artis dari field artist/channel."""
    track = track or {}
    title = (track.get("title") or "").strip()
    artist = (track.get("artist") or track.get("channel") or "").strip()
    if " - " in title:
        art, _, tit = title.partition(" - ")
        return (art.strip() or artist, tit.strip())
    return (artist, title)

# ---------------------------------------------------------------------------
# Perangkingan kecocokan pencarian (search relevance ranking) — ditulis
# sendiri buat Nadia. MASALAHNYA (log live deployment 5617faa1, 1 Des
# 19:17:28 WIB): Emon cari "putri gisella hari ini engkau di sana",
# hasilnya 8, tapi yang pertama dimainkan "Ayah Aku Rindu (Live
# Ngamen)" — lagu lain, artis lain — sementara lagu yang dicari ("Hari
# Ini Engkau Disana" dari Putri Gisella) baru bunyi sesudah pencet N
# dua kali (urutan ke-3). AKARNYA: search_youtube nurut urutan YouTube
# Music apa adanya — tidak ada perangkingan kecocokan dengan kata
# pencarian. CARA KERJA: tiap hasil diberi skor dari kecocokan kata
# query dengan judul + artisnya, lalu diurutkan dari skor tertinggi;
# yang tertinggi jadi results[0] dan langsung dimainkan /p seperti
# biasa (aliran /p, N, B tidak berubah — cuma urutannya yang diperbaiki).
# Yang dicontek dari Alpha/Parekoy: TIDAK ADA — dua-duanya tidak
# memberi skor kecocokan ke hasil pencarian (Alpha menjawab dengan
# daftar bernomor per pengguna, Parekoy percaya urutan YouTube / mode
# Topic-only). Jadi rumus ini bikinan Nadia sendiri.
#
# RUMUS SKOR (per hasil):
#   kata query = kata-kata inti query (_song_key, kata pengisi dibuang)
#     yang panjangnya >= 3 huruf (kata 1-2 huruf seperti "di"/"ke"
#     itu partikel — diabaikan supaya tidak menambah noise).
#   +10  tiap kata query yang cocok dengan kata di judul (cocok = sama
#        persis, atau yang satu terkandung di yang lain minimal 4 huruf
#        — supaya "sana" cocok dengan "disana", "cinta" dengan
#        "cintaku").
#   +8   tiap kata query yang cocok dengan nama artis (dari channel /
#        judul) tapi TIDAK ada di judul — artis yang dicari memang
#        harus dihitung, tapi nilainya di bawah kecocokan judul.
#   +25  kalau SEMUA kata query tercakup (di judul dan/atau artis) —
#        ini yang membuat lagu yang dicari menang telak atas lagu lain
#        yang cuma kebetulan cocok satu-dua kata.
#   +20  kalau judul inti sama persis dengan query ("benci" vs "Benci").
#   +6   kalau judul/channel resmi (kata "official" di judul, atau
#        channel berakhiran "- Topic") — versi resmi didahulukan.
#   -20  kalau judul mengandung kata penanda bukan-musik
#        (_BAD_TITLE_WORDS) — jaring pengaman kalau filter lolos.
#   -12  kalau judul itu versi live ("live" / "ngamen") — KECUALI query
#        sendiri mengandung kata "live".
#   -10  kalau judul itu cover — KECUALI query mengandung "cover".
#   -8   kalau judul itu versi lain (remix/acoustic/dll.) — KECUALI
#        query mengandung kata versi itu.
#   -10  kalau judul itu karaoke/instrumental — KECUALI query
#        mengandung kata itu.
#   -15  kalau aksara judul beda dari aksara query (latin vs cyrillic
#        / arabic / dll.).
#   Seri (skor sama) = urutan asli YouTube Music dipertahankan (sort
#   stabil). Ranking TIDAK MEMBUANG hasil apa pun — cuma mengurutkan;
#   hasil skor rendah tetap bisa dijangkau lewat N/B. Beda dengan
#   filter _looks_like_song yang menolak.
# ---------------------------------------------------------------------------

def _query_words(query):
    """Kata-kata inti query buat perangkingan: _song_key (kata pengisi
    dibuang, akhiran milik dilepas) lalu buang kata < 3 huruf."""
    return [w for w in _song_key(query or "").split() if len(w) >= 3]

def _lev_le1(a, b):
    """Apakah a dan b 'hampir sama' (typo satu huruf)? Aturannya:
    jarak edit (Levenshtein) <= 1, DENGAN pengaman: kalau panjangnya
    sama, huruf awalnya harus sama minimal 3 huruf. Tanpa pengaman
    ini, kata Indonesia yang beda arti tapi cuma beda 1 huruf ikut
    cocok — 'kamu' vs 'tamu' (jarak 1) menaikkan skor 'Tamu Tak
    Diundang' sampai seri dengan 'Surat Undangan' (kasus Iis Dahlia
    yang sudah lulus). Yang diloloskan: huruf hilang/ganda ('gisela'
    vs 'gisella' — panjang beda 1) dan salah ketik di tengah/ujung
    ('giselka' vs 'gisella' — awalan sama 5 huruf). 'cinta' vs
    'benci' jaraknya 4, tetap tidak cocok. Kedua kata sudah huruf
    kecil (dari _song_key / _artist_from_*)."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        # Sama panjang: boleh beda di 1 posisi saja DAN awalan 3 huruf
        # pertama harus sama (pengaman kata beda arti).
        diff = 0
        for x, y in zip(a, b):
            if x != y:
                diff += 1
                if diff > 1:
                    return False
        if diff != 1:
            return False
        common = 0
        for x, y in zip(a, b):
            if x != y:
                break
            common += 1
        return common >= 3
    # Beda 1 huruf: yang panjang harus jadi yang pendek kalau 1 huruf
    # dibuang (di mana pun posisinya, termasuk di ujung).
    if la < lb:
        a, b = b, a
        la, lb = lb, la
    i = j = 0
    skipped = False
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
        elif not skipped:
            skipped = True
            i += 1
        else:
            return False
    return True

def _word_matches(qw, words):
    """Apakah kata query qw cocok dengan salah satu kata di words?
    Cocok = sama persis, atau yang satu terkandung di yang lain
    (minimal 4 huruf di sisi yang terkandung) — 'sana' cocok dengan
    'disana', 'cinta' dengan 'cintaku' — atau jarak edit <= 1 untuk
    kata >= 4 huruf (typo satu huruf: 'gisela' cocok 'gisella')."""
    for w in words:
        if qw == w:
            return True
        if len(qw) >= 4 and qw in w:
            return True
        if len(w) >= 4 and w in qw:
            return True
        if len(qw) >= 4 and len(w) >= 4 and _lev_le1(qw, w):
            return True
    return False

def _phrase_bonus(q_words, target_words):
    """Apakah >= 2 kata query berurutan cocok dengan kata-kata
    berurutan di target (judul atau artis)? Cocok memakai
    _word_matches (sama persis atau terkandung) — 'jadi' cocok
    dengan 'menjadi', 'caca' dengan 'cacaa'. (Catatan: 'gisela'
    TIDAK cocok dengan 'gisella' — huruf l ganda memutus substring;
    itu batasan _word_matches yang sudah ada.)
    Dipakai bonus frasa di ranking: kata tunggal bisa kebetulan
    (artis lain bernama 'Caca', judul yang mirip), tapi frasa 2+
    kata yang sama persis itu sinyal kuat bahwa hasil itu versi
    yang diminta ('clarissa caca' di artis, 'cinta berubah jadi
    benci' di judul)."""
    if not q_words or len(q_words) < 2:
        return False
    if not target_words or len(target_words) < 2:
        return False
    for qi in range(len(q_words) - 1):
        for ti in range(len(target_words) - 1):
            run = 0
            while (qi + run < len(q_words)
                   and ti + run < len(target_words)
                   and _word_matches(q_words[qi + run],
                                     [target_words[ti + run]])):
                run += 1
            if run >= 2:
                return True
    return False


def _artist_match_count(q_words, title, channel=""):
    """Berapa kata query yang cocok dengan nama artis hasil ini
    (dari channel dan dari judul)? Dipakai dedup pencarian: saat
    lagu yang sama muncul dari banyak pengunggah, versi yang
    bertahan harus yang artisnya paling cocok dengan query —
    bukan cuma yang pertama dari YouTube (ranking tidak pernah
    melihat versi artis yang diminta kalau sudah dibuang dedup
    sebelum ranking)."""
    artist_words = set(_artist_from_channel(channel or "").split())
    artist_words.update(_artist_from_title(title, channel or "").split())
    return sum(1 for qw in (q_words or [])
               if _word_matches(qw, artist_words))


def _search_rank_score(query, q_words, title, channel=""):
    """Skor kecocokan satu hasil pencarian dengan query (lihat rumus
    di atas). Kembalikan (skor, alasan-singkat)."""
    title_words = _song_key(title).split()
    artist_words = set(_artist_from_channel(channel).split())
    artist_words.update(_artist_from_title(title, channel).split())
    score = 0
    why = []
    matched = 0
    for qw in q_words:
        if _word_matches(qw, title_words):
            score += 10
            matched += 1
        elif _word_matches(qw, artist_words):
            score += 8
            matched += 1
    if q_words and matched == len(q_words):
        score += 25
        why.append("semua-kata-cocok")
    # Judul inti sama persis dengan query — TAPI hanya kalau judulnya
    # bersih (tanpa kata penanda bukan-musik): versi karaoke/cover dari
    # lagu yang sama tidak boleh dapat bonus "persis" (isi kurungnya
    # sudah dibuang _song_key, jadi "(Karaoke)" tidak kelihatan di kunci).
    if (_song_key(title) and _song_key(title) == _song_key(query)
            and not _BAD_TITLE_WORDS.search(title or "")):
        score += 20
        why.append("judul-persis")
    # Bonus frasa: >= 2 kata query berurutan yang cocok dengan frasa
    # berurutan di artis atau judul (mis. "clarissa caca" di artis,
    # "cinta berubah jadi benci" di judul). Kata tunggal bisa
    # kebetulan (artis lain bernama "Caca"), tapi frasa itu sinyal
    # kuat bahwa ini versi yang diminta. Bobot +15: cukup buat
    # mengalahkan versi judul-sama-artis-beda, tapi tidak cukup buat
    # mengalahkan judul yang jauh lebih cocok — kecocokan judul
    # tetap syarat utama. Dicek di artis DAN judul: "iis dahlia"
    # bisa muncul di field artis ("Surat Undangan") maupun di judul
    # ("PAYUNG HITAM - IIS DAHLIA"), dan keduanya sama-sama bukti
    # artis yang diminta.
    artist_list = _artist_from_channel(channel or "").split()
    if _phrase_bonus(q_words, title_words) or \
            _phrase_bonus(q_words, artist_list):
        score += 15
        why.append("frasa-cocok")
    if _is_official(title) or (channel or "").strip().lower().endswith("- topic"):
        score += 6
        why.append("official")
    if _BAD_TITLE_WORDS.search(title or ""):
        score -= 20
        why.append("kata-bukan-musik")
    q_lower = (query or "").lower()
    if "live" not in q_lower and (_is_live_word(title) or "ngamen" in (title or "").lower()):
        score -= 12
        why.append("live")
    if "cover" not in q_lower and _is_cover(title):
        score -= 10
        why.append("cover")
    if _is_version(title) and not any(
            v in q_lower for v in ("remix", "acoustic", "unplugged",
                                   "remaster", "extended", "radio edit",
                                   "version", "edit")):
        score -= 8
        why.append("versi")
    if not any(k in q_lower for k in ("karaoke", "instrumental")) and \
            _title_has(title, "karaoke", "instrumental"):
        score -= 10
        why.append("karaoke/instrumental")
    if _script_of(title) != _script_of(query):
        score -= 15
        why.append("aksara-beda")
    return score, ",".join(why) if why else "-"

def _rank_search_results(query, results):
    """Urutkan hasil pencarian dari skor kecocokan tertinggi (lihat
    rumus di atas). Kembalikan daftar BARU yang sudah diurutkan;
    daftar masuk tidak diubah. Seri = urutan asli dipertahankan
    (sorted stabil). Mencetak baris log 3 teratas buat diagnosa."""
    if not results:
        return results
    q_words = _query_words(query)
    scored = []
    for idx, item in enumerate(results):
        title = item.get("title", "") if isinstance(item, dict) else ""
        channel = item.get("channel", "") if isinstance(item, dict) else ""
        score, why = _search_rank_score(query, q_words, title, channel)
        scored.append((idx, score, why, item))
        # Tempel skor ke item (2 Des 2026, pisah tegas): _on_search_results
        # memakainya buat ambang _SEARCH_MIN_SCORE — hasil terbaik yang
        # skornya terlalu rendah ditolak, bukan diputar. Kunci "_score"
        # cuma metadata (int) dan ikut tersimpan JSON tanpa efek.
        if isinstance(item, dict):
            item["_score"] = score
            item["_score_why"] = why
    # Skor tertinggi dulu; seri = indeks asli terkecil dulu.
    scored.sort(key=lambda t: (-t[1], t[0]))
    ranked = [item for _, _, _, item in scored]
    top = ", ".join(
        f"#{i + 1} \"{it.get('title', '')[:40]}\" ({s}, {w})"
        for i, (_, s, w, it) in enumerate(scored[:3]))
    print(f"[search] ranked #1 \"{scored[0][3].get('title', '')}\" "
          f"(score {scored[0][1]}, {scored[0][2]}) dari {len(results)} "
          f"hasil untuk \"{query}\" | teratas: {top}")
    return ranked

# ---------------------------------------------------------------------------
# Riwayat autoplay di file disk + picker berskor (ditulis ulang dari
# pelajaran cara kerja Alpha Music Bot dan Parekoy — bukan salinan kode
# mereka). Otak pemilih = Alpha: seed = lagu terakhir yang dipilih user;
# kandidat dari Mix seed + Mix lagu terakhir + radio YouTube Musik +
# cari artis seed + cari artis tetangga + cari judul mirip; skor = bobot
# sumber - penalti posisi + penalti/bonus aturan; ambang GOOD = 25.
# Gerbang mutu = Parekoy: jalur YouTube Musik hanya terima trek resmi
# MODE HIBURAN TERPISAH (2 Des 2026, perintah Emon "perbaiki dulu aja,
# jadi ada macam-macam hiburan, jadi biar gak campur-campur" + "Sediakan
# juga ya layanan video YouTube" — cara MediaStreamer: layanan dipisah,
# bukan dicampur; tiru METODE, bukan kode):
#   - MODE MUSIK (/p, /n, /b, /ap, /u, /favorit): pencarian + autoplay
#     HANYA dari YouTube Musik (ytmusicapi + yt-dlp URL
#     music.youtube.com + Mix RDAMVM). TIDAK pakai ytsearch biasa
#     (Tier 3) dan TIDAK pakai Mix biasa (RD www.youtube.com) —
#     keduanya campur video bukan-musik (podcast/berita/vlog).
#     Gerbang Topic (longgar, d476fff) tetap jadi jaring pengaman
#     kedua. Antrean: search_results (per pengguna).
#   - MODE VIDEO (/video): cari + putar video YouTube biasa
#     (ytsearch, tanpa filter lagu — video boleh apa saja: ceramah,
#     podcast, vlog, berita). Antrean SENDIRI (video_results) —
#     video TIDAK masuk antrean/rekomendasi musik dan musik TIDAK
#     masuk antrean video. Berakhir: lanjut video berikutnya di
#     antrean video, atau berhenti (tanpa autoplay musik).
#   - MODE RADIO (/radio): stream stasiun langsung (is_radio=True),
#     tanpa antrean — berakhir sendiri tanpa autoplay/ulang.
#   - play_stream menandai jenis media di _current_kind
#     ("music"/"radio"/"video"); cuma "music" yang menyentuh
#     keadaan musik (seed picker, riwayat autoplay disk,
#     recent_history). Podcast TIDAK dibangun sebagai layanan
#     (Nadia tidak punya podcast) — video biasa sudah mencakupnya
#     lewat mode video.
# ---------------------------------------------------------------------------
# (Topic/ATV atau video klip resmi/OMV; UGC ditolak), dan calon dari
# Mix/pencarian dicek jenis videonya (channel '- Topic' atau kategori
# 'Music') sebelum diterima.
# ---------------------------------------------------------------------------

_PICKER_GOOD = 25            # Ambang skor: calon di bawah ini tidak dipilih.
_SEARCH_MIN_SCORE = 25        # Ambang skor /p (2 Des 2026, perintah Emon:
                              # YouTube Musik isinya musik semua — kalau hasil
                              # terbaik skornya di bawah ini, itu BUKAN lagu
                              # yang dicari, JANGAN diputar; tolak + sarankan
                              # /video. Sama dengan _PICKER_GOOD: skor 25 =
                              # semua kata query cocok (+25) — di bawah itu
                              # cuma cocok sebagian (mis. 1 kata dari 2).
                              # Contoh tolak: "Radio Tengah Malam" buat
                              # "nadia umara" (skor 8). Contoh terima:
                              # "Cinta Tak Salah" (skor 86).
_PICKER_MAX_HISTORY = 500    # Maks lagu di riwayat disk.
_PICKER_MIN_SEC = 60         # Durasi minimal lagu (detik).
_PICKER_MAX_SEC = 600        # Durasi maksimal lagu (detik).
_PICKER_MIX_GAP = 3          # Artis yang baru diputar: 3 terakhir dilarang keras.
_PICKER_POOL_MAX = 800       # Maks kandidat di pool.
_PICKER_TIME_BUDGET = 75     # Maks detik satu pick (supaya tidak gantung).
_PICKER_MIX_ORDER = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11)
_PICKER_ARTIST_ORDER = (2, 5, 3, 6, 7, 12, 4, 13, 9, 10, 0, 11, 1, 8)
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

# Perbaikan kecepatan (prefetch + cache URL stream): selagi satu lagu
# bunyi, 2 lagu berikutnya disiapkan di latar (ekstrak URL + unduh
# file audio) supaya pas gilirannya tiba langsung bunyi dari file
# lokal — cara MediaStreamer, tanpa mengubah perilaku yang terlihat
# pengguna (perintah, konfirmasi, filter, ranking, picker tetap sama).
_PREFETCH_COUNT = 2                 # Berapa lagu berikutnya disiapkan.
_PREFETCH_CACHE_DIR = "/tmp/ttutils-cache"  # Folder file lagu prefetch.
_PREFETCH_KEEP = 8                  # Simpan 8 file cache terbaru saja (P3:
                                    # dulu 3 — file lagu yang gilirannya
                                    # masih jauh sudah terhapus sebelum
                                    # diputar, lalu harus ekstraksi 16 dtk).
_STREAM_URL_TTL = 6 * 3600          # URL stream hasil ekstrak berlaku 6 jam.
_PLAYLIST_MAX = 50                  # Maks lagu dari satu playlist yang masuk antrean.
_FAVORITES_MAX = 100                # Maks lagu favorit yang disimpan.
_WATCHDOG_INTERVAL = 10             # Watchdog: cek time-pos tiap 10 detik.
_WATCHDOG_STUCK_SECS = 30           # Watchdog: time-pos diam selama ini = macet.
_WATCHDOG_MAX_SKIPS = 3             # Watchdog: skip beruntun maks sebelum berhenti skip.

def _video_id_from_link(link):
    """Ambil video_id YouTube dari tautan watch/music (11 karakter).
    Kembalikan "" kalau tidak ada."""
    if not link or "watch?v=" not in link:
        return ""
    try:
        vid = link.split("watch?v=", 1)[1].split("&")[0].split("#")[0]
    except (AttributeError, IndexError):
        return ""
    return vid if _YT_ID_RE.match(vid) else ""

# ---------------------------------------------------------------------------
# Sumber musik lain (batch 3): SoundCloud / TikTok / Spotify / radio.
# YouTube tetap sumber utama; sumber lain cuma tambahan — semuanya tanpa
# kunci berbayar. Spotify TIDAK bisa diekstrak langsung (yt-dlp tidak
# mengambil audio Spotify), jadi tautannya di-resolve lewat oEmbed
# (gratis, tanpa kunci) jadi judul+artis lalu dicari di YouTube.
# ---------------------------------------------------------------------------

_AUDIO_EXT_RE = re.compile(
    r"\.(mp3|aac|ogg|oga|flac|m4a|opus|wav|m3u8|pls)(\?|#|$)", re.I)

def _is_direct_audio_link(link):
    """Apakah tautan ini stream audio langsung (radio / file mp3),
    bukan halaman video? Dipakai pengaman: stream langsung TIDAK BOLEH
    diunduh fallback (stream radio itu tak berujung — mengunduhnya
    memenuhi /tmp) dan tidak boleh dianggap lagu YouTube. Tautan
    radio tanpa ekstensi (mis. radiojar) tidak ketahuan di sini —
    itu ditandai lewat parameter is_radio di play_stream (/radio)."""
    low = (link or "").lower()
    if not low.startswith(("http://", "https://")):
        return False
    if any(d in low for d in ("youtube.com", "youtu.be",
                              "soundcloud.com", "tiktok.com",
                              "spotify.com")):
        return False
    return bool(_AUDIO_EXT_RE.search(low))

def _link_kind(link):
    """Jenis tautan buat routing pemutaran: 'spotify' | 'soundcloud' |
    'tiktok' | 'youtube' | 'radio' (stream audio langsung) | 'lain'."""
    low = (link or "").lower()
    if "open.spotify.com/" in low:
        return "spotify"
    if "soundcloud.com/" in low:
        return "soundcloud"
    if "tiktok.com/" in low:
        return "tiktok"
    if ("youtube.com/" in low or "youtu.be/" in low
            or "music.youtube.com/" in low):
        return "youtube"
    if _is_direct_audio_link(link):
        return "radio"
    return "lain"

_SPOTIFY_OEMBED_URL = "https://open.spotify.com/oembed"

def resolve_spotify_link(url, timeout=8):
    """Tautan Spotify -> (artis, judul) lewat oEmbed (gratis, tanpa
    kunci: GET open.spotify.com/oembed?url=...). Kembalikan
    (artist, title) atau (None, None) kalau gagal / bukan track.
    JANGAN pakai API Spotify (butuh client id/secret) atau spotdl
    (butuh kredensial)."""
    try:
        r = requests.get(
            _SPOTIFY_OEMBED_URL, params={"url": url}, timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            print(f"[spotify] oEmbed HTTP {r.status_code} buat {url}")
            return (None, None)
        data = r.json()
        title = (data.get("title") or "").strip()
        artist = (data.get("author_name") or "").strip()
        if not title:
            return (None, None)
        return (artist, title)
    except Exception as e:
        print(f"[spotify] oEmbed gagal ({e})")
        return (None, None)

# Stasiun radio Indonesia (stream audio langsung). URL diverifikasi
# 2026-12-01 lewat Radio Browser (de1.api.radio-browser.info) +
# curl Range: semuanya mengembalikan HTTP 200 + audio/* (mp3/aac).
# Kalau satu stasiun mati di kemudian hari, /radio tetap jalan buat
# stasiun lain (gagalnya ditangani ramah, bukan crash).
_RADIO_STATIONS = [
    ("I-Radio Jakarta", "http://stream.radiojar.com/4ywdgup3bnzuv"),
    ("Prambors FM", "https://stream.rcs.revma.com/h77wwp48kxcwv"),
    ("RRI Pro 2 Jakarta", "https://stream-node1.rri.co.id/streaming/25/9025/rrijakartapro2.mp3"),
    ("Dangdut2", "https://stream.zeno.fm/vwhplynnpfjtv"),
    ("Mettaswara Koplo", "https://mettaswara.com:8700//koplo"),
    ("Suara Soneta", "https://a2.siar.us//listen//suarasoneta//radio.mp3"),
    ("SB FM Tembang Kenangan", "https://stream.zeno.fm/d16n50mkzhhvv"),
    ("Hard Rock FM", "https://n06.radiojar.com/7csmg90fuqruv"),
]

def _radio_station_by_name(name):
    """Cari stasiun radio dari nomor (1-based) atau nama (sebagian,
    tanpa peduli huruf besar-kecil). Kembalikan (nama, url) atau None."""
    if name is None:
        return None
    arg = str(name).strip()
    if not arg:
        return None
    if arg.isdigit():
        idx = int(arg) - 1
        if 0 <= idx < len(_RADIO_STATIONS):
            return _RADIO_STATIONS[idx]
        return None
    low = arg.lower()
    for station_name, url in _RADIO_STATIONS:
        if low in station_name.lower():
            return (station_name, url)
    return None

class _DiskHistory:
    """Riwayat lagu autoplay di file disk (per server — bot ini satu
    server). Isi: id video + channel + judul, dipisah tab. Lagu yang
    ada di sini DITOLAK KERAS oleh picker (bukan cuma dihindari).
    Simpan atomik via file .tmp + ganti (os.replace). Himpunan kunci
    (id, core, bare, kata) dihitung di muka supaya cek 'sudah diputar'
    cepat walau riwayat sudah 500 lagu."""

    def __init__(self, path, max_items=_PICKER_MAX_HISTORY):
        self.path = path
        self.max_items = max_items
        self._lock = threading.Lock()
        self._rows = []  # list (video_id, channel, title), tertua dulu
        self._load()

    def _row_keys(self, video_id, channel, title):
        core = _core_key(title) or ""
        bare = _bare(title, channel)
        wkey = _word_key(title, channel)
        words = frozenset(_song_key(title).split())
        return (video_id or "", core, bare, wkey, words)

    def _rebuild_index(self):
        self._ids = set()
        self._cores = set()
        self._bares = set()
        self._wkeys = set()
        self._word_sets = []
        for vid, chan, title in self._rows:
            _id, core, bare, wkey, words = self._row_keys(vid, chan, title)
            if _id:
                self._ids.add(_id)
            if core:
                self._cores.add(core)
            if bare:
                self._bares.add(bare)
            if wkey:
                self._wkeys.add(wkey)
            if len(words) >= 2:
                self._word_sets.append(words)

    def _load(self):
        try:
            if not os.path.exists(self.path):
                self._rebuild_index()
                return
            with open(self.path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.rstrip("\n")
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split("\t")
                    if len(parts) >= 3:
                        self._rows.append((parts[0], parts[1], parts[2]))
                    elif len(parts) == 2:
                        self._rows.append((parts[0], "", parts[1]))
            self._rows = self._rows[-self.max_items:]
        except OSError as e:
            print(f"[autoplay] riwayat gagal dibaca ({e}); mulai kosong")
            self._rows = []
        self._rebuild_index()

    def _save(self):
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("# Nadia autoplay history (TTUtilities): id\tchannel\ttitle\n")
                for vid, chan, title in self._rows:
                    title = (title or "").replace("\t", " ").replace("\n", " ")
                    f.write(f"{vid}\t{chan}\t{title}\n")
            os.replace(tmp, self.path)
        except OSError as e:
            print(f"[autoplay] riwayat gagal disimpan ({e})")

    def add(self, video_id, title, channel=""):
        """Tambah lagu ke riwayat (paling baru di belakang; yang
        tertua dibuang kalau sudah 500)."""
        if not video_id and not title:
            return
        with self._lock:
            self._rows = [r for r in self._rows
                          if not (video_id and r[0] == video_id)]
            self._rows.append((video_id or "", channel or "", title or ""))
            self._rows = self._rows[-self.max_items:]
            self._rebuild_index()
            self._save()

    def contains(self, video_id=None, title=None, channel=None, keys=None):
        """Apakah lagu ini sudah pernah diputar? Cek id, kunci inti,
        judul telanjang, kunci kata, dan part-containment. keys =
        kunci yang sudah dihitung sebelumnya (id, core, bare, wkey,
        words) supaya tidak dihitung ulang di jalur panas picker."""
        with self._lock:
            if video_id and video_id in self._ids:
                return True
            if not title:
                return False
            if keys is None:
                _id, core, bare, wkey, words = self._row_keys(
                    video_id, channel, title)
            else:
                _id, core, bare, wkey, words = keys
            if core and core in self._cores:
                return True
            if bare and bare in self._bares:
                return True
            if wkey and wkey in self._wkeys:
                return True
            if len(words) >= 2:
                for stored in self._word_sets:
                    if words <= stored or stored <= words:
                        return True
            return False

    def clear(self):
        """Lupakan semua lagu yang sudah diputar (perintah 'lupakan')."""
        with self._lock:
            self._rows = []
            self._rebuild_index()
            self._save()

    def __len__(self):
        with self._lock:
            return len(self._rows)


class _Favorites:
    """Lagu favorit di file disk (per server — bot ini satu server).
    Isi: id video + channel + judul, dipisah tab (kolom sama seperti
    _DiskHistory). Simpan atomik via file .tmp + ganti (os.replace).
    Maks 100 lagu; yang tertua dibuang kalau penuh. Lagu dikenali
    dari id video (kalau ada), kalau tidak ada id, dari judul intinya."""

    def __init__(self, path, max_items=_FAVORITES_MAX):
        self.path = path
        self.max_items = max_items
        self._lock = threading.Lock()
        self._rows = []  # list (video_id, channel, title), tertua dulu
        self._load()

    def _load(self):
        try:
            if not os.path.exists(self.path):
                return
            with open(self.path, "r", encoding="utf-8",
                      errors="replace") as f:
                for line in f:
                    line = line.rstrip("\n")
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split("\t")
                    if len(parts) >= 3:
                        self._rows.append((parts[0], parts[1], parts[2]))
                    elif len(parts) == 2:
                        self._rows.append((parts[0], "", parts[1]))
            self._rows = self._rows[-self.max_items:]
        except OSError as e:
            print(f"[favorit] gagal dibaca ({e}); mulai kosong")
            self._rows = []

    def _save(self):
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("# Nadia favorites (TTUtilities): id\tchannel\ttitle\n")
                for vid, chan, title in self._rows:
                    title = (title or "").replace("\t", " ").replace("\n", " ")
                    f.write(f"{vid}\t{chan}\t{title}\n")
            os.replace(tmp, self.path)
        except OSError as e:
            print(f"[favorit] gagal disimpan ({e})")

    def contains(self, video_id=None, title=None):
        """Apakah lagu ini sudah ada di favorit? Cek id dulu, kalau
        tidak ada id, cek judul intinya."""
        with self._lock:
            if video_id:
                for vid, _chan, _title in self._rows:
                    if vid and vid == video_id:
                        return True
            if title:
                key = _song_key(title)
                if key:
                    for _vid, _chan, t in self._rows:
                        if _song_key(t) == key:
                            return True
            return False

    def add(self, video_id, title, channel=""):
        """Tambah lagu ke favorit. Kembalikan True kalau ditambah,
        False kalau sudah ada di favorit (atau tidak ada id/judul)."""
        if not video_id and not title:
            return False
        with self._lock:
            if video_id:
                for vid, _chan, _title in self._rows:
                    if vid and vid == video_id:
                        return False
            if title:
                key = _song_key(title)
                if key:
                    for _vid, _chan, t in self._rows:
                        if _song_key(t) == key:
                            return False
            self._rows = [r for r in self._rows
                          if not (video_id and r[0] == video_id)]
            self._rows.append((video_id or "", channel or "", title or ""))
            self._rows = self._rows[-self.max_items:]
            self._save()
            return True

    def remove(self, index):
        """Hapus favorit nomor `index` (1-based). Kembalikan judul
        yang dihapus, atau None kalau nomornya tidak ada."""
        with self._lock:
            if not (1 <= index <= len(self._rows)):
                return None
            _vid, _chan, title = self._rows.pop(index - 1)
            self._save()
            return title or ""

    def list_all(self):
        """Daftar favorit: list (video_id, channel, title), tertua dulu."""
        with self._lock:
            return list(self._rows)

    def __len__(self):
        with self._lock:
            return len(self._rows)


class _Cand:
    """Satu kandidat lagu di pool picker. Kunci identitas (core/bare/
    wkey/words) dihitung sekali saat kandidat dibuat, supaya _score
    tidak menghitung ulang regex di tiap putaran _best."""
    __slots__ = ("video_id", "title", "channel", "artist", "duration",
                 "live", "was_live", "video_type", "from_ytm", "found",
                 "core", "bare", "wkey", "words")

    def __init__(self, video_id, title, channel="", artist="",
                 duration=None, live=False, was_live=False,
                 video_type=None, from_ytm=False):
        self.video_id = video_id
        self.title = title
        self.channel = channel
        self.artist = artist
        self.duration = duration
        self.live = live
        self.was_live = was_live
        self.video_type = video_type
        self.from_ytm = from_ytm
        self.found = {}  # sumber -> nilai terbaik (bobot - penalti posisi)
        self.core = _core_key(title) or ""
        self.bare = _bare(title, channel)
        self.wkey = _word_key(title, channel)
        self.words = frozenset(_song_key(title).split())

    def base(self):
        """Skor dasar = nilai sumber terbaik + 3 per sumber tambahan
        (maks 9). Lagu yang muncul di BANYAK sumber sekaligus naik."""
        if not self.found:
            return -100
        return max(self.found.values()) + min(9, 3 * (len(self.found) - 1))


class _ScoredPicker:
    """Pemilih lagu autoplay berskor (cara Alpha, ditulis ulang).
    fetcher(kind, target, count) -> list baris dict {id, title,
    duration, channel, artist, live, live_status, video_type,
    from_ytm}. kind: 'mix' (URL Mix YTM RDAMVM), 'ytm' (cari lagu
    YouTube Musik), 'radio' (videoId buat radio ytmusicapi). MODE
    MUSIK: TIDAK ADA kind 'search' (ytsearch biasa, campur) —
    semua sumber picker hanya YouTube Musik."""

    def __init__(self, fetcher, history, mode="mix"):
        self._fetch = fetcher
        self.history = history
        self.mode = mode if mode in ("mix", "artist") else "mix"
        self.seed = None  # dict {id, title, channel, artist}
        self._pool = {}
        self._fetched = set()
        self._fetched_mixes = set()
        self._played_since_seed = []  # list dict {id, title, artist}, max 30
        self._best_unfetched = []
        self._ranked = []  # list (skor, alasan, _Cand) sesudah _best terakhir
        self._artist_cache = {}
        self._lock = threading.RLock()

    # -- seed & riwayat main ------------------------------------------------
    def set_seed(self, track):
        """Ganti seed (lagu terakhir yang dipilih user). Kalau seed
        baru, pool + yang sudah di-fetch + yang sudah diputar sejak
        seed dikosongkan."""
        if not track or not track.get("title"):
            return
        with self._lock:
            if (self.seed and track.get("id") == self.seed.get("id")
                    and _same_song(track.get("title", ""), self.seed.get("title", ""))):
                return
            self.seed = dict(track)
            self._pool = {}
            self._fetched = set()
            self._fetched_mixes = set()
            self._played_since_seed = []
            self._best_unfetched = []
            self._ranked = []

    def on_played(self, track, by_user):
        """Dipanggil tiap lagu mulai diputar: selalu masuk riwayat
        disk; kalau dipilih user, jadi seed baru; kalau lagu autoplay,
        masuk depan daftar 'diputar sejak seed' (maks 30)."""
        if not track:
            return
        with self._lock:
            self.history.add(track.get("id", ""), track.get("title", ""),
                             track.get("channel", ""))
            if by_user:
                self.set_seed(track)
            else:
                vid = track.get("id", "")
                self._played_since_seed = [
                    t for t in self._played_since_seed if t.get("id") != vid]
                self._played_since_seed.insert(0, dict(track))
                self._played_since_seed = self._played_since_seed[:30]

    # -- ambil kandidat ------------------------------------------------------
    def _fetch_step(self, kind, target, count, src, weight, per_pos):
        """Ambil satu sumber kandidat; lewati target yang sudah pernah
        di-fetch. Kembalikan True kalau ada baris baru."""
        if not target or target in self._fetched:
            return False
        self._fetched.add(target)
        try:
            rows = self._fetch(kind, target, count) or []
        except Exception as e:
            print(f"[autoplay] fetch {kind} gagal ({e})")
            return False
        added = False
        for pos, row in enumerate(rows):
            if not row or not row.get("id"):
                continue
            vid = row["id"]
            cand = self._pool.get(vid)
            if cand is None:
                if len(self._pool) >= _PICKER_POOL_MAX:
                    continue
                cand = _Cand(
                    vid, row.get("title") or "",
                    channel=row.get("channel") or "",
                    artist=row.get("artist") or "",
                    duration=row.get("duration"),
                    live=bool(row.get("live")),
                    was_live=(row.get("live_status") == "was_live"),
                    video_type=row.get("video_type"),
                    from_ytm=bool(row.get("from_ytm")))
                self._pool[vid] = cand
            value = weight - per_pos * pos
            if value > cand.found.get(src, -1000):
                cand.found[src] = value
            added = True
            if (self.seed and not self.seed.get("channel")
                    and vid == self.seed.get("id") and cand.channel):
                self.seed["channel"] = cand.channel
        return added

    def _seed_artist_names(self):
        """Nama-nama artis seed (dari metadata + channel + judul)."""
        names = []
        if not self.seed:
            return names
        for raw in (self.seed.get("artist") or "",
                    _artist_from_channel(self.seed.get("channel") or ""),
                    _artist_from_title(self.seed.get("title", ""),
                                       self.seed.get("channel") or "")):
            for part in str(raw or "").split("|"):
                p = part.strip().lower()
                if p and p not in names:
                    names.append(p)
        return names

    def _cand_artist(self, cand):
        """Artis kandidat: dari metadata, kalau kosong dari judul/channel."""
        if cand.artist:
            return cand.artist.strip().lower()
        return _artist_from_title(cand.title, cand.channel)

    def _neighbors(self, artist_cache):
        """Artis tetangga: artis yang paling sering muncul di pool
        selain artis seed (maks 5)."""
        seed_names = self._seed_artist_names()
        counts = {}
        order = []
        for vid, cand in self._pool.items():
            art = artist_cache.get(vid, "")
            if not art:
                continue
            if any(_same_artist(art, s) for s in seed_names):
                continue
            if art not in counts:
                counts[art] = 0
                order.append(art)
            counts[art] += 1
        order.sort(key=lambda a: -counts[a])
        return order[:5]

    @staticmethod
    def _track_keys(title, channel):
        """Kunci identitas satu lagu: (core, bare, wkey, words)."""
        return (_core_key(title) or "", _bare(title, channel),
                _word_key(title, channel),
                frozenset(_song_key(title).split()))

    @staticmethod
    def _keys_match(a, b):
        """Apakah dua kunci lagu itu lagu yang sama? core sama, bare
        sama, wkey sama, atau kata-katanya saling tercakup (salah satu
        >= 2 kata dan tercakup di yang lain)."""
        if a[0] and a[0] == b[0]:
            return True
        if a[1] and a[1] == b[1]:
            return True
        if a[2] and a[2] == b[2]:
            return True
        if len(a[3]) >= 2 and len(b[3]) >= 2 and (a[3] <= b[3] or b[3] <= a[3]):
            return True
        return False

    def _context(self, last, artist_cache):
        seed_names = self._seed_artist_names()
        recent_artists = []
        recent_primary = []
        for t in self._played_since_seed:
            art = (t.get("artist") or _artist_from_title(
                t.get("title", ""), t.get("channel") or "")).strip().lower()
            if art and art not in recent_artists:
                recent_artists.append(art)
            primary = (art.split("|")[0].strip() if art else "")
            if primary:
                recent_primary.append(primary)
        recent_seed = 0
        for art in recent_artists:
            if any(_same_artist(art, s) for s in seed_names):
                recent_seed += 1
        # CATATAN: artis lagu TERAKHIR (last) sengaja TIDAK dimasukkan
        # ke recent_artists — last itu seed-nya sendiri (baru dipilih
        # user, played_since_seed masih kosong) atau lagu autoplay yang
        # SUDAH ada di played_since_seed. Kalau artis last ikut
        # dihitung, seed_artist_recent jadi selalu True dan semua calon
        # artis seed ditolak keras di relax 0 — mode artist jadi tidak
        # pernah memilih artis seed.
        return {
            "seed_names": seed_names,
            "seed_scripts": {_script_of(self.seed.get("title", ""))} if self.seed else set(),
            "seed_is_cover": _is_cover(self.seed.get("title", "")) if self.seed else False,
            "seed_is_version": _is_version(self.seed.get("title", "")) if self.seed else False,
            "seed_is_live": _is_live_word(self.seed.get("title", "")) if self.seed else False,
            "seed_keys": self._track_keys(self.seed.get("title", ""),
                                          self.seed.get("channel", "")) if self.seed else ("", "", "", frozenset()),
            "last_keys": self._track_keys((last or {}).get("title", ""),
                                          (last or {}).get("channel", "")),
            "recent_artists": recent_artists,
            "recent_primary": recent_primary,
            "recent_seed_artist": recent_seed,
            "seed_artist_recent": recent_seed > 0,
            "neighbors": self._neighbors(artist_cache),
        }

    # -- skor -----------------------------------------------------------------
    def _score(self, cand, ctx, last, relax, artist_cache):
        """Skor satu kandidat. Kembalikan (skor, alasan) atau None
        kalau kandidat ditolak keras."""
        title = cand.title or ""
        if not title:
            return None
        seed_id = (self.seed or {}).get("id", "")
        last_id = (last or {}).get("id", "")
        # Penolakan keras.
        if cand.video_id == seed_id or (last_id and cand.video_id == last_id):
            return None
        # Lagu yang SAMA dengan seed / lagu terakhir (dari pengunggah
        # lain) — bukan cuma id yang sama. Pertahanan lapis kedua
        # sesudah riwayat: seed/last belum tentu sempat masuk riwayat
        # (mis. seed dipasang dari lagu yang sedang jalan).
        cand_keys = (cand.video_id, cand.core, cand.bare, cand.wkey, cand.words)
        if self._keys_match(cand_keys[1:], ctx["seed_keys"]):
            return None
        if last and self._keys_match(cand_keys[1:], ctx["last_keys"]):
            return None
        if cand.live:
            return None
        dur = cand.duration
        if dur is not None:
            try:
                dur = float(dur)
            except (TypeError, ValueError):
                dur = None
        if dur is not None and (dur < _PICKER_MIN_SEC or dur > _PICKER_MAX_SEC):
            return None
        if not _looks_like_song(title, dur):
            return None
        if _is_cover(title) and not ctx["seed_is_cover"]:
            return None
        # Trek radio YouTube Musik yang BUKAN lagu resmi (UGC: upload
        # pengguna — di sinilah video berita/vlog bersembunyi) ditolak.
        if cand.video_type == "MUSIC_VIDEO_TYPE_UGC":
            return None
        if self.history.contains(cand.video_id, title, cand.channel,
                                 keys=cand_keys):
            return None

        score = cand.base()
        reasons = []
        best_src = max(cand.found.items(), key=lambda kv: kv[1])[0] if cand.found else "?"
        reasons.append(best_src)
        art = artist_cache.get(cand.video_id, "")
        is_seed_artist = any(_same_artist(art, s) for s in ctx["seed_names"]) if art else False
        is_neighbor = any(_same_artist(art, n) for n in ctx["neighbors"]) if art else False

        if art and is_seed_artist:
            if ctx["seed_artist_recent"] and relax < 1:
                return None
            if ctx["seed_artist_recent"]:
                score -= 20
                reasons.append("seed artist baru diputar -20")
            if self.mode == "mix":
                score += 10
                reasons.append("same artist +10")
            else:
                n = ctx["recent_seed_artist"]
                bonus = 15 if n >= 4 else (25 if n >= 3 else 35)
                score += bonus
                reasons.append(f"same artist +{bonus}")
        elif art:
            # Artis yang baru diputar: makin baru makin besar penaltinya.
            k = None
            for i, ra in enumerate(ctx["recent_artists"]):
                if _same_artist(art, ra):
                    k = i
                    break
            if k is not None:
                if self.mode == "mix":
                    if k == 0 and relax < 2:
                        return None
                    if k == 0:
                        score -= 60
                        reasons.append("artis baru diputar -60")
                    elif k < _PICKER_MIX_GAP and relax < 1:
                        return None
                    elif k < _PICKER_MIX_GAP:
                        score -= 25
                        reasons.append("artis baru diputar -25")
                    elif k < 6:
                        score -= 14
                        reasons.append("artis baru diputar -14")
                    else:
                        score -= 8
                        reasons.append("artis baru diputar -8")
            if is_neighbor:
                bonus = 18 if self.mode == "mix" else 12
                score += bonus
                reasons.append(f"similar artist +{bonus}")
            else:
                reasons.append("related")
        # Bahasa beda dari seed (kecuali artis seed sendiri): -35.
        if not is_seed_artist:
            cand_script = _script_of(title)
            if cand_script not in ctx["seed_scripts"]:
                score -= 35
                reasons.append("other language -35")
        if _is_official(title):
            score += 8
            reasons.append("official +8")
        chan_art = _artist_from_channel(cand.channel)
        if chan_art and _title_has(title, chan_art):
            score += 8
            reasons.append("channel artist +8")
        if _is_lyrics(title):
            score -= 4
            reasons.append("lyrics -4")
        if _is_live_word(title):
            score -= 14 if ctx["seed_is_live"] else 20
            reasons.append("live -14" if ctx["seed_is_live"] else "live -20")
        if cand.was_live:
            score -= 15
            reasons.append("was_live -15")
        if _is_version(title) and not ctx["seed_is_version"]:
            score -= 8
            reasons.append("version -8")
        if dur is not None:
            if dur < 90:
                score -= 10
                reasons.append("durasi <90 -10")
            elif dur > 540:
                score -= 6
                reasons.append("durasi >540 -6")
            elif dur > 420:
                score -= 4
                reasons.append("durasi >420 -4")
        if self.mode == "artist" and art:
            primary = art.split("|")[0].strip()
            run = 0
            for p in ctx["recent_primary"]:
                if _same_artist(p, primary):
                    run += 1
                else:
                    break
            in5 = sum(1 for p in ctx["recent_primary"][:5]
                      if _same_artist(p, primary))
            if run >= 2:
                score -= 14
                reasons.append("run -14")
            elif run >= 1:
                score -= 6
                reasons.append("run -6")
            if in5 >= 3:
                score -= 10
                reasons.append("in5 -10")
        return (score, ", ".join(reasons))

    def _best(self, last, relax):
        """Kandidat terbaik yang skornya >= GOOD. Simpan juga daftar
        peringkat (buat gerbang Topic + langkah Mix berikutnya)."""
        artist_cache = {vid: self._cand_artist(c) for vid, c in self._pool.items()}
        self._artist_cache = artist_cache
        ctx = self._context(last, artist_cache)
        scored = []
        for cand in self._pool.values():
            res = self._score(cand, ctx, last, relax, artist_cache)
            if res is not None:
                scored.append((res[0], res[1], cand))
        scored.sort(key=lambda t: -t[0])
        self._ranked = [(s, w, c) for s, w, c in scored]
        # 3 kandidat terbaik yang Mix-nya belum di-fetch (buat langkah
        # Mix berikutnya).
        self._best_unfetched = [c.video_id for _s, _w, c in scored
                                if c.video_id not in self._fetched_mixes][:3]
        if scored and scored[0][0] >= _PICKER_GOOD:
            s, why, cand = scored[0]
            return {"id": cand.video_id, "title": cand.title,
                    "channel": cand.channel, "artist": artist_cache.get(cand.video_id, ""),
                    "duration": cand.duration, "score": s, "why": why,
                    "video_type": cand.video_type, "from_ytm": cand.from_ytm}
        return None

    # -- langkah pencarian -----------------------------------------------------
    def _run_step(self, step, last):
        """Satu langkah pencarian (nomor langkah sesuai urutan Alpha).
        Kembalikan True kalau ada baris baru yang di-fetch."""
        seed = self.seed or {}
        seed_id = seed.get("id", "")
        seed_title = seed.get("title", "")
        seed_names = self._seed_artist_names()
        seed_artist = seed_names[0] if seed_names else ""
        # Judul seed bersih (tanpa kata pengisi) buat pencarian judul.
        seed_title_clean = _song_key(seed_title)
        neighbors = self._neighbors(
            {vid: self._cand_artist(c) for vid, c in self._pool.items()})
        # MODE MUSIK: semua langkah di sini HANYA dari YouTube Musik
        # ('ytm' = cari lagu YTM, 'mix' = Mix RDAMVM music.youtube.com).
        # TIDAK ADA lagi ytsearch biasa / Mix biasa (campur).
        if step in (0, 1):
            if not seed_artist:
                return False
            q = seed_artist + (" songs" if step == 1 else "")
            return self._fetch_step("ytm", q, 20,
                                    "artist search", 22, 0.3)
        if step in (2, 3, 4):
            idx = step - 2
            if idx < len(self._played_since_seed):
                pid = self._played_since_seed[idx].get("id", "")
                if pid and pid not in self._fetched_mixes:
                    self._fetched_mixes.add(pid)
                    return self._fetch_step(
                        "mix", f"https://music.youtube.com/watch?v={pid}&list=RDAMVM{pid}",
                        25, "Mix", 16, 0.25)
            return False
        if step in (5, 6, 7):
            idx = step - 5
            if idx < len(neighbors):
                return self._fetch_step(
                    "ytm", neighbors[idx], 15,
                    "similar artist", 12, 0.3)
            return False
        if step == 8:
            if not seed_artist:
                return False
            return self._fetch_step(
                "ytm", seed_artist + " songs", 40,
                "artist search", 20, 0.2)
        if step in (9, 10):
            idx = step - 9
            if idx < len(self._best_unfetched):
                bid = self._best_unfetched[idx]
                if bid not in self._fetched_mixes:
                    self._fetched_mixes.add(bid)
                    return self._fetch_step(
                        "mix", f"https://music.youtube.com/watch?v={bid}&list=RDAMVM{bid}",
                        25, "Mix", 12, 0.25)
            return False
        if step == 11:
            q = seed_title_clean if seed_title_clean else ""
            if not q:
                return False
            return self._fetch_step("ytm", q, 30,
                                    "title search", 10, 0.2)
        if step in (12, 13):
            idx = step - 12
            if idx < len(self._best_unfetched):
                bid = self._best_unfetched[idx]
                if bid not in self._fetched_mixes:
                    self._fetched_mixes.add(bid)
                    return self._fetch_step(
                        "mix", f"https://music.youtube.com/watch?v={bid}&list=RDAMVM{bid}",
                        25, "similar artist", 12, 0.25)
            return False
        return False

    # -- pick ------------------------------------------------------------------
    def pick(self, last):
        """Pilih SATU lagu berikutnya. Kembalikan dict pick atau None
        kalau tidak ada kandidat yang lolos ambang GOOD."""
        with self._lock:
            if last and not self.seed:
                self.set_seed(last)
            if not self.seed:
                return None
            deadline = time.time() + _PICKER_TIME_BUDGET
            seed_id = self.seed.get("id", "")
            seed_title = self.seed.get("title", "")
            # Sumber 0: radio YouTube Musik (ytmusicapi) buat seed.
            if seed_id and _YT_ID_RE.match(seed_id):
                self._fetch_step("radio", seed_id, 25, "radio", 20, 0.2)
            # Sumber 1: Mix seed (50) atau cari judul seed di YTM (20).
            # MODE MUSIK: sumbernya cuma YouTube Musik — Mix RDAMVM di
            # music.youtube.com + cari lagu YTM; TIDAK pakai ytsearch
            # biasa (campur: berita/podcast/vlog bisa masuk).
            if seed_id and _YT_ID_RE.match(seed_id):
                self._fetch_step(
                    "mix", f"https://music.youtube.com/watch?v={seed_id}&list=RDAMVM{seed_id}",
                    50, "seed Mix", 30, 0.3)
                self._fetched_mixes.add(seed_id)
            elif seed_title and _song_key(seed_title):
                self._fetch_step("ytm", _song_key(seed_title),
                                 20, "title search", 18, 0.4)
            # Sumber 2: Mix lagu terakhir (25) — YTM RDAMVM, bukan
            # Mix biasa (campur).
            last_id = (last or {}).get("id", "")
            if last_id and last_id != seed_id and _YT_ID_RE.match(last_id):
                self._fetch_step(
                    "mix", f"https://music.youtube.com/watch?v={last_id}&list=RDAMVM{last_id}",
                    25, "Mix", 16, 0.25)
                self._fetched_mixes.add(last_id)
            best = self._best(last, relax=0)
            if best:
                return best
            order = _PICKER_MIX_ORDER if self.mode == "mix" else _PICKER_ARTIST_ORDER
            for step in order:
                if time.time() > deadline:
                    print("[autoplay] pick: batas waktu habis, berhenti di langkah "
                          f"{step}")
                    break
                if self._run_step(step, last):
                    best = self._best(last, relax=0)
                    if best:
                        return best
            # Pelonggaran terakhir: coba lagi dengan relax 1 lalu 2
            # (artis yang baru diputar boleh lagi, dengan penalti).
            for relax in (1, 2):
                best = self._best(last, relax=relax)
                if best:
                    return best
            return None


# Cookies YouTube (file cookies.txt di root proyek, TIDAK ikut ke GitHub).
# Tanpa cookies, YouTube memblokir ekstraksi stream dari IP Railway dengan
# "Sign in to confirm you're not a bot". Kalau file tidak ada, yt-dlp jalan
# tanpa cookies (pencarian tetap jalan, pemutaran bisa kena bot-check).
_COOKIES_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cookies.txt")
_YDL_COOKIES = {"cookiefile": _COOKIES_PATH} if os.path.exists(_COOKIES_PATH) else {}

# Helper Deno youtubei.js (yt-helper-deno/yt.mjs) — jalur ekstraksi URL
# stream pengganti yt-dlp (3 Des 2026). AKAR: YouTube memblokir IP
# datacenter Railway, jadi yt-dlp gagal 403 walau cookies segar; helper
# Deno (port sidecar MediaStreamer) mengambil URL m4a itag 140 lewat
# klien MWEB → WEB_CREATOR → YTMUSIC lalu VISIONOS → TV_SIMPLY →
# YTMUSIC dan TERBUKTI jalan dari IP Railway yang sama (bot Rust).
# Hanya sumber URL yang diganti — URL hasil helper tetap dimainkan
# mpv seperti biasa (rantai audio tidak berubah). Kalau helper gagal,
# fallback ke yt-dlp seperti semula.
_DENO_BIN = shutil.which("deno") or "/usr/local/bin/deno"
_DENO_HELPER = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "yt-helper-deno", "yt.mjs")
_DENO_TIMEOUT = 120  # detik; jangan sampai hang


# Daemon Deno persisten (3 Des 2026 — Emon: "bebas yang penting dia
# cepat"). Spawn `deno run` baru + bootstrap sesi youtubei.js tiap lagu
# makan ~10-16 detik; daemon (yt-daemon.mjs, turunan bot Rust) membuat
# sesi SEKALI lalu dipakai ulang (~1-2 detik per lagu). Protokol: satu
# baris JSON {"id":N,"cmd":"stream","args":[vid]} ke stdin daemon, satu
# baris JSON {"id":N,"ok":...} kembali ke stdout. Satu daemon global
# buat semua thread (warm/play/prefetch) — permintaan diserialkan lewat
# lock (daemon memproses berurutan). Daemon mati/timeout -> spawn ulang
# sekali; masih gagal -> pemanggil fallback ke one-shot.
_DENO_DAEMON_HELPER = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "yt-helper-deno", "yt-daemon.mjs")


class _DenoDaemon:
    """Klien daemon Deno persisten (yt-daemon.mjs). Dipakai lewat
    _deno_stream_url (yang fallback ke one-shot kalau daemon gagal).
    Generasi (_gen) membedakan jawaban daemon lama yang sudah mati dari
    daemon baru — thread pembaca daemon lama bisa mengirim sentinel
    sesudah daemon baru dinyalakan, dan itu harus diabaikan."""

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._gen = 0
        self._next_id = 1
        self._resp_queue = queue.Queue()

    def _spawn(self):
        """Nyalakan proses daemon + thread pembaca stdout. Raise kalau
        deno/helper tidak ada atau proses tidak bisa dinyalakan.
        stderr DIWARISKAN (bukan pipe) supaya log daemon masuk ke log
        bot (Railway) dan pipenya tidak pernah penuh-macet."""
        if not os.path.exists(_DENO_DAEMON_HELPER):
            raise RuntimeError("helper daemon tidak ada")
        proc = subprocess.Popen(
            [_DENO_BIN, "run", "--allow-all", _DENO_DAEMON_HELPER,
             "--cookies", _COOKIES_PATH],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=None, text=True, bufsize=1)
        self._proc = proc
        self._gen += 1
        threading.Thread(target=self._reader, args=(proc, self._gen),
                         daemon=True).start()

    def _reader(self, proc, gen):
        """Thread latar: baca baris JSON jawaban dari stdout daemon,
        masukkan (generasi, dict) ke antrean. EOF (daemon mati) ->
        (generasi, None) sebagai sentinel."""
        try:
            for line in proc.stdout:
                line = (line or "").strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except ValueError:
                    continue
                if isinstance(data, dict) and "id" in data:
                    self._resp_queue.put((gen, data))
        except Exception:
            pass
        finally:
            self._resp_queue.put((gen, None))

    def _kill(self):
        """Matikan daemon (kalau masih jalan) + buang handle. Dipanggil
        sambil memegang lock."""
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass

    def _ensure_proc(self):
        """Pastikan daemon jalan; spawn baru kalau belum ada / sudah mati."""
        proc = self._proc
        if proc is not None and proc.poll() is None:
            return
        if proc is not None:
            self._kill()
        self._spawn()

    def _call_once(self, cmd, args, timeout):
        """Satu percobaan panggil daemon: tulis permintaan JSON, tunggu
        jawaban dengan id yang sama (timeout detik). Kembalikan dict
        jawaban (tanpa 'id'). Raise RuntimeError kalau daemon mati /
        timeout / tulis gagal (daemon sudah dibunuh)."""
        with self._lock:
            self._ensure_proc()
            # Buang sisa antrean dari percobaan lama (jawaban basi /
            # sentinel daemon lama) sebelum mengirim permintaan baru.
            while True:
                try:
                    self._resp_queue.get_nowait()
                except queue.Empty:
                    break
            gen = self._gen
            req_id = self._next_id
            self._next_id += 1
            req = json.dumps({"id": req_id, "cmd": cmd, "args": args})
            try:
                self._proc.stdin.write(req + "\n")
                self._proc.stdin.flush()
            except Exception as e:
                self._kill()
                raise RuntimeError(f"gagal tulis ke daemon ({e})")
            deadline = time.time() + timeout
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    self._kill()
                    raise RuntimeError("daemon timeout")
                try:
                    got_gen, resp = self._resp_queue.get(
                        timeout=min(remaining, 1.0))
                except queue.Empty:
                    # Cek berkala: daemon mati tapi sentinel-nya hilang
                    # (mis. termakan drain di atas) -> jangan tunggu
                    # sampai timeout penuh baru sadar.
                    if self._proc is None or self._proc.poll() is not None:
                        self._kill()
                        raise RuntimeError("daemon mati")
                    continue
                if got_gen != gen:
                    continue  # jawaban/sentinel daemon lama — abaikan
                if resp is None:
                    self._kill()
                    raise RuntimeError("daemon mati")
                if resp.get("id") != req_id:
                    continue
                resp = dict(resp)
                resp.pop("id", None)
                return resp

    def call(self, cmd, args, timeout=_DENO_TIMEOUT):
        """Panggil daemon (sekali coba; kalau gagal karena daemon
        mati/timeout, spawn daemon baru lalu coba lagi sekali).
        Perintah stream idempotent (hanya baca), jadi coba ulang aman.
        Raise RuntimeError kalau dua-duanya gagal."""
        last_err = None
        for _ in range(2):
            try:
                return self._call_once(cmd, args, timeout)
            except RuntimeError as e:
                last_err = e
                continue
        raise last_err if last_err is not None else RuntimeError(
            "daemon gagal")

    def stop(self):
        """Matikan daemon (kalau jalan). Dipanggil saat bot berhenti;
        daemon juga keluar sendiri kalau stdin-nya ditutup."""
        with self._lock:
            self._kill()


_DENO_DAEMON = _DenoDaemon()


def _deno_stream_url(video_id):
    """Ambil URL stream lewat helper Deno youtubei.js. Kembalikan dict
    {url, title, artist, duration} atau None kalau gagal. Tidak pernah
    raise. Jalur utama: daemon Deno persisten (3 Des 2026) — sesi
    dibuat sekali, dipakai ulang (~1-2 detik); daemon-nya sendiri
    bermasalah -> one-shot `deno run yt.mjs` seperti semula; daemon
    menjawab ok:false (video tidak tersedia) -> langsung None, tidak
    buang waktu coba one-shot yang akan gagal sama. Gagal dua-duanya
    -> None (pemanggil fallback ke yt-dlp)."""
    if not video_id:
        return None
    # Daemon dulu (cepat).
    try:
        data = _DENO_DAEMON.call("stream", [video_id])
    except Exception as e:
        print(f"[deno] daemon stream {video_id} gagal ({e}); fallback one-shot")
        data = None
    if isinstance(data, dict):
        if data.get("ok") and data.get("url"):
            return {"url": data["url"], "title": data.get("title") or "",
                    "artist": data.get("artist") or "",
                    "duration": data.get("duration_secs")}
        print(f"[deno] daemon stream {video_id} gagal: "
              f"{data.get('error', '?')}")
        return None
    # One-shot (jalur lama) — cuma kalau daemon-nya sendiri bermasalah.
    if not os.path.exists(_DENO_HELPER):
        return None
    try:
        proc = subprocess.run(
            [_DENO_BIN, "run", "--allow-all", _DENO_HELPER,
             "--cookies", _COOKIES_PATH, "stream", video_id],
            capture_output=True, text=True, timeout=_DENO_TIMEOUT)
    except Exception as e:
        print(f"[deno] stream gagal {video_id} ({e})")
        return None
    try:
        data = json.loads((proc.stdout or "").strip().splitlines()[-1])
    except Exception:
        print(f"[deno] stream {video_id}: stdout bukan JSON")
        return None
    if not isinstance(data, dict) or not data.get("ok") or not data.get("url"):
        print(f"[deno] stream {video_id} gagal: {(data or {}).get('error', '?')}")
        return None
    return {"url": data["url"], "title": data.get("title") or "",
            "artist": data.get("artist") or "",
            "duration": data.get("duration_secs")}


# Unduh stream pakai requests + cookies (3 Des 2026): googlevideo.com
# dari IP datacenter Railway WAJIB pakai cookies + UA Chrome — mpv
# tidak mengirim keduanya, jadi URL stream Deno yang valid pun sunyi
# total saat distream langsung (mpv jalan, time-pos maju, nol suara;
# file lokal TTS tetap bunyi). Pola ini meniru download_stream bot
# Rust (engine.rs): cookies Netscape -> header Cookie, UA Chrome,
# Range 8 MB (HTTP 206, resume per chunk, cek berhenti antar chunk).
# Tanpa Range, googlevideo membatasi unduh penuh ke ~16-30 KB/dtk.

_DOWNLOAD_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
_DOWNLOAD_CHUNK_BYTES = 8 * 1024 * 1024
_DOWNLOAD_CHUNK_RETRIES = 3
_DOWNLOAD_TIMEOUT_SECS = 90


def _parse_netscape_cookies(path):
    """Baca cookies.txt format Netscape -> [(nama, nilai)].
    Meniru parse_netscape_cookies bot Rust (engine.rs): baris # dilewati
    (kecuali awalan #HttpOnly_ yang dibuang), butuh >=7 kolom tab,
    hanya path root (/), cookie kedaluwarsa dilewati (expiry 0 = sesi,
    dipakai), nama kosong dilewati, nama ganda: yang PERTAMA menang.
    File tidak ada / tidak bisa dibaca -> [] (bukan error)."""
    out = []
    seen = set()
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except OSError:
        return out
    now = int(time.time())
    for raw in text.splitlines():
        line = raw[len("#HttpOnly_"):] if raw.startswith("#HttpOnly_") else raw
        if not line.strip() or line.startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) < 7:
            continue
        if cols[2].strip() != "/":
            continue
        try:
            expiry = int(cols[4].strip())
        except ValueError:
            expiry = 0
        if expiry > 0 and expiry < now:
            continue
        name = cols[5].strip()
        value = cols[6].strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append((name, value))
    return out


def _build_cookie_header(cookies):
    """Bangun nilai header Cookie: 'nama1=nilai1; nama2=nilai2'.
    None kalau daftar kosong."""
    if not cookies:
        return None
    return "; ".join(f"{n}={v}" for n, v in cookies)


def _total_from_content_range(header):
    """Total ukuran file dari 'Content-Range: bytes start-end/total'.
    None kalau header tidak ada / tidak bisa diparse / total 0."""
    if not header:
        return None
    try:
        total = int(header.rsplit("/", 1)[1].strip())
    except (ValueError, IndexError):
        return None
    return total if total > 0 else None


def _download_chunk(session, url, cookie_header, start, end, tmp_path):
    """Unduh satu chunk Range (bytes=start-end), append ke tmp_path.
    Kembalikan (byte_tertulis, total_atau_None). Respons 200 = Range
    diabaikan, bodi = file penuh (total None, pemanggil berhenti).
    Respons 206 = chunk + total dari Content-Range. Status lain /
    byte kurang / tanpa Content-Range -> raise RuntimeError."""
    headers = {"Range": f"bytes={start}-{end}"}
    if cookie_header:
        headers["Cookie"] = cookie_header
    resp = session.get(url, headers=headers, stream=True,
                       timeout=_DOWNLOAD_TIMEOUT_SECS)
    try:
        status = resp.status_code
        if status == 200:
            n = 0
            with open(tmp_path, "ab") as f:
                for chunk in resp.iter_content(65536):
                    if chunk:
                        f.write(chunk)
                        n += len(chunk)
            return n, None
        if status != 206:
            raise RuntimeError(f"chunk {start}-{end}: HTTP {status}")
        total = _total_from_content_range(
            resp.headers.get("Content-Range"))
        if total is None:
            raise RuntimeError(f"chunk {start}-{end}: tanpa Content-Range")
        expected = end - start + 1
        cr = resp.headers.get("Content-Range", "")
        try:
            rng = cr.split(" ", 1)[1].split("/", 1)[0]
            rs, re_ = rng.split("-", 1)
            expected = int(re_) - int(rs) + 1
        except (ValueError, IndexError):
            pass
        n = 0
        with open(tmp_path, "ab") as f:
            for chunk in resp.iter_content(65536):
                if chunk:
                    f.write(chunk)
                    n += len(chunk)
        if n != expected:
            raise RuntimeError(
                f"chunk {start}-{end}: hanya {n} dari {expected} byte")
        return n, total
    finally:
        close = getattr(resp, "close", None)
        if close is not None:
            try:
                close()
            except Exception:
                pass


def _download_range(url, dest, cookie_header=None, stopped=None):
    """Satu percobaan unduh Range: per chunk 8 MB (HTTP 206).
    Total dibaca dari Content-Range chunk pertama (tanpa probe
    terpisah). Tulis ke file .tmp unik lalu rename ke dest (file
    setengah unduh tidak dipakai). stopped() dicek antar chunk dan
    antar retry. Raise RuntimeError kalau gagal."""
    dest_dir = os.path.dirname(dest)
    if dest_dir:
        os.makedirs(dest_dir, exist_ok=True)
    tmp = f"{dest}.tmp{os.getpid()}-{time.time_ns()}"
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
    except OSError:
        pass
    session = requests.Session()
    session.headers.update({"User-Agent": _DOWNLOAD_UA})
    downloaded = 0
    total = None
    try:
        while True:
            if stopped is not None and stopped():
                raise RuntimeError("unduh dibatalkan")
            if total is not None and downloaded >= total:
                break
            if total is None:
                end = downloaded + _DOWNLOAD_CHUNK_BYTES - 1
            else:
                end = min(downloaded + _DOWNLOAD_CHUNK_BYTES - 1,
                          total - 1)
            last_err = ""
            done = None
            for _ in range(_DOWNLOAD_CHUNK_RETRIES):
                if stopped is not None and stopped():
                    raise RuntimeError("unduh dibatalkan")
                try:
                    done = _download_chunk(session, url, cookie_header,
                                           downloaded, end, tmp)
                    break
                except Exception as e:
                    # Error status HTTP (403/404/...) tidak berubah
                    # kalau diulang — langsung gagal, jangan buang waktu.
                    # Error lain (putus koneksi, timeout, byte kurang)
                    # transient — boleh diulang (seperti bot Rust).
                    msg = str(e)
                    if ": HTTP " in msg:
                        raise
                    last_err = msg
                    # Buang byte setengah chunk supaya chunk diulang utuh.
                    try:
                        with open(tmp, "r+b") as f:
                            f.truncate(downloaded)
                    except OSError:
                        pass
            if done is None:
                raise RuntimeError(
                    f"chunk {downloaded}-{end} gagal: {last_err}")
            written, chunk_total = done
            downloaded += written
            if chunk_total is None:
                break  # 200: file penuh sudah diterima.
            total = chunk_total
        if total is not None:
            got = os.path.getsize(tmp) if os.path.exists(tmp) else 0
            if got != total:
                raise RuntimeError(f"ukuran file {got} != {total}")
        os.replace(tmp, dest)
    except BaseException:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise
    return dest


def download_stream_file(url, dest, cookies_path=None, stopped=None):
    """Unduh URL stream ke file dest (Range 8 MB, cookies + UA Chrome).
    Percobaan 1: DENGAN cookies (dari cookies_path format Netscape).
    Gagal -> percobaan 2: TANPA cookies. Kembalikan dest kalau berhasil.
    Raise (error percobaan terakhir) kalau dua-duanya gagal. File
    setengah unduh tidak pernah tertulis ke dest."""
    cookie_header = None
    if cookies_path:
        cookie_header = _build_cookie_header(
            _parse_netscape_cookies(cookies_path))
    if cookie_header:
        try:
            return _download_range(url, dest, cookie_header, stopped)
        except Exception as e:
            if stopped is not None and stopped():
                raise
            print(f"[download] unduh dengan cookies gagal ({e}); "
                  "coba tanpa cookies")
    return _download_range(url, dest, None, stopped)


def _is_valid_audio_file(path):
    """Apakah file ini audio yang bisa diputar mpv (bukan halaman HTML
    error / file kosong)? googlevideo kadang membalas URL stream yang
    bermasalah dengan HTTP 200 + halaman HTML — unduhan 'berhasil'
    tapi isinya bukan audio; mpv gagal memuatnya diam-diam lalu lagu
    berhenti setelah 0,1 detik (3 Des 2026: 'Terbaik Selamanya' dan
    'Pilu Terbalut Rindu' loncat begitu). Cek ukuran + magic bytes:
    ftyp (mp4/m4a), ID3/FF FB (mp3), OggS (ogg/opus), EBML (webm),
    RIFF (wav). Kembalikan False kalau file tidak ada / kosong /
    HTML / format tidak dikenal."""
    try:
        if not path or not os.path.exists(path):
            return False
        if os.path.getsize(path) < 1024:
            return False
        with open(path, 'rb') as f:
            head = f.read(12)
        if not head:
            return False
        # Halaman HTML error (boleh ada spasi/baris kosong di depan).
        if head.lstrip()[:1] == b'<':
            return False
        # mp4/m4a: 4 byte ukuran kotak + 'ftyp' di offset 4.
        if len(head) >= 8 and head[4:8] == b'ftyp':
            return True
        if head[:3] == b'ID3' or head[:2] in (b'\xff\xfb', b'\xff\xf3',
                                             b'\xff\xf2'):
            return True
        if head[:4] == b'OggS':
            return True
        if head[:4] == b'\x1a\x45\xdf\xa3':
            return True
        if head[:4] == b'RIFF':
            return True
        return False
    except OSError:
        return False


# Pemutaran progresif (3 Des 2026 — Emon: "bebas yang penting dia
# cepat"). AKAR LAMBAT: play_stream mengunduh SELURUH file secara
# sinkron baru memutar — lagu 5 menit cuma ~2 detik, tapi video 2 jam
# 41 menit = 156 MB = ~59 detik, ditambah ekstrak Deno one-shot
# ~10-16 detik. Solusi: mulai mpv sesudah chunk pertama (8 MB ≈ 8,5
# menit audio) keunduh; sisa file diunduh di thread latar. Unduh
# ~2,5 MB/dtk vs konsumsi putar ~16 KB/dtk (unduh ~150x lebih cepat),
# jadi mpv tidak akan menyusul ujung unduhan.
#
# KENAPA LEWAT SERVER HTTP LOKAL (bukan file yang tumbuh langsung):
# mpv membuka file lokal lalu demuxer-nya berhenti saat mencapai EOF
# yang terlihat saat itu — file yang tumbuh TIDAK dijamin dibaca terus
# (perilaku ini tidak bisa diverifikasi dari VM, tanpa binary mpv).
# Server HTTP lokal (127.0.0.1, port acak) menyajikan file yang tumbuh
# sebagai STREAM: kalau byte yang diminta mpv belum keunduh, server
# MENUNGGU (bukan EOF) sampai datanya ada. mpv melihat stream HTTP
# biasa — perilaku ini pasti. Mendukung Range (seek +/- Emon) + HEAD.
# Kalau server/progresif gagal apa pun, play_stream jatuh ke unduh
# penuh (kode lama) lalu stream langsung — bot tetap bunyi.

class _ProgressiveDownload:
    """Unduh file audio di thread latar + sajikan lewat server HTTP
    lokal selagi tumbuh. Satu objek per lagu; dihentikan lewat stop()
    saat lagu diganti/dihentikan (thread + server dimatikan, file
    setengah unduh dihapus)."""

    def __init__(self, url, dest, cookies_path=None):
        self.url = url
        self.dest = dest
        self.cookies_path = cookies_path
        self._cond = threading.Condition()
        self._downloaded = 0
        self._total = None
        self._done = False
        self._error = None
        self._stopped = threading.Event()
        self._server = _GrowingFileServer(self)
        self._server_thread = threading.Thread(
            target=self._server.serve_forever, daemon=True)
        self._server_thread.start()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    @property
    def http_url(self):
        """URL yang diputar mpv, mis. http://127.0.0.1:PORT/nama.m4a."""
        return self._server.url

    @property
    def downloaded(self):
        with self._cond:
            return self._downloaded

    @property
    def total(self):
        with self._cond:
            return self._total

    def _set_error(self, err):
        with self._cond:
            self._error = err
            self._cond.notify_all()

    def _set_done(self):
        with self._cond:
            self._done = True
            self._cond.notify_all()

    def wait_first_chunk(self, timeout=60):
        """Tunggu sampai chunk pertama (8 MB) keunduh ATAU unduhan
        selesai (file < 8 MB) ATAU gagal. True kalau ada data yang
        bisa diputar; False kalau gagal/timeout (pemanggil fallback
        ke unduh penuh)."""
        deadline = time.time() + timeout
        with self._cond:
            while True:
                if self._error is not None:
                    return False
                if self._done:
                    return self._downloaded > 0
                if self._downloaded >= _DOWNLOAD_CHUNK_BYTES:
                    return True
                if (self._total is not None
                        and self._downloaded >= self._total):
                    return self._downloaded > 0
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=min(remaining, 1.0))

    def wait_for_total(self, timeout=60):
        """Tunggu sampai total ukuran diketahui (chunk pertama selesai)
        ATAU unduhan selesai/gagal. True kalau total diketahui."""
        deadline = time.time() + timeout
        with self._cond:
            while True:
                if self._total is not None:
                    return True
                if self._error is not None or self._done:
                    return self._total is not None
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=min(remaining, 1.0))

    def wait_for(self, pos, timeout=60):
        """Tunggu sampai byte ke-`pos` tersedia (downloaded > pos)
        ATAU unduhan selesai/gagal. Dipakai server HTTP: byte yang
        diminta mpv ditunggu, bukan dijawab EOF. True kalau byte itu
        tersedia."""
        deadline = time.time() + timeout
        with self._cond:
            while True:
                if self._downloaded > pos:
                    return True
                if self._done:
                    return self._downloaded > pos
                if self._error is not None:
                    return False
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=min(remaining, 1.0))

    def _download_attempt(self, cookie_header):
        """Satu percobaan unduh Range LANGSUNG ke self.dest (tanpa
        .tmp+rename — file harus bisa dibaca server selagi tumbuh).
        Memberi tahu condition sesudah tiap chunk. Raise kalau gagal.
        Mirip _download_range (chunk 8 MB, retry transient 3x, error
        HTTP gagal cepat), tapi menulis ke dest final."""
        with open(self.dest, "wb"):
            pass
        with self._cond:
            self._downloaded = 0
            self._total = None
            self._cond.notify_all()
        session = requests.Session()
        session.headers.update({"User-Agent": _DOWNLOAD_UA})
        downloaded = 0
        total = None
        try:
            while True:
                if self._stopped.is_set():
                    raise RuntimeError("unduh dibatalkan")
                if total is not None and downloaded >= total:
                    break
                if total is None:
                    end = downloaded + _DOWNLOAD_CHUNK_BYTES - 1
                else:
                    end = min(downloaded + _DOWNLOAD_CHUNK_BYTES - 1,
                              total - 1)
                last_err = ""
                done = None
                for _ in range(_DOWNLOAD_CHUNK_RETRIES):
                    if self._stopped.is_set():
                        raise RuntimeError("unduh dibatalkan")
                    try:
                        done = _download_chunk(session, self.url,
                                               cookie_header, downloaded,
                                               end, self.dest)
                        break
                    except Exception as e:
                        msg = str(e)
                        if ": HTTP " in msg:
                            raise
                        last_err = msg
                        try:
                            with open(self.dest, "r+b") as f:
                                f.truncate(downloaded)
                        except OSError:
                            pass
                if done is None:
                    raise RuntimeError(
                        f"chunk {downloaded}-{end} gagal: {last_err}")
                written, chunk_total = done
                downloaded += written
                if chunk_total is None:
                    # 200: server mengabaikan Range, file penuh diterima.
                    total = downloaded
                    break
                total = chunk_total
                with self._cond:
                    self._downloaded = downloaded
                    self._total = total
                    self._cond.notify_all()
            if total is not None:
                got = os.path.getsize(self.dest) if os.path.exists(
                    self.dest) else 0
                if got != total:
                    raise RuntimeError(f"ukuran file {got} != {total}")
            with self._cond:
                self._downloaded = downloaded
                self._total = total
                self._cond.notify_all()
        finally:
            try:
                session.close()
            except Exception:
                pass

    def _run(self):
        """Thread unduhan: coba DENGAN cookies dulu; gagal di chunk
        pertama karena HTTP -> coba TANPA cookies dari nol. Gagal di
        tengah jalan (sesudah chunk pertama) tidak diulang dari awal —
        file setengah jalan tetap bisa diputar sampai batasnya, lalu
        mpv berhenti (idle fallback yang menangani)."""
        cookie_header = None
        if self.cookies_path:
            cookie_header = _build_cookie_header(
                _parse_netscape_cookies(self.cookies_path))
        attempts = [cookie_header] if cookie_header else []
        attempts.append(None)
        for attempt_no, ch in enumerate(attempts):
            if self._stopped.is_set():
                self._set_error(RuntimeError("unduh dibatalkan"))
                return
            try:
                self._download_attempt(ch)
                self._set_done()
                print(f"[progresif] unduh selesai: {self.dest} "
                      f"({self._downloaded} byte)")
                return
            except Exception as e:
                if (self._downloaded == 0 and attempt_no == 0
                        and ch is not None):
                    print(f"[progresif] unduh dengan cookies gagal ({e}); "
                          "coba tanpa cookies")
                    continue
                print(f"[progresif] unduh gagal ({e})")
                self._set_error(e)
                return
        self._set_error(RuntimeError("unduh dibatalkan"))

    def stop(self):
        """Hentikan unduhan + server HTTP lokal. Dipanggil saat lagu
        diganti/dihentikan. Tidak raise. File setengah unduh dihapus
        (pemanggil mengunduh ulang kalau perlu)."""
        self._stopped.set()
        try:
            if self._server is not None:
                self._server.shutdown()
                self._server.server_close()
        except Exception:
            pass
        try:
            self._thread.join(timeout=2.0)
        except Exception:
            pass
        with self._cond:
            self._cond.notify_all()
        try:
            if os.path.exists(self.dest):
                os.remove(self.dest)
        except OSError:
            pass


class _GrowingFileRequestHandler(BaseHTTPRequestHandler):
    """Handler server HTTP lokal buat file yang tumbuh (pemutaran
    progresif). Hanya melayani SATU path yang terdaftar di server.
    Mendukung Range (seek mpv) + HEAD. Byte yang diminta tapi belum
    keunduh DITUNGGU (bukan EOF) sampai datanya ada / unduhan selesai
    / gagal. HTTP/1.0 (tutup tiap request) — mpv membuka koneksi baru
    per Range, sederhana dan kokoh."""

    def log_message(self, *args):
        pass  # jangan spam log bot

    def _serve_headers(self, status, total, start, end):
        self.send_response(status)
        self.send_header("Content-Type", "audio/mp4")
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range",
                             f"bytes {start}-{end}/{total}")
            self.send_header("Content-Length", str(end - start + 1))
        else:
            self.send_header("Content-Length", str(total))
        self.end_headers()

    def _stream_range(self, start, end):
        """Kirim byte start..end dari file yang tumbuh. Tunggu tiap
        blok sampai tersedia. False kalau unduhan gagal / timeout
        (pemanggil menutup koneksi — mpv lalu error dan idle
        fallback yang menangani)."""
        prog = self.server.prog
        pos = start
        while pos <= end:
            if not prog.wait_for(pos, timeout=60):
                return False
            avail = min(prog.downloaded, end + 1) - pos
            if avail <= 0:
                return False
            n = min(avail, 65536)
            try:
                with open(prog.dest, "rb") as f:
                    f.seek(pos)
                    data = f.read(n)
            except OSError:
                return False
            if not data:
                return False
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                return False
            pos += len(data)
        return True

    def _parse_range(self, total):
        """Parse header Range -> (start, end, is_range) atau None kalau
        tidak valid. Dukung 'bytes=start-' dan 'bytes=start-end' dan
        'bytes=-suffix'. Di luar total -> (None, None, True) = 416."""
        raw = (self.headers.get("Range") or "").strip()
        if not raw:
            return 0, total - 1, False
        m = re.match(r"bytes=(\d*)-(\d*)$", raw)
        if not m:
            return None
        s, e = m.group(1), m.group(2)
        if s == "" and e == "":
            return None
        if s == "":
            start = max(0, total - int(e))
            return start, total - 1, True
        start = int(s)
        end = int(e) if e != "" else total - 1
        if start >= total or end < start:
            return None, None, True
        return start, min(end, total - 1), True

    def do_GET(self):
        prog = self.server.prog
        if self.path != self.server.path:
            self.send_error(404)
            return
        if not prog.wait_for_total(timeout=60):
            self.send_error(502, "unduhan gagal")
            return
        total = prog.total
        parsed = self._parse_range(total)
        if parsed is None:
            self.send_error(416, "Range tidak didukung")
            return
        start, end, is_range = parsed
        if start is None:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{total}")
            self.end_headers()
            return
        self._serve_headers(206 if is_range else 200, total, start, end)
        self._stream_range(start, end)

    def do_HEAD(self):
        prog = self.server.prog
        if self.path != self.server.path:
            self.send_error(404)
            return
        if not prog.wait_for_total(timeout=60):
            self.send_error(502, "unduhan gagal")
            return
        total = prog.total
        self._serve_headers(200, total, 0, total - 1)


class _GrowingFileServer(ThreadingHTTPServer):
    """Server HTTP lokal (127.0.0.1, port acak) yang menyajikan satu
    file yang sedang tumbuh dari _ProgressiveDownload."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, prog):
        self.prog = prog
        self.path = "/" + os.path.basename(prog.dest)
        super().__init__(("127.0.0.1", 0), _GrowingFileRequestHandler)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}{self.path}"


def _read_visitor_data_from_cookies():
    """Baca VISITOR_INFO1_LIVE (visitor_data) dari cookies.txt saat runtime.

    visitor_data = pengenal sesi YouTube yang dipakai yt-dlp buat minta
    PO Token ke provider bgutil (token diikat ke sesi ini). Dibaca dari
    cookies.txt (BUKAN hardcode) supaya kalau cookies diganti, nilainya
    ikut baru. Return None kalau cookies.txt tidak ada / cookie tidak
    ketemu — yt-dlp lalu mengambil visitor_data sendiri dari ytcfg saat
    ekstraksi (jalur normal). Catatan: data_sync_id (pengenal sesi login)
    TIDAK ada di cookies.txt — itu adanya di ytcfg halaman YouTube dan
    diambil otomatis oleh yt-dlp saat ekstraksi; jadi tidak dibaca di
    sini dan tidak di-hardcode.
    """
    try:
        with open(_COOKIES_PATH, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                parts = line.split('\t')
                if len(parts) >= 7 and parts[5] == 'VISITOR_INFO1_LIVE':
                    return parts[6] or None
    except OSError:
        pass
    return None

# Klien player YouTube yang dipakai buat ekstraksi stream/unduhan
# (perbaikan lambat, 1 Des 2026 — Emon: "lambat saat memutar lagu").
# AKAR: Nadia memakai cookies → yt-dlp menganggap "authenticated" →
# klien bawaan = ('tv_samsung', 'web_embedded', 'web') + 'web_music'
# (URL musik) = 4 klien; _extract_player_responses mengambil player
# response dari SEMUA klien (tidak berhenti di yang pertama berhasil),
# masing-masing 1-2 permintaan HTTP (client config + player API JSON)
# + kemungkinan PO token (Deno/JS) — total ~9 permintaan berurutan
# ≈ 16 detik (terbukti dari log Railway 1 Des 23:29-23:30 WIB).
# DIPIN ke 2 klien: 'web_music' (klien asli link music.youtube.com,
# mengembalikan audio m4a itag 140) + 'web' (fallback kalau web_music
# gagal untuk suatu video). Perkiraan: ~4-5 permintaan, ~5-7 detik.
# 'tv_samsung' + 'web_embedded' dibuang — tidak memberi format audio
# yang tidak ada di 2 klien itu. Dipakai _ydl_opts (stream + warm),
# download_ydl (fallback unduh), _prefetch_ydl (prefetch).
# LAPIS 2 (2 Des 2026 — Emon: lagu MASIH ~16 detik sesudah pin):
# pin TIDAK mempercepat. Bukti log Railway d4c8a349 2 Des 05:53 WIB
# ("Orang Sebaik Aku", play_stream 22:53:28.313Z → mpv.play
# 22:53:44.097Z = 15,8 detik): webpage 2,85 dtk + config klien
# web_music 0,95 dtk + unduh player JS (base.js) 2,94 dtk + POST
# player web_music 0,48 dtk + POST player web 0,87 dtk + Deno
# (tantangan JS sig/n) 5,69 dtk + proses format 0,85 dtk. Jadi
# hambatannya BUKAN jumlah klien, melainkan rantai permintaan
# berurutan + Deno — pin tidak menyentuh ketiganya. Perbaikan di
# sini: 'player_skip': ['configs'] — lewati unduh homepage
# music.youtube.com buat ytcfg klien web_music (0,95 dtk); ytcfg
# bawaan (INNERTUBE_CONTEXT WEB_REMIX) sudah cukup, STS + visitor
# data diambil dari ytcfg halaman tonton (web). Didukung yt-dlp
# (tes resminya di youtube/_video.py: "Skip download of additional
# client configs (remix client config in this case)"). Sisa hambatan
# besar (Deno ~5,7 dtk + webpage ~2,9 dtk) TIDAK bisa dipangkas
# dari sini: Deno wajib buat tantangan sig/n klien web (tanpanya
# tidak ada URL stream), dan menggantinya dengan QuickJS butuh
# Deno dimatikan total (preferensi yt-dlp: Deno 1000 > QuickJS
# 850) sehingga tidak ada fallback kalau QuickJS gagal — butuh
# keputusan + tes live terpisah. Lihat juga _extract_stream_info
# (warm lagu #1 sesudah ranking).
# PO Token via provider bgutil (2 Des 2026 — SEMUA video gagal "Video
# unavailable", log Railway 13:21 WIB: "web_music client https formats
# require a GVS PO Token which was not provided"). YouTube minta PO Token
# (bukti permintaan dari browser asli) buat memutar video; tanpa itu
# YouTube menolak semua format video. CARA KERJA (bukan token statis):
# plugin bgutil-ytdlp-pot-provider (pip, di requirements.txt) mendaftar
# sebagai provider PO Token di yt-dlp; tiap kali yt-dlp butuh token,
# framework-nya memanggil provider itu, provider menjalankan script
# generate_once.js pakai node (server_home di bawah) dengan
# innertube_context sesi saat ini (berisi visitor_data/data_sync_id dari
# cookies + ytcfg) — token dibuat dinamis, di-cache yt-dlp berjam-jam.
# Karena itu TIDAK ADA 'po_token' statis di sini: token statis kedaluwarsa
# dalam hitungan jam dan akan mematikan provider (kalau po_token statis
# diisi, yt-dlp memakai itu dan TIDAK memanggil provider). Yang diatur
# di sini hanya LOKASI script provider + visitor_data dari cookies.
# 'player_client' dan 'player_skip' TIDAK diubah.
_YDL_PLAYER_EXTRACTOR_ARGS = {
    'youtube': {
        'player_client': ['web_music', 'web'],
        'player_skip': ['configs'],
    },
    # Lokasi kode server bgutil di image (dipasang Dockerfile ke
    # /root/bgutil-ytdlp-pot-provider/server, lalu npm ci + npx tsc).
    # Plugin membaca server_home ini buat menemukan build/generate_once.js.
    # Tanpa argumen ini plugin memakai bawaan ~/bgutil-ytdlp-pot-provider
    # /server (sama saja di image ini), tapi eksplisit lebih aman kalau
    # $HOME berubah.
    'youtubepot-bgutilscript': {
        'server_home': ['/root/bgutil-ytdlp-pot-provider/server'],
    },
}
# visitor_data (VISITOR_INFO1_LIVE) dari cookies.txt — pengenal sesi buat
# PO Token; dibaca saat runtime (bukan hardcode). Hanya ditambahkan
# kalau ketemu di cookies.
_visitor_data = _read_visitor_data_from_cookies()
if _visitor_data:
    _YDL_PLAYER_EXTRACTOR_ARGS['youtube']['visitor_data'] = [_visitor_data]

# Runtime JS buat tantangan sig/n YouTube: QuickJS ganti Deno
# (PERCOBAAN, 2 Des 2026 — Emon: "coba dulu aja, jangan langsung
# gegabah"). Bukti log Railway a56fee7a 2 Des 06:12 WIB ("Pelangi Tak
# Berwarna", play_stream 23:12:34.679Z → mpv.play 23:12:46.208Z =
# 11,5 dtk): Deno 4,4 dtk — biaya tunggal terbesar yang tersisa
# (cold start + kompilasi ulang JS --no-code-cache di CPU Railway).
# qjs (quickjs-ng 0.18.0, binary ~1,4 MB) di VM: cold start 3 mdtk
# vs Deno 38 mdtk (~13x) + solver EJS sintetis 0,032 dtk vs Deno
# 0,073 dtk (~2,2x) — angka live HARUS dibuktikan sesudah deploy.
# Hanya 'quickjs' yang diaktifkan: preferensi yt-dlp Deno 1000 >
# QuickJS 850 (jsc/_builtin/deno.py vs quickjs.py), jadi kalau Deno
# ikut diaktifkan, Deno selalu menang; satu-satunya cara QuickJS jadi
# utama adalah Deno TIDAK ada di dict ini (default yt-dlp adalah
# {'deno': {}} — YoutubeDL.py:740). TANPA FALLBACK: kalau qjs gagal
# menyelesaikan tantangan JS, tidak ada provider lain yang tersedia
# dan /p rusak total (tidak ada URL stream). Ini risiko yang disadari;
# rollback = deploy ulang dari commit 11fda29. Binary qjs dipasang
# Dockerfile ke /usr/local/bin (on PATH); yt-dlp mendeteksinya via
# `qjs --help` (nama quickjs-ng, versi 0.18.0 >= 0.12.0 minimum
# rekomendasi, utils/_jsruntime.py + jsc/_builtin/quickjs.py).
# Dipakai di _ydl_opts (stream + warm), download_ydl, _verify_ydl,
# _prefetch_ydl. TIDAK dipakai di recommend_ydl/search_ydl
# (extract_flat, tidak ada info per video, tidak ada tantangan JS).
_YDL_JS_RUNTIMES = {'quickjs': {}}

class Player(mpv.MPV):
    config_handler = ConfigHandler()
    def __init__(self, *args, **kwargs):
        super().__init__(ytdl=False, vo='null', video=False, *args, **kwargs)
        self.playback_config = self.config_handler.get_playback_config()
        self.is_playing=False
        # Volume /v (0-130, bawaan 50) disimpan sebagai angka pengguna
        # (self._user_volume) dan diterapkan sebagai gain dB di rantai
        # `af` (rumus Alpha, lihat _volume_gain_db) — BUKAN lewat
        # properti volume mpv, karena properti volume mpv itu KURVA
        # KUBIK (terbukti render mpv langsung 1 Des 2026: vol 50 =
        # -18,1 dB, vol 130 = +6,8 dB, vol 100 = 0 dB). Itulah akar
        # "masih sama" sesudah gain +6 dB lapis 1: Nadia di vol 50 =
        # -14 + 6 - 18,06 = -26,06 LUFS, sama persis dengan Alfia di
        # vol 50 (-26,04 LUFS). Properti volume mpv DIPIN 100 (unity)
        # supaya tidak ada pelemahan tersembunyi; ubah volume HANYA
        # lewat set_user_volume() (itu yang membangun ulang rantai af).
        self._user_volume = int(self.playback_config['default_volume'])
        self.volume = 100
        # Rantai pengeras suara (cara Parekoy): loudnorm memaksa semua
        # lagu ke -14 LUFS supaya kerasnya rata dan tidak ada lagu yang
        # pelan sendiri, lalu gain +10 dB menaikkan ke skala penuh
        # (maks Parekoy), lalu limiter menahan puncak di -1 dBFS
        # supaya tidak distorsi. Dipasang di mpv lewat properti 'af' —
        # berlaku untuk SEMUA pemutaran musik, baik jalur stream maupun
        # file unduhan (fallback), karena filter menempel di mpv-nya.
        # Volume /v ikut di rantai `af` (satu filter `volume` dB,
        # rumus Alpha) — jadi limiter di akhir rantai MENJAMIN puncak
        # sesudah SEMUA gain (termasuk /v 130), tidak seperti dulu
        # waktu volume mpv diterapkan sesudah rantai af.
        # Setting audio (crossfade/EQ/kecepatan, batch 2) tersimpan di
        # file — dibaca di sini supaya sesudah restart bot, setting
        # yang terakhir dipakai tetap berlaku. Rantai `af` dibangun
        # dari setting itu (lihat _build_audio_chain).
        self._crossfade_secs = self._read_crossfade()
        self._eq_preset = self._read_eq_preset()
        self._speed = self._read_speed()
        # Pasang rantai audio awal lewat _apply_audio_chain (bukan set
        # langsung) supaya baris log diagnostik [audio] tercetak juga
        # saat bot start — dari log Railway bisa diverifikasi bahwa
        # gain benar-benar aktif di mpv, bukan cuma diset.
        self._apply_audio_chain()
        # Buffer mpv (perbaikan tersendat, 1 Des 2026 — Emon: lagu
        # "tersendat-sendat untuk di awal sedikit"). cache 8 detik +
        # readahead 4 detik (dulu 2 + 1 dari fix kecepatan aaf2d16;
        # bawaan mpv cache 10). Buffer 2 detik terlalu dangkal: goyangan
        # jaringan/CPU sedikit saja di awal langsung mengurasnya dan
        # mpv tersendat. 8 detik memberi 4x ruang; mulai bunyi hampir
        # tidak bertambah (mpv bunyi begitu ada data, cache terisi di
        # latar) — dan penghematan ekstraksi (~10 detik, pin klien)
        # jauh lebih besar. Hanya memengaruhi buffering, BUKAN rantai
        # suara (loudnorm + volume di atas tidak berubah).
        self.cache_secs = 8
        self.demuxer_readahead_secs = 4
        self.current_link=None
        self._play_start_link = None  # link lagu yang mulai diputar
        # (dipakai _on_idle_active untuk membedakan "stream gagal"
        # dari "pengguna pencet N/S" — lihat _on_idle_active).
        # P1 (2 Des 2026, Emon: lagu ngulang-ulang) — penanda
        # anti-fallback palsu. _play_attempted_link = link yang mpv
        # SUDAH dicoba putar (diset sesudah self.play() kembali);
        # event idle yang datang SEBELUM play() buat link ini (sisa
        # stop() lagu sebelumnya) bukan kegagalan muat dan tidak
        # boleh fallback. _expect_idle_from_stop = flag sekali-pakai
        # dari stop_for_replace(): event idle pertama sesudah stop()
        # yang disengaja ditelan (tanpa fallback/end) — kedaluwarsa
        # 10 detik supaya tidak menelan kegagalan yang asli.
        self._play_attempted_link = None
        self._expect_idle_from_stop = False
        self._expect_idle_from_stop_at = 0.0
        # P3 (3 Des 2026): timer tunda observe idle-active (lihat
        # _schedule_idle_observe) — observe langsung sesudah mpv.play()
        # memicu event awal palsu saat file masih dimuat.
        self._idle_observe_timer = None
        self.search_results = {}
        self.current_search_index = 0
        # Daftar pencarian PER PENGGUNA: username -> {"results": [...],
        # "index": int}. Dulu satu daftar global — kalau dua orang cari
        # barengan, daftarnya tabrakan (N orang A muter daftar orang B).
        # search_results / current_search_index di atas tetap jadi antrean
        # AKTIF (yang sedang diputar); set_search_user() menyimpan +
        # memuat antrean milik orang yang memerintah, save_search_user()
        # menulis balik antrean aktif ke daftar orang itu. Daftar
        # disimpan sebagai objek list yang sama (bukan salinan) supaya
        # sisipan rekomendasi autoplay langsung terlihat di daftar
        # pemiliknya; yang perlu ditulis balik cuma indeksnya.
        self._user_search = {}
        self._active_search_user = None
        self.recent_history = {}
        # Riwayat autoplay di FILE DISK (maks 500 lagu, per server) +
        # picker berskor (cara Alpha) + gerbang Topic (cara Parekoy).
        # File riwayat: autoplay_history.txt di root proyek (data jalan,
        # TIDAK ikut ke GitHub); mode: autoplay_mode.txt (mix/artist).
        # File-file ini mulai kosong tiap deploy bersih Railway (FS
        # ephemeral) — riwayat terisi lagi sendiri dari lagu yang diputar.
        _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.autoplay_history = _DiskHistory(
            os.path.join(_root, "autoplay_history.txt"))
        # Lagu favorit di file disk (maks 100, per server). File ini
        # mulai kosong tiap deploy bersih Railway (FS ephemeral) — sama
        # seperti riwayat autoplay.
        self.favorites = _Favorites(os.path.join(_root, "favorites.txt"))
        self._picker = _ScoredPicker(
            fetcher=self._picker_fetch, history=self.autoplay_history,
            mode=self._read_autoplay_mode())
        # Mode ulang + acak (tersimpan di file, selamat dari restart —
        # pola yang sama seperti autoplay_mode.txt).
        self._repeat_mode = self._read_repeat_mode()
        self._shuffle_mode = self._read_shuffle_mode()
        self._current_track = None  # dict {id, title, channel, artist}
        self._autoplay_fails = 0    # gagal pick berturut-turut (maks 3 lalu diam)
        self._topic_cache = {}      # video_id -> True/False/None (gerbang Topic)
        self.end_callback = None
        # P2 — callback status ke TTUtilities (pola yang sama seperti
        # end_callback/watchdog_callback): Player memanggil
        # status_callback(kind) saat fallback unduh dimulai /
        # ekstraksi lambat, TTUtilities yang mengirim PM-nya ke
        # peminta musik. _status_notified = jenis PM yang sudah
        # dikirim buat lagu ini (sekali per lagu supaya tidak nyepam).
        self.status_callback = None
        self._status_notified = set()
        # Watchdog lagu macet (batch 3): thread latar mengecek time-pos
        # mpv tiap 10 detik; kalau tidak maju >30 detik padahal sedang
        # memutar, watchdog_callback dipanggil (TTUtilities yang skip +
        # PM). _current_is_radio = lagu yang sedang diputar itu radio
        # (/radio) — radio macet itu berhenti, bukan next.
        self.watchdog_callback = None
        self._current_is_radio = False
        # MODE HIBURAN TERPISAH (2 Des 2026, perintah Emon "biar gak
        # campur-campur" + "Sediakan juga ya layanan video YouTube"):
        # tiga mode punya antrean + keadaan sendiri-sendiri:
        #   - "music": antrean search_results (YouTube Music saja).
        #   - "radio": stream stasiun /radio (is_radio=True), tanpa
        #     antrean — berakhir sendiri tanpa autoplay.
        #   - "video": antrean video_results di bawah (YouTube biasa,
        #     /video) — video TIDAK masuk antrean musik dan musik
        #     TIDAK masuk antrean video.
        # _current_kind = jenis media yang sedang diputar sekarang.
        self._current_kind = "music"
        self._current_is_video = False
        self.video_results = []  # Antrean video: [{title, link, channel}]
        self.video_index = 0     # Indeks video yang sedang diputar.
        self._watchdog_last_pos = None
        self._watchdog_last_pos_time = None
        self._watchdog_fired = False
        self._watchdog_consecutive_skips = 0
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop, daemon=True)
        self._watchdog_thread.start()
        self.set_output_device()
        # Opsi yt-dlp buat ekstrak URL stream (dipakai self.ydl dan
        # _warm_ydl — dua instance supaya thread warm tidak berebut
        # satu instance dengan play_stream).
        _ydl_opts = {
            # Utamakan format file langsung (http/https, mis. m4a itag 140)
            # supaya mpv menerima URL-nya; HLS (m3u8) jadi pilihan terakhir
            # karena mpv pernah menolak URL manifest YouTube.
            'format': 'bestaudio[ext=m4a][protocol^=http]/bestaudio[protocol^=http]/bestaudio/best',
            'noplaylist': True,
            'extract-audio': True,
            'audio-format': 'm4a',
            'extractor_args': _YDL_PLAYER_EXTRACTOR_ARGS,
            'js_runtimes': _YDL_JS_RUNTIMES,
            **_YDL_COOKIES,
        }
        # Tanpa login OAuth2: plugin yt-dlp-youtube-oauth2 (username "oauth2")
        # memulai alur device-code interaktif dan macet menunggu kode, jadi
        # lagu tidak pernah diputar. Ekstraksi memakai cookies (kalau ada)
        # supaya YouTube tidak memblokir dengan bot-check.
        self.ydl = yt_dlp.YoutubeDL(_ydl_opts)
        # Ekstraktor warm (batch 3): cuma dipakai thread warm_stream_info
        # (ekstrak lagu pertama di latar selagi pencarian berjalan).
        self._warm_ydl = yt_dlp.YoutubeDL(_ydl_opts)
        # Downloader untuk fallback: kalau mpv menolak memutar URL stream
        # langsung (pernah terjadi: "Invalid value for mpv parameter" untuk
        # URL YouTube), unduh dulu audionya ke file lokal lalu putar file
        # itu — cara yang dipakai MediaStreamer dan terbukti jalan.
        self.download_ydl = yt_dlp.YoutubeDL({
            'format': 'bestaudio[ext=m4a]/bestaudio/best',
            'noplaylist': True,
            'quiet': True,
            'outtmpl': '/tmp/ttutils-audio-%(id)s.%(ext)s',
            'extractor_args': _YDL_PLAYER_EXTRACTOR_ARGS,
            'js_runtimes': _YDL_JS_RUNTIMES,
            **_YDL_COOKIES,
        })
        # Ekstraktor rekomendasi (Mix YouTube): tanpa noplaylist supaya
        # playlist Mix bisa diambil utuh, extract_flat supaya cepat (cuma
        # daftar entri, tanpa info per video). socket_timeout 15 detik
        # supaya satu panggilan YouTube yang macet tidak menggantung
        # picker autoplay.
        self.recommend_ydl = yt_dlp.YoutubeDL({
            'quiet': True,
            'extract_flat': True,
            'skip_download': True,
            'socket_timeout': 15,
            **_YDL_COOKIES,
        })
        # Ekstraktor verifikasi gerbang Topic: info LENGKAP satu video
        # (uploader/channel + kategori) — dipakai buat mengecek apakah
        # calon lagu dari Mix/pencarian itu beneran lagu (channel
        # '- Topic' atau kategori 'Music'), bukan video berita/polisi.
        self._verify_ydl = yt_dlp.YoutubeDL({
            'quiet': True,
            'noplaylist': True,
            'skip_download': True,
            'socket_timeout': 15,
            # PO Token (2 Des 2026): verifikasi gerbang Topic juga ekstrak
            # info video lengkap — kalau YouTube minta PO Token di sini,
            # provider bgutil harus tersedia (sama seperti jalur putar).
            'extractor_args': _YDL_PLAYER_EXTRACTOR_ARGS,
            'js_runtimes': _YDL_JS_RUNTIMES,
            **_YDL_COOKIES,
        })
        self._downloaded_file = None
        # Pemutaran progresif (3 Des 2026): unduhan + server HTTP
        # lokal lagu yang sedang diputar; None kalau lagu ini diputar
        # dari file prefetch / unduhan penuh / stream langsung.
        self._progressive = None
        # Perbaikan kecepatan: cache URL stream (fix 3) + prefetch lagu
        # berikutnya (fix 2). _stream_url_cache: video_id -> {"info":
        # {...}, "expires": ts} (URL berlaku 6 jam). _prefetched:
        # video_id -> {"file", "title", "link", "id"} (file lokal siap
        # putar). _prefetch_ydl: downloader sendiri buat thread prefetch
        # (instance yt-dlp dipakai satu thread saja supaya aman).
        self._stream_url_cache = {}
        self._prefetched = {}
        self._prefetch_lock = threading.Lock()
        self._prefetch_busy = False
        # Dedup ekstrak antar-thread (batch 3): video_id -> Event yang
        # ditandai selesai saat ekstraknya beres. Kalau dua thread mau
        # ekstrak video yang sama (warm + play_stream), yang kedua
        # menunggu hasil yang pertama, bukan ekstrak dua kali.
        self._extract_lock = threading.Lock()
        self._extract_in_flight = {}
        self._prefetch_ydl = yt_dlp.YoutubeDL({
            'format': 'bestaudio[ext=m4a]/bestaudio/best',
            'noplaylist': True,
            'quiet': True,
            'outtmpl': _PREFETCH_CACHE_DIR + '/%(id)s.%(ext)s',
            'extractor_args': _YDL_PLAYER_EXTRACTOR_ARGS,
            'js_runtimes': _YDL_JS_RUNTIMES,
            **_YDL_COOKIES,
        })
        # Lightweight client used only for searching (flat extraction: no
        # per-video info fetch). Dipakai Tier 2 pencarian musik (URL
        # music.youtube.com), pencarian video biasa (ytsearch, mode
        # video), dan pencarian SoundCloud (scsearch) — BUKAN lagi
        # buat pencarian lagu utama (itu ytmusicapi, Tier 1).
        self.search_ydl = yt_dlp.YoutubeDL({
            'quiet': True,
            'noplaylist': True,
            'extract_flat': True,
            'skip_download': True,
            'socket_timeout': 15,
            **_YDL_COOKIES,
        })

    def _apply_audio_chain(self, duration=None):
        """Bangun ulang rantai `af` dari setting sekarang (loudnorm +
        EQ + atempo + afade + gain + limiter) dan pasang ke mpv.
        Dipanggil saat setting berubah dan sebelum tiap lagu diputar
        (supaya fade-out memakai durasi lagu itu). Kalau duration tidak
        dikasih, pakai durasi lagu yang sedang diputar
        (self._current_info) kalau ada.
        Diagnostik (1 Des 2026, Emon: suara "masih sama" sesudah gain
        +6 dB): sesudah memasang `af`, baca balik `af` + `volume` dari
        mpv dan cetak ke log — supaya dari log Railway bisa dibuktikan
        bahwa gain benar-benar AKTIF di mpv (bukan cuma diset tapi
        ditolak/dibuang diam-diam). Kalau mpv menolak rantai, yang
        terbaca akan beda dari yang dipasang. Baca-balik dibungkus
        try/except supaya tidak pernah mengganggu pemutaran.
        Akar lapis 2 (kubik mpv): log juga mencetak volume /v + gain
        dB-nya, supaya dari log kelihatan angka /v berapa dan gain
        berapa yang dipakai (properti volume mpv harus selalu 100)."""
        if duration is None:
            try:
                duration = (getattr(self, "_current_info", None) or {}).get("duration")
            except Exception:
                duration = None
        _user_vol = getattr(self, "_user_volume", 50)
        chain = _build_audio_chain(
            getattr(self, "_eq_preset", "flat"),
            getattr(self, "_speed", 1.0),
            getattr(self, "_crossfade_secs", 0),
            duration,
            volume=_user_vol)
        self.af = chain
        try:
            _af_terbaca = self.af
            _vol_terbaca = self.volume
        except Exception:
            _af_terbaca = "?"
            _vol_terbaca = "?"
        _gain_db = _volume_gain_db(_user_vol)
        _gain_txt = "hening" if _gain_db is None else f"{_gain_db:+.2f} dB"
        print(f"[audio] af aktif: {chain} | volume /v: {_user_vol} (gain {_gain_txt}) | volume mpv: {_vol_terbaca} | af terbaca: {_af_terbaca}")

    def set_user_volume(self, volume):
        """Set volume /v (0-130, skala perintah Emon; bawaan 50).

        Dijepit ke [0, max_volume] lalu diterapkan sebagai gain dB di
        rantai `af` (rumus Alpha) lewat _apply_audio_chain; properti
        volume mpv tetap dipin 100 (unity) karena kurvanya kubik.
        Mengembalikan volume akhir (angka /v). Nilai bukan angka =
        tidak berubah (kembalikan volume sekarang)."""
        try:
            volume = int(volume)
        except (TypeError, ValueError):
            return getattr(self, "_user_volume", 50)
        try:
            _max = int(self.playback_config.get("max_volume", 130))
        except (TypeError, ValueError):
            _max = 130
        volume = max(0, min(volume, _max))
        self._user_volume = volume
        self.volume = 100
        self._apply_audio_chain()
        return volume

    def get_user_volume(self):
        """Volume /v sekarang (0-130, angka perintah Emon)."""
        return getattr(self, "_user_volume", 50)

    def _read_autoplay_mode(self):
        """Baca mode autoplay tersimpan (mix/artist). Bawaan mix."""
        try:
            _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            with open(os.path.join(_root, "autoplay_mode.txt"),
                      "r", encoding="utf-8") as f:
                mode = f.read().strip().lower()
            if mode in ("mix", "artist"):
                return mode
        except OSError:
            pass
        return "mix"

    @property
    def autoplay_mode(self):
        """Mode picker saat ini: 'mix' (artis beda, gaya sama) atau
        'artist' (kebanyakan artis sama)."""
        return self._picker.mode

    def set_autoplay_mode(self, mode):
        """Ganti mode picker + simpan ke file (selamat dari restart)."""
        mode = (mode or "").strip().lower()
        if mode not in ("mix", "artist"):
            return False
        self._picker.mode = mode
        try:
            _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            with open(os.path.join(_root, "autoplay_mode.txt"),
                      "w", encoding="utf-8") as f:
                f.write(mode + "\n")
        except OSError as e:
            print(f"[autoplay] mode gagal disimpan ({e})")
        return True

    # -- mode ulang + acak (tersimpan di file, pola autoplay_mode) --------
    def _mode_path(self, filename):
        """Jalur file mode di root proyek (dipisah supaya tes bisa
        mengarahkan ke folder sementara)."""
        _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(_root, filename)

    def _read_repeat_mode(self):
        """Baca mode ulang tersimpan: 'off'/'one'/'all'. Bawaan off."""
        try:
            with open(self._mode_path("repeat_mode.txt"),
                      "r", encoding="utf-8") as f:
                mode = f.read().strip().lower()
            if mode in ("off", "one", "all"):
                return mode
        except (OSError, AttributeError):
            pass
        return "off"

    def _read_shuffle_mode(self):
        """Baca mode acak tersimpan: 'off'/'on'. Bawaan off."""
        try:
            with open(self._mode_path("shuffle_mode.txt"),
                      "r", encoding="utf-8") as f:
                mode = f.read().strip().lower()
            if mode in ("off", "on"):
                return mode
        except (OSError, AttributeError):
            pass
        return "off"

    @property
    def repeat_mode(self):
        """Mode ulang saat ini: 'off' (mati), 'one' (ulang lagu ini
        terus), 'all' (ulang antrean dari awal kalau habis)."""
        return getattr(self, "_repeat_mode", "off")

    def set_repeat_mode(self, mode):
        """Ganti mode ulang + simpan ke file. Kembalikan False kalau
        modenya tidak dikenal."""
        mode = (mode or "").strip().lower()
        if mode not in ("off", "one", "all"):
            return False
        self._repeat_mode = mode
        try:
            with open(self._mode_path("repeat_mode.txt"),
                      "w", encoding="utf-8") as f:
                f.write(mode + "\n")
        except OSError as e:
            print(f"[ulang] mode gagal disimpan ({e})")
        return True

    def cycle_repeat_mode(self):
        """Siklus mode ulang: off -> one -> all -> off. Kembalikan
        mode barunya."""
        nxt = {"off": "one", "one": "all", "all": "off"}.get(
            self.repeat_mode, "off")
        self.set_repeat_mode(nxt)
        return nxt

    @property
    def shuffle_mode(self):
        """Mode acak saat ini: 'off' (urutan normal) atau 'on'
        (lagu berikutnya dipilih acak dari antrean)."""
        return getattr(self, "_shuffle_mode", "off")

    def set_shuffle_mode(self, mode):
        """Ganti mode acak + simpan ke file. Kembalikan False kalau
        modenya tidak dikenal."""
        mode = (mode or "").strip().lower()
        if mode not in ("off", "on"):
            return False
        self._shuffle_mode = mode
        try:
            with open(self._mode_path("shuffle_mode.txt"),
                      "w", encoding="utf-8") as f:
                f.write(mode + "\n")
        except OSError as e:
            print(f"[acak] mode gagal disimpan ({e})")
        return True

    def toggle_shuffle_mode(self):
        """Balik mode acak (off <-> on). Kembalikan mode barunya."""
        nxt = "on" if self.shuffle_mode == "off" else "off"
        self.set_shuffle_mode(nxt)
        return nxt

    @staticmethod
    def next_index_random(total, current):
        """Pilih indeks acak dari antrean (0..total-1) yang BUKAN
        indeks sekarang. Kalau antrean cuma 1 lagu, kembalikan lagu
        itu. Dipakai mode acak buat lagu berikutnya."""
        if total <= 1:
            return 0
        choices = [i for i in range(total) if i != current]
        return random.choice(choices)

    # -- crossfade / EQ / kecepatan (batch 2) ---------------------------
    def _read_crossfade(self):
        """Baca crossfade tersimpan (detik 0-10). Bawaan 0 (mati)."""
        try:
            with open(self._mode_path("crossfade.txt"),
                      "r", encoding="utf-8") as f:
                secs = int(f.read().strip())
            if 0 <= secs <= _CROSSFADE_MAX:
                return secs
        except (OSError, AttributeError, ValueError):
            pass
        return 0

    @property
    def crossfade_secs(self):
        """Crossfade saat ini (detik 0-10; 0 = mati)."""
        return getattr(self, "_crossfade_secs", 0)

    def set_crossfade(self, secs):
        """Ganti crossfade + simpan ke file + terapkan ke rantai `af`.
        Kembalikan False kalau di luar 0-10."""
        try:
            secs = int(secs)
        except (TypeError, ValueError):
            return False
        if secs < 0 or secs > _CROSSFADE_MAX:
            return False
        self._crossfade_secs = secs
        try:
            with open(self._mode_path("crossfade.txt"),
                      "w", encoding="utf-8") as f:
                f.write(str(secs) + "\n")
        except OSError as e:
            print(f"[crossfade] setting gagal disimpan ({e})")
        self._apply_audio_chain()
        return True

    def _read_eq_preset(self):
        """Baca preset EQ tersimpan. Bawaan flat."""
        try:
            with open(self._mode_path("eq_preset.txt"),
                      "r", encoding="utf-8") as f:
                preset = f.read().strip().lower()
            if preset in _EQ_PRESETS:
                return preset
        except (OSError, AttributeError):
            pass
        return "flat"

    @property
    def eq_preset(self):
        """Preset EQ saat ini."""
        return getattr(self, "_eq_preset", "flat")

    def set_eq_preset(self, preset):
        """Ganti preset EQ + simpan ke file + terapkan ke rantai `af`.
        Kembalikan False kalau preset tidak dikenal."""
        preset = (preset or "").strip().lower()
        if preset not in _EQ_PRESETS:
            return False
        self._eq_preset = preset
        try:
            with open(self._mode_path("eq_preset.txt"),
                      "w", encoding="utf-8") as f:
                f.write(preset + "\n")
        except OSError as e:
            print(f"[eq] preset gagal disimpan ({e})")
        self._apply_audio_chain()
        return True

    def _read_speed(self):
        """Baca kecepatan putar tersimpan (0.5-2.0). Bawaan 1.0."""
        try:
            with open(self._mode_path("speed.txt"),
                      "r", encoding="utf-8") as f:
                speed = float(f.read().strip())
            if _SPEED_MIN <= speed <= _SPEED_MAX:
                return speed
        except (OSError, AttributeError, ValueError):
            pass
        return 1.0

    @property
    def speed(self):
        """Kecepatan putar saat ini (1.0 = normal)."""
        return getattr(self, "_speed", 1.0)

    def set_speed(self, value):
        """Ganti kecepatan putar + simpan ke file + terapkan ke rantai
        `af`. Kembalikan False kalau di luar 0.5-2.0."""
        try:
            value = float(value)
        except (TypeError, ValueError):
            return False
        if value < _SPEED_MIN or value > _SPEED_MAX:
            return False
        self._speed = value
        try:
            with open(self._mode_path("speed.txt"),
                      "w", encoding="utf-8") as f:
                f.write(str(value) + "\n")
        except OSError as e:
            print(f"[cepat] kecepatan gagal disimpan ({e})")
        self._apply_audio_chain()
        return True

    # -- daftar pencarian per pengguna --------------------------------------
    def set_search_user(self, username):
        """Jadikan daftar pencarian milik `username` sebagai antrean
        aktif. Antrean aktif yang lama disimpan dulu ke daftar
        pemiliknya (supaya indeksnya tidak hilang). Kalau pengguna
        belum pernah cari, antrean aktif jadi kosong. Username None
        atau "" = tidak ada pemilik (antrean aktif dikosongkan)."""
        username = (username or "").strip() or None
        if username == getattr(self, "_active_search_user", None):
            return
        old = getattr(self, "_active_search_user", None)
        if old is not None:
            self.save_search_user()
        if username is None:
            self._active_search_user = None
            self.search_results = {}
            self.current_search_index = 0
            return
        entry = self._user_search.get(username)
        if entry:
            self.search_results = entry.get("results") or {}
            try:
                self.current_search_index = int(entry.get("index", 0))
            except (TypeError, ValueError):
                self.current_search_index = 0
        else:
            self.search_results = {}
            self.current_search_index = 0
        self._active_search_user = username

    def save_search_user(self):
        """Tulis balik antrean aktif (daftar + indeks) ke daftar milik
        pemilik aktif. Dipanggil sesudah antrean diganti atau indeks
        berubah (cari, N/B, autoplay maju)."""
        active = getattr(self, "_active_search_user", None)
        if active is None:
            return
        results = self.search_results
        if not isinstance(results, list):
            results = []
        try:
            index = int(self.current_search_index)
        except (TypeError, ValueError):
            index = 0
        self._user_search[active] = {"results": results, "index": index}

    def clear_search_user(self, username=None):
        """Hapus daftar pencarian milik `username` (bawaan: pemilik
        aktif) dan kosongkan antrean aktif kalau itu daftarnya.
        Dipakai perintah stop (S): musik berhenti buat semua orang,
        tapi daftar pengguna lain tetap tersimpan."""
        username = (username or "").strip() or getattr(
            self, "_active_search_user", None)
        if not username:
            self.search_results = {}
            self.current_search_index = 0
            return
        self._user_search.pop(username, None)
        if username == getattr(self, "_active_search_user", None):
            self.search_results = {}
            self.current_search_index = 0

    def user_has_search(self, username):
        """True kalau pengguna ini punya daftar pencarian yang tidak kosong."""
        if not username:
            return False
        entry = self._user_search.get((username or "").strip())
        return bool(entry and isinstance(entry.get("results"), list)
                    and entry["results"])

    # -- playlist + favorit ---------------------------------------------------
    def extract_playlist(self, link, max_items=_PLAYLIST_MAX):
        """Ambil daftar lagu dari tautan playlist YouTube (flat, cepat
        — cuma daftar entri, tanpa info per video). Kembalikan
        (judul_playlist, entries, terpotong): entries = list
        {"title","link","channel"} yang sudah disaring (filter judul +
        dedup lagu sama, sama seperti hasil pencarian) dan dipotong
        max_items; terpotong = True kalau playlist aslinya lebih dari
        max_items lagu valid. (None, [], False) kalau tautan bukan
        playlist / kosong / gagal."""
        try:
            info = self.recommend_ydl.extract_info(link, download=False)
        except Exception as e:
            print(f"[playlist] ekstrak gagal ({e})")
            return (None, [], False)
        if not info or not info.get("entries"):
            return (None, [], False)
        pl_title = (info.get("title") or "").strip()
        entries = []
        seen_titles = []
        valid_total = 0
        for entry in (info.get("entries") or []):
            if not entry:
                continue
            if entry.get("_type") in ("channel", "playlist"):
                continue
            video_id = entry.get("id", "")
            if not video_id:
                continue
            title = (entry.get("title") or "").strip()
            if not title:
                continue
            channel = entry.get("channel") or entry.get("uploader") or ""
            if not _looks_like_song(title, entry.get("duration")):
                continue
            # Dedup dengan judul tanpa nama channel (lagu beda dari
            # artis yang sama tidak boleh runtuh jadi satu).
            dedup_title = _strip_channel_from_title(title, channel)
            if any(_same_song(dedup_title, prev) for prev in seen_titles):
                continue
            seen_titles.append(dedup_title)
            valid_total += 1
            if len(entries) < max_items:
                entries.append({
                    "title": title,
                    "link": f"https://www.youtube.com/watch?v={video_id}",
                    "channel": channel,
                })
        return (pl_title, entries, valid_total > max_items)

    def favorites_as_entries(self):
        """Daftar favorit sebagai entri antrean ({"title","link",
        "channel"}) — dipakai buat memutar favorit lewat N/B."""
        entries = []
        for vid, channel, title in self.favorites.list_all():
            if not vid:
                continue
            entries.append({
                "title": title or "",
                "link": f"https://www.youtube.com/watch?v={vid}",
                "channel": channel or "",
            })
        return entries

    def search_youtube(self, query, callback=None):
        """Cari lagu di YouTube MUSIC di thread latar (MODE MUSIK:
        HANYA YouTube Musik — Tier 1 ytmusicapi + Tier 2 yt-dlp URL
        music.youtube.com; TIDAK pakai ytsearch biasa)."""
        def search_thread():
            results = []
            # Judul dedup (tanpa nama channel) yang sudah masuk results,
            # PARALEL dengan results (indeks sama) — dipakai buat cari
            # entri yang sama saat dedup mau mengganti versinya dengan
            # versi yang artisnya lebih cocok dengan query.
            seen_titles = []
            # Kata-kata query buat perbandingan artis di dedup.
            q_words = _query_words(query)
            # Sudah warm lagu pertama? (batch 3: ekstrak URL stream lagu
            # pertama di latar selagi sisa pencarian berjalan.)
            warmed = False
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
                # bikin Emon bingung). MODE MUSIK: ytsearch biasa TIDAK
                # dipakai sama sekali (lihat Tier 3 di bawah yang
                # dihapus) — pencarian cuma YTM.
                # CARA: buka URL pencarian music.youtube.com langsung —
                # awalan ytmsearch TIDAK ADA di yt-dlp (tidak ada
                # extractor YoutubeMusicSearchIE; yang ada cuma
                # YoutubeMusicSearchURLIE untuk URL music.youtube.com).
                # Kalau Tier 1 (ytmusicapi) kosong/gagal, jatuh ke
                # Tier 2 (yt-dlp URL YTM) di bawah — BUKAN ytsearch.
                def _tambah_hasil(entries):
                    # Masukkan entri pencarian ke results (lewati channel
                    # & playlist, buang duplikat lagu yang sama).
                    for entry in (entries or []):
                        if not entry:
                            continue
                        # Lewati channel & playlist: hanya video yang bisa diputar.
                        # Pencarian kadang mengembalikan channel sebagai hasil pertama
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
                        channel = (entry.get("channel") or entry.get("uploader") or "")
                        if link:
                            # Saring video bukan-musik (cara Alpha Music
                            # Bot: _songlike) — tolak judul berita /
                            # tutorial / vlog / podcast / trailer /
                            # reaction / film panjang, dan durasi di luar
                            # 45-900 detik. Video berita "Mengenang
                            # Perjalanan Karier ... Poppy Mercury ||
                            # Mega Musik Dalam Berita" tertolak di sini.
                            if filter_titles and not _looks_like_song(title, entry.get("duration")):
                                rejected.append({"title": title, "link": link, "channel": channel})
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
                            # Dedup dengan judul tanpa nama channel (lagu
                            # beda dari artis yang sama tidak boleh runtuh
                            # jadi satu — "Begadang - Rhoma Irama" vs
                            # "Cinta - Rhoma Irama" itu dua lagu, bukan
                            # satu).
                            dedup_title = _strip_channel_from_title(title, channel)
                            if key:
                                match_idx = None
                                for i, prev in enumerate(seen_titles):
                                    if _same_song(dedup_title, prev):
                                        match_idx = i
                                        break
                                if match_idx is not None:
                                    # Lagu yang sama sudah ada — tapi versi
                                    # yang bertahan harus yang artisnya
                                    # paling cocok dengan query. Tanpa ini,
                                    # yang bertahan cuma yang pertama dari
                                    # YouTube, dan ranking tidak pernah
                                    # melihat versi artis yang diminta
                                    # (mis. Clarissa Caca) karena sudah
                                    # dibuang dedup sebelum ranking.
                                    kept = results[match_idx]
                                    if _artist_match_count(q_words, title, channel) > \
                                            _artist_match_count(
                                                q_words, kept.get("title", ""),
                                                kept.get("channel", "")):
                                        results[match_idx] = {
                                            "title": title, "link": link,
                                            "channel": channel}
                                        seen_titles[match_idx] = dedup_title
                                    continue
                            seen_titles.append(dedup_title)
                            results.append({"title": title, "link": link, "channel": channel})
                # TIER 1 — lagu beneran dari YouTube Music (cara Parekoy
                # Topic-only + MediaStreamer "songs shelf"): ytmusicapi
                # search filter="songs" HANYA mengembalikan lagu (bukan
                # video berita/drama/polisi), jadi video bukan-musik
                # tidak bisa masuk secara struktur, bukan karena
                # disaring kata judulnya. Kalau gagal / kosong, jatuh
                # ke yt-dlp di bawah (cara lama).
                try:
                    from ytmusicapi import YTMusic
                    _ytm = YTMusic()
                    _songs = _ytm.search(query, filter="songs", limit=20)
                    _entries = []
                    for _s in (_songs or []):
                        if not isinstance(_s, dict):
                            continue
                        _vid = _s.get("videoId") or ""
                        _t = (_s.get("title") or "").strip()
                        if not _vid or not _t:
                            continue
                        _artists = _s.get("artists") or []
                        _aname = ""
                        if _artists and isinstance(_artists[0], dict):
                            _aname = (_artists[0].get("name") or "").strip()
                        # Judul = judul lagu SAJA (tanpa "Artis - " di
                        # depan): kalau judulnya "Putri Gisella - ...",
                        # dedup _same_song menganggap semua lagu Putri
                        # Gisella itu lagu yang sama (berbagi frasa
                        # "putri gisella") lalu membuangnya. Artis
                        # disimpan di "channel" — ranking tetap menghitung
                        # kata artis dari sana.
                        _entries.append({
                            "id": _vid, "title": _t, "channel": _aname,
                            "duration": _s.get("duration_seconds"),
                            "webpage_url": f"https://music.youtube.com/watch?v={_vid}",
                        })
                    if _entries:
                        print(f"[search] ytmusicapi songs: {len(_entries)} lagu")
                        _tambah_hasil(_entries)
                        # Warm lagu pertama (batch 3): ekstrak URL-nya
                        # di latar selagi Tier 2/3 + ranking berjalan.
                        if not warmed and results:
                            warmed = self.warm_stream_info(results[0]["link"])
                except Exception as _ytm_err:
                    print(f"[search] ytmusicapi songs gagal ({_ytm_err}); lanjut yt-dlp")
                # TIER 2 — yt-dlp YouTube Music (cara lama), cuma kalau
                # Tier 1 kurang dari 5 hasil sesudah saring/dedup.
                # Ambang 5 (bukan 10): Tier 1 yang memberi 5+ lagu
                # sudah cukup buat /p + N; Tier 2/3 cuma buang ~5 detik
                # mengekstrak ulang lagu yang sama (dedup membuangnya).
                info = None
                if len(results) < 5:
                    try:
                        from urllib.parse import quote_plus
                        ytm_url = f"https://music.youtube.com/search?q={quote_plus(query)}"
                        info = self.search_ydl.extract_info(ytm_url, download=False)
                    except Exception as ytm_err:
                        print(f"[search] YouTube Music gagal ({ytm_err}); fallback ke yt-dlp YTM")
                        info = None
                    if info and info.get("entries"):
                        _tambah_hasil(info.get("entries"))
                        if not warmed and results:
                            warmed = self.warm_stream_info(results[0]["link"])
                # MODE MUSIK (2 Des 2026, perintah Emon "biar gak
                # campur-campur" — cara MediaStreamer: sumber khusus
                # musik): TIDAK ADA lagi Tier 3 ytsearch biasa di
                # sini. Dulu kalau hasil YTM kurang dari 5, daftar
                # dilengkapi ytsearch20 — tapi ytsearch biasa itu
                # campur (video berita/podcast/vlog bisa masuk daftar
                # dan ikut diputar). Sekarang pencarian HANYA Tier 1
                # (ytmusicapi songs) + Tier 2 (yt-dlp URL
                # music.youtube.com) — keduanya khusus musik, jadi
                # video bukan-musik tidak bisa masuk secara struktur.
                # Kalau hasilnya sedikit, yang diputar tetap lagu
                # terbaik hasil ranking, bukan video campur.
            except Exception as e:
                print(f"Error searching YouTube: {e}")
            # Kalau SEMUA hasil ditolak filter lagu, pakai hasil yang
            # ditolak itu (cara Alpha: kalau tidak ada yang kelihatan
            # seperti lagu, pakai hasil pertama) — supaya pengguna tetap
            # dapat sesuatu, bukan "tidak ditemukan".
            if not results and rejected:
                print(f"[search] semua {len(rejected)} hasil ditolak filter lagu; pakai hasil apa adanya")
                results = rejected[:10]
            # Urutkan berdasarkan kecocokan dengan kata pencarian
            # (perangkingan): yang paling cocok jadi nomor satu dan
            # langsung dimainkan /p — dulu urutan YouTube Music dipakai
            # apa adanya, sampai lagu yang salah ("Ayah Aku Rindu (Live
            # Ngamen)") menang atas lagu yang dicari ("Hari Ini Engkau
            # Disana" Putri Gisella) cuma karena urutannya di depan.
            if results:
                results = _rank_search_results(query, results)
            # Warm lagu #1 SETELAH ranking (perbaikan lambat, 2 Des
            # 2026): warm di Tier 1/2/3 menargetkan results[0]
            # SEBELUM ranking — lagu itu bisa beda dari #1 sesudah
            # ranking (mis. Clarissa Caca: #1 sebelum ranking bukan
            # versi Clarissa, sesudah ranking baru benar), jadi
            # warm-nya sia-sia dan play_stream ekstrak ulang dari
            # nol. Di sini results[0] sudah yang TERBAIK (sesudah
            # ranking), jadi warm menargetkan lagu yang benar-benar
            # akan diputar. Kalau lagunya sama dengan yang sudah
            # di-warm, warm_stream_info mengembalikan False (sudah
            # jalan / sudah di-cache) — tidak ada ekstrak ganda.
            # Kalau beda, warm yang baru ini yang dipakai play_stream
            # lewat dedup _extract_with_dedup (satu ekstrak saja).
            if results:
                self.warm_stream_info(results[0]["link"])
            if callback:
                callback(results)

        threading.Thread(target=search_thread).start()  # Run search in a new thread

    def search_videos(self, query, callback=None):
        """Cari VIDEO YouTube biasa (mode video, /video) di thread
        latar via yt-dlp ytsearch. BEDA dengan search_youtube:
        TIDAK ada filter lagu (_looks_like_song) dan TIDAK ada
        dedup judul lagu — video boleh apa saja (ceramah, podcast,
        vlog, berita, obrolan), dan dua video beda boleh punya judul
        yang sama; dedup cuma berdasarkan video_id yang sama persis.
        Hasilnya entri {"title","link","channel"} seperti
        search_youtube, lalu callback(results). Antrean video
        (video_results) TERPISAH dari antrean musik (search_results)
        — video tidak pernah masuk rekomendasi/antrean musik."""
        def search_thread():
            results = []
            seen_ids = set()
            try:
                info = self.search_ydl.extract_info(
                    f"ytsearch20:{query}", download=False)
                for entry in (info or {}).get("entries") or []:
                    if not entry:
                        continue
                    if entry.get("_type") in ("channel", "playlist"):
                        continue
                    video_id = entry.get("id", "")
                    if not video_id or video_id in seen_ids:
                        continue
                    link = (entry.get("webpage_url") or entry.get("url") or
                            (f"https://www.youtube.com/watch?v={video_id}"))
                    if not link or "watch?v=" not in link:
                        continue
                    title = (entry.get("title") or "").strip()
                    if not title:
                        continue
                    seen_ids.add(video_id)
                    results.append({
                        "title": title, "link": link,
                        "channel": (entry.get("channel")
                                    or entry.get("uploader") or ""),
                    })
            except Exception as e:
                print(f"[video] pencarian gagal ({e})")
            if callback:
                callback(results)

        threading.Thread(target=search_thread, daemon=True).start()

    def search_soundcloud(self, query, callback=None, limit=10):
        """Cari di SoundCloud (scsearch) di thread latar. Hasilnya entri
        {"title","link","channel"} seperti search_youtube (disaring
        judul + dedup lagu sama + ranking), lalu callback(results).
        Dipakai /p sc:<kata>. Tanpa Tier 1 YouTube Music — SoundCloud
        tidak punya itu; scsearch yt-dlp sudah cukup."""
        def search_thread():
            results = []
            seen_titles = []
            try:
                info = self.search_ydl.extract_info(
                    f"scsearch{limit}:{query}", download=False)
            except Exception as e:
                print(f"[search] SoundCloud gagal ({e})")
                info = None
            for entry in ((info or {}).get("entries") or []):
                if not entry:
                    continue
                title = (entry.get("title") or "").strip()
                link = (entry.get("webpage_url") or entry.get("url") or "").strip()
                channel = (entry.get("uploader") or entry.get("channel") or "")
                if not title or not link:
                    continue
                if not _looks_like_song(title, entry.get("duration")):
                    continue
                # Dedup dengan judul tanpa nama channel (sama seperti
                # jalur pencarian YouTube).
                dedup_title = _strip_channel_from_title(title, channel)
                if any(_same_song(dedup_title, prev) for prev in seen_titles):
                    continue
                seen_titles.append(dedup_title)
                results.append({"title": title, "link": link,
                                "channel": channel})
            if results:
                results = _rank_search_results(query, results)
            if callback:
                callback(results)

        threading.Thread(target=search_thread, daemon=True).start()

    # -- autoplay gabungan: picker berskor (Alpha) + gerbang Topic (Parekoy) --
    def fetch_recommendations(self, video_id, callback=None):
        """Ambil SATU lagu berikutnya buat autoplay (picker berskor).
        Jalan di thread latar; hasilnya dikirim ke callback sebagai
        list 1 lagu {"title": ..., "link": ...} (atau list kosong kalau
        gagal). Cara kerja: picker berskor (seed = lagu terakhir yang
        dipilih user; kandidat dari radio YTM + Mix seed RDAMVM + cari
        artis/tetangga/judul di YTM; skor >= 25 menang) lalu gerbang
        Topic (calon dari jalur YouTube Musik harus trek resmi;
        calon Mix/pencarian dicek jenis videonya). MODE MUSIK: semua
        sumber kandidat hanya YouTube Musik — TIDAK pakai ytsearch /
        Mix biasa (campur). Kalau picker tidak menemukan apa pun,
        tangga fallback: Mix RDAMVM -> cari judul seed di YTM. Kalau
        gagal 3x berturut-turut, autoplay diam sampai ada permintaan
        baru (cara Parekoy: 'failed 3 times in a row; waiting for the
        next request')."""
        def fetch_thread():
            results = []
            try:
                if self._autoplay_fails >= 3:
                    print("[autoplay] sudah gagal 3x berturut-turut; "
                          "menunggu permintaan baru (lupakan/minta lagu)")
                else:
                    pick = self._run_scored_pick(video_id)
                    if pick:
                        self._autoplay_fails = 0
                        print(f"[autoplay] picked \"{pick['title']}\" "
                              f"(score {pick['score']:.0f}, {pick['why']})")
                        results = [{"title": pick["title"],
                                    "link": pick["link"]}]
                    else:
                        self._autoplay_fails += 1
                        print(f"[autoplay] pick gagal "
                              f"({self._autoplay_fails}/3)")
            except Exception as e:
                print(f"[autoplay] fetch_recommendations gagal ({e})")
                self._autoplay_fails += 1
            if callback:
                callback(results)

        threading.Thread(target=fetch_thread, daemon=True).start()

    def _pick_dict(self, cand, score, why):
        """Bangun dict pick dari satu kandidat pool (dipakai gerbang
        Topic kalau calon terbaik ditolak tapi calon berikut lolos)."""
        return {"id": cand.video_id, "title": cand.title,
                "channel": cand.channel,
                "artist": self._picker._artist_cache.get(cand.video_id, ""),
                "duration": cand.duration, "score": score, "why": why,
                "video_type": cand.video_type, "from_ytm": cand.from_ytm}

    def _run_scored_pick(self, video_id):
        """Satu pick lengkap: picker berskor -> gerbang Topic ->
        fallback. Kembalikan dict {title, link, score, why} atau None."""
        last = self._current_track
        if not last and video_id:
            last = {"id": video_id, "title": "", "channel": "", "artist": ""}
        pick = self._picker.pick(last)
        if pick:
            # Gerbang Topic (longgar, cara MediaStreamer: percaya pada
            # sumber/tipe penyedia): coba calon-calon terbaik berurutan
            # (maks 4, skor minimal 15). Calon radio yang videoType-nya
            # ATV/OMV sudah lolos dari sananya; calon lain dicek gerbang
            # (channel '- Topic', kategori 'Music', ATAU channel resmi
            # artis). Kalau calon terbaik ditolak tapi calon berikut
            # lolos, yang berikut yang dipakai — bukan yang terbaik.
            chosen = None
            for score, why, cand in self._picker._ranked[:4]:
                if score < 15:
                    continue
                if cand.from_ytm and cand.video_type in (
                        "MUSIC_VIDEO_TYPE_ATV", "MUSIC_VIDEO_TYPE_OMV"):
                    chosen = self._pick_dict(cand, score, why)
                    break
                verdict = self._verify_topic(cand.video_id, cand)
                if verdict is True:
                    chosen = self._pick_dict(cand, score, why)
                    break
                if verdict is None:
                    # Tidak bisa dicek (YouTube error) — terima apa
                    # adanya (fail-open) supaya autoplay tidak mati
                    # gara-gara gangguan sesaat.
                    print(f"[autoplay] gerbang Topic tidak bisa cek "
                          f"{cand.video_id}; terima apa adanya")
                    chosen = self._pick_dict(cand, score, why)
                    break
                print(f"[autoplay] gerbang Topic menolak: {cand.title} "
                      f"[{cand.channel}] (bukan lagu)")
            if chosen is None:
                # Semua calon ditolak gerbang — pakai pick terbaik apa
                # adanya (sudah lolos filter judul) supaya musik tidak
                # berhenti.
                print("[autoplay] semua calon ditolak gerbang Topic; "
                      "pakai pick terbaik (lolos filter judul)")
                chosen = pick
            chosen["link"] = (f"https://www.youtube.com/watch?v={chosen['id']}"
                              if chosen.get("id") else "")
            return chosen
        # Tangga fallback (cara Parekoy): Mix RDAMVM -> Mix RD -> cari
        # judul seed; ambil yang pertama lolos filter judul + riwayat.
        return self._fallback_pick(last)

    def _fallback_pick(self, last):
        """Tangga fallback kalau picker berskor tidak menemukan apa
        pun: Mix YouTube Musik (RDAMVM), lalu cari judul seed di YTM.
        MODE MUSIK: TIDAK pakai Mix biasa (RD) / ytsearch biasa
        (campur). Kembalikan dict {title, link, score, why} atau None."""
        current_title = (last or {}).get("title", "")
        seed = self._picker.seed or {}
        seed_id = seed.get("id", "") or (last or {}).get("id", "")
        seed_title = seed.get("title", "") or current_title
        if not seed_id and not seed_title:
            return None
        candidates = []
        if seed_id and _YT_ID_RE.match(seed_id):
            # Cuma Mix YTM (RDAMVM) — Mix biasa (RD) campur video
            # bukan-musik, jadi tidak dipakai lagi.
            try:
                info = self.recommend_ydl.extract_info(
                    f"https://music.youtube.com/watch?v={seed_id}&list=RDAMVM{seed_id}",
                    download=False)
                for e in (info or {}).get("entries") or []:
                    if e and e.get("id"):
                        candidates.append(e)
            except Exception as e:
                print(f"[autoplay] fallback Mix gagal ({e})")
        if not candidates and seed_title:
            # Cari judul seed di YouTube Musik (bukan ytsearch biasa).
            try:
                candidates = self._ytm_search_rows(
                    _song_key(seed_title), 15)
            except Exception as e:
                print(f"[autoplay] fallback cari judul gagal ({e})")
        for e in candidates:
            if not e or e.get("_type") in ("channel", "playlist"):
                continue
            vid = e.get("id", "")
            title = e.get("title") or ""
            if not vid or not title:
                continue
            if not _looks_like_song(title, e.get("duration")):
                continue
            if self.autoplay_history.contains(vid, title, e.get("channel") or ""):
                continue
            if current_title and _same_song(title, current_title):
                continue
            print(f"[autoplay] fallback memakai: {title}")
            return {"id": vid, "title": title,
                    "channel": e.get("channel") or "",
                    "artist": "", "duration": e.get("duration"),
                    "score": 0, "why": "fallback",
                    "link": f"https://www.youtube.com/watch?v={vid}"}
        return None

    def _verify_topic(self, video_id, cand=None):
        """Gerbang Topic buat SATU calon dari Mix/pencarian: apakah
        video ini beneran lagu? Lolos kalau SALAH SATU:
          - channel/uploader-nya berakhiran '- Topic' (trek resmi
            YouTube Music), atau
          - kategorinya 'Music', atau
          - channel-nya channel RESMI artis (nama artis channel
            cocok dengan artis kandidat / muncul di judul) — cara
            MediaStreamer: percaya pada sumber/tipe penyedia, bukan
            cuma nama channel '- Topic'. Lagu resmi dari channel
            artis sendiri (mis. 'Hari Ini Engkau Disana' dari
            Putri Gisella, 'Kau Bunuh Hatiku' dari Muhammad Rifai)
            tidak boleh ditolak cuma karena bukan '- Topic'.
        Ditolak kalau kategorinya jelas bukan-musik (podcast,
        berita, ceramah, dll). None kalau tidak bisa dicek (error
        jaringan/ekstraksi). Hasilnya di-cache di memori supaya
        tidak dicek berulang (putusan hanya bergantung pada data
        video itu sendiri, jadi aman di-cache per video_id)."""
        if not video_id:
            return None
        if video_id in self._topic_cache:
            return self._topic_cache[video_id]
        verdict = None
        try:
            info = self._verify_ydl.extract_info(
                f"https://www.youtube.com/watch?v={video_id}", download=False)
            info = info or {}
            channel = ((info.get("uploader")
                        or info.get("channel") or ""))
            title = info.get("title") or ""
            if channel.strip().endswith("- Topic"):
                verdict = True
            else:
                cats = [str(c).lower()
                        for c in (info.get("categories") or [])]
                if any(c == "music" for c in cats):
                    verdict = True
                elif any(c in _TOPIC_NON_MUSIC_CATEGORIES for c in cats):
                    verdict = False
                else:
                    verdict = self._is_official_artist_video(
                        channel, title, cand)
        except Exception as e:
            print(f"[autoplay] verifikasi Topic {video_id} gagal ({e})")
            verdict = None
        self._topic_cache[video_id] = verdict
        return verdict

    def _is_official_artist_video(self, channel, title, cand):
        """Apakah video ini dari channel RESMI artisnya? Lolos kalau
        nama artis channel cocok dengan artis kandidat, atau muncul
        di judul. Dipakai gerbang Topic supaya lagu resmi dari
        channel artis (bukan '- Topic') tidak ditolak. Podcast/talk
        tetap ditolak oleh filter judul di picker (_looks_like_song)
        + kategori non-musik di gerbang ini; channel yang namanya
        sendiri mengandung kata bukan-musik (podcast, talk show,
        berita, ceramah, dll) tidak pernah dianggap channel resmi
        artis. Sengaja TIDAK memakai 'channel kandidat == channel
        hasil ekstrak' sebagai bukti — itu cuma konsistensi, bukan
        bukti musik (talk show pun konsisten dengan channel-nya)."""
        if _BAD_TITLE_WORDS.search(channel or ""):
            return False
        if "talkshow" in _squash(channel):
            return False
        chan_artist = _artist_from_channel(channel)
        if not chan_artist:
            return False
        if cand is not None:
            if cand.artist and _same_artist(chan_artist, cand.artist):
                return True
            if _channel_artist_in_title(cand.title or title, chan_artist):
                return True
        else:
            if _channel_artist_in_title(title, chan_artist):
                return True
        return False

    def _picker_fetch(self, kind, target, count):
        """Fetcher buat picker: 'mix' (URL Mix YTM RDAMVM, yt-dlp
        flat), 'ytm' (cari lagu YouTube Musik via ytmusicapi),
        'radio' (radio ytmusicapi). MODE MUSIK (2 Des 2026): TIDAK
        ADA lagi kind 'search' (ytsearchN biasa) — sumber picker
        HANYA YouTube Musik, supaya podcast/berita/vlog tidak bisa
        masuk pool kandidat. Kembalikan list baris dict {id, title,
        duration, channel, artist, live, live_status, video_type,
        from_ytm}."""
        if kind == "radio":
            return self._radio_rows(target, count)
        if kind == "ytm":
            return self._ytm_search_rows(target, count)
        try:
            if kind == "mix":
                info = self.recommend_ydl.extract_info(target, download=False)
            else:
                return []
        except Exception as e:
            print(f"[autoplay] fetch {kind} gagal ({e})")
            return []
        rows = []
        for e in (info or {}).get("entries") or []:
            if not e or e.get("_type") in ("channel", "playlist"):
                continue
            vid = e.get("id", "")
            if not vid:
                continue
            live_status = e.get("live_status")
            rows.append({
                "id": vid,
                "title": e.get("title") or "",
                "duration": e.get("duration"),
                "channel": e.get("channel") or e.get("uploader") or "",
                "artist": e.get("artist") or "",
                "live": bool(e.get("is_live"))
                        or live_status in ("is_live", "is_upcoming"),
                "live_status": live_status,
                "video_type": None,
                "from_ytm": kind == "mix" and "music.youtube.com" in (target or ""),
            })
        return rows

    def _radio_rows(self, video_id, count):
        """Radio YouTube Musik via ytmusicapi (get_watch_playlist
        radio=True) sebagai baris kandidat picker. videoType ikut
        dibawa: 'MUSIC_VIDEO_TYPE_ATV' = trek Topic resmi,
        'MUSIC_VIDEO_TYPE_OMV' = video klip resmi, 'MUSIC_VIDEO_TYPE_UGC'
        = upload pengguna (ditolak picker — di sinilah video
        berita/vlog bersembunyi). List kosong kalau ytmusicapi tidak
        terpasang / gagal."""
        try:
            from ytmusicapi import YTMusic
        except ImportError:
            print("[autoplay] ytmusicapi tidak terpasang; radio dilewati")
            return []
        try:
            ytm = YTMusic()
            data = ytm.get_watch_playlist(videoId=video_id, limit=count,
                                          radio=True)
        except Exception as e:
            print(f"[autoplay] get_watch_playlist gagal ({e})")
            return []
        rows = []
        seen = set()
        for track in (data or {}).get("tracks") or []:
            if not isinstance(track, dict):
                continue
            vid = track.get("videoId") or ""
            if not vid or vid in seen:
                continue
            seen.add(vid)
            title = (track.get("title") or "").strip()
            if not title:
                continue
            artists = track.get("artists") or []
            artist_names = [(a or {}).get("name", "") for a in artists
                            if isinstance(a, dict)]
            artist_names = [n for n in artist_names if n]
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
            rows.append({
                "id": vid,
                "title": title,
                "duration": dur,
                "channel": "",
                "artist": artist_names[0] if artist_names else "",
                "live": False,
                "live_status": None,
                "video_type": track.get("videoType"),
                "from_ytm": True,
            })
        return rows

    def _ytm_search_rows(self, query, count):
        """Cari lagu di YouTube Musik via ytmusicapi (filter 'songs')
        sebagai baris kandidat picker. MODE MUSIK (cara MediaStreamer):
        sumber khusus musik — hasil YTM bertipe lagu; episode podcast
        (videoType MUSIC_VIDEO_TYPE_PODCAST_EPISODE) dibuang di sini
        (gerbang TIPE), jadi podcast tidak pernah masuk pool picker.
        Barisnya sama seperti _radio_rows (from_ytm=True). List kosong
        kalau ytmusicapi tidak terpasang / gagal."""
        try:
            from ytmusicapi import YTMusic
        except ImportError:
            print("[autoplay] ytmusicapi tidak terpasang; cari YTM dilewati")
            return []
        try:
            ytm = YTMusic()
            songs = ytm.search(query, filter="songs", limit=count)
        except Exception as e:
            print(f"[autoplay] cari YTM gagal ({e})")
            return []
        rows = []
        seen = set()
        for s in (songs or []):
            if not isinstance(s, dict):
                continue
            vid = s.get("videoId") or ""
            if not vid or vid in seen:
                continue
            # Gerbang TIPE (cara MediaStreamer): episode podcast tidak
            # pernah masuk jalur lagu.
            if (s.get("videoType") or "") == "MUSIC_VIDEO_TYPE_PODCAST_EPISODE":
                continue
            seen.add(vid)
            title = (s.get("title") or "").strip()
            if not title:
                continue
            artists = s.get("artists") or []
            artist_names = [(a or {}).get("name", "") for a in artists
                            if isinstance(a, dict)]
            artist_names = [n for n in artist_names if n]
            rows.append({
                "id": vid,
                "title": title,
                "duration": s.get("duration_seconds"),
                "channel": artist_names[0] if artist_names else "",
                "artist": artist_names[0] if artist_names else "",
                "live": False,
                "live_status": None,
                "video_type": s.get("videoType"),
                "from_ytm": True,
            })
        return rows

    # -- perbaikan kecepatan: cache URL stream + prefetch --
    def _cache_stream_info(self, vid, info):
        """Simpan info stream ke cache (dipakai _extract_with_dedup dan
        warm). URL berlaku 6 jam; entri kedaluwarsa dibuang."""
        if not vid or not info or not info.get("url"):
            return
        now = time.time()
        for key in [k for k, v in self._stream_url_cache.items()
                    if v.get("expires", 0) <= now]:
            del self._stream_url_cache[key]
        self._stream_url_cache[vid] = {
            "info": {"url": info["url"],
                     "title": info.get("title", ""),
                     "id": info.get("id", vid),
                     "protocol": info.get("protocol", ""),
                     "ext": info.get("ext", ""),
                     # Durasi ikut disimpan (batch 2): crossfade
                     # butuh durasi buat fade-out, dan tanpa ini
                     # lagu yang URL-nya dari cache tidak punya
                     # durasi sehingga fade-out-nya dilewati.
                     "duration": info.get("duration"),
                     "_type": "video"},
            "expires": now + _STREAM_URL_TTL,
        }

    def _extract_with_dedup(self, link, vid, ydl):
        """Ekstrak URL stream dengan dedup antar-thread: kalau video
        yang sama sedang diekstrak thread lain (warm / play lain),
        tunggu hasilnya (maks 2x30 detik) daripada ekstrak dua kali.
        Kalau yang ditunggu macet, ambil alih dan ekstrak sendiri.
        Kembalikan info yt-dlp."""
        waits = 0
        while True:
            with self._extract_lock:
                event = self._extract_in_flight.get(vid)
                if event is None:
                    event = threading.Event()
                    self._extract_in_flight[vid] = event
                    mine = True
                else:
                    mine = False
            if not mine:
                if waits >= 2:
                    # Ekstrak yang ditunggu macet — ambil alih.
                    with self._extract_lock:
                        self._extract_in_flight.pop(vid, None)
                    continue
                waits += 1
                event.wait(timeout=30)
                hit = self._stream_url_cache.get(vid)
                if hit and hit.get("expires", 0) > time.time():
                    return dict(hit["info"])
                continue
            # Saya pengekstraknya.
            try:
                info = ydl.extract_info(link, download=False)
                self._cache_stream_info(vid, info)
                return info
            finally:
                event.set()
                with self._extract_lock:
                    self._extract_in_flight.pop(vid, None)

    def warm_stream_info(self, link):
        """Mulai ekstrak URL stream lagu ini di latar (non-blocking)
        supaya pas gilirannya diputar, URL-nya sudah ada di cache
        (bottleneck lagu pertama ~12 detik). Dipakai buat lagu pertama
        hasil pencarian: ekstraknya tumpang-tindih dengan sisa
        pencarian (Tier 2/3 + ranking), jadi tidak menambah waktu
        tunggu. Kembalikan True kalau thread warm dimulai."""
        vid = _video_id_from_link(link)
        if not vid:
            return False
        with self._extract_lock:
            hit = self._stream_url_cache.get(vid)
            if hit and hit.get("expires", 0) > time.time():
                return False
            if vid in self._extract_in_flight:
                return False
            event = threading.Event()
            self._extract_in_flight[vid] = event

        def _warm():
            try:
                # Jalur Deno dulu (3 Des 2026): helper youtubei.js
                # mengambil URL stream walau IP Railway diblokir yt-dlp.
                deno = _deno_stream_url(vid)
                if deno:
                    info = {"url": deno["url"], "title": deno["title"],
                            "id": vid, "protocol": "https", "ext": "m4a",
                            "duration": deno["duration"], "_type": "video",
                            "channel": deno["artist"],
                            "artist": deno["artist"]}
                    self._cache_stream_info(vid, info)
                    print(f"[player] warm URL stream siap (Deno): {vid}")
                    return
                info = self._warm_ydl.extract_info(link, download=False)
                self._cache_stream_info(vid, info)
                print(f"[player] warm URL stream siap: {vid}")
            except Exception as e:
                print(f"[player] warm URL stream gagal {vid} ({e})")
            finally:
                event.set()
                with self._extract_lock:
                    self._extract_in_flight.pop(vid, None)

        threading.Thread(target=_warm, daemon=True).start()
        return True

    def _extract_stream_info(self, link):
        """Ekstrak info stream pakai cache URL (fix 3): URL stream hasil
        yt-dlp berlaku ~6 jam, jadi kalau lagu yang sama diminta lagi
        dalam 6 jam, pakai URL tersimpan tanpa ekstrak ulang (~5-9 detik
        hemat). URL kedaluwarsa dibuang dan diekstrak ulang. Info yang
        disimpan cuma field yang dipakai play_stream (url/title/id/
        protocol/ext/duration) supaya ringan. Ekstrak antar-thread
        didedup (_extract_with_dedup) supaya warm + play_stream tidak
        ekstrak video yang sama dua kali.
        CATATAN (eksperimen, belum dicoba live): ytmusicapi.get_song
        bisa memberi URL audio langsung (streamingData.adaptiveFormats,
        itag 140 m4a) tanpa yt-dlp — tapi docstring-nya sendiri
        memperingatkan signatureTimestamp bawaan "might result in
        invalid streaming URLs", sebagian video mengembalikan
        signatureCipher (tidak bisa didekode library ini), dan dari VM
        tidak bisa diverifikasi (YouTube diblokir proxy). Jadi jalur
        cepat itu TIDAK dipakai di sini; kalau mau dicoba, tes live di
        Railway dulu: get_song -> pilih format audio -> HEAD Range
        ke URL-nya (200/206 = bisa dipakai) -> fallback yt-dlp kalau
        gagal."""
        vid = _video_id_from_link(link)
        if vid:
            hit = self._stream_url_cache.get(vid)
            if hit and hit.get("expires", 0) > time.time():
                print(f"[player] cache URL stream dipakai: {vid}")
                return dict(hit["info"])
            # Jalur Deno dulu (3 Des 2026): helper youtubei.js
            # mengambil URL stream walau IP Railway diblokir yt-dlp.
            # Gagal → fallback ke yt-dlp seperti semula.
            deno = _deno_stream_url(vid)
            if deno:
                info = {"url": deno["url"], "title": deno["title"],
                        "id": vid, "protocol": "https", "ext": "m4a",
                        "duration": deno["duration"], "_type": "video",
                        "channel": deno["artist"], "artist": deno["artist"]}
                self._cache_stream_info(vid, info)
                return info
            print("[player] helper Deno gagal; fallback ke yt-dlp")
            return self._extract_with_dedup(link, vid, self.ydl)
        info = self.ydl.extract_info(link, download=False)
        return info

    def prefetch_tracks(self, tracks):
        """Siapkan lagu-lagu berikutnya di latar (fix 2): ekstrak URL +
        unduh file audio ke /tmp/ttutils-cache supaya pas gilirannya
        tiba, lagu langsung bunyi dari file lokal tanpa nunggu ekstrak
        (~5-9 detik) + buffering mpv (~2-5 detik). Diam-diam: tanpa
        pesan ke channel/PM, tanpa mengubah antrean. Cuma 2 lagu
        pertama yang belum disiapkan; kalau thread prefetch sudah
        jalan, panggilan ini dilewati (pemicu berikutnya yang akan
        menyiapkan sisanya)."""
        if not tracks:
            return
        wanted = []
        with self._prefetch_lock:
            if self._prefetch_busy:
                return
            for t in (tracks or []):
                link = (t or {}).get("link", "")
                vid = _video_id_from_link(link)
                if not vid or vid in self._prefetched:
                    continue
                if link and link == self.current_link:
                    continue
                wanted.append((vid, (t or {}).get("title", ""), link))
                if len(wanted) >= _PREFETCH_COUNT:
                    break
            if wanted:
                self._prefetch_busy = True
        if not wanted:
            return
        threading.Thread(target=self._prefetch_worker, args=(wanted,),
                         daemon=True).start()

    def _prefetch_worker(self, wanted):
        """Thread latar prefetch: unduh tiap lagu ke cache. Gagal
        prefetch (video dihapus / YouTube menolak / disk penuh) cuma
        dicatat — lagu itu nanti diputar lewat jalur biasa, lagu yang
        sedang bunyi tidak terganggu."""
        try:
            try:
                os.makedirs(_PREFETCH_CACHE_DIR, exist_ok=True)
            except OSError as e:
                print(f"[prefetch] folder cache gagal dibuat ({e})")
                return
            for vid, title, link in wanted:
                try:
                    with self._prefetch_lock:
                        if vid in self._prefetched:
                            continue
                    # Jalur utama (3 Des 2026): unduh dari URL stream
                    # Deno pakai requests + cookies (yt-dlp 403 dari
                    # IP Railway). Gagal -> yt-dlp seperti semula.
                    local = None
                    try:
                        _info = self._extract_stream_info(link)
                        _url = _info.get("url") if isinstance(_info, dict) else None
                    except Exception as e:
                        print(f"[prefetch] ekstrak URL gagal {vid} ({e})")
                        _url = None
                    if _url:
                        _dest = os.path.join(_PREFETCH_CACHE_DIR, f"{vid}.m4a")
                        try:
                            download_stream_file(_url, _dest, _COOKIES_PATH)
                            # P3 (3 Des 2026): unduhan 'berhasil' belum
                            # tentu audio — googlevideo kadang balas 200
                            # + halaman HTML; file begitu bikin mpv gagal
                            # diam-diam (lagu berhenti 0,1 detik). Kalau
                            # bukan audio valid, buang dan coba yt-dlp.
                            if not _is_valid_audio_file(_dest):
                                print(f"[prefetch] file {vid} bukan audio "
                                      f"valid; coba yt-dlp")
                                try:
                                    os.remove(_dest)
                                except OSError:
                                    pass
                            else:
                                local = _dest
                        except Exception as e:
                            print(f"[prefetch] unduh Deno gagal {vid} ({e}); fallback yt-dlp")
                    if local is None:
                        self._prefetch_ydl.download([link])
                        cands = sorted(glob.glob(os.path.join(
                            _PREFETCH_CACHE_DIR, f"{vid}.*")))
                        # Cuma file audio valid yang boleh dicatat siap;
                        # file HTML/kosong dibuang supaya tidak dipakai.
                        cands = [c for c in cands
                                 if _is_valid_audio_file(c)]
                        if not cands:
                            print(f"[prefetch] file {vid} tidak ketemu "
                                  f"sesudah unduh")
                            continue
                        local = cands[-1]
                    with self._prefetch_lock:
                        self._prefetched[vid] = {
                            "file": local, "title": title,
                            "link": link, "id": vid}
                    print(f"[prefetch] siap: {title or vid} -> {local}")
                except Exception as e:
                    print(f"[prefetch] gagal {vid} ({e})")
            self._prefetch_cleanup()
        finally:
            with self._prefetch_lock:
                self._prefetch_busy = False

    def _prefetch_cleanup(self):
        """Hapus file cache lama; simpan 8 file terbaru saja (file yang
        sedang diputar termasuk yang terbaru, jadi aman). Entri memori
        file yang dihapus ikut dibersihkan (P3) supaya tidak ada entri
        'hantu' — dulu _take_prefetched mengira file masih siap lalu
        jatuh ke ekstraksi 16 detik karena file di disk sudah tidak
        ada."""
        try:
            files = sorted(
                glob.glob(os.path.join(_PREFETCH_CACHE_DIR, "*.*")),
                key=lambda p: os.path.getmtime(p))
            removed = set()
            for old in files[:-_PREFETCH_KEEP]:
                try:
                    os.remove(old)
                    removed.add(old)
                except OSError:
                    pass
            if removed:
                with self._prefetch_lock:
                    for vid in [v for v, e in self._prefetched.items()
                                if e.get("file") in removed]:
                        del self._prefetched[vid]
        except OSError:
            pass

    def _take_prefetched(self, video_id):
        """Ambil entri prefetch buat video_id (sekali pakai). Kembalikan
        dict {file, title, link, id} atau None. File TIDAK dihapus di
        sini (masih diputar); cleanup berkala yang menghapusnya."""
        if not video_id:
            return None
        with self._prefetch_lock:
            return self._prefetched.pop(video_id, None)

    def clear_prefetch(self):
        """Buang daftar prefetch (mis. musik di-stop / antrean diganti).
        File di disk dibiarkan; cleanup berkala menghapusnya."""
        with self._prefetch_lock:
            self._prefetched.clear()

    def _stop_progressive(self):
        """Hentikan unduhan progresif + server HTTP lokal lagu yang
        sedang diputar (kalau ada). Dipanggil sebelum file lagunya
        dihapus / lagu diganti / bot berhenti. Tidak raise."""
        prog = getattr(self, "_progressive", None)
        self._progressive = None
        if prog is not None:
            try:
                prog.stop()
            except Exception as e:
                print(f"[player] stop progresif gagal ({e})")

    def stop(self):
        """Berhenti total (/s, radio macet, daftar habis): hentikan
        juga unduhan progresif yang sedang jalan + tandai
        is_playing=False. Perbaikan watchdog false positive (3 Des
        2026): stop() bawaan mpv.MPV tidak menyentuh is_playing
        (atribut kustom Player), jadi watchdog mengira lagu masih
        macet sesudah pengguna pencet /s dan bunyi 'skip' sendiri.
        play_stream menyetel is_playing=True lagi saat lagu baru
        mulai, jadi stop_for_replace (/n, /b, autoplay) tetap aman."""
        self._stop_progressive()
        self.is_playing = False
        super().stop()

    def stop_for_replace(self):
        """Berhenti untuk DIGANTI lagu lain (/n, /b, autoplay,
        watchdog, ulang) — BUKAN berhenti total (/s). Menandai bahwa
        event idle mpv yang datang sesudah stop() ini adalah gema
        stop() yang disengaja, bukan kegagalan muat lagu pengganti:
        _on_idle_active menelan event itu sekali (tanpa fallback,
        tanpa end_callback). Jalur berhenti total (/s, radio macet,
        daftar habis) memakai stop() biasa supaya event akhirnya
        tetap diproses."""
        self._expect_idle_from_stop = True
        self._expect_idle_from_stop_at = time.time()
        self.stop()

    def _notify_status(self, kind):
        """Beri tahu TTUtilities sekali per lagu (P2): kind =
        'fallback_download' (fallback unduh dimulai) atau
        'extract_slow' (ekstraksi URL >5 detik). TTUtilities yang
        mengirim PM-nya ke peminta musik."""
        try:
            if kind in self._status_notified:
                return
            self._status_notified.add(kind)
            cb = getattr(self, "status_callback", None)
            if cb is not None:
                cb(kind)
        except Exception:
            pass

    def _schedule_idle_observe(self, link):
        """Jadwalkan observe idle-active 2 detik sesudah lagu mulai.
        AKAR 'sepotong-sepotong' (3 Des 2026): mpv_observe_property
        langsung mengirim nilai idle-active SAAT INI sebagai event.
        play_stream dulu observe LANGSUNG sesudah mpv.play() — saat
        itu file baru masih dimuat, mpv masih idle (True), jadi handler
        mengira lagu gagal dimuat 0,1 detik sesudah mulai (fallback
        palsu -> lagu loncat; terbukti di log: 'Terbaik Selamanya' dan
        'Pilu Terbalut Rindu' berhenti 0,1 detik). Dengan tunda 2 detik:
        file yang berhasil dimuat sudah bunyi (idle False, event awal
        tidak berbahaya); file yang gagal tetap idle (True) dan
        fallback jalan seperti seharusnya. Timer lama dibatalkan kalau
        lagu sudah diganti/dihentikan sebelum waktunya."""
        try:
            _old = getattr(self, "_idle_observe_timer", None)
            if _old is not None:
                try:
                    _old.cancel()
                except Exception:
                    pass
        except Exception:
            pass

        def _do_observe():
            # Cuma observe kalau lagu ini masih yang diputar dan bot
            # masih bunyi; kalau sudah diganti/dihentikan, diam saja.
            if getattr(self, "current_link", None) != link:
                return
            if not getattr(self, "is_playing", False):
                return
            try:
                print(f"[player] observe idle-active mulai")
                self.observe_property('idle-active', self._on_idle_active)
                print(f"[player] observe idle-active selesai")
            except Exception as e:
                print(f"[player] observe idle-active gagal ({e})")

        _t = threading.Timer(2.0, _do_observe)
        _t.daemon = True
        self._idle_observe_timer = _t
        _t.start()

    def play_stream(self, link, by_user=False, is_radio=False, is_video=False):
        """Plays the audio stream using yt_dlp. by_user=True kalau lagu
        ini dipilih langsung oleh pengguna (/p, /u, N, B, riwayat) —
        lagu itu jadi seed autoplay yang baru; kalau False (lagu dari
        autoplay), lagu cuma masuk riwayat + daftar 'diputar sejak
        seed' supaya picker tidak mengulang artis yang baru diputar.
        is_radio=True kalau yang diputar itu radio (/radio): stream
        langsung tak berujung — tanpa fallback unduh dan tanpa lanjut
        autoplay/ulang saat berakhir. is_video=True kalau yang
        diputar itu video YouTube biasa (/video): suaranya diputar,
        tapi video TIDAK masuk riwayat/seed/rekomendasi musik
        (mode terpisah). _current_kind = "music"/"radio"/"video"."""
        try:
            print(f"[player] play_stream mulai: {link}")
            # Catat lagu yang mulai diputar (link-nya): _on_idle_active
            # memakai ini untuk membedakan "stream gagal diam-diam"
            # dari "pengguna pencet N/S" — kalau lagu yang berhenti
            # sudah bukan lagu ini lagi, fallback tidak boleh jalan.
            # Dicatat di AWAL (sebelum prefetch/ekstrak) supaya jeda
            # ekstrak yang lambat tidak membuat guard ketinggalan.
            self._play_start_link = link
            # P2: lagu baru mulai — reset penanda PM sekali-per-lagu.
            self._status_notified = set()
            # Radio (/radio) atau stream audio langsung: tandai supaya
            # fallback unduh + on_playback_end tidak salah jalan.
            # MODE TERPISAH: _current_kind menandai jenis media yang
            # sedang diputar ("music"/"radio"/"video") — cuma "music"
            # yang menyentuh keadaan musik (seed picker, riwayat
            # autoplay, recent_history) di bawah.
            self._current_is_radio = bool(is_radio)
            self._current_is_video = bool(is_video)
            self._current_kind = ("radio" if is_radio else
                                  ("video" if is_video else "music"))
            # Jalur cepat (fix 4): file lokal hasil prefetch sudah siap —
            # putar langsung tanpa ekstrak (~5-9 detik) dan tanpa
            # buffering jaringan (~2-5 detik). Lagu /p pertama (belum
            # ada prefetch) tetap lewat jalur stream di bawah.
            _pref = self._take_prefetched(_video_id_from_link(link))
            # P3 (3 Des 2026): file prefetch harus audio valid — file
            # HTML/kosong (dari unduhan yang 'berhasil' tapi isinya
            # halaman error) bikin mpv gagal diam-diam, lagu berhenti
            # 0,1 detik lalu loncat. Kalau tidak valid, abaikan prefetch
            # dan jatuh ke jalur biasa (ekstrak + unduh-dulu).
            if _pref and os.path.exists(_pref["file"]) and \
                    _is_valid_audio_file(_pref["file"]):
                print(f"[player] putar file prefetch: {_pref['file']}")
                info = {"id": _pref.get("id", ""),
                        "title": _pref.get("title", ""),
                        "url": "", "protocol": "file",
                        "ext": os.path.splitext(_pref["file"])[1].lstrip("."),
                        "_type": "video"}
                direct_link = _pref["file"]
                self._media_title = info['title']
            else:
                # Jalur biasa: ekstrak URL stream (pakai cache fix 3),
                # lalu UNDUH DULU file-nya baru putar file lokal (3 Des
                # 2026). googlevideo dari IP Railway WAJIB cookies —
                # mpv tidak mengirimnya, jadi stream langsung sunyi
                # total walau URL-nya valid. Cara ini meniru
                # MediaStreamer/bot Rust yang terbukti jalan.
                # P2: kalau ekstraksi + unduhan lambat (>5 detik), beri
                # tahu peminta musik sekali lewat PM (timer latar —
                # dibatalkan kalau sudah selesai) supaya dia tahu bot
                # sedang bekerja, bukan mati.
                _slow_timer = threading.Timer(
                    5.0, lambda: self._notify_status("extract_slow"))
                _slow_timer.daemon = True
                _slow_timer.start()
                try:
                    info = self._extract_stream_info(link)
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
                    # UNDUH DULU: unduh media dari URL stream (Deno)
                    # pakai requests + cookies + UA Chrome, lalu putar
                    # file lokal. Gagal -> stream langsung seperti
                    # semula (fallback lama di bawah + _on_idle_active).
                    # Radio / stream audio langsung dilewati: tak
                    # berujung, tidak bisa diunduh (sama seperti
                    # _play_downloaded).
                    if not is_radio and not _is_direct_audio_link(link):
                        _vid = _video_id_from_link(link) or (info.get("id") or "")
                        _ext = info.get("ext") or "m4a"
                        _dest = (f"/tmp/ttutils-audio-{_vid}.{_ext}" if _vid
                                 else "/tmp/ttutils-audio.m4a")
                        try:
                            # Hentikan unduhan progresif lagu sebelumnya
                            # (thread + server HTTP lokal) SEBELUM
                            # file-nya dihapus — kalau tidak, thread
                            # menulis ke file yang sudah tidak ada.
                            self._stop_progressive()
                            # Hapus file lagu sebelumnya (unduh-dulu)
                            # supaya /tmp tidak penuh; juga hapus dest
                            # lama supaya tidak dikira hasil unduhan baru.
                            if self._downloaded_file and os.path.exists(self._downloaded_file):
                                try:
                                    os.remove(self._downloaded_file)
                                except OSError:
                                    pass
                                self._downloaded_file = None
                            if os.path.exists(_dest):
                                try:
                                    os.remove(_dest)
                                except OSError:
                                    pass
                            # PROGRESIF (3 Des 2026): mulai mpv sesudah
                            # chunk pertama (8 MB) keunduh, sisa file
                            # diunduh di latar dan disajikan lewat
                            # server HTTP lokal (mpv melihat stream,
                            # bukan file yang tumbuh). Gagal -> unduh
                            # penuh (kode lama) -> stream langsung.
                            _played = False
                            try:
                                _prog = _ProgressiveDownload(
                                    direct_link, _dest, _COOKIES_PATH)
                                if _prog.wait_first_chunk(timeout=60):
                                    print(f"[player] memutar progresif: {_prog.http_url} (chunk pertama {_prog.downloaded} byte dari {_prog.total or '?'})")
                                    self._progressive = _prog
                                    self._downloaded_file = _dest
                                    direct_link = _prog.http_url
                                    info = dict(info)
                                    info["protocol"] = "http"
                                    _played = True
                                else:
                                    _prog.stop()
                                    raise RuntimeError(
                                        "chunk pertama tidak siap")
                            except Exception as e:
                                print(f"[player] progresif gagal ({e}); unduh penuh")
                            if not _played:
                                download_stream_file(direct_link, _dest, _COOKIES_PATH)
                                print(f"[player] memutar file lokal (unduh-dulu): {_dest}")
                                self._downloaded_file = _dest
                                direct_link = _dest
                                info = dict(info)
                                info["protocol"] = "file"
                        except Exception as e:
                            print(f"[player] unduh-dulu gagal ({e}); stream langsung")
                finally:
                    _slow_timer.cancel()
            self.is_playing = True
            # Watchdog: lagu baru mulai — reset deteksi macet (posisi
            # terakhir + penanda sudah-skip; penghitung skip beruntun
            # di-reset kalau lagu ini jalan, di _watchdog_check).
            self._watchdog_last_pos = None
            self._watchdog_last_pos_time = None
            self._watchdog_fired = False
            # P1: _play_start_time TIDAK dicatat di sini lagi — dulu
            # dicatat sebelum mpv.play(), sehingga event idle dari
            # stop() lagu sebelumnya yang datang terlambat terlihat
            # seperti "lagu baru gagal dalam 0,0 detik" (fallback
            # palsu -> lagu ngulang). Dicatat sesudah self.play()
            # di bawah (sukses maupun gagal — lihat except).
            self._current_info = info
            self._download_fallback_tried = False
            self._fallback_downloading = False
            # Terapkan rantai audio (loudnorm + EQ + atempo + afade)
            # buat lagu ini — fade-out memakai durasi lagu ini kalau
            # diketahui (jalur stream); jalur prefetch tidak punya
            # durasi, jadi fade-out dilewati (fade-in tetap jalan).
            self._apply_audio_chain(duration=info.get("duration"))
            try:
                print(f"[player] mpv.play mulai")
                self.play(direct_link)
                print(f"[player] mpv.play kembali (tidak blokir)")
                # P1 (utama): catat waktu mulai SETELAH mpv.play()
                # berhasil — event idle dari stop() lagu sebelumnya
                # yang datang sebelum play() ini masih menghitung
                # dari waktu mulai lagu LAMA (besar), jadi tidak
                # terlihat seperti "lagu baru gagal dalam 0,0
                # detik". Sekaligus tandai link ini SUDAH dicoba
                # putar (dipakai _on_idle_active).
                self._play_start_time = time.time()
                self._play_attempted_link = link
            except Exception as stream_err:
                # mpv.play() gagal — catat juga supaya logika
                # sesudahnya konsisten (lihat diagnosis P1):
                # play() SUDAH dicoba (walau gagal), jadi event
                # idle sesudah ini milik percobaan ini, bukan
                # gema stop() lagu sebelumnya.
                self._play_start_time = time.time()
                self._play_attempted_link = link
                # mpv menolak URL stream-nya (mis. URL manifest/HLS YouTube):
                # fallback ke unduh-dulu-putar-file-lokal — KECUALI radio /
                # stream audio langsung (tak berujung, tidak bisa diunduh).
                if self._current_is_radio or _is_direct_audio_link(link):
                    print(f"[player] stream radio gagal ({stream_err}); tanpa fallback unduh")
                else:
                    print(f"[player] stream play gagal ({stream_err}); fallback: unduh dulu")
                    self._play_downloaded(link, info)
            self.current_link = link
            # MODE TERPISAH: cuma mode "music" yang mencatat ke riwayat
            # autoplay + picker (seed) + recent_history. Radio dan
            # video TIDAK menyentuh keadaan musik — stasiun radio /
            # video tidak boleh jadi seed picker, tidak masuk riwayat
            # disk 500 lagu, dan tidak masuk recent_history (supaya
            # tidak mencemari rekomendasi/anti-ulang lagu).
            if self._current_kind == "music":
                # Catat lagu yang mulai diputar ke riwayat autoplay + picker:
                # selalu masuk riwayat disk (anti-ulang); kalau dipilih user,
                # jadi seed baru (pool picker dikosongkan) dan penghitung
                # gagal autoplay di-reset.
                try:
                    _vid = ""
                    if "watch?v=" in link:
                        _vid = link.split("watch?v=", 1)[1].split("&")[0].split("#")[0]
                    _track = {
                        "id": _vid or (info.get("id") or ""),
                        "title": self._media_title or (info.get("title") or ""),
                        "channel": (info.get("uploader") or info.get("channel") or ""),
                        "artist": info.get("artist") or "",
                    }
                    if _track["id"] or _track["title"]:
                        self._picker.on_played(_track, by_user=by_user)
                        self._current_track = dict(_track)
                        if by_user:
                            self._autoplay_fails = 0
                except (AttributeError, TypeError, IndexError):
                    pass
                self.add_to_recent_history(self._media_title, link)
            # P3 (3 Des 2026): observe idle-active DITUNDA 2 detik
            # (lihat _schedule_idle_observe) — observe langsung sesudah
            # mpv.play() memicu event awal palsu saat file masih dimuat.
            self._schedule_idle_observe(link)
            print(f"[player] play_stream selesai: {self._media_title}")
            # Kembalikan True kalau stream berhasil dimulai (2 Des 2026,
            # pisah tegas): pemanggil video (_play_video_index) memakai
            # ini buat tahu videonya gagal dimuat lalu coba berikutnya.
            # Pemanggil lama mengabaikan nilai balik, jadi aman.
            return True

        except Exception as e:
            print(f"Error playing stream: {e}")
            # Gagal (mis. video unavailable / ekstraksi gagal): beri tahu
            # pemanggil lewat False — jangan diam saja.
            return False

    def _play_downloaded(self, link, info):
        """Unduh audio ke file lokal lalu putar file itu (fallback).
        DILARANG buat radio / stream audio langsung: stream itu tak
        berujung — mengunduhnya memenuhi /tmp sampai bot mati."""
        if getattr(self, "_current_is_radio", False) or _is_direct_audio_link(link):
            raise RuntimeError("stream radio langsung tidak bisa diunduh")
        # Hentikan unduhan progresif yang sedang jalan (kalau ada)
        # sebelum file-nya dihapus / diunduh ulang penuh.
        self._stop_progressive()
        # Hapus file unduhan lagu sebelumnya supaya /tmp tidak penuh.
        if self._downloaded_file and os.path.exists(self._downloaded_file):
            try:
                os.remove(self._downloaded_file)
            except OSError:
                pass
            self._downloaded_file = None
        # Tandai fallback sedang berjalan: watchdog + on_playback_end
        # harus MENAHAN diri selama unduhan (mpv diam = bukan macet,
        # dan lagu pengganti belum diputuskan) — kalau tidak, bot
        # loncat ke lagu berikut padahal file ini sedang diunduh
        # (fix ganti-ganti sendiri, 2 Des 2026). Dibersihkan di
        # finally (sukses maupun gagal).
        self._fallback_downloading = True
        # P1: fallback ini yang sedang berjalan — event idle lain
        # yang datang selama unduhan tidak boleh memicu fallback
        # bersarang (unduh ulang lagu yang sama).
        self._download_fallback_tried = True
        # P2: beri tahu peminta musik sekali (PM) bahwa lagu ini
        # gagal dimuat langsung dan sedang diunduh dulu — supaya
        # dia tahu bot sedang bekerja, bukan mati.
        self._notify_status("fallback_download")
        try:
            # Jalur utama (3 Des 2026): unduh dari URL stream (Deno)
            # pakai requests + cookies + UA Chrome, lalu putar file
            # lokal. googlevideo dari IP Railway WAJIB cookies — mpv
            # tidak mengirimnya, yt-dlp kena 403. Gagal -> yt-dlp
            # seperti semula.
            video_id = (info or {}).get('id') or _video_id_from_link(link) or ''
            stream_url = (info or {}).get('url') or ''
            # P3 (3 Des 2026): lagu dari prefetch tidak membawa URL
            # (info['url'] kosong) — langsung ke yt-dlp berarti 403
            # pasti. Ekstrak ulang dulu lewat Deno (cache URL 6 jam
            # bikin ini cepat) supaya fallback benar-benar punya
            # kesempatan kedua.
            if not stream_url:
                try:
                    _fresh = self._extract_stream_info(link)
                    if isinstance(_fresh, dict) and _fresh.get('url'):
                        stream_url = _fresh['url']
                        info = dict(info or {})
                        info['url'] = stream_url
                        if _fresh.get('ext'):
                            info['ext'] = _fresh['ext']
                except Exception as e:
                    print(f"[player] ekstrak ulang URL gagal ({e})")
            local_file = None
            if stream_url:
                ext = (info or {}).get('ext') or 'm4a'
                dest = (f'/tmp/ttutils-audio-{video_id}.{ext}' if video_id
                        else '/tmp/ttutils-audio.m4a')
                try:
                    download_stream_file(stream_url, dest, _COOKIES_PATH)
                    # P3: unduhan 'berhasil' belum tentu audio (200 +
                    # halaman HTML). Kalau bukan audio valid, anggap
                    # gagal dan coba yt-dlp.
                    if not _is_valid_audio_file(dest):
                        raise RuntimeError('file hasil unduh bukan audio valid')
                    local_file = dest
                except Exception as e:
                    print(f"[player] unduh Deno gagal ({e}); fallback yt-dlp")
            if local_file is None:
                self.download_ydl.download([link])
                # Cari file hasil unduhan (ekstensi mengikuti format yang didapat).
                candidates = sorted(glob.glob(f'/tmp/ttutils-audio-{video_id}.*'))
                if not candidates:
                    candidates = sorted(glob.glob('/tmp/ttutils-audio-*'))
                # Cuma file audio valid yang boleh diputar.
                candidates = [c for c in candidates
                              if _is_valid_audio_file(c)]
                if not candidates:
                    raise RuntimeError('file audio hasil unduhan tidak ketemu')
                local_file = candidates[-1]
            self._downloaded_file = local_file
            print(f"[player] memutar file lokal: {local_file}")
            # Reset waktu mulai supaya kalau file lokal ini selesai diputar,
            # _on_idle_active menghitung durasi dari file ini (bukan dari
            # percobaan stream yang gagal), jadi tidak memicu fallback lagi.
            # Link-nya juga dicatat ulang supaya guard _on_idle_active
            # tetap tahu lagu ini yang sedang diputar.
            self._play_start_time = time.time()
            self._play_start_link = link
            # Rantai audio buat file lokal ini (durasi dari info yang
            # sama seperti jalur stream).
            self._apply_audio_chain(duration=info.get("duration"))
            self.play(local_file)
            # P1: file lokal ini SUDAH dicoba putar.
            self._play_attempted_link = link
        finally:
            self._fallback_downloading = False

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
        # (3 Des 2026) stop() kini menyetel is_playing=False SEBELUM
        # event idle datang — tanpa ini, flag gema stop() tidak
        # termakan (badan di bawah tidak jalan kalau is_playing
        # False) lalu basi dan bisa menelan kegagalan lagu BERIKUTNYA
        # yang datang dalam 10 detik. Konsumsi di sini kalau
        # is_playing sudah False; kalau masih True, blok P1 (B) di
        # bawah yang menangani seperti biasa.
        if (value is True and not self.is_playing
                and getattr(self, "_expect_idle_from_stop", False)):
            _age = time.time() - getattr(
                self, "_expect_idle_from_stop_at", 0.0)
            self._expect_idle_from_stop = False
            if _age <= 10.0:
                return
        if value is True and self.is_playing:
            # P1 (B): event idle pertama sesudah stop_for_replace()
            # adalah gema stop() yang disengaja (/n, /b, autoplay,
            # watchdog, ulang) — telan sekali, tanpa fallback dan
            # tanpa end_callback (lagu pengganti sudah diputuskan).
            # Kedaluwarsa 10 detik: kalau flag sudah basi (stop
            # tanpa event — mis. mpv memang sudah idle), event ini
            # diperlakukan seperti biasa supaya kegagalan yang asli
            # tidak ikut tertelan.
            if getattr(self, "_expect_idle_from_stop", False):
                _age = time.time() - getattr(
                    self, "_expect_idle_from_stop_at", 0.0)
                self._expect_idle_from_stop = False
                if _age <= 10.0:
                    return
            # P1 (C): event idle yang datang SEBELUM mpv.play() buat
            # link ini (sisa stop() lagu sebelumnya — mis. /n ditekan
            # <10 detik sesudah lagu mulai, saat _play_start_time lama
            # masih <10 detik) bukan kegagalan muat: telan tanpa
            # fallback dan tanpa end_callback.
            if getattr(self, "_play_attempted_link", None) != getattr(
                    self, "current_link", None):
                return
            # P1: fallback unduh-dulu sedang BERJALAN (dimulai dari
            # play_stream karena mpv.play() gagal) — event idle ini
            # bukan akhir lagu, jadi telan tanpa fallback baru dan
            # tanpa tail is_playing=False/end_callback;
            # _play_downloaded yang menyelesaikan (putar file, atau
            # gagal). Penjaga ini HARUS sebelum blok fallback di
            # bawah: kalau tidak, event yang sama memicu fallback
            # bersarang. Tanpa ini juga, is_playing jadi False di
            # tengah unduhan dan autoplay berhenti sesudah lagu
            # fallback itu habis.
            if getattr(self, "_fallback_downloading", False):
                return
            # Kalau lagu berhenti dalam < 10 detik sesudah mulai, itu
            # hampir pasti mpv gagal memuat stream-nya diam-diam (mis.
            # YouTube 403 — mpv tidak mengirim cookies seperti yt-dlp).
            # Coba sekali dengan fallback unduh-dulu-putar-file-lokal
            # (cara MediaStreamer, terbukti jalan) sebelum menyerah.
            played = time.time() - getattr(self, '_play_start_time', 0)
            # Guard: fallback cuma kalau lagu yang berhenti itu masih
            # lagu yang sedang diputar. Kalau pengguna sudah pencet N/S
            # (current_link sudah jadi lagu lain, sementara
            # _play_start_link masih lagu yang berhenti tadi),
            # berhentinya itu disengaja — jangan unduh/putar ulang.
            # Kalau _play_start_link belum pernah dicatat, izinkan
            # fallback (perilaku lama) supaya tidak merusak kasus
            # yang belum dikenal.
            _start_link = getattr(self, '_play_start_link', None)
            _still_current = (
                _start_link is None
                or _start_link == getattr(self, 'current_link', None)
            )
            if played < 10 and _still_current and not getattr(self, '_download_fallback_tried', False):
                # Radio / stream audio langsung: JANGAN fallback unduh
                # (stream tak berujung memenuhi /tmp). Lagu radio yang
                # gagal muat cukup berhenti; on_playback_end yang
                # membereskannya (guard radio).
                if getattr(self, "_current_is_radio", False) or \
                        _is_direct_audio_link(getattr(self, "current_link", "") or ""):
                    print(f"[player] radio gagal muat setelah {played:.1f} detik; tanpa fallback unduh")
                else:
                    self._download_fallback_tried = True
                    print(f"[player] lagu berhenti setelah {played:.1f} detik (gagal muat stream?); fallback: unduh dulu")
                    try:
                        self._play_downloaded(self.current_link, getattr(self, '_current_info', None) or {})
                        return
                    except Exception as e:
                        print(f"[player] fallback unduh gagal: {e}")
            # Lagu benar-benar berakhir (bukan fallback): hentikan
            # unduhan progresif yang mungkin masih jalan supaya tidak
            # mengunduh file lagu yang sudah selesai diputar.
            self._stop_progressive()
            self.is_playing = False

            # Stop observing idle-active to prevent further triggers 
            self.unobserve_property('idle-active', self._on_idle_active)

            if self.end_callback: 
                self.end_callback()

    # -- watchdog lagu macet (batch 3) --
    # Penjaga di thread latar: kalau time-pos mpv tidak maju >30 detik
    # padahal sedang memutar, lagunya macet (stream putus diam-diam) —
    # watchdog_callback dipanggil (TTUtilities yang skip + PM).
    # CATATAN (deteksi DIAM yang sebenarnya, belum dibuat): level audio
    # = 0 padahal waktu jalan itu butuh properti 'audio-level' mpv
    # atau filter lavfi 'silencedetect' di rantai `af` — keduanya tidak
    # bisa diverifikasi dari VM (tidak ada libmpv; dukungan lavfi di
    # build mpv Railway belum terkonfirmasi) dan filter lavfi berisiko
    # merusak rantai loudnorm/EQ. Jadi bagian (b) ini DILEWATI; kalau
    # mau dicoba, tes live di Railway dulu (cek properti audio-level
    # dan `mpv --af=help` di hasil deploy). Watchdog time-pos di bawah
    # sudah menangkap kasus yang penting (stream macet = tidak bunyi).

    def _get_time_pos(self):
        """Posisi putar sekarang (detik) atau None kalau tidak diketahui
        (belum mulai / buffering / tidak ada lagu). time_pos = properti
        mpv 'time-pos'; playback_time alias lamanya (dipakai get_duration)."""
        for attr in ("time_pos", "playback_time"):
            try:
                val = getattr(self, attr, None)
                if val is None:
                    continue
                return float(val)
            except Exception:
                continue
        return None

    def _watchdog_check(self, now):
        """Satu langkah deteksi macet. Kembalikan True kalau lagu macet
        dan harus di-skip (pemanggil yang memanggil callback). Dipakai
        loop watchdog + tes."""
        if not getattr(self, "is_playing", False):
            self._watchdog_last_pos = None
            self._watchdog_last_pos_time = None
            self._watchdog_fired = False
            return False
        # Fallback unduh-dulu sedang berjalan (stream gagal muat, player
        # mengunduh file lokal): mpv diam selama unduhan, tapi itu BUKAN
        # macet — jangan skip. Reset penghitung supaya tidak langsung
        # fire sesudah unduhan selesai (fix ganti-ganti sendiri,
        # 2 Des 2026).
        if getattr(self, "_fallback_downloading", False):
            self._watchdog_last_pos = None
            self._watchdog_last_pos_time = None
            self._watchdog_fired = False
            return False
        if getattr(self, "pause", False):
            # Dijeda pengguna — time-pos memang tidak maju, bukan macet.
            return False
        pos = self._get_time_pos()
        if pos is None:
            # Belum ada posisi (lagu baru mulai / buffering) — beri waktu.
            if self._watchdog_last_pos_time is None:
                self._watchdog_last_pos_time = now
            if now - self._watchdog_last_pos_time > _WATCHDOG_STUCK_SECS:
                return self._watchdog_fire()
            return False
        if self._watchdog_last_pos is None or abs(pos - self._watchdog_last_pos) > 0.5:
            # Maju — reset (termasuk penghitung skip beruntun).
            self._watchdog_last_pos = pos
            self._watchdog_last_pos_time = now
            self._watchdog_fired = False
            self._watchdog_consecutive_skips = 0
            return False
        # Tidak maju.
        if self._watchdog_last_pos_time is None:
            self._watchdog_last_pos_time = now
            return False
        if now - self._watchdog_last_pos_time > _WATCHDOG_STUCK_SECS:
            return self._watchdog_fire()
        return False

    def _watchdog_fire(self):
        """Lagu macet >30 detik. Kembalikan True kalau harus di-skip;
        False kalau sudah terlalu banyak skip beruntun (berhenti skip,
        jangan spam PM / jangan habiskan antrean karena jaringan yang
        memang lambat). Sekali per lagu (_watchdog_fired)."""
        if getattr(self, "_watchdog_fired", False):
            return False
        # Tandai sudah fire SEKALI per lagu (termasuk saat menolak karena
        # sudah 3x skip) supaya loop watchdog tidak spam log tiap 10 detik.
        self._watchdog_fired = True
        if getattr(self, "_watchdog_consecutive_skips", 0) >= _WATCHDOG_MAX_SKIPS:
            print("[watchdog] lagu macet, tapi sudah 3x skip beruntun — berhenti skip")
            return False
        self._watchdog_consecutive_skips += 1
        print(f"[watchdog] lagu macet (time-pos diam >{_WATCHDOG_STUCK_SECS} detik); skip")
        return True

    def _watchdog_loop(self):
        """Thread latar watchdog: cek tiap 10 detik; kalau macet,
        panggil watchdog_callback (TTUtilities yang skip + PM)."""
        while True:
            try:
                time.sleep(_WATCHDOG_INTERVAL)
                if self._watchdog_check(time.time()):
                    cb = getattr(self, "watchdog_callback", None)
                    if cb:
                        try:
                            cb()
                        except Exception as e:
                            print(f"[watchdog] callback gagal ({e})")
            except Exception as e:
                print(f"[watchdog] loop gagal ({e})")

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
            self.play_stream(link, by_user=True)
            return f"Memutar: {title}"
        else:
            return "Nomor riwayat tidak valid."