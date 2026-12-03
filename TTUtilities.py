# -*- coding: utf-8 -*
from TeamTalk5 import TeamTalk, User, UserType, UserAccount, UserRight, TextMessage, BanType, ttstr, BannedUser, TextMsgType, Subscription, TTMessage, VideoCodec, Channel, ChannelType, AudioCodec, OpusCodec, Codec, OPUS_APPLICATION_VOIP, RemoteFile
import TeamTalk5
import logging
import time
from datetime import datetime
import re
import configparser
import os
import requests
import json
import zipfile
import sys
import subprocess
from tqdm import tqdm
import random
import threading
from threading import Thread, Lock
from concurrent.futures import ThreadPoolExecutor
import paramiko
import wikipedia
import langdetect
from gtts import gTTS
import edge_tts
import asyncio
import ast
from deep_translator import GoogleTranslator
from bot.config_handler import ConfigHandler
from bot.help import HelpCommands
import string
import yt_dlp
from bot.player import Player, _song_key, _same_song, _EQ_PRESETS, fetch_lyrics, search_lyrics, split_lyrics_text, parse_lyrics_query, track_lyrics_query, resolve_spotify_link, _RADIO_STATIONS, _radio_station_by_name, _SEARCH_MIN_SCORE
from bot.account import Account
from bot.auto_update import AutoUpdater, parse_enabled

def load_messages(filename):
    with open(filename, "r", encoding="utf-8") as f:
        messages = [line.strip() for line in f]
    return messages

def load_blacklist(filename):
    with open(filename, "r", encoding="utf-8") as f:
        blacklist = [line.strip().lower() for line in f]
    return blacklist

if not os.path.exists("files"):
    os.makedirs("files")

# Jeda sebelum prefetch dimulai (perbaikan tersendat, 1 Des 2026 —
# Emon: lagu "tersendat-sendat untuk di awal sedikit"). Prefetch
# (ekstraksi yt-dlp + kemungkinan Deno/EJS buat PO token) tadinya
# jalan tepat bersamaan dengan awal lagu — beban CPU + jaringan
# bersamaan dengan stream yang baru mulai (buffer mpv masih dangkal)
# → tersendat. Jeda 10 detik memberi waktu stream stabil (buffer
# terisi, loudnorm settle) sebelum prefetch mulai. Timer menghitung
# ulang daftar upcoming saat berbunyi (bukan memakai daftar basi),
# dan N yang ditekan cepat membatalkan timer lama lalu menjadwalkan
# ulang — jadi prefetch selalu untuk lagu berikutnya yang sekarang.
_PREFETCH_START_DELAY_SECS = 10

# Suara bawaan TTS (pilihan Emon 2 Des 2026): Gadis, sama seperti
# Nadia Security dulu — katanya lebih keras dari suara lama.
_DEFAULT_TTS_VOICE = "id-ID-GadisNeural"

# Rantai audio TTS (2 Des 2026 — Emon: suara /say KECIL dibanding
# musik). Musik diproses loudnorm + gain +10 dB + limiter di rantai
# af mpv, sedangkan TTS mentah dari edge-tts/gTTS di-stream langsung
# tanpa proses apa-apa. Samakan: keraskan file TTS dengan ffmpeg
# memakai rantai SAMA seperti musik (lihat bot/player.py:
# _LOUDNORM, _GAIN_DB, _LIMITER) sebelum di-stream.
_TTS_AUDIO_FILTER = "loudnorm=I=-14:TP=-1.5:LRA=11,volume=10dB,alimiter=limit=0.891:level=false"

# Pengaturan TTS per pengguna (3 Des 2026 — Emon: pengaturan HARUS
# tersimpan supaya saat robot restart suaranya tetap keras). Disimpan
# di tts_settings.json (repo root, ikut ke GitHub + image deploy)
# dengan kunci USERNAME (stabil — user_id TeamTalk berubah tiap
# login, dan onCmdUserLoggedOut menghapus pengaturan dari memori).
# Bot memuatnya saat startup; tiap perubahan perintah /voice /rate
# /pitch /volume /ld langsung ditulis balik ke file (atomik .tmp +
# os.replace, pola sama seperti favorites.txt) + dicatat ke log.
# CATATAN deploy: file runtime di container HANYA bertahan sampai
# redeploy; sebelum deploy, sinkronkan dulu isi file ini dari log
# live bot (baris "[tts-settings] disimpan: {...}" terakhir) supaya
# perubahan terakhir Emon ikut ke image baru (lihat
# sync-tts-settings.sh di workspace).
_TTS_SETTINGS_FILE = "tts_settings.json"

# Jeda maksimum musik menunggu pengumuman TTS /p MULAI di-stream
# (3 Des 2026): dulu musik mulai ~12 dtk sesudah /p sehingga TTS
# sempat ngomong dulu; sesudah perbaikan cepat musik mulai ~4-6 dtk
# sehingga pengumuman (sintesis ~3-8 dtk) ketutup musik. Menunggu
# pengumuman MULAI saja (bukan selesai) — total mulai ~10 dtk,
# masih jauh lebih cepat dari 70 dtk dulu; kalau TTS gagal, musik
# tetap jalan sesudah timeout ini.
_TTS_ANNOUNCE_WAIT_SECS = 6.0

# Variasi kalimat pengumuman TTS otomatis (2 Des 2026 — Emon: JANGAN
# monoton dan JANGAN pendek; harus bagus, agak panjang dikit, dan
# BERVARIASI tiap lagu, gaya Nadia yang ramah/imut, pakai kalimat
# "Nadia carikan dulu"). Dipilih acak (random.choice) tiap lagu.
# PENTING: teks polos TANPA EMOJI sama sekali — ini TTS, emoji
# dibacakan aneh / bisa bikin gagal. {nama} = nickname peminta,
# {judul} = judul lagu.
_ANNOUNCE_REQUESTED = [
    "Oke {nama}, Nadia carikan dulu lagu {judul} ya, sebentar...",
    "Siap {nama}, lagu {judul} lagi Nadia siapin buat kamu, tunggu sebentar ya...",
    "{nama} minta lagu {judul} ya, Nadia putarkan sekarang, selamat mendengarkan...",
    "Oke deh {nama}, Nadia carikan lagu {judul} dulu, bentar ya, jangan kemana-mana...",
]

class EdgeTTSEngine:
    """Adapter Edge TTS (library edge-tts) dengan interface yang sama
    seperti MSSpeech lama, supaya _speak/_list_voices tidak perlu
    diubah pemanggilnya: set_voice/set_rate/set_pitch/set_volume,
    synthesize(teks, path) async -> byte tertulis, dan
    get_voices_list() async -> list dict ShortName/Locale/FriendlyName.

    Menggantikan MSSpeech (2 Des 2026): token MSSpeech ditolak
    Microsoft (HTTP 403 di speech.platform.bing.com) sehingga /say
    gagal tanpa balasan. edge-tts memakai jalur WebSocket Edge yang
    sama seperti Nadia Security dulu (suara Gadis).
    """

    def __init__(self, voice=_DEFAULT_TTS_VOICE):
        self._voice = voice
        self._rate = 0
        self._pitch = 0
        self._volume = 1.0

    async def set_voice(self, name):
        self._voice = name

    async def set_rate(self, rate):
        self._rate = int(rate)

    async def set_pitch(self, pitch):
        # edge-tts hanya mendukung pitch -50..+50 Hz, padahal /pitch
        # menerima -100..100 — clamp supaya tidak ditolak server.
        self._pitch = max(-50, min(50, int(pitch)))

    async def set_volume(self, volume):
        self._volume = float(volume)

    async def synthesize(self, text, path):
        rate = f"{self._rate:+d}%"
        pitch = f"{self._pitch:+d}Hz"
        volume = f"{int((self._volume - 1.0) * 100):+d}%"
        communicate = edge_tts.Communicate(
            text, voice=self._voice, rate=rate, pitch=pitch, volume=volume)
        await communicate.save(path)
        return os.path.getsize(path)

    async def get_voices_list(self):
        return await edge_tts.list_voices()


class TTUtilities(TeamTalk):
    config_handler = ConfigHandler()
    help_commands=HelpCommands()
    user_speech_settings = {}
    duration_kicks = {}
    banned_users = {}
    private_channels = {}
    private_channel_lock = Lock()
    download_in_progress = False
    upload_timers = {}
    pending_uploads = {}
    notifications = {}
    username_notifications = {}
    user_messages = {}

    def __init__(self):
        super().__init__()
        # Load config from the config handler
        self.server_config = self.config_handler.get_server_config()
        self.bot_config = self.config_handler.get_bot_config()
        self.playback_config = self.config_handler.get_playback_config()
        self.telegram_config = self.config_handler.get_telegram_config()
        self.exclusion_config = self.config_handler.get_exclusion_config()
        self.accounts_config = self.config_handler.get_accounts_config()
        self.weather_config = self.config_handler.get_weather_config()
        self.ssh_config = self.config_handler.get_ssh_config()
        self.teamtalk_license_config = self.config_handler.get_teamtalk_license_config()
        self.just_joined = True
        self.detection_mode = None
        self.custom_username = ""
        self.excluded_ips = []
        self.doSubscribe(0, Subscription.SUBSCRIBE_USER_MSG)
        self.encrypted=False
        self.user_ip_info = {}
        self.user_join_timers={}
        self.auto_translate = False
        self.source_lang = None
        self.target_lang = None
        self.last_translated_message = None
        self.translation_pool = ThreadPoolExecutor(max_workers=1)
        self.translate_lock = threading.Lock()
        self.last_t_command_time=0
        self.user_translation_modes = {}
        self.user_translation_cooldowns = {}
        self.char_limit_mode=None
        self.blacklist_mode=None
        self.speech_engine = EdgeTTSEngine()
        self.user_speech_settings = {}
        # Pengaturan TTS tahan restart: muat dari tts_settings.json
        # (kunci username) ke _tts_settings_by_name; cache user_id
        # di user_speech_settings tetap diisi sesuai kebutuhan.
        self._tts_settings_by_name = {}
        self._load_tts_settings()
        self.speech_thread = None
        self.voice_thread = None
        self.duration_bans = {}
        self.last_command_sender_id = None
        self.last_command_sender_username = None
        self.commands = self.help_commands.commands
        self.player = Player()
        self.account_creator=Account()
        self.player.end_callback = self.on_playback_end
        # Watchdog lagu macet (batch 3): Player memanggil ini kalau
        # time-pos diam >30 detik (lagu macet). _last_music_requester_id
        # = yang terakhir memerintah lagu (penerima PM watchdog).
        self.player.watchdog_callback = self._on_watchdog_stuck
        self._last_music_requester_id = None
        # P2: Player memberi tahu (sekali per lagu) kalau fallback
        # unduh dimulai / ekstraksi URL lambat — _on_player_status
        # yang mengirim PM-nya ke peminta musik.
        self.player.status_callback = self._on_player_status
        # Dihentikan watchdog (bukan pengguna): on_playback_end tidak
        # boleh lanjut autoplay/ulang — flag sekali pakai ini yang
        # membedakannya.
        self._watchdog_stopping = False
        self.loading_new_track = False
        # Kunci ganti lagu (fix /n berulang, 2 Des 2026): SATU RLock
        # yang menyeragamkan SEMUA operasi ganti lagu (N, B, autoplay,
        # watchdog, ulang) supaya /n yang ditekan cepat-cepat antre
        # satu-satu, tidak berebut baca indeks + stop() + play_stream().
        # RLock (bukan Lock) supaya jalur yang sama boleh masuk lagi
        # dari thread yang sama. loading_new_track HANYA diset /
        # dibersihkan di dalam lock ini.
        self._track_lock = threading.RLock()
        # Autoplay ala Nazipa/MediaStreamer: kalau nyala, begitu satu lagu
        # selesai bot otomatis muter lagu berikutnya dari hasil pencarian,
        # jadi musiknya jalan terus dan lagunya ganti-ganti.
        self.autoplay = False
        # Autoplay ala Rocky/MediaStreamer (rekomendasi tanpa henti): kalau
        # daftar lagu tinggal sedikit, bot otomatis mengambil rekomendasi
        # lagu mirip dari Mix YouTube supaya daftar terus terisi lagu baru
        # dan musik tidak pernah habis/mengulang. Penanda supaya tidak ada
        # dua pengambilan rekomendasi yang jalan bersamaan.
        self._fetching_recommendations = False
        # Video terakhir yang sudah diambil rekomendasinya (supaya tidak
        # mengambil rekomendasi yang sama berulang-ulang untuk satu lagu).
        self._last_recommendation_video_id = ""
        # Autoplay kehabisan lagu yang belum diputar (daftar habis dan
        # rekomendasi belum datang): musik berhenti, JANGAN balik ke
        # lagu yang sudah diputar di sesi ini. Dibersihkan saat
        # rekomendasi baru tiba (lalu autoplay lanjut sendiri) atau
        # saat _play_next_autoplay menemukan lagu baru. Fix pengulangan
        # murni-autoplay, 2 Des 2026.
        self._autoplay_exhausted = False
        # Pengumuman musik di channel: bawaan MATI (Emon, 1 Des 2026).
        # Kalau nyala, bot kirim "meminta memutar" dll ke channel saat musik
        # diputar; kalau mati, musik tetap bunyi tapi tanpa tulisan di channel.
        self.music_announce = False
        # Filter kata kasar: hitung pelanggaran per pengguna (user_id -> jumlah).
        # Peringatan 1 dan 2, tendang pada pelanggaran ke-3.
        self.badword_warnings = {}

        if self.teamtalk_license_config['license_name'] is not None and self.teamtalk_license_config['license_key'] is not None:
            TeamTalk5.setLicense(ttstr(self.teamtalk_license_config['license_name']), ttstr(self.teamtalk_license_config['license_key']))

        # Auto-update + auto-restart (2 Des 2026, Emon: versi GitHub
        # boleh perbarui + restart sendiri saat ada update; Nadia di
        # Istana Immortal TETAP MANUAL). Updater dibuat di sini, tapi
        # thread-nya baru jalan sesudah bot masuk channel (lihat
        # _start_auto_update, dipanggil dari onCmdMyselfLoggedIn)
        # supaya pengumuman update sampai ke channel. Saklar mati:
        # env TT_AUTO_UPDATE=0 (diutamakan, buat Railway) atau config
        # [bot] auto_update=0; kalau mati, TIDAK ADA cek / unduh /
        # restart otomatis sama sekali. Bawaan NYALA (pengguna GitHub).
        self.auto_updater = self._make_auto_updater()
        self._auto_update_started = False

        try:
            print("Initializing audio devices...")
            input_device_id = self._find_music_input_device()
            ok = self.initSoundInputDevice(input_device_id)
            print(f"Audio devices Initialized. Input device id={input_device_id}, ok={ok}.")
        except Exception as e:
            print("Error while initializing audio devices: {e}")

        try:
            self.connect(ttstr(self.server_config["address"]), self.server_config["port"], self.server_config["port"], bEncrypted=self.server_config["encrypted"])
        except:
            print("Error, Please check your config file and try again, or recreate your config file by deleting existing file and then run the bot")
            input("Press Enter to quit...")
            sys.exit(1)

    def _find_music_input_device(self):
        """Pilih perangkat input suara untuk musik berdasarkan NAMA, bukan indeks.

        Musik mpv diputar ke PulseAudio null sink, jadi TeamTalk harus
        menangkap dari MONITOR null sink itu ("Monitor of Null Output").
        Indeks hardcoded dari config (bawaan 14, dari mesin dev asli) TIDAK
        ADA di container Railway — daftar perangkat di sana cuma 7 entri
        (id 0,1,2,3,4,5,1978) dan monitor null sink itu id 5. Kalau pakai
        indeks yang tidak ada, TeamTalk tidak menangkap apa-apa dan musik
        tidak terdengar meski ekstraksi + mpv berhasil. Kalau monitor tidak
        ketemu, fallback ke input_device dari config.
        """
        configured = self.playback_config.get('input_device')
        try:
            devices = self.getSoundDevices()
            for dev in devices:
                name = ttstr(dev.szDeviceName)
                print(f"Sound device: id={dev.nDeviceID} name={name!r} inCh={dev.nMaxInputChannels} outCh={dev.nMaxOutputChannels}")
                if dev.nMaxInputChannels > 0 and 'monitor' in name.lower():
                    print(f"Music input device: {name!r} (id={dev.nDeviceID})")
                    return dev.nDeviceID
            print(f"No monitor input device found, falling back to configured input_device={configured}")
        except Exception as e:
            print(f"Could not enumerate sound devices ({e}), falling back to configured input_device={configured}")
        return configured

    def generate_password(self, length=random.randint(15, 32)):
        """Generates a random password of specified length."""
        characters = string.ascii_letters + string.digits
        return ''.join(random.choice(characters) for i in range(length))

    def onConnectSuccess(self):
        print("Connected successfully!")
        self.doLogin(ttstr(self.bot_config["nickname"]), ttstr(self.server_config["username"]), ttstr(self.server_config["password"]), ttstr(self.bot_config["client_name"]))

    def onConnectFailed(self):
        print("Could not connect to server " + self.server_config["address"] + "port = " + str(self.server_config["port"]))
        print("Trying to reconnect.")
        self.reconnect()

    def onConnectionLost(self):
        print("Connection lost. Trying to reconnect...")
        self.reconnect()

    def reconnect(self):
        time.sleep(3)
        os.execv(sys.executable, [sys.executable] + sys.argv)
        os._exit(0)

    # -- auto-update + auto-restart (2 Des 2026, Emon) --
    def _make_auto_updater(self):
        """Bangun AutoUpdater. Saklar mati (diutamakan): env
        TT_AUTO_UPDATE; kalau env tidak diset, pakai config [bot]
        auto_update (bawaan "1" = nyala). Kalau mati, updater tetap
        dibuat tapi enabled=False — tidak ada cek/unduh/restart."""
        env_val = os.environ.get("TT_AUTO_UPDATE")
        if env_val is not None:
            enabled = parse_enabled(env_val, True)
        else:
            try:
                cfg_val = self.bot_config.get("auto_update", "1")
            except Exception:
                cfg_val = "1"
            enabled = parse_enabled(cfg_val, True)
        return AutoUpdater(
            bot_dir=".",
            enabled=enabled,
            announce_fn=self._auto_update_announce,
            is_idle_fn=self._auto_update_is_idle,
            restart_fn=self._auto_update_restart,
        )

    def _auto_update_announce(self, text):
        """Pengumuman update ke channel (teks, gaya Nadia)."""
        try:
            self.send_broadcast_message(text)
        except Exception as exc:
            print(f"[auto-update] gagal umumkan ke channel: {exc}")

    def _auto_update_is_idle(self):
        """True kalau bot lagi sepi dan aman di-restart: tidak ada
        lagu bunyi, tidak sedang ganti lagu, tidak ada TTS, dan
        autoplay tidak sedang mengantre lagu berikutnya."""
        try:
            if getattr(self.player, "is_playing", False):
                return False
            if getattr(self, "loading_new_track", False):
                return False
            speech = getattr(self, "speech_thread", None)
            if speech is not None and speech.is_alive():
                return False
            # Autoplay nyala + masih ada lagu di daftar + daftar belum
            # habis = lagu berikutnya akan jalan sebentar lagi.
            if getattr(self, "autoplay", False):
                results = getattr(self.player, "search_results", None)
                if results and not getattr(self, "_autoplay_exhausted",
                                           False):
                    return False
            return True
        except Exception:
            return False

    def _auto_update_restart(self):
        """Restart bot pakai kode baru (pola yang sama seperti
        reconnect): execv jalan ulang proses ini dengan perintah yang
        sama. Diumumkan dulu ke channel supaya pengguna tidak kaget."""
        try:
            self.send_broadcast_message(
                "Nadia restart dulu ya, bentar aja, terus balik lagi "
                "pakai update yang baru.")
        except Exception:
            pass
        try:
            sys.stdout.flush()
        except Exception:
            pass
        try:
            os.execv(sys.executable, [sys.executable] + sys.argv)
        except Exception:
            pass
        os._exit(0)

    def _start_auto_update(self):
        """Jalankan thread updater (daemon) — sekali saja, sesudah bot
        masuk channel supaya pengumuman sampai. Kalau saklar mati,
        thread TIDAK dibuat sama sekali."""
        if getattr(self, "_auto_update_started", False):
            return
        self._auto_update_started = True
        updater = getattr(self, "auto_updater", None)
        if updater is None or not updater.enabled:
            print("[auto-update] mati (TT_AUTO_UPDATE=0 / auto_update=0)"
                  " — tidak ada cek/unduh/restart otomatis")
            return
        print("[auto-update] nyala — cek GitHub tiap 6 jam")
        thread = Thread(target=updater.run_loop, daemon=True)
        thread.start()

    def onCmdMyselfLoggedIn(self, userid, useraccount):
        print("Logged in successfully")
        while True:
            channel_id=self.getChannelIDFromPath(ttstr(self.bot_config['default_channel']))
            if channel_id == 0 or channel_id is None:
                continue
            else:
                break
        self.doJoinChannelByID(channel_id, ttstr(self.bot_config['channel_password']))
        self.subscribe_user_messages()
        self.subscribe_channel_messages()
        # Auto-update mulai di sini (sesudah masuk channel) supaya
        # pengumuman update sampai ke channel; cuma sekali (flag di
        # dalam _start_auto_update) walau login ulang sesudah ditendang.
        self._start_auto_update()
        if self.bot_config["status_message"] is not None:
            self.doChangeStatus(ttstr(self.bot_config["gender"]), ttstr(self.bot_config["status_message"]))
        else:
            self.doChangeStatus(ttstr(self.bot_config["gender"]), ttstr(""))

    def onCmdMyselfKickedFromChannel(self, channelid, user):
        print("I've been kicked from the channel. Reconnecting in 5 seconds...")
        time.sleep(5)
        self.doLogin(ttstr(self.bot_config["nickname"]), ttstr(self.server_config["username"]), ttstr(self.server_config["password"]), ttstr(self.bot_config["client_name"]))
        time.sleep(0.1)
        self.doJoinChannelByID(self.getRootChannelID(), ttstr(""))
        time.sleep(0.1)
        self.subscribe_user_messages()
        self.subscribe_channel_messages()
        time.sleep(0.1)
        if self.bot_config["status_message"] is not None:
            self.doChangeStatus(ttstr(self.bot_config["gender"]), ttstr(self.bot_config["status_message"]))
        else:
            self.doChangeStatus(ttstr(self.bot_config["gender"]), ttstr(""))
        time.sleep(0.1)
        self.send_broadcast_message(f"Hei! Kenapa aku ditendang? \U0001f622")

        self.config_handler.read_config_file()

    def subscribe_user_messages(self):
        users = self.getServerUsers()

        for user in users:
            self.doSubscribe(user.nUserID, Subscription.SUBSCRIBE_USER_MSG)
            if self.bot_config['intercept_channel_messages'] is True:
                self.doSubscribe(user.nUserID, 131072)
                print(f"intercepting channel messages for user {ttstr(user.szNickname)}")
            print("subscribed to user messages")

    def subscribe_channel_messages(self):
        channel_id = self.getMyChannelID()

        result = self.doSubscribe(channel_id, Subscription.SUBSCRIBE_CHANNEL_MSG)
        print("Subscribed to channel messages")

    def handle_user_command(self, textmessage: TextMessage):
        user_id = textmessage.nFromUserID
        user=self.getUser(user_id)
        if ttstr(textmessage.szMessage).startswith("/rate"):
            try:
                _, rate_value = textmessage.szMessage.split()
                rate_value = int(rate_value)
                if -100 <= rate_value <= 100:
                    self._set_speech_setting(
                        user_id, ttstr(textmessage.szFromUsername),
                        "rate", rate_value)
                    self.privateMessage(user_id, f"Kecepatan suara diatur ke {rate_value}.")
                else:
                    self.privateMessage(user_id, "Nilai kecepatan tidak valid. Kecepatan harus antara -100 sampai 100.")
            except ValueError:
                self.privateMessage(user_id, "Perintah tidak valid. Cara pakai: /rate <nilai_kecepatan>.")
        elif ttstr(textmessage.szMessage).startswith("/pitch"):
            try:
                _, pitch_value = textmessage.szMessage.split()
                pitch_value = int(pitch_value)
                if -100 <= pitch_value <= 100:
                    self._set_speech_setting(
                        user_id, ttstr(textmessage.szFromUsername),
                        "pitch", pitch_value)
                    self.privateMessage(user_id, f"Nada suara diatur ke {pitch_value}.")
                else:
                    self.privateMessage(user_id, "Nilai nada tidak valid. Nada harus antara -100 sampai 100.")
            except ValueError:
                self.privateMessage(user_id, "Perintah tidak valid. Cara pakai: /pitch <nilai_nada>")
        elif ttstr(textmessage.szMessage).startswith("/volume"):
            try:
                _, volume_value = textmessage.szMessage.split()
                volume_value = float(volume_value)
                if 0.1 <= volume_value <= 1.0:
                    self._set_speech_setting(
                        user_id, ttstr(textmessage.szFromUsername),
                        "volume", volume_value)
                    self.privateMessage(user_id, f"Volume suara diatur ke {volume_value}.")
                else:
                    self.privateMessage(user_id, "Nilai volume tidak valid. Volume harus antara 0.1 sampai 1.0.")
            except ValueError:
                self.privateMessage(user_id, "Perintah tidak valid. Cara pakai: /volume <nilai_volume>")
        elif ttstr(textmessage.szMessage).startswith("/voice") and " " in ttstr(textmessage.szMessage):
            try:
                _, voice_name = ttstr(textmessage.szMessage).split(" ", 1)
                self._set_speech_setting(
                    user_id, ttstr(textmessage.szFromUsername),
                    "voice", voice_name)
                self.privateMessage(user_id, f"Suara diatur ke {voice_name}.")
            except ValueError:
                self.privateMessage(user_id, "Perintah tidak valid. Cara pakai: /voice <nama_suara>.")
        elif textmessage.szMessage== ttstr("/s"):
            if user.nChannelID != self.getMyChannelID():
                self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
                return
            self.handle_stop(textmessage)

    def onCmdUserLoggedIn(self, user: User):
        # Never act on our own login: with detection_mode=2 the bot would
        # otherwise broadcast its own arrival at startup.
        if user.nUserID == self.getMyUserID():
            return
        if self.just_joined:
            self.just_joined = False
            return
        self.subscribe_user_messages()

        if self.accounts_config['detect_server_admins']==True:
            if user.uUserType==UserType.USERTYPE_ADMIN:
                if ttstr(user.szUsername) in self.accounts_config['authorized_users']:
                    pass
                else:
                    self.accounts_config['authorized_users'].append(ttstr(user.szUsername))

        nickname = ttstr(user.szNickname)
        if nickname in self.notifications:
            notification_data = self.notifications[nickname]
            user_id = notification_data["user_id"]
            telegram_chat_id = notification_data["telegram_chat_id"]

            self.send_telegram_notification(telegram_chat_id, f"Halo. Penting: {nickname} baru saja masuk ke server.")
            del self.notifications[nickname]

        username = ttstr(user.szUsername)
        if username in self.username_notifications:
            notification_data = self.username_notifications[username]
            user_id = notification_data["user_id"]
            telegram_chat_id = notification_data["telegram_chat_id"]

            self.send_telegram_notification(telegram_chat_id, f"Halo. Penting: {username} baru saja masuk ke server.")
            del self.username_notifications[username]

        if username in self.user_messages:
            for sender_data in self.user_messages[username]:
                message = sender_data["message"]
                sender_username = sender_data["sender_username"] or "Pengguna Tidak Dikenal"
                sender_nickname = sender_data["sender_nickname"]
                self.privateMessage(user.nUserID, f"Kamu punya pesan dari {sender_username} ({sender_nickname}): {message}")
            del self.user_messages[username]

        if username and username in self.exclusion_config["usernames"] or \
           nickname and nickname in self.exclusion_config["nicknames"]:
            print(f"User {nickname} is excluded, skipping action.")
            return

        if ttstr(user.szUsername) in self.bot_config["jail_users"] or ttstr(user.szNickname) in self.bot_config["jail_names"]:
            jail_channel_id = self.getChannelIDFromPath(ttstr(self.bot_config["jail_channel"]))
            self.doMoveUser(user.nUserID, jail_channel_id)

        if self.should_kick_user(user):
            self.kick_user(user.nUserID)
            return

        if ttstr(user.szIPAddress) in self.duration_bans:
            duration_seconds, end_time = self.duration_bans[user.szIPAddress]
            if time.time() < end_time:
                print(f"Duration ban (IP) activated for {ttstr(user.szNickname)}")
                self.kick_user(user.nUserID)
            else:
                del self.duration_bans[user.szIPAddress]
        elif ttstr(user.szUsername) in self.duration_bans:
            duration_seconds, end_time = self.duration_bans[user.szUsername]
            if time.time() < end_time:
                print(f"Duration ban (Username) activated for {ttstr(user.szNickname)}")
                self.kick_user(user.nUserID)
            else:
                del self.duration_bans[user.szUsername]

        blacklist = load_blacklist("blacklist.txt")

        if self.accounts_config["detection_mode"] == 1:
            if ttstr(user.szUsername)!=ttstr("guest"):
                return
        elif self.accounts_config["detection_mode"] == 3:
            if ttstr(user.szUsername) != self.accounts_config["custom_username"]:
                return

        user_id = user.nUserID
        nickname_words = ttstr(user.szNickname.lower()).split()  # Split nickname into words

        if any(word in blacklist for word in nickname_words):
            if self.bot_config["blacklist_mode"]==1:
                self.kick_user(user_id)
            elif self.bot_config["blacklist_mode"]==2:
                self.ban_user(user_id, BanType.BANTYPE_USERNAME)
                self.kick_user(user_id)
            return

        if self.bot_config['prevent_noname'] is True:
            if ttstr(user.szNickname) == ttstr("") or re.match(r"^NoName\s*(?:-\s*#\d+)?$", ttstr(user.szNickname)):
                self.privateMessage(user_id, self.bot_config['noname_note'])
                self.kick_user(user.nUserID)

        ip_address = ttstr(user.szIPAddress)

        if ip_address in self.exclusion_config["ips"]:
                return
        elif user.szNickname in self.duration_kicks:
            return

        if self.bot_config['vpn_detection'] == True:
            if self.is_vpn(ip_address):
                self.ban_user(user.nUserID, BanType.BANTYPE_IPADDR)
                self.send_broadcast_message(f"{ttstr(user.szNickname)} diblokir karena memakai VPN.")
                self.kick_user(user.nUserID)

        if len(ttstr(user.szNickname)) > self.bot_config["char_limit"] and self.bot_config['char_limit'] > 0:
            if self.bot_config["char_limit_mode"]==1:
                self.send_broadcast_message(f"{ttstr(user.szNickname)} ditendang karena namanya lebih dari {self.bot_config['char_limit']} karakter.")
                self.privateMessage(user_id, f"{ttstr(user.szNickname)} ditendang karena namanya lebih dari {self.bot_config['char_limit']} karakter.")
                self.kick_user(user_id)
            elif self.bot_config["char_limit_mode"]==2:
                self.ban_user(user_id, BanType.BANTYPE_USERNAME)
                self.kick_user(user_id)

        # Sapaan broadcast hanya untuk tamu (username kosong / guest / Tamu).
        # User terdaftar tidak di-broadcast.
        is_guest = ttstr(user.szUsername).lower() in ("", "guest", "tamu")

        country, city = self.get_user_location(user.nUserID)
        if country and city:
            if country.lower() in self.bot_config['banned_countries']:
                self.ban_user(user.nUserID, BanType.BANTYPE_USERNAME)
                self.send_broadcast_message(f"Hei {ttstr(user.szNickname)}, maaf ya, tempat ini bukan buat kamu dari {country}. Silakan pergi.")
                self.kick_user(user.nUserID) 
                return
            else:
                welcome_messages = [
                    f"Selamat datang ya, {ttstr(user.szNickname)} sayang! Kamu dari {country}, senang banget kamu sudah datang! \U0001f496",
                    f"Halo-halo, {ttstr(user.szNickname)} dari {country}! Selamat bergabung di istana ini ya, semoga betah! \U0001f496",
                    f"Salam kenal ya, {ttstr(user.szNickname)} dari {country}! Senang sekali kamu ada di sini, jangan sungkan-sungkan ya! \U0001f496",
                    f"Hai hai, {ttstr(user.szNickname)}! Selamat datang dari {country}! Senang banget ketemu kamu di sini! \U0001f496",
                    f"Wah wah, {ttstr(user.szNickname)} baru saja datang dari {country}! Ayo kita seru-seruan bareng, pasti asyik! \U0001f389",
                    f"Lihat siapa yang datang! {ttstr(user.szNickname)} dari {country} baru saja masuk! Halo, selamat datang ya! \U0001f496",
                    f"Semangat dan vibes baik buat {ttstr(user.szNickname)} dari {country}! Selamat datang ya, temanku tersayang! \U0001f496",
                    f"Kejutan, kejutan! Ini {ttstr(user.szNickname)} dari {country}! Senang sekali kamu datang, selamat bergabung ya! \U0001f496",
                    f"Keseruan pun dimulai! Selamat datang, {ttstr(user.szNickname)} dari negeri {country} yang indah! Semoga betah ya! \U0001f389"
                ]

                welcome_message = random.choice(welcome_messages)
                if is_guest:
                    self.send_broadcast_message(welcome_message)

            if user.nUserID not in self.user_ip_info: # Store after checking ban
                self.user_ip_info[user.nUserID] = {"country": country, "city": city} 
        else:
            print(f"cannot identify the country name for that IP address  likely due to an invalid IP address: {ttstr(user.szIPAddress)}")
            if is_guest:
                self.send_broadcast_message(f"{ttstr(user.szNickname)} baru saja masuk ke server! Halo, selamat datang ya! \U0001f496")

    def should_kick_user(self, user: User):
        """Checks if the user should be kicked based on duration kick information."""
        for user_data in list(self.duration_kicks.keys()):
            (nickname, ip_address, username) = user_data
            (duration_seconds, end_time) = self.duration_kicks[user_data]

            if time.time() < end_time:
                if (nickname == ttstr(user.szNickname) or 
                    (ip_address == ttstr(user.szIPAddress) and username != "guest") or
                    (username == ttstr(user.szUsername) and username != "guest" and username != self.accounts_config['custom_username'])):
                    return True
            else:
                del self.duration_kicks[user_data]
        return False

    def send_telegram_notification(self, chat_id, message):
        """Sends a notification to the specified Telegram chat ID."""
        url = f"https://api.telegram.org/bot{self.telegram_config['telegram_bot_token']}/sendMessage"
        data = {
            "chat_id": chat_id,
            "text": message
        }
        try:
            response = requests.post(url, json=data)
            response.raise_for_status()
        except requests.exceptions.RequestException as e:
            print(f"Error sending Telegram notification: {e}")

    def onCmdUserJoinedChannel(self, user: User):
        if ttstr(user.szUsername) in self.bot_config["jail_users"] or user.szNickname in self.bot_config["jail_names"]:
            jail_channel_id = self.getChannelIDFromPath(ttstr(self.bot_config["jail_channel"]))
            if user.nChannelID != jail_channel_id:
                self.doMoveUser(user.nUserID, jail_channel_id)  # Move user back to jail channel
                self.track_user_joins(user)

    def onCmdUserLeftChannel(self, channelid: int, user: User):
        user_id = user.nUserID
        if user_id in self.user_translation_modes:
            del self.user_translation_modes[user_id]
        if user_id in self.user_translation_cooldowns:
            del self.user_translation_cooldowns[user_id]
        self.cleanup_private_channel(user)

    def onCmdUserLoggedOut(self, user: User):
        user_id = user.nUserID
        if user_id in self.user_translation_modes:
            del self.user_translation_modes[user_id]
        if user_id in self.user_translation_cooldowns:
            del self.user_translation_cooldowns[user_id]
        if user_id in self.user_speech_settings:
            del self.user_speech_settings[user_id]
        if user_id in self.user_ip_info:
            del self.user_ip_info[user_id]
        self.cleanup_private_channel(user)

    def cleanup_private_channel(self, user: User):
        """Checks if a private channel needs to be deleted."""
        with self.private_channel_lock:
            channel_keys = list(self.private_channels.keys()) 

            for users in channel_keys:
                if ttstr(user.szNickname) in users:
                    self.doRemoveChannel(self.private_channels[users].nChannelID)
                    del self.private_channels[users]

    def track_user_joins(self, user: User):
        user_id = user.nUserID
        if user_id not in self.user_join_timers:
            self.user_join_timers[user_id] = {
                "start_time": time.time(),
                "join_count": 1
            }
            Thread(target=self.monitor_user_joins, args=(user_id,)).start()
        else:
            self.user_join_timers[user_id]["join_count"] += 1

    def monitor_user_joins(self, user_id):
        timer_data = self.user_join_timers[user_id]
        warning_sent = False  # Flag to keep track if warning has been sent
        while time.time() - timer_data["start_time"] < self.bot_config["jail_timer_seconds"]:
            if timer_data["join_count"] >=3 and not warning_sent:
                self.privateMessage(user_id, "Peringatan: Kamu sudah mencoba keluar dari penjara lebih dari 3 kali. Kalau terus spam, kamu akan diblokir. Jangan spam ya!")
                warning_sent=True
            time.sleep(1)
            if timer_data["join_count"] >= self.bot_config["jail_flood_count"]:
                user = self.getUser(user_id)
                if ttstr(user.szUsername)=="guest":
                    self.ban_user(user_id, BanType.BANTYPE_IPADDR)
                else:
                    self.ban_user(user_id, BanType.BANTYPE_USERNAME)
                self.kick_user(user_id)
                self.send_broadcast_message(f"{ttstr(user.szNickname)} diblokir karena berkali-kali mencoba keluar dari penjara.")
                break
        del self.user_join_timers[user_id]

    def split_long_message(self, message, chunk_size=500):
        chunks = []
        while message:
            chunk = message[:chunk_size]
            message = message[chunk_size:]
            if message:
                last_space = chunk.rfind(" ")
                if last_space != -1:
                    # Urutan penting: ambil sisa kata dari chunk ASLI
                    # dulu, baru potong chunk — kalau dibalik, kata yang
                    # terpotong di batas chunk HILANG (bug lama: /search
                    # kehilangan kata, ketahuan tes _send_help 3 Des 2026).
                    message = chunk[last_space + 1:] + message
                    chunk = chunk[:last_space]
            chunks.append(chunk)
        return chunks

    def _send_help(self, user_id):
        """Kirim daftar perintah ke PM pengguna (untuk /help di PM).
        Bantuan SELALU lewat PM supaya channel tidak kebanjiran pesan.
        /help di channel SENGAJA tidak ditangani (perintah Emon 3 Des
        2026: yang di channel biarkan saja, jangan diapa-apain).
        Isi digabung jadi satu teks lalu dipotong per 500 karakter
        (split_long_message) supaya tidak mengirim ~50 PM beruntun:
        kiriman beruntun sebanyak itu rawan kena batas banjir TeamTalk
        dan tidak kebaca screen reader (3 Des 2026: /help di PM Emon
        diam tanpa error di log — 47 perintah = 49 PM beruntun)."""
        lines = ["TeamTalk Utilities",
                 "Oleh tim Blind Masters",
                 "https://blindmasters.org",
                 "",
                 "Perintah yang tersedia:"]
        for command, description in self.commands.items():
            lines.append(f"{command} : {description}")
        # Gabung baris UTUH per PM (<=500 karakter) — jangan potong di
        # tengah baris supaya nama perintah tetap utuh dan kebaca screen
        # reader. Baris tunggal yang lebih dari 500 karakter dipotong
        # pakai split_long_message.
        chunks = []
        current = ""
        for line in lines:
            parts = [line] if len(line) <= 500 else self.split_long_message(line)
            for part in parts:
                if current and len(current) + 1 + len(part) > 500:
                    chunks.append(current)
                    current = part
                else:
                    current = part if not current else current + "\n" + part
        if current:
            chunks.append(current)
        print(f"[help] kirim bantuan ke user {user_id}: {len(chunks)} pesan")
        for chunk in chunks:
            self.privateMessage(user_id, chunk)

    def onCmdUserTextMessage(self, textmessage: TextMessage):
        print(f"Message received: {ttstr(textmessage.szMessage)} from {ttstr(textmessage.szFromUsername)}")
        blacklist = load_blacklist("blacklist.txt")
        pattern = r"\b(" + "|".join(blacklist) + r")\b"

        if textmessage.nMsgType != TextMsgType.MSGTYPE_USER and re.search(pattern, ttstr(textmessage.szMessage), re.IGNORECASE):
            # Filter kata kasar: bot sendiri dan admin dikecualikan.
            sender_username = ttstr(textmessage.szFromUsername)
            sender_is_admin = self.is_admin_user(textmessage.nFromUserID, sender_username)
            if textmessage.nFromUserID == self.getMyUserID() or sender_is_admin:
                pass
            else:
                # Aturan tiga kali: peringatan 1 dan 2, tendang pada yang ke-3.
                sender_id = textmessage.nFromUserID
                count = self.badword_warnings.get(sender_id, 0) + 1
                self.badword_warnings[sender_id] = count
                sender_nickname = ttstr(self.getUser(sender_id).szNickname) if self.getUser(sender_id) else sender_username
                if count < 3:
                    if count == 1:
                        self.send_message(f"Hai {sender_nickname}, jangan pakai kata kasar di sini ya, aku jadi sedih. Ini peringatan 1/3, yuk ngobrol yang baik-baik aja! 💕")
                    else:
                        self.send_message(f"{sender_nickname}, ini peringatan 2/3 ya. Sekali lagi pakai kata kasar, aku terpaksa tendang kamu dari channel. Yuk dijaga omongannya! 💕")
                    return
                # Pelanggaran ke-3: tendang (mode 1) atau ban + tendang (mode 2).
                self.badword_warnings[sender_id] = 0
                streamer=TeamTalk5.VideoCodec()
                streamer.nCodec=1
                self.startStreamingMediaFileToChannel(ttstr(os.path.join("files", "blacklist.wav")), streamer)
                if self.bot_config['blacklist_mode']==1:
                    self.kick_user(textmessage.nFromUserID)
                else:
                    self.ban_user(textmessage.nFromUserID)
                    self.kick_user(textmessage.nFromUserID)
                return

        # Perintah PM tanpa garis miring, ala MediaStreamer: kalau pesan PM
        # diawali kata perintah musik (p, s, n, b, ap, umumkan, u, v, r, d,
        # ulang, acak, suka, favorit, hapusfavorit, lirik, crossfade, eq,
        # cepat), langsung panggil
        # handler-nya (tanpa ubah szMessage, karena handler memecah pesan
        # pakai spasi dan tidak butuh "/" di depannya).
        # Di channel tetap harus pakai "/" seperti biasa.
        if textmessage.nMsgType == TextMsgType.MSGTYPE_USER:
            msg_text = ttstr(textmessage.szMessage).strip()
            if msg_text and not msg_text.startswith("/"):
                first_word = msg_text.split(maxsplit=1)[0].lower()
                if first_word == "p" and len(msg_text.split(maxsplit=1)) > 1:
                    self.handle_youtube_search(textmessage)
                    return
                elif first_word == "p":
                    self.handle_pause(textmessage)
                    return
                elif first_word == "s":
                    self.handle_stop(textmessage)
                    return
                elif first_word == "n":
                    self.handle_next_track(textmessage)
                    return
                elif first_word == "b":
                    self.handle_previous_track(textmessage)
                    return
                elif first_word == "ap":
                    self.handle_autoplay(textmessage)
                    return
                elif first_word == "lupakan":
                    self.handle_forget_autoplay(textmessage)
                    return
                elif first_word == "umumkan":
                    self.handle_music_announce(textmessage)
                    return
                elif first_word == "u":
                    self.handle_play(textmessage)
                    return
                elif first_word == "v":
                    self.handle_change_volume(textmessage)
                    return
                elif first_word == "r":
                    self.handle_recent_history(textmessage)
                    return
                elif first_word == "d":
                    self.get_duration(textmessage)
                    return
                elif first_word == "gl":
                    self.get_video_link(textmessage)
                    return
                elif first_word == "ulang":
                    self.handle_repeat(textmessage)
                    return
                elif first_word == "acak":
                    self.handle_shuffle(textmessage)
                    return
                elif first_word == "suka":
                    self.handle_favorite_add(textmessage)
                    return
                elif first_word == "favorit":
                    self.handle_favorites_list(textmessage)
                    return
                elif first_word == "hapusfavorit":
                    self.handle_favorite_remove(textmessage)
                    return
                elif first_word == "lirik":
                    self.handle_lyrics(textmessage)
                    return
                elif first_word == "crossfade":
                    self.handle_crossfade(textmessage)
                    return
                elif first_word == "eq":
                    self.handle_eq(textmessage)
                    return
                elif first_word == "cepat":
                    self.handle_speed(textmessage)
                    return
                elif first_word == "radio":
                    self.handle_radio(textmessage)
                    return
                elif first_word == "video":
                    self.handle_video(textmessage)
                    return
                elif first_word == "sv":
                    # Pengalih layanan (2 Des 2026, perintah Emon — KHAS
                    # NADIA: sv yt / sv ytm; BUKAN podcast ala
                    # MediaStreamer). "sv" saja tampilkan daftar layanan.
                    self.handle_service(textmessage)
                    return
                elif first_word == "help":
                    self.privateMessage(textmessage.nFromUserID, """TeamTalk Utilities
                Oleh tim Blind Masters
                https://blindmasters.org""")
                    self.privateMessage(textmessage.nFromUserID, "Perintah yang tersedia:")
                    for command, description in self.commands.items():
                        message = f"{command} : {description}"
                        self.privateMessage(textmessage.nFromUserID, message)
                    return

        if textmessage.szMessage.startswith(ttstr("/weather")):
            command, *rest = ttstr(textmessage.szMessage).split(maxsplit=1)
            sender_user_id = textmessage.nFromUserID
            sender_channel_id = self.getUser(sender_user_id).nChannelID

            if rest:
                target_user = self.getUserByName(rest[0])
                if not target_user:
                    if textmessage.nMsgType == 1:
                        self.privateMessage(sender_user_id, f"Pengguna '{rest[0]}' tidak ditemukan.")
                    else:
                        self.send_message(f"Pengguna '{rest[0]}' tidak ditemukan.", sender_channel_id or 0)
                    return
                lookup_user_id = target_user.nUserID
            else:
                lookup_user_id = sender_user_id

            if lookup_user_id in self.user_ip_info:
                country = self.user_ip_info[lookup_user_id]["country"]
                city = self.user_ip_info[lookup_user_id]["city"]
            else:
                country, city = self.get_user_location(lookup_user_id)
                if country and city:
                    self.user_ip_info[lookup_user_id] = {"country": country, "city": city}

            if country and city:
                weather_info = self.get_weather(country, city)
                if textmessage.nMsgType == 1:
                    self.privateMessage(sender_user_id, weather_info)
                else:
                    self.send_message(weather_info, sender_channel_id or 0)

            else:
                error_msg = "Tidak bisa mendapatkan info lokasi."
                if textmessage.nMsgType == 1:
                    self.privateMessage(sender_user_id, error_msg)
                else:
                    self.send_message(error_msg, sender_channel_id or 0)  # handle server messages
        elif textmessage.szMessage.startswith(ttstr("/search")):
            query = ttstr(textmessage.szMessage).split("/search ", 1)[1]
            lang = langdetect.detect(query)
            wikipedia.set_lang(lang)

            try:
                summary = wikipedia.summary(query, sentences=10)

                if isinstance(summary, list):
                    summary = summary[0]

                if len(summary) > 500:
                    chunks = self.split_long_message(summary)
                    for chunk in chunks:
                        self.privateMessage(textmessage.nFromUserID, chunk)
                else:
                    self.privateMessage(textmessage.nFromUserID, summary)

                page_url = wikipedia.page(query).url
                self.privateMessage(textmessage.nFromUserID, f"Tautan Wikipedia: {page_url}")

            except wikipedia.exceptions.PageError:
                self.privateMessage(textmessage.nFromUserID, "Halaman tidak ditemukan di Wikipedia.")
            except wikipedia.exceptions.DisambiguationError as e:
                self.privateMessage(textmessage.nFromUserID, f"Ada beberapa halaman untuk '{query}'. Tolong lebih spesifik ya.")
        elif textmessage.szMessage.startswith(ttstr("/file")):
            query = ttstr(textmessage.szMessage).split("/file ", 1)[1]
            lang = langdetect.detect(query)
            wikipedia.set_lang(lang)

            try:
                filename = os.path.join("files", f"{query}.html")
                with open(filename, "w", encoding="utf-8") as f:
                    f.write(wikipedia.page(query).html())

                self.doSendFile(self.getMyChannelID(), ttstr(filename))

                self.send_message(f"Wikipedia page for '{query}' uploaded as {filename}")

            except wikipedia.exceptions.PageError:
                self.send_message("Halaman tidak ditemukan di Wikipedia.")
            except wikipedia.exceptions.DisambiguationError as e:
                self.send_message(f"Ada beberapa halaman untuk '{query}'. Tolong lebih spesifik ya.")
        elif textmessage.szMessage==ttstr("/reboot") or textmessage.szMessage.startswith(ttstr("/exec")) or textmessage.szMessage.startswith(ttstr("/db ")) or textmessage.szMessage.startswith(ttstr("/udb ")) or textmessage.szMessage.startswith(ttstr("/dk ")) or textmessage.szMessage.startswith(ttstr("/b ")) or textmessage.szMessage.startswith(ttstr("/clear ")) or textmessage.szMessage.startswith(ttstr("/clear")) or textmessage.szMessage.startswith(ttstr("/jail")) or textmessage.szMessage.startswith(ttstr("/unjail")) or textmessage.szMessage.startswith(ttstr("/cn")) or textmessage.szMessage==ttstr("/save") or textmessage.szMessage==ttstr("/jails") or textmessage.szMessage.startswith(ttstr("/cs")) or textmessage.szMessage.startswith(ttstr("/cg")) or textmessage.szMessage.startswith(ttstr("/new")):
            self.handle_admin_commands(textmessage)
        sender = self.getUser(textmessage.nFromUserID)
        user_id = textmessage.nFromUserID
        if textmessage.szMessage.startswith(ttstr("/rate")):
            self.handle_user_command(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/pitch")):
            self.handle_user_command(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/volume")):
            self.handle_user_command(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/voice")):
            self.handle_user_command(textmessage)
        elif textmessage.szMessage==ttstr("/s"):
            self.handle_user_command(textmessage)
        elif textmessage.szMessage == ttstr("/ld"):
            cur = self._speech_settings_for(
                user_id, ttstr(textmessage.szFromUsername)).get(
                    "lang_detection", False)
            new = not cur
            self._set_speech_setting(
                user_id, ttstr(textmessage.szFromUsername),
                "lang_detection", new)
            self.privateMessage(
                user_id,
                "Deteksi bahasa sekarang MATI." if not new
                else "Deteksi bahasa sekarang NYALA.")
        elif textmessage.szMessage.startswith(ttstr("/say")):
            if sender.nChannelID != self.getMyChannelID():
                self.privateMessage(user_id, "Maaf, kamu tidak ada di channel yang sama")
                return

            try:
                text_to_speak = ttstr(textmessage.szMessage).split("/say ", 1)[1]
                if text_to_speak:
                    self.speak(text_to_speak, user_id)
                else:
                    self.privateMessage(user_id, "Tolong tulis teks yang mau dibacakan.")
            except:
                self.privateMessage(user_id, "Tolong tulis teks yang mau dibacakan.")
        elif textmessage.szMessage.startswith(ttstr("'")):
            if sender.nChannelID != self.getMyChannelID():
                self.privateMessage(user_id, "Maaf, kamu tidak ada di channel yang sama")
                return

            try:
                text_to_speak = ttstr(textmessage.szMessage).split("' ", 1)[1]
                if text_to_speak:
                    self.speak(text_to_speak, user_id)
                else:
                    self.privateMessage(user_id, "Tolong tulis teks yang mau dibacakan.")
            except:
                self.privateMessage(user_id, "Tolong tulis teks yang mau dibacakan.")
        elif textmessage.szMessage.startswith(ttstr("/get_voices")) and textmessage.nMsgType==TextMsgType.MSGTYPE_USER:
            self.list_voices_thread(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/private ")) and textmessage.nMsgType==TextMsgType.MSGTYPE_USER:
            self.handle_private_channel(textmessage)
        elif textmessage.szMessage == ttstr("/who") and textmessage.nMsgType==TextMsgType.MSGTYPE_USER:
            self.handle_who_command(textmessage.nFromUserID)
        elif textmessage.szMessage == ttstr("/whoall") and textmessage.nMsgType==TextMsgType.MSGTYPE_USER:
            self.handle_whoall_command(textmessage.nFromUserID)
        elif textmessage.szMessage.startswith(ttstr("/dl")):
            if not self.download_in_progress:
                self.handle_download_command(textmessage)
            else:
                self.privateMessage(textmessage.nFromUserID, "Unduhan sedang berjalan. Mohon tunggu ya.")
        elif textmessage.szMessage.startswith(ttstr("/notify ")):
            self.handle_notify_command(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/unotify ")):
            self.handle_unotify_command(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/pm")):
            self.handle_tell_command(textmessage)
        elif textmessage.szMessage == ttstr("/messages"):
            self.handle_messages_command(textmessage)
        elif textmessage.szMessage == ttstr("/users"):
            self.handle_users_command(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/u ")):
            self.handle_play(textmessage)
        elif textmessage.szMessage == ttstr("/p"):
            self.handle_pause(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/p ")):
            self.handle_youtube_search(textmessage)
        elif textmessage.szMessage==ttstr("/n"):
            self.handle_next_track(textmessage)
        elif textmessage.szMessage==ttstr("/b"):
            self.handle_previous_track(textmessage)
        elif ttstr(textmessage.szMessage).startswith(ttstr("/ap")) and ttstr(textmessage.szMessage)[3:4] in ("", " "):
            # /ap, /ap mix, /ap artist, /ap on, /ap off — argumen diurai
            # di handle_autoplay. "[3:4]" memastikan "/apa" tidak ikut.
            self.handle_autoplay(textmessage)
        elif textmessage.szMessage==ttstr("/lupakan"):
            self.handle_forget_autoplay(textmessage)
        elif textmessage.szMessage==ttstr("/umumkan"):
            self.handle_music_announce(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/ulang")):
            self.handle_repeat(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/acak")):
            self.handle_shuffle(textmessage)
        elif textmessage.szMessage==ttstr("/suka"):
            self.handle_favorite_add(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/favorit")):
            self.handle_favorites_list(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/hapusfavorit")):
            self.handle_favorite_remove(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/lirik")):
            self.handle_lyrics(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/crossfade")):
            self.handle_crossfade(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/eq")):
            self.handle_eq(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/cepat")):
            self.handle_speed(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/radio")):
            self.handle_radio(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/video")):
            # HARUS sebelum "/v" (volume) di bawah — "/video" diawali "/v".
            self.handle_video(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/sv")):
            # Pengalih layanan (2 Des 2026, perintah Emon): "/sv" saja
            # tampilkan daftar layanan, "/sv yt ..." YouTube biasa,
            # "/sv ytm ..." YouTube Musik.
            self.handle_service(textmessage)
        elif textmessage.szMessage.startswith(ttstr("+")):
            self.handle_seek_forward(textmessage)
        elif textmessage.szMessage.startswith(ttstr("-")):
            self.handle_seek_back(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/v")):
            self.handle_change_volume(textmessage)
        elif textmessage.szMessage==ttstr("/gl"):
            self.get_video_link(textmessage)
        elif textmessage.szMessage == ttstr("/myinfo"):
            self.last_command_sender_id = textmessage.nFromUserID
            self.last_command_sender_username = ttstr(textmessage.szFromUsername)
            self.doListUserAccounts(0, 100)
        elif textmessage.szMessage==ttstr("/d"):
            self.get_duration(textmessage)
        elif textmessage.szMessage == ttstr("/r"):
            self.handle_recent_history(textmessage)
        elif textmessage.szMessage.startswith(ttstr("/r ")):
            self.handle_play_from_history(textmessage)
        if textmessage.nMsgType==TextMsgType.MSGTYPE_USER:
            user_id = textmessage.nFromUserID
            if textmessage.szMessage.startswith(ttstr("/help")):
                self._send_help(textmessage.nFromUserID)
            if not ttstr(textmessage.szMessage).startswith(("/", "+", "-", "'")):
                if user_id not in self.user_translation_modes:
                    self.privateMessage(user_id, "Perintah tidak valid. Kirim /help untuk melihat daftar perintah.")
        sender = self.getUser(textmessage.nFromUserID)  # Get the User object of the sender
        if not (textmessage.szFromUsername== self.server_config["username"] and ttstr(sender.szNickname) == self.bot_config["nickname"]):
            if textmessage.szMessage.startswith(ttstr("/t")):
                if time.time() - self.last_t_command_time >= 10:
                    if self.auto_translate:
                        self.auto_translate = False
                        self.send_message("Auto-translate is now OFF.")
                    else:
                        try:
                            _, source_lang, target_lang = ttstr(textmessage.szMessage).split()
                            self.source_lang = source_lang
                            self.target_lang = target_lang
                            self.auto_translate = True
                            self.send_message(f"Auto-translate is now ON: {source_lang} -> {target_lang}")
                        except ValueError:
                            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /t [bahasa_asal] [bahasa_tujuan]")
                    self.last_t_command_time = time.time()  # Update last command time
                else:
                    self.privateMessage(textmessage.nFromUserID, "Mohon tunggu 10 detik sebelum memakai perintah /t lagi.")
            elif self.auto_translate and (textmessage.nMsgType == TextMsgType.MSGTYPE_CHANNEL or textmessage.nMsgType == TextMsgType.MSGTYPE_BROADCAST):
                self.translation_pool.submit(self._translate_and_send, textmessage)
        if textmessage.nMsgType ==1:
            user_id = textmessage.nFromUserID
            if textmessage.szMessage == ttstr("/pt"):
                if user_id in self.user_translation_modes:
                    del self.user_translation_modes[user_id]
                    self.privateMessage(user_id, "Mode terjemahan pribadi dimatikan.")
                else:
                    self.privateMessage(user_id, "Mode terjemahan pribadi sedang tidak aktif.")
            elif textmessage.szMessage.startswith(ttstr("/pt ")):
                try:
                    _, source_lang, target_lang = ttstr(textmessage.szMessage).split()
                    self.user_translation_modes[user_id] = {
                        "source": source_lang,
                        "target": target_lang,
                    }
                    self.privateMessage(user_id, f"Mode terjemahan pribadi dinyalakan: {source_lang} -> {target_lang}")
                except ValueError:
                    self.privateMessage(user_id, "Perintah tidak valid. Cara pakai: /pt [bahasa_asal] [bahasa_tujuan]")
            elif user_id in self.user_translation_modes:
                if user_id in self.user_translation_cooldowns:
                    if time.time() - self.user_translation_cooldowns[user_id] < 1.3:
                        return
                self.user_translation_cooldowns[user_id] = time.time()

                self.translate_and_send_private_message(textmessage, user_id)
        else:
            super().onCmdUserTextMessage(textmessage)

    def translate_and_send_private_message(self, textmessage, user_id):
        user = self.getUser(user_id)
        channel_id=user.nChannelID
        translation_mode = self.user_translation_modes[user_id]
        try:
            translated = GoogleTranslator(
                source=translation_mode["source"], target=translation_mode["target"]
            ).translate(ttstr(textmessage.szMessage))
            if channel_id is not self.getMyChannelID():
                del self.user_translation_modes[user_id]
                self.privateMessage(user_id, "Maaf, mode ini hanya bisa dinyalakan kalau bot dan kamu ada di channel yang sama")
            else:
                self.send_message(f"{ttstr(user.szNickname)} says: {translated}")
        except ValueError as e:
            self.privateMessage(user_id, f"Maaf: Bahasa tidak didukung ({e})")
            del self.user_translation_modes[user_id]  # Disable mode on error

    def _perkeras_file_tts(self, path, user_id):
        """Kerahkan file TTS dengan ffmpeg (rantai sama seperti musik).

        Kembalikan path file hasil proses (mis. files/speech_loud.mp3).
        Kalau ffmpeg gagal / file hasil kosong, kembalikan path asli +
        PM (TTS tetap jalan, cuma tidak dikeraskan) — jangan pernah
        matikan TTS gara-gara pengerasan gagal.
        """
        base, ext = os.path.splitext(path)
        loud_path = base + "_loud" + ext
        try:
            result = subprocess.run(
                ["ffmpeg", "-y", "-i", path,
                 "-af", _TTS_AUDIO_FILTER,
                 "-c:a", "libmp3lame", "-q:a", "4", loud_path],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=30)
            if (result.returncode == 0 and os.path.exists(loud_path)
                    and os.path.getsize(loud_path) > 0):
                print(f"[tts] perkeras ok: {path} -> {loud_path} "
                      f"({os.path.getsize(loud_path)} byte, ffmpeg rc=0)")
                return loud_path
            print(f"[tts] perkeras gagal: ffmpeg rc={result.returncode}, "
                  f"hasil {'ada' if os.path.exists(loud_path) else 'tidak ada'} "
                  f"({path}); pakai file asli")
        except Exception as e:
            print(f"[tts] perkeras gagal: exception {e} ({path}); pakai file asli")
        print(f"[tts] perkeras gagal ({path}); pakai file asli tanpa dikeraskan")
        self.privateMessage(user_id, "Suara gagal dikeraskan, memakai suara biasa.")
        return path

    def _tts_settings_path(self):
        """Path file pengaturan TTS (tts_settings.json di root proyek,
        di samping TTUtilities.py — ikut ke GitHub + image deploy)."""
        return os.path.join(
            os.path.dirname(os.path.abspath(__file__)), _TTS_SETTINGS_FILE)

    def _load_tts_settings(self):
        """Muat pengaturan TTS dari tts_settings.json ke
        _tts_settings_by_name (kunci username, tahan restart +
        reconnect). Dipanggil sekali saat startup. Nilai divalidasi +
        di-clamp ke rentang perintahnya; isi rusak -> mulai kosong
        (bawaan Gadis, volume 1.0) supaya bot tetap jalan."""
        self._tts_settings_by_name = {}
        path = self._tts_settings_path()
        try:
            if not os.path.exists(path):
                print("[tts-settings] tidak ada file, mulai kosong "
                      "(bawaan Gadis, volume 1.0)")
                return
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                print("[tts-settings] isi file bukan dict, mulai kosong")
                return
            for name, s in data.items():
                if not isinstance(name, str) or not name \
                        or not isinstance(s, dict):
                    continue
                clean = {}
                if isinstance(s.get("voice"), str) and s["voice"]:
                    clean["voice"] = s["voice"]
                if "rate" in s:
                    try:
                        clean["rate"] = max(-100, min(100, int(s["rate"])))
                    except (TypeError, ValueError):
                        pass
                if "pitch" in s:
                    try:
                        clean["pitch"] = max(-100, min(100, int(s["pitch"])))
                    except (TypeError, ValueError):
                        pass
                if "volume" in s:
                    try:
                        clean["volume"] = max(0.1, min(1.0, float(s["volume"])))
                    except (TypeError, ValueError):
                        pass
                if isinstance(s.get("lang_detection"), bool):
                    clean["lang_detection"] = s["lang_detection"]
                if clean:
                    self._tts_settings_by_name[name] = clean
            print(f"[tts-settings] dimuat: {len(self._tts_settings_by_name)} "
                  f"pengguna dari {path}: "
                  f"{json.dumps(self._tts_settings_by_name, ensure_ascii=False, sort_keys=True)}")
        except (OSError, ValueError) as e:
            print(f"[tts-settings] gagal dibaca ({e}); mulai kosong")
            self._tts_settings_by_name = {}

    def _save_tts_settings(self):
        """Tulis _tts_settings_by_name ke tts_settings.json (atomik
        .tmp + os.replace, pola sama seperti favorites.txt) + catat
        isinya ke log supaya sebelum deploy bisa disinkronkan dari
        log live bot (baris '[tts-settings] disimpan: {...}')."""
        path = self._tts_settings_path()
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._tts_settings_by_name, f,
                          ensure_ascii=False, indent=2, sort_keys=True)
            os.replace(tmp, path)
            print(f"[tts-settings] disimpan: "
                  f"{json.dumps(self._tts_settings_by_name, ensure_ascii=False, sort_keys=True)}")
        except OSError as e:
            print(f"[tts-settings] gagal disimpan ({e})")

    def _speech_settings_for(self, user_id, username=None):
        """Pengaturan TTS efektif buat user_id: cache user_id dulu,
        kalau kosong cari di penyimpanan username (tahan restart +
        reconnect — user_id TeamTalk berubah tiap login), lalu salin
        ke cache. Kembalikan {} kalau tidak ada di mana-mana (bawaan
        Gadis, volume 1.0)."""
        cached = self.user_speech_settings.get(user_id)
        if cached:
            return cached
        name = username
        if not name:
            try:
                u = self.getUser(user_id)
                name = ttstr(u.szUsername) if u is not None else None
            except Exception:
                name = None
        if name:
            stored = self._tts_settings_by_name.get(name)
            if stored:
                self.user_speech_settings[user_id] = dict(stored)
                return self.user_speech_settings[user_id]
        return {}

    def _set_speech_setting(self, user_id, username, key, value):
        """Ubah satu pengaturan TTS: tulis ke cache user_id +
        penyimpanan username, lalu simpan file (tahan restart dan —
        sesudah disinkronkan ke repo sebelum deploy — tahan redeploy).
        Dipakai semua perintah pengubah suara (/voice /rate /pitch
        /volume /ld)."""
        self.user_speech_settings.setdefault(user_id, {})[key] = value
        if username:
            self._tts_settings_by_name.setdefault(username, {})[key] = value
            self._save_tts_settings()

    def _umumkan_lagu(self, nama, judul, user_id):
        """Umumkan lagu yang mau diputar pakai TTS (suara Gadis).

        Dipanggil SEBELUM play_stream supaya pengumuman selesai
        sebelum musik bunyi (ekstraksi ~12 detik memberi jendela;
        speak jalan di thread sendiri jadi tidak menunda musik).
        Hanya untuk lagu yang diminta pakai /p (Emon 2 Des 2026:
        pengumuman cuma sekali pas /p, JANGAN bunyi kalau lagu
        ganti otomatis/autoplay atau pas tekan N/B).
        nama = nickname peminta. Kalimat dipilih acak dari
        _ANNOUNCE_REQUESTED. Hanya umumkan kalau user_id ada di
        channel bot (supaya tidak buang sintesis sia-sia); kalau
        tidak ada, diam saja.

        KEMBALIAN (3 Des 2026): threading.Event yang disetel saat
        pengumuman MULAI di-stream, atau None kalau tidak ada
        pengumuman. _on_search_results menunggu event ini (maks
        _TTS_ANNOUNCE_WAIT_SECS) supaya musik tidak menabrak
        pengumuman yang kini mulai cepat (~4-6 dtk).
        """
        if not judul or not nama:
            return None
        teks = random.choice(_ANNOUNCE_REQUESTED).format(
            nama=nama, judul=judul)
        try:
            if user_id != self.getMyUserID():
                user = self.getUser(user_id)
                if user is None or user.nChannelID != self.getMyChannelID():
                    print(f"[tts] pengumuman dilewati: peminta (user={user_id}) "
                          "tidak di channel bot")
                    return None
        except Exception as e:
            print(f"[tts] pengumuman dilewati: gagal cek channel ({e})")
            return None
        print(f"[tts] pengumuman: {teks!r}")
        ev = threading.Event()
        self.speak(teks, user_id, started_event=ev)
        return ev

    def speak(self, text_to_speak, user_id, filename="speech.mp3",
              started_event=None):
        """Handles speech synthesis in a separate thread using asyncio.run().
        started_event (threading.Event, opsional): disetel _speak saat
        pengumuman/suara MULAI di-stream — dipakai _on_search_results
        supaya musik menunggu pengumuman mulai dulu."""
        print(f"[tts] speak: user={user_id} teks={text_to_speak[:60]!r}")
        def run_speech_synthesis():
            asyncio.run(self._speak(text_to_speak, user_id, filename,
                                    started_event=started_event))

        if self.speech_thread is not None and self.speech_thread.is_alive():
            self.speech_thread.join()

        self.speech_thread = Thread(target=run_speech_synthesis)
        self.speech_thread.start()

    async def _speak(self, text_to_speak, user_id, language="en-us", filename="speech.mp3",
                     started_event=None):
        """Asynchronous speech synthesis logic."""
        try:
            user_settings = self._speech_settings_for(user_id)
            voice_name = user_settings.get("voice")
            rate = user_settings.get("rate", 0)
            pitch = user_settings.get("pitch", 0)
            volume = user_settings.get("volume", 1.0)
            lang_detection = user_settings.get("lang_detection", False)
            print(f"[tts] _speak mulai: user={user_id} suara="
                  f"{voice_name or _DEFAULT_TTS_VOICE} rate={rate} "
                  f"pitch={pitch} volume={volume} "
                  f"deteksi_bahasa={lang_detection} "
                  f"teks={text_to_speak[:60]!r}")

            if lang_detection:
                try:
                    detected_lang = langdetect.detect(text_to_speak)
                    voices = await self.speech_engine.get_voices_list()
                    matching_voices = [voice for voice in voices if voice["Locale"].lower().startswith(detected_lang)]
                    if matching_voices:
                        voice_name = random.choice(matching_voices)["ShortName"]
                        self.privateMessage(user_id, f"Memakai suara untuk {detected_lang}: {voice_name}")
                    else:
                        tts = gTTS(text=text_to_speak, lang=detected_lang)
                        tts.save(os.path.join("files", filename))
                        self.privateMessage(user_id, f"Bahasa yang terdeteksi ({detected_lang}) tidak tersedia di Edge TTS, memakai gTTS.")
                        print(f"[tts] deteksi bahasa: {detected_lang} tidak ada di Edge TTS, memakai gTTS")
                        path_suara = self._perkeras_file_tts(os.path.join("files", filename), user_id)
                        streamer = TeamTalk5.VideoCodec()
                        streamer.nCodec = 1
                        user = self.getUser(user_id)
                        channel_id = user.nChannelID
                        if channel_id == self.getMyChannelID():
                            print(f"[tts] streaming ke channel: {path_suara}")
                            if started_event is not None:
                                started_event.set()
                            self.startStreamingMediaFileToChannel(ttstr(path_suara), streamer)
                        else:
                            print(f"[tts] streaming dilewati: user tidak di channel bot "
                                  f"(channel={channel_id})")
                            pass
                        return

                except langdetect.lang_detect_exception.LangDetectException:
                    self.privateMessage(user_id, "Deteksi bahasa gagal. Memakai suara bawaan.")

            # SELALU setel ulang keempatnya (3 Des 2026): speech_engine
            # dipakai bersama semua pengguna; kalau cuma disetel saat
            # beda dari bawaan, nilai dari sintesis pengguna lain
            # (mis. volume 0.3) akan MENEMPEL dan membuat TTS pengguna
            # bawaan ikut pelan/beda — salah satu tersangka kenapa
            # /say tiba-tiba kecil padahal pengaturannya bawaan.
            await self.speech_engine.set_voice(
                voice_name or _DEFAULT_TTS_VOICE)
            await self.speech_engine.set_rate(rate)
            await self.speech_engine.set_pitch(pitch)
            await self.speech_engine.set_volume(volume)

            # Sintesis utama via Edge TTS (suara Gadis). Kalau gagal
            # (mis. Microsoft menolak seperti 403 MSSpeech 2 Des 2026),
            # jatuh ke gTTS supaya suara tetap keluar — jangan diam
            # tanpa balasan seperti dulu.
            bytes_written = 0
            try:
                print(f"[tts] sintesis Edge TTS mulai: "
                      f"suara={voice_name or _DEFAULT_TTS_VOICE}")
                bytes_written = await self.speech_engine.synthesize(text_to_speak, os.path.join("files", filename))
                print(f"[tts] sintesis Edge TTS selesai: {bytes_written} "
                      f"byte -> files/{filename}")
            except Exception as e:
                print(f"[tts] sintesis Edge TTS gagal ({e}); fallback gTTS")
                bytes_written = 0
            if bytes_written <= 0:
                print("[tts] Edge TTS tidak menghasilkan audio; fallback gTTS")
                self.privateMessage(user_id, "Edge TTS gagal, memakai gTTS.")
                try:
                    fallback_lang = "id"
                    if lang_detection:
                        try:
                            fallback_lang = langdetect.detect(text_to_speak)
                        except Exception:
                            fallback_lang = "id"
                    tts = gTTS(text=text_to_speak, lang=fallback_lang)
                    tts.save(os.path.join("files", filename))
                    bytes_written = os.path.getsize(os.path.join("files", filename))
                    print(f"[tts] sintesis gTTS selesai: {bytes_written} "
                          f"byte (lang={fallback_lang}) -> files/{filename}")
                except Exception as e:
                    print(f"[tts] sintesis gTTS gagal juga ({e})")
                    self.privateMessage(user_id, "Maaf, suara gagal dibuat, coba lagi nanti.")
                    return

            if bytes_written > 0:
                # Keraskan dulu (rantai sama seperti musik) baru stream.
                path_suara = self._perkeras_file_tts(os.path.join("files", filename), user_id)
                streamer = TeamTalk5.VideoCodec()
                streamer.nCodec = 1
                user = self.getUser(user_id)
                channel_id = user.nChannelID
                if channel_id == self.getMyChannelID():
                    print(f"[tts] streaming ke channel: {path_suara}")
                    if started_event is not None:
                        started_event.set()
                    self.startStreamingMediaFileToChannel(ttstr(path_suara), streamer)
                else:
                    print(f"[tts] streaming dilewati: user tidak di channel bot "
                          f"(channel={channel_id})")
                    pass  # Handle cases where bot and user are not in the same channel

        except Exception as e:
            print(f"[tts] _speak gagal: {e}")
            self.privateMessage(user_id, f"Maaf, terjadi kesalahan: {e}")
        finally:
            # Lepaskan penunggu pengumuman (mis. _on_search_results)
            # dalam segala kondisi — gagal TTS tidak boleh menahan
            # musik sampai timeout penuh.
            if started_event is not None:
                started_event.set()

    def list_voices_thread(self, textmessage: TextMessage):
        """Handles the /voices command in a separate thread to run asynchronously."""
        user_id = textmessage.nFromUserID
        def run_list_voices():
            asyncio.run(self._list_voices(textmessage))

        if self.voice_thread is not None and self.voice_thread.is_alive():
            self.voice_thread.join()

        self.voice_thread = Thread(target=run_list_voices)
        self.voice_thread.start()

    async def _list_voices(self, textmessage: TextMessage):
        """Asynchronous logic for listing voices."""
        user_id = textmessage.nFromUserID
        voices = await self.speech_engine.get_voices_list()
        if textmessage.szMessage.startswith(ttstr("/get_voices ")):
            lang_code = ttstr(textmessage.szMessage).split("/get_voices ", 1)[1].strip()
            for voice in voices:
                if voice["Locale"].lower().startswith(lang_code): 
                    self.privateMessage(user_id, f"Nama: {voice['FriendlyName']}, Nama pendek: {voice['ShortName']}, Bahasa: {voice['Locale']}")
        else:
            for voice in voices:
                self.privateMessage(user_id, f"Nama: {voice['FriendlyName']}, Nama pendek: {voice['ShortName']}, Bahasa: {voice['Locale']}")

    def execute_ssh_command(self, textmessage: TextMessage, hostname, port, username, password, command):
        ssh_client = paramiko.SSHClient()
        ssh_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            ssh_client.connect(self.ssh_config["hostname"], self.ssh_config["port"], username=self.ssh_config["username"], password=self.ssh_config["password"])
            stdin, stdout, stderr = ssh_client.exec_command(command)
            output = stdout.read().decode()
            error = stderr.read().decode()
            if error:
                print(f"Error: {error}")
            else:
                print(f"Output: {output}")
                sender_id = textmessage.nFromUserID
                user = self.getUser(sender_id)
                self.privateMessage(textmessage.nFromUserID, output)
        except Exception as e:
            print(f"SSH connection error: {e}")
        finally:
            ssh_client.close()

    def get_user_location(self, user_id):
        user = self.getUser(user_id)
        if user is None:
            return None, None

        ip_address = ttstr(user.szIPAddress)
        base_url = f"http://ip-api.com/json/{ip_address}"
        params = {
            "fields": "status,message,country,city",
        }

        try:
            response = requests.get(base_url, params=params)
            response.raise_for_status()
            data = response.json()

            if data.get("status") == "success":
                country = data.get("country")
                city = data.get("city")
                return country, city
            elif data.get("status") == "fail":
                print(f"Error getting location: {data.get('message')} for IP: {ip_address}")
                return None, None


        except requests.exceptions.RequestException as e:
            print(f"Error getting location: {e} for IP: {ip_address}")
            return None, None

    def get_weather(self, country_name, city):
        base_url = "http://api.weatherapi.com/v1/forecast.json"
        params = {
            "key": self.weather_config,
            "q": f"{city}, {country_name}",
            "days": 1
        }

        try:
            response = requests.get(base_url, params=params)
            response.raise_for_status()

            data = response.json()
            current = data["current"]
            forecast = data["forecast"]["forecastday"][0]["day"]
            current_time_str = data["location"]["localtime"]
            current_time = datetime.strptime(current_time_str, "%Y-%m-%d %H:%M")
            current_hour = current_time.hour
            forecast_hour = data["forecast"]["forecastday"][0]["hour"][current_hour]

            temperature = current["temp_c"]
            condition = current["condition"]["text"]
            feels_like = current["feelslike_c"]
            wind_speed = current["wind_kph"]
            cloudiness = current["cloud"]
            humidity = current["humidity"]
            time=data["location"]["localtime"]
            visibility=current["vis_km"]
            precip_mm = current["precip_mm"]
            windchill_c = forecast_hour["windchill_c"]
            chance_of_rain = forecast["daily_chance_of_rain"]
            gust_kph = current["gust_kph"]

            return f"Cuaca saat ini di {city}, {country_name} adalah {temperature}\u00B0C, {condition}. \nSuhu yang dirasakan {feels_like} derajat C, kecepatan angin {wind_speed} kilometer per jam, hembusan angin {gust_kph} kilometer per jam, angin dingin {windchill_c}\u00B0C, curah hujan {precip_mm} mm, \nKeawanan {cloudiness}%. Kemungkinan hujan {chance_of_rain}%, dan jarak pandang mencapai {visibility} kilometer. Kelembapan {humidity}%, \nWaktu saat ini {time}."
        except requests.exceptions.RequestException as e:
            return f"Gagal mengambil data cuaca: {e}"
        except KeyError as e:
            print(f"KeyError in get_weather: {e}. Check API response:")
            print(data)
            return "Maaf: Data cuaca yang diterima tidak valid."

    def handle_private_channel(self, textmessage: TextMessage):
        try:
            _, second_name = ttstr(textmessage.szMessage).split(" ", 1)
            sender = self.getUser(textmessage.nFromUserID)
            sender_name = sender.szNickname

            if second_name:
                self.create_private_channel(sender_name, second_name)
            else:
                self.privateMessage(textmessage.nFromUserID, "Tolong tulis nama pengguna.")

        except ValueError:
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /private <nama_kedua>")

    def create_private_channel(self, sender_name, second_name):
        """Creates a private channel for two users."""
        sender_name=ttstr(sender_name)
        with self.private_channel_lock:
            for users in self.private_channels.keys():
                if sender_name in users or second_name in users:
                    self.privateMessage(self.getUserByName(sender_name).nUserID, f"Kamu atau {second_name} sudah ada di channel pribadi.")
                    return

            password = self.generate_password()

            channel = Channel()
            channel.nParentID = self.getRootChannelID()
            channel.szName = ttstr(f"Private Channel for {sender_name} and {second_name}")
            channel.szPassword = ttstr(password)
            channel.bPassword = True
            channel.uChannelType = ChannelType.CHANNEL_HIDDEN
            channel.nMaxUsers = 2
            channel.audiocodec.nCodec = Codec.OPUS_CODEC
            channel.audiocodec.opus.nBitRate = 96000
            channel.audiocodec.u.opus.nSampleRate = 48000
            channel.audiocodec.u.opus.nChannels = 2
            channel.audiocodec.opus.nFrameSizeMSec = 20
            channel.audiocodec.u.opus.nTxIntervalMSec = 20
            channel.audiocodec.u.opus.nApplication = OPUS_APPLICATION_VOIP

            sender_user_id = self.getUserByName(sender_name).nUserID
            try:
                second_user_id = self.getUserByName(second_name).nUserID
            except:
                self.privateMessage(sender_user_id, f"Pengguna {second_name} tidak ditemukan.")
                return

            self.doMakeChannel(channel)

            self.private_channels[(sender_name, second_name)] = channel
            self.private_channels[(second_name, sender_name)] = channel 

            channel_id=self.getChannelIDFromPath(ttstr(f"/Private Channel for {sender_name} and {second_name}"))

            self.privateMessage(sender_user_id, f"Kata sandi channel pribadi: {password}")
            self.privateMessage(second_user_id, f"Kata sandi channel pribadi: {password}")
            while True:
                channel_id=self.getChannelIDFromPath(ttstr(f"/Private Channel for {sender_name} and {second_name}"))
                if channel_id==0:
                    continue
                else:
                    break
            self.doMoveUser(sender_user_id, channel_id)
            self.doMoveUser(second_user_id, channel_id)
            self.doChannelOp(sender_user_id, channel_id, bMakeOperator=True)
            self.doChannelOp(second_user_id, channel_id, bMakeOperator=True)

    def onCmdChannelNew(self, channel: Channel):
        blacklist = load_blacklist("blacklist.txt")
        pattern = r"\b(" + "|".join(blacklist) + r")\b"

        if re.search(pattern, ttstr(channel.szName), re.IGNORECASE) or re.search(pattern, ttstr(channel.szTopic), re.IGNORECASE):
            self.doRemoveChannel(channel.nChannelID)
            return

    def handle_who_command(self, user_id):
        if user_id not in self.user_ip_info:
            users = self.getServerUsers()
            for user in users:
                current_user_id = user.nUserID
                if current_user_id not in self.user_ip_info:
                    country, city = self.get_user_location(current_user_id)
                    if country and city:
                        self.user_ip_info[current_user_id] = {
                            "country": country,
                            "city": city,
                        }
                    else:
                        print(f"Cannot identify country and city for user ID: {current_user_id}")

        if user_id in self.user_ip_info:
            user_country = self.user_ip_info[user_id]["country"]
            count = 0
            for info in self.user_ip_info.values():
                if info["country"] == user_country:
                    count += 1
            if count == 1:
                self.privateMessage(user_id, f"Kamu satu-satunya dari {user_country}.")
            else:
                self.privateMessage(user_id, f"Ada {count} pengguna dari {user_country}.")
        else:
            self.privateMessage(user_id, "Maaf, info negaramu tidak tersedia.")

    def handle_whoall_command(self, user_id):
        if not self.user_ip_info:
            users = self.getServerUsers()
            for user in users:
                current_user_id = user.nUserID
                if current_user_id not in self.user_ip_info:
                    country, city = self.get_user_location(current_user_id)
                    if country and city:
                        self.user_ip_info[current_user_id] = {
                            "country": country,
                            "city": city,
                        }
                    else:
                        print(f"Cannot identify country and city for user ID: {current_user_id}")

        country_counts = {}
        for info in self.user_ip_info.values():
            country = info["country"]
            if country in country_counts:
                country_counts[country] += 1
            else:
                country_counts[country] = 1

        if country_counts:
            message = "Saat ini: "
            for country, count in country_counts.items():
                message += f"Ada {count} pengguna dari {country}, "
            self.privateMessage(user_id, message[:-2])
        else:
            self.privateMessage(user_id, "Tidak ada info negara untuk para pengguna.")

    def handle_download_command(self, textmessage: TextMessage):
        user_id = textmessage.nFromUserID
        user=self.getUser(user_id)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return

        try:
            _, link = ttstr(textmessage.szMessage).split(" ", 1)
            threading.Thread(target=self._download_and_upload, args=(user_id, link)).start()

        except ValueError:
            if self.player.current_link is not None:
                threading.Thread(target=self._download_and_upload, args=(user_id, self.player.current_link)).start()
                self.privateMessage(user_id, f"Mengunduh: {self.player._media_title}")
            else:
                self.privateMessage(user_id, "Perintah tidak valid. Cara pakai: /dl <tautan_youtube>")

    def _download_and_upload(self, user_id, link):
        """Downloads and uploads the audio file in a separate thread."""
        self.download_in_progress = True
        self.privateMessage(user_id, "Mengunduh audio. Mohon tunggu ya...")

        try:
            ydl_opts = {
                'format': 'bestaudio[ext=m4a]/bestaudio/best',
                'outtmpl': os.path.join("files", "%(title)s.%(ext)s"),
                "username": "oauth2",
                "password": "''",
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([link])

            audio_info = ydl.extract_info(link, download=False)
            filename = ydl.prepare_filename(audio_info)

            channel_id = self.getUser(user_id).nChannelID
            self.doSendFile(channel_id, ttstr(filename))
            filename_only = os.path.basename(filename)

            self.privateMessage(user_id, f"Berkas {filename_only} berhasil diunduh. Mengunggah ke server...")
            if self.bot_config['video_deletion_timer'] != 0:
                self.upload_timers[filename] = threading.Timer(self.bot_config['video_deletion_timer'] * 60, self.delete_uploaded_file, args=(filename, channel_id))
                self.upload_timers[filename].start()

        except Exception as e:
            self.privateMessage(user_id, f"Gagal mengunduh atau mengunggah: {str(e)}")

        finally:
            self.download_in_progress = False

    def delete_uploaded_file(self, filename, channel_id):
        """Deletes the uploaded audio file after 10 minutes."""
        try:
            os.remove(filename)
            file_id = self.get_file_id_by_name(channel_id, os.path.basename(filename)) 
            if file_id:
                self.doDeleteFile(channel_id, file_id) 
            del self.upload_timers[filename]
        except Exception as e:
            print(f"Error deleting file: {str(e)}")

    def get_file_id_by_name(self, channel_id, filename):
        """Gets the file ID from the TeamTalk server based on filename."""
        files = self.getChannelFiles(channel_id)
        for file in files:
            if ttstr(file.szFileName) == filename:
                return file.nFileID
        return None

    def handle_play(self, textmessage: TextMessage):
        user=self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return

        try:
            _, link = ttstr(textmessage.szMessage).split(" ", 1)
            link = (link or "").strip()
            if not link:
                raise ValueError("tautan kosong")
            # /u menimpa lagu yang sedang diputar (perilaku lama).
            self._play_url(textmessage, link)
        except ValueError:
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /u <tautan>")

    def _play_url(self, textmessage: TextMessage, url):
        """Putar dari tautan (dipakai /p dan /u): playlist YouTube ->
        _play_playlist; Spotify -> oEmbed lalu cari di YouTube;
        SoundCloud / TikTok / YouTube / stream langsung -> putar
        langsung lewat yt-dlp. INTERUPSI (2 Des 2026, perintah Emon):
        /p dan /u langsung gantiin lagu yang sedang jalan — JANGAN
        nolak. Yang berhentiin dikerjakan _interrupt_current tepat
        sebelum tautannya diputar (playlist: di thread-nya sesudah
        daftar siap; Spotify: di _on_search_results)."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        url = (url or "").strip()
        if not url:
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /u <tautan>")
            return
        self._last_music_requester_id = textmessage.nFromUserID
        # Tautan playlist: putar playlist utuh (semua lagunya masuk antrean).
        if "list=" in url:
            self._play_playlist(textmessage, url)
            return
        # Tautan Spotify: ambil judul+artis lewat oEmbed (gratis, tanpa
        # kunci), lalu cari di YouTube — yt-dlp tidak bisa mengambil
        # audio Spotify langsung.
        if "open.spotify.com/" in url.lower():
            self._play_spotify_link(textmessage, url)
            return
        # SoundCloud / TikTok / YouTube / stream langsung: yt-dlp yang
        # mengekstrak (play_stream langsung ke tautannya).
        self._interrupt_current("music")
        self.player.current_link = url
        self.enableVoiceTransmission(True)
        self.player.play_stream(url, by_user=True)
        if textmessage.nMsgType == TextMsgType.MSGTYPE_USER:
            self.privateMessage(textmessage.nFromUserID, f"Memutar dari tautan: {self.player._media_title}")
        elif self.music_announce:
            self.send_message(f"{ttstr(user.szNickname)} meminta memutar dari tautan")
        self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar: {self.player._media_title}"))

    def _play_spotify_link(self, textmessage: TextMessage, url):
        """Tautan Spotify: ambil judul + artis lewat oEmbed (gratis,
        tanpa kunci) di thread latar, lalu cari di YouTube dan putar.
        Kalau oEmbed gagal / tidak ketemu di YouTube, balas ramah."""
        user_id = textmessage.nFromUserID
        self.privateMessage(user_id, "Mencari lagu Spotify-nya di YouTube, tunggu sebentar ya 🎵")

        def _worker():
            try:
                artist, title = resolve_spotify_link(url)
            except Exception as e:
                print(f"[spotify] resolve gagal ({e})")
                artist, title = None, None
            if not title:
                self.privateMessage(user_id, "Tautan Spotify-nya nggak bisa dibaca, coba tautan lain ya.")
                return
            query = f"{artist} {title}".strip() if artist else title
            # Tautan Spotify = pilihan eksplisit user: JANGAN tolak
            # skornya (check_threshold=False) — judulnya dari Spotify
            # sendiri, jadi kalaupun skornya rendah tetap dicoba.
            self._search_and_play(textmessage, query, check_threshold=False)

        threading.Thread(target=_worker, daemon=True).start()

    def _play_playlist(self, textmessage: TextMessage, link):
        """Putar playlist YouTube utuh: semua lagunya masuk antrean
        (maks 50), lagu pertama langsung bunyi. Ekstraksi flat di
        thread latar (tidak menghentikan lagu yang sedang diputar
        sampai daftarnya siap). Konfirmasi jumlah lagu ke PM."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        self._last_music_requester_id = textmessage.nFromUserID
        sender = ttstr(textmessage.szFromUsername)
        self.privateMessage(textmessage.nFromUserID, "Mengambil playlist, tunggu sebentar ya 🎵")
        # Antrean ini milik yang memerintah (per pengguna).
        self.player.set_search_user(sender)

        def _playlist_thread():
            try:
                pl_title, entries, truncated = self.player.extract_playlist(link)
            except Exception as e:
                print(f"[playlist] gagal ({e})")
                self.privateMessage(textmessage.nFromUserID, "Playlist-nya nggak bisa diambil, coba tautan lain ya.")
                return
            if not entries:
                self.privateMessage(textmessage.nFromUserID, "Playlist-nya kosong atau nggak bisa diambil, coba tautan lain ya.")
                return
            self.player.search_results = entries
            self.player.current_search_index = 0
            self.player.save_search_user()
            first = entries[0]
            # INTERUPSI (2 Des 2026, perintah Emon): kalau ada lagu/
            # video/radio yang sedang jalan, hentikan dulu baru putar
            # playlistnya. (Daftar sudah pasti ada di titik ini, jadi
            # tidak ada lagu yang berhenti sia-sia.)
            self._interrupt_current("music")
            self.player.current_link = first["link"]
            self.enableVoiceTransmission(True)
            self.player.play_stream(first["link"], by_user=True)
            self._maybe_fetch_recommendations()
            self._prefetch_upcoming()
            total = len(entries)
            title_part = f"Playlist {pl_title} " if pl_title else "Playlist "
            extra = " (cuma 50 pertama yang diambil)" if truncated else ""
            self.privateMessage(textmessage.nFromUserID, f"{title_part}ditambah: {total} lagu 🎵{extra}")
            self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar: {self.player._media_title}"))

        threading.Thread(target=_playlist_thread, daemon=True).start()

    def _play_favorite(self, textmessage: TextMessage, query):
        """Putar lagu favorit: '/p favorit' (tanpa nomor) menampilkan
        daftar favorit; '/p favorit <nomor>' memutar favorit nomor itu
        (antrean jadi daftar favorit, mulai dari nomor itu). INTERUPSI
        (2 Des 2026, perintah Emon): /p favorit langsung gantiin lagu
        yang sedang jalan — JANGAN nolak."""
        parts = (query or "").strip().split()
        if len(parts) == 1:
            self.handle_favorites_list(textmessage)
            return
        try:
            num = int(parts[1])
        except (ValueError, IndexError):
            self.privateMessage(textmessage.nFromUserID, "Cara pakai: /p favorit <nomor> (lihat nomornya di /favorit)")
            return
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        self._last_music_requester_id = textmessage.nFromUserID
        favs = self.player.favorites.list_all()
        if not favs:
            self.privateMessage(textmessage.nFromUserID, "Favorit kamu masih kosong, coba /suka dulu buat nandain lagu kesayanganmu.")
            return
        if not (1 <= num <= len(favs)):
            self.privateMessage(textmessage.nFromUserID, "Nomor favorit nggak ada, coba /favorit dulu ya.")
            return
        sender = ttstr(textmessage.szFromUsername)
        entries = self.player.favorites_as_entries()
        self.player.set_search_user(sender)
        self.player.search_results = entries
        self.player.current_search_index = num - 1
        self.player.save_search_user()
        chosen = entries[num - 1]
        # INTERUPSI (2 Des 2026, perintah Emon): kalau ada lagu/video/
        # radio yang sedang jalan, hentikan dulu baru putar favoritnya.
        self._interrupt_current("music")
        self.player.current_link = chosen["link"]
        self.enableVoiceTransmission(True)
        self.player.play_stream(chosen["link"], by_user=True)
        self._maybe_fetch_recommendations()
        self._prefetch_upcoming()
        self.privateMessage(textmessage.nFromUserID, f"Memutar dari favorit: {chosen['title']} 🎵")
        self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar: {self.player._media_title}"))

    def _play_search_index(self, index):
        """Putar lagu di antrean aktif pada `index` (dipakai mode ulang
        saat lagu habis). Bukan pilihan pengguna, jadi by_user=False."""
        try:
            results = self.player.search_results
            if not results or not (0 <= index < len(results)):
                return False
            item = results[index]
            link = item.get("link", "")
            title = item.get("title", "")
            if not link:
                return False
        except (IndexError, AttributeError, TypeError):
            return False
        # Dikunci _track_lock seperti jalur ganti lagu lain (fix /n
        # berulang): ulang tidak boleh berebut dengan N/B/autoplay.
        with self._track_lock:
            self.loading_new_track = True
            try:
                self.player.current_search_index = index
                self.player.save_search_user()
                self.player.current_link = link
                self.player.stop_for_replace()
                self.enableVoiceTransmission(True)
                self.player.play_stream(link)
                self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar: {title} 🎵"))
            finally:
                self.loading_new_track = False
            self._prefetch_upcoming()
        return True

    def _repeat_mode_text(self, mode):
        """Teks balasan buat mode ulang (Bahasa Indonesia gaul)."""
        return {
            "off": "Mode ulang: mati. Lagu berhenti setelah antrean habis.",
            "one": "Mode ulang: satu 🎵 Lagu yang ini bakal diulang terus sampai kamu ganti mode.",
            "all": "Mode ulang: semua 🎵 Kalau antrean habis, mulai lagi dari awal.",
        }.get(mode, "Mode ulang: mati.")

    def handle_repeat(self, textmessage: TextMessage):
        """Mode ulang (/ulang): tanpa argumen siklus mati -> satu ->
        semua -> mati; dengan argumen langsung set (satu/semua/mati).
        Konfirmasi ke PM pengirim. Mode tersimpan di file."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        parts = ttstr(textmessage.szMessage).strip().split()
        arg = parts[1].lower() if len(parts) > 1 else ""
        if arg in ("satu", "one", "1"):
            self.player.set_repeat_mode("one")
            self.privateMessage(textmessage.nFromUserID, self._repeat_mode_text("one"))
        elif arg in ("semua", "all"):
            self.player.set_repeat_mode("all")
            self.privateMessage(textmessage.nFromUserID, self._repeat_mode_text("all"))
        elif arg in ("mati", "off", "0", "tidak"):
            self.player.set_repeat_mode("off")
            self.privateMessage(textmessage.nFromUserID, self._repeat_mode_text("off"))
        elif arg in ("", "nyala", "on"):
            mode = self.player.cycle_repeat_mode()
            self.privateMessage(textmessage.nFromUserID, self._repeat_mode_text(mode))
        else:
            self.privateMessage(textmessage.nFromUserID, "Cara pakai: /ulang [satu/semua/mati] — tanpa argumen, modenya ganti-ganti.")

    def handle_shuffle(self, textmessage: TextMessage):
        """Mode acak (/acak): tanpa argumen balik nyala/mati; dengan
        argumen langsung set (nyala/mati). Kalau nyala, lagu berikutnya
        dipilih acak dari antrean. Konfirmasi ke PM pengirim. Mode
        tersimpan di file."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        parts = ttstr(textmessage.szMessage).strip().split()
        arg = parts[1].lower() if len(parts) > 1 else ""
        if arg in ("nyala", "on", "1", "ya"):
            self.player.set_shuffle_mode("on")
            self.privateMessage(textmessage.nFromUserID, "Acak: nyala 🎵 Lagu berikutnya dipilih acak dari antrean.")
        elif arg in ("mati", "off", "0", "tidak"):
            self.player.set_shuffle_mode("off")
            self.privateMessage(textmessage.nFromUserID, "Acak: mati. Urutan lagu kembali normal.")
        elif arg == "":
            mode = self.player.toggle_shuffle_mode()
            if mode == "on":
                self.privateMessage(textmessage.nFromUserID, "Acak: nyala 🎵 Lagu berikutnya dipilih acak dari antrean.")
            else:
                self.privateMessage(textmessage.nFromUserID, "Acak: mati. Urutan lagu kembali normal.")
        else:
            self.privateMessage(textmessage.nFromUserID, "Cara pakai: /acak [nyala/mati] — tanpa argumen, nyala-matinya dibalik.")

    def handle_favorite_add(self, textmessage: TextMessage):
        """Tandai lagu yang sedang diputar sebagai favorit (/suka).
        Konfirmasi ke PM pengirim."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        track = getattr(self.player, "_current_track", None) or {}
        if not self.player.is_playing or not track.get("title"):
            self.privateMessage(textmessage.nFromUserID, "Tidak ada lagu yang sedang diputar.")
            return
        # Favorit cuma buat lagu YouTube (disimpan sebagai video_id):
        # radio / SoundCloud / TikTok belum bisa ditandai (link-nya
        # bukan tautan YouTube, jadi tidak bisa diputar balik).
        link = self.player.current_link or ""
        if "watch?v=" not in link:
            self.privateMessage(textmessage.nFromUserID, "Lagu dari sumber lain (radio/SoundCloud/TikTok) belum bisa ditandai favorit, maaf ya.")
            return
        vid = track.get("id", "")
        title = track.get("title", "")
        channel = track.get("channel", "") or track.get("artist", "")
        if self.player.favorites.contains(video_id=vid, title=title):
            self.privateMessage(textmessage.nFromUserID, "Lagu ini udah ada di favorit kamu 💕")
            return
        self.player.favorites.add(vid, title, channel)
        self.privateMessage(textmessage.nFromUserID, f"Ditambah ke favorit: {title} 💕")

    def handle_favorites_list(self, textmessage: TextMessage):
        """Tampilkan daftar favorit bernomor (/favorit). Kalau ada nomor
        sesudah 'favorit' (mis. '/favorit 3'), langsung putar favorit
        nomor itu. Daftar dikirim ke PM, 4 baris per pesan."""
        parts = ttstr(textmessage.szMessage).strip().split()
        if len(parts) > 1 and parts[1].isdigit():
            self._play_favorite(textmessage, "favorit " + parts[1])
            return
        favs = self.player.favorites.list_all()
        if not favs:
            self.privateMessage(textmessage.nFromUserID, "Favorit kamu masih kosong, tandai lagu yang lagi diputar pakai /suka ya 🎵")
            return
        lines = ["Favorit kamu:"]
        for i, (_vid, channel, title) in enumerate(favs, 1):
            suffix = f" - {channel}" if channel else ""
            lines.append(f"{i}. {title}{suffix}")
        for i in range(0, len(lines), 4):
            chunk = "\n".join(lines[i:i + 4])
            self.privateMessage(textmessage.nFromUserID, chunk)

    def handle_favorite_remove(self, textmessage: TextMessage):
        """Hapus lagu favorit (/hapusfavorit <nomor>). Konfirmasi ke PM."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        try:
            _, num_str = ttstr(textmessage.szMessage).split(" ", 1)
            num = int(num_str)
        except (ValueError, IndexError):
            self.privateMessage(textmessage.nFromUserID, "Cara pakai: /hapusfavorit <nomor> (lihat nomornya di /favorit)")
            return
        removed = self.player.favorites.remove(num)
        if removed:
            self.privateMessage(textmessage.nFromUserID, f"Dihapus dari favorit: {removed}")
        else:
            self.privateMessage(textmessage.nFromUserID, "Nomor favorit nggak ada, coba /favorit dulu ya.")

    def handle_lyrics(self, textmessage: TextMessage):
        """Lirik (/lirik): tanpa argumen, lirik lagu yang sedang
        diputar; dengan argumen (/lirik <judul lagu>), cari lirik lagu
        itu. Lirik diambil dari lrclib (gratis, tanpa kunci) dan
        dikirim via PM (dipotong ~1000 karakter per PM). Pengambilan
        lirik jalan di thread latar supaya bot tetap responsif.
        Konfirmasi ke PM pengirim."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        text = ttstr(textmessage.szMessage).strip()
        parts = text.split(" ", 1)
        query = parts[1].strip() if len(parts) > 1 else ""
        user_id = textmessage.nFromUserID
        if query:
            # /lirik <judul> — cari di lrclib (coba artis-judul dulu,
            # kalau gagal coba pencarian bebas).
            artist, title = parse_lyrics_query(query)
            self.privateMessage(user_id, f"Mencari lirik: {query}...")
            threading.Thread(
                target=self._lyrics_search_worker,
                args=(user_id, query, artist, title),
                daemon=True).start()
            return
        # /lirik — lirik lagu yang sedang diputar.
        track = getattr(self.player, "_current_track", None) or {}
        if not self.player.is_playing or not track.get("title"):
            self.privateMessage(user_id, "Tidak ada lagu yang sedang diputar. Coba /lirik <judul lagu> ya.")
            return
        artist, title = track_lyrics_query(track)
        self.privateMessage(user_id, f"Mencari lirik: {title}...")
        threading.Thread(
            target=self._lyrics_fetch_worker,
            args=(user_id, artist, title),
            daemon=True).start()

    def _lyrics_search_worker(self, user_id, query, artist, title):
        """Thread latar /lirik <judul>: ambil lirik lalu kirim via PM."""
        result = None
        try:
            if artist and title:
                result = fetch_lyrics(artist, title)
            if not result:
                result = search_lyrics(query)
        except Exception:
            result = None
        self._send_lyrics_result(user_id, result, query)

    def _lyrics_fetch_worker(self, user_id, artist, title):
        """Thread latar /lirik (lagu yang sedang diputar): ambil lirik
        lalu kirim via PM. Kalau artisnya kosong, cari bebas pakai
        judulnya; kalau /api/get gagal, coba pencarian bebas."""
        result = None
        try:
            if artist and title:
                result = fetch_lyrics(artist, title)
            if not result:
                result = search_lyrics(title)
        except Exception:
            result = None
        self._send_lyrics_result(user_id, result, title)

    def _send_lyrics_result(self, user_id, result, label):
        """Kirim hasil lirik via PM: judul dulu, lalu liriknya
        potong-potong. Kalau tidak ketemu, balas ramah (lirik
        Indonesia tidak selalu ada di lrclib — itu wajar)."""
        if not result or not (result.get("lyrics") or "").strip():
            self.privateMessage(user_id, f"Lirik {label} belum ketemu, maaf ya. Coba judul lain.")
            return
        title = result.get("title") or label
        artist = result.get("artist") or ""
        header = f"Lirik: {title}" + (f" - {artist}" if artist else "")
        chunks = split_lyrics_text(result["lyrics"])
        if not chunks:
            self.privateMessage(user_id, f"Lirik {label} belum ketemu, maaf ya.")
            return
        self.privateMessage(user_id, header)
        for chunk in chunks:
            self.privateMessage(user_id, chunk)

    def handle_crossfade(self, textmessage: TextMessage):
        """Crossfade (/crossfade): tanpa argumen tampilkan setting
        sekarang; /crossfade <detik 0-10> (0 = mati, bawaan 0).
        Lagu memudar di akhir dan masuk mulus di awal lagu
        berikutnya (fade-in 2 detik + fade-out sepanjang setting).
        Konfirmasi ke PM pengirim. Setting tersimpan di file."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        parts = ttstr(textmessage.szMessage).strip().split()
        arg = parts[1] if len(parts) > 1 else ""
        if arg == "":
            secs = self.player.crossfade_secs
            if secs == 0:
                self.privateMessage(textmessage.nFromUserID, "Crossfade: mati. Pakai /crossfade <detik 0-10> buat nyalain.")
            else:
                self.privateMessage(textmessage.nFromUserID, f"Crossfade: {secs} detik. Lagu memudar di akhir dan masuk mulus di awal lagu berikutnya.")
            return
        try:
            secs = int(arg)
        except ValueError:
            self.privateMessage(textmessage.nFromUserID, "Cara pakai: /crossfade <detik 0-10> — 0 buat matiin.")
            return
        if secs < 0 or secs > 10:
            self.privateMessage(textmessage.nFromUserID, "Crossfade cuma 0 sampai 10 detik ya.")
            return
        if not self.player.set_crossfade(secs):
            self.privateMessage(textmessage.nFromUserID, "Cara pakai: /crossfade <detik 0-10> — 0 buat matiin.")
            return
        if secs == 0:
            self.privateMessage(textmessage.nFromUserID, "Crossfade: mati.")
        else:
            self.privateMessage(textmessage.nFromUserID, f"Crossfade: {secs} detik 🎵 Lagu memudar di akhir dan masuk mulus di awal lagu berikutnya.")

    def handle_eq(self, textmessage: TextMessage):
        """EQ (/eq): tanpa argumen tampilkan preset sekarang + daftar
        preset; /eq <preset> (flat/bass/vokal/treble/dance).
        Konfirmasi ke PM pengirim. Preset tersimpan di file."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        parts = ttstr(textmessage.szMessage).strip().split()
        arg = parts[1].lower() if len(parts) > 1 else ""
        preset_list = ", ".join(sorted(_EQ_PRESETS.keys()))
        if arg == "":
            self.privateMessage(textmessage.nFromUserID, f"EQ sekarang: {self.player.eq_preset}. Preset: {preset_list}. Pakai /eq <preset> buat ganti.")
            return
        if arg not in _EQ_PRESETS:
            self.privateMessage(textmessage.nFromUserID, f"Preset EQ nggak dikenal. Pilih: {preset_list}.")
            return
        if not self.player.set_eq_preset(arg):
            self.privateMessage(textmessage.nFromUserID, f"Preset EQ nggak dikenal. Pilih: {preset_list}.")
            return
        if arg == "flat":
            self.privateMessage(textmessage.nFromUserID, "EQ: flat (tanpa EQ, suara normal).")
        else:
            self.privateMessage(textmessage.nFromUserID, f"EQ: {arg} 🎵 Suaranya udah disetel {arg}.")

    def handle_speed(self, textmessage: TextMessage):
        """Kecepatan putar (/cepat): tanpa argumen tampilkan kecepatan
        sekarang; /cepat <0.5-2.0> (1.0 = normal). Kecepatan mengubah
        nada (pitch) karena pakai atempo. Konfirmasi ke PM pengirim.
        Kecepatan tersimpan di file."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        parts = ttstr(textmessage.szMessage).strip().split()
        arg = parts[1] if len(parts) > 1 else ""
        if arg == "":
            speed = self.player.speed
            if speed == 1.0:
                self.privateMessage(textmessage.nFromUserID, "Kecepatan: normal (1.0x). Pakai /cepat <0.5-2.0> buat ganti.")
            else:
                self.privateMessage(textmessage.nFromUserID, f"Kecepatan: {speed:g}x. Pakai /cepat 1 buat balik normal.")
            return
        try:
            speed = float(arg)
        except ValueError:
            self.privateMessage(textmessage.nFromUserID, "Cara pakai: /cepat <0.5-2.0> — 1.0 itu normal.")
            return
        if speed < 0.5 or speed > 2.0:
            self.privateMessage(textmessage.nFromUserID, "Kecepatan cuma 0.5 sampai 2.0 ya (1.0 itu normal).")
            return
        if not self.player.set_speed(speed):
            self.privateMessage(textmessage.nFromUserID, "Cara pakai: /cepat <0.5-2.0> — 1.0 itu normal.")
            return
        if speed == 1.0:
            self.privateMessage(textmessage.nFromUserID, "Kecepatan: normal (1.0x).")
        else:
            self.privateMessage(textmessage.nFromUserID, f"Kecepatan: {speed:g}x 🎵 Lagunya jadi lebih {'cepat' if speed > 1.0 else 'lambat'} (nadanya ikut berubah ya).")

    def handle_radio(self, textmessage: TextMessage):
        """Radio (/radio): tanpa argumen tampilkan daftar stasiun;
        /radio <nomor/nama> putar stasiun itu; /radio <url> putar
        stream langsung; /radio stop berhenti (atau /s). Stasiun dari
        _RADIO_STATIONS (URL stream langsung, sudah diverifikasi).
        Radio = stream tak berujung: diputar dengan is_radio=True
        (tanpa fallback unduh; kalau macet, watchdog berhenti, bukan
        next). Konfirmasi ke PM pengirim."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        parts = ttstr(textmessage.szMessage).strip().split(" ", 1)
        arg = parts[1].strip() if len(parts) > 1 else ""
        if arg == "":
            lines = ["Radio (pilih nomor atau nama):"]
            for i, (name, _url) in enumerate(_RADIO_STATIONS, 1):
                lines.append(f"{i}. {name}")
            lines.append("Cara pakai: /radio <nomor/nama> atau /radio <url stream>")
            for i in range(0, len(lines), 4):
                self.privateMessage(textmessage.nFromUserID, "\n".join(lines[i:i + 4]))
            return
        if arg.lower() in ("stop", "berhenti", "mati", "off"):
            self.handle_stop(textmessage)
            return
        station = _radio_station_by_name(arg)
        if station:
            name, url = station
        elif arg.startswith("http"):
            name, url = arg, arg
        else:
            self.privateMessage(textmessage.nFromUserID, "Stasiun radionya nggak ketemu, coba /radio buat lihat daftarnya.")
            return
        self._last_music_requester_id = textmessage.nFromUserID
        self.player.current_link = url
        self.enableVoiceTransmission(True)
        self.player.play_stream(url, by_user=True, is_radio=True)
        self.player._media_title = f"Radio {name}"
        # MODE TERPISAH: radio TIDAK jadi _current_track (lagu
        # sekarang) — _current_track tetap lagu musik terakhir,
        # supaya radio tidak mencemari picker/riwayat/lirik musik.
        # (Dulu di sini _current_track diisi "Radio {name}".)
        self.privateMessage(textmessage.nFromUserID, f"Memutar radio: {name} \U0001f4fb")
        self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar radio: {name}"))

    def _play_video_index(self, index, announce=True):
        """Putar video di antrean video pada `index` (dipakai /video,
        /n, /b, dan lanjut otomatis saat video habis). Kembalikan
        True kalau berhasil diputar, False kalau indeks tidak valid
        ATAU videonya gagal dimuat dan antrean sudah habis (semua
        video berikutnya juga gagal). Kalau videonya gagal tapi masih
        ada video berikutnya, OTOMATIS coba berikutnya (2 Des 2026,
        pisah tegas) dan kembalikan hasil video berikutnya itu.
        Video diputar dengan is_video=True — TIDAK menyentuh keadaan
        musik (seed picker, riwayat autoplay, recent_history).
        announce=True: PM "Memutar video: ..." ke peminta terakhir;
        False: cuma ubah status (dipakai lanjut otomatis supaya
        tidak nyepam PM tiap video)."""
        try:
            results = self.player.video_results or []
            if not results or not (0 <= index < len(results)):
                return False
            item = results[index]
            link = item.get("link", "")
            title = item.get("title", "")
            if not link:
                return False
            self.player.video_index = index
            self.player.current_link = link
            self.loading_new_track = True
            _ok = None
            try:
                if getattr(self.player, "is_playing", False):
                    self.player.stop_for_replace()
                self.enableVoiceTransmission(True)
                # play_stream kembalikan True kalau stream berhasil
                # dimulai, False kalau gagal dimuat (mis. video
                # unavailable / ekstraksi gagal).
                _ok = self.player.play_stream(link, by_user=True, is_video=True)
            finally:
                self.loading_new_track = False
            if _ok is False:
                # VIDEO GAGAL DIMUAT (2 Des 2026, pisah tegas): jangan
                # berhenti diam — coba video berikutnya di antrean.
                _uid = getattr(self, "_last_music_requester_id", None)
                _results = self.player.video_results or []
                _has_next = (self.player.video_index + 1) < len(_results)
                if _has_next:
                    if _uid:
                        try:
                            self.privateMessage(
                                _uid, f"Hmm, video '{title}' nggak bisa "
                                f"diputar nih, Nadia cobain video berikutnya "
                                f"ya 🎬")
                        except Exception:
                            pass
                    return self._play_next_video(announce=True)
                # Antrean habis — berhenti bersih + beri kabar (jangan diam).
                self.player.video_results = []
                self.player.video_index = 0
                self.player._current_is_video = False
                self.player._current_kind = "music"
                self._stop_playback_cleanup()
                if _uid:
                    try:
                        self.privateMessage(
                            _uid, f"Video '{title}' nggak bisa diputar, "
                            f"dan daftar videonya udah habis nih 🎬")
                    except Exception:
                        pass
                return False
            shown = self.player._media_title or title
            if announce:
                user_id = getattr(self, "_last_music_requester_id", None)
                if user_id:
                    try:
                        self.privateMessage(user_id, f"Memutar video: {shown} 🎬")
                    except Exception:
                        pass
            self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar video: {shown}"))
            return True
        except (AttributeError, TypeError, IndexError):
            return False

    def _play_next_video(self, announce=True):
        """Lanjut ke video berikutnya di antrean video (dipakai saat
        video habis sendiri dan /n mode video). Kembalikan True kalau
        ada video berikutnya dan berhasil diputar, False kalau antrean
        video sudah habis (musik TIDAK dilanjutkan — mode video
        berhenti sendiri, tanpa autoplay musik; dan video TIDAK
        diulang ke awal supaya tidak mengulang-ulang)."""
        try:
            results = self.player.video_results or []
            nxt = self.player.video_index + 1
            if not results or nxt >= len(results):
                return False
            return self._play_video_index(nxt, announce=announce)
        except (AttributeError, TypeError):
            return False

    def _interrupt_current(self, target_kind):
        """Hentikan yang sedang jalan supaya perintah baru bisa langsung
        gantiin (interupsi, 2 Des 2026 — perintah Emon: /video dan /p
        harus bisa gantiin lagu yang lagi jalan, jangan nolak).
        target_kind: "music" / "video" — mode yang mau dimulai.
        Dipanggil TEPAT SEBELUM play_stream baru (sesudah pencarian
        berhasil / tautan dipastikan bisa diputar), supaya kalau
        pencarian gagal, lagu/video yang sedang jalan tidak ikut
        berhenti sia-sia.
        - Kalau yang jalan itu video dan targetnya musik: bersihkan
          antrean video (seperti /s) supaya tidak nyangkut.
        - Kalau ada yang sedang jalan (musik/video/radio): stop_for_replace()
          (mekanisme /n — set flag _expect_idle_from_stop supaya idle
          dari stop ini ditelan P1, tidak picu fallback palsu) +
          current_link=None (tanda tidak ada lagu aktif; on_playback_end
          tidak lanjut autoplay buat lagu yang diinterupsi).
        play_stream sesudah ini yang menentukan mode akhirnya
        (_current_kind lewat is_video/is_radio)."""
        if getattr(self.player, "_current_is_video", False) \
                and target_kind != "video":
            self.player.video_results = []
            self.player.video_index = 0
            self.player._current_is_video = False
            self.player._current_kind = "music"
        if getattr(self.player, "is_playing", False):
            self.player.stop_for_replace()
            self.player.current_link = None

    def handle_video(self, textmessage: TextMessage, query=None):
        """Video YouTube biasa (/video, alias sv yt): MODE VIDEO terpisah
        dari musik (2 Des 2026, perintah Emon "Sediakan juga ya layanan
        video YouTube" — takut ada yang mau muter video tapi tidak ada
        layanannya). /video (tanpa argumen) tampilkan antrean video +
        cara pakai; /video <kata kunci> cari video YouTube biasa lalu
        putar yang pertama (antrean = hasil pencarian, BUKAN antrean
        musik); /video <tautan YouTube> putar tautan itu sebagai video.
        Video boleh apa saja (ceramah, podcast, vlog, berita, musik) —
        TIDAK disaring filter lagu (YouTube biasa itu umum, isinya apa
        saja termasuk musik — klarifikasi Emon 2 Des ~13:02 WIB).
        Video TIDAK masuk antrean/rekomendasi musik dan TIDAK memicu
        autoplay musik; habis satu video lanjut ke video berikutnya di
        antrean video, atau berhenti. Di PM bisa kata polos
        ("video <kata kunci>"); di channel wajib "/video <kata kunci>".
        Konfirmasi ke PM pengirim. query: dipakai "sv yt <kata>" —
        kalau diisi, pakai itu sebagai argumen (jangan parsing pesan)."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        if query is None:
            parts = ttstr(textmessage.szMessage).strip().split(" ", 1)
            arg = parts[1].strip() if len(parts) > 1 else ""
        else:
            arg = (query or "").strip()
        if arg == "":
            # Tanpa argumen: tampilkan antrean video + cara pakai.
            results = self.player.video_results or []
            if results:
                lines = ["Antrean video:"]
                for i, item in enumerate(results, 1):
                    mark = "▶ " if (i - 1 == self.player.video_index
                                   and getattr(self.player, "is_playing", False)
                                   and getattr(self.player, "_current_is_video", False)) else ""
                    lines.append(f"{i}. {mark}{item.get('title', '')}")
                lines.append("Cara pakai: /video <kata kunci/tautan> buat cari dan putar video, /n video berikutnya, /b video sebelumnya, /s berhenti.")
                for i in range(0, len(lines), 4):
                    self.privateMessage(textmessage.nFromUserID, "\n".join(lines[i:i + 4]))
            else:
                self.privateMessage(textmessage.nFromUserID, "Belum ada video. Cara pakai: /video <kata kunci atau tautan YouTube> buat cari dan putar video.")
            return
        # INTERUPSI (2 Des 2026, perintah Emon): /video langsung gantiin
        # yang sedang jalan (musik/video/radio) — JANGAN nolak. Yang
        # berhentiin dikerjakan _play_video_index (stop_for_replace,
        # mekanisme /n) tepat sebelum videonya diputar.
        self._last_music_requester_id = textmessage.nFromUserID
        # PM MODE (2 Des 2026, pisah tegas): beri tahu peminta kalau
        # ini YouTube biasa (bukan YouTube Musik) — berlaku buat kata
        # kunci MAUPUN tautan langsung.
        self.privateMessage(textmessage.nFromUserID, "Nadia cariin videonya di YouTube dulu ya! 🎬")
        if arg.startswith("http"):
            # Tautan langsung: antrean video cuma tautan itu.
            self.player.video_results = [{"title": arg, "link": arg, "channel": ""}]
            self.player.video_index = 0
            self._play_video_index(0)
            return
        self.player.search_videos(
            arg,
            callback=lambda results: self._on_video_results(
                textmessage, arg, results))

    def _on_video_results(self, textmessage: TextMessage, query, results):
        """Callback hasil pencarian video (/video): antrean video jadi
        hasil pencarian, putar yang pertama. TIDAK menyentuh antrean
        musik (search_results) dan TIDAK memicu rekomendasi/prefetch
        musik."""
        if results:
            self.player.video_results = results
            self.player.video_index = 0
            self.enableVoiceTransmission(True)
            self._play_video_index(0)
        else:
            self.privateMessage(textmessage.nFromUserID, f"Tidak ada video untuk '{query}'.")

    def handle_service(self, textmessage: TextMessage):
        """Pengalih layanan "sv" (2 Des 2026, perintah Emon — KHAS NADIA,
        bukan jiplak MediaStreamer: di MediaStreamer "sv" itu podcast,
        di Nadia "sv" itu pengalih layanan).
        - "sv" saja: tampilkan daftar layanan (yt / ytm).
        - "sv yt <kata/tautan>": cari + putar dari YouTube biasa
          (perilaku SAMA seperti /video: antrean video sendiri,
          gagal -> coba berikutnya, PM mode YouTube biasa).
        - "sv yt" saja: tampilkan antrean video / konfirmasi layanan
          YouTube biasa (sama seperti /video saja).
        - "sv ytm <kata>": cari + putar dari YouTube Musik (perilaku
          SAMA seperti /p: ambang skor rendah berlaku, PM "silakan
          ganti ke YouTube biasa" kalau skor rendah).
        - "sv ytm" saja: konfirmasi layanan YouTube Musik + lagu yang
          sedang diputar (kalau ada).
        "P" TETAP buat musik cepat (YouTube Musik); /video TETAP jalan
        sebagai alias sv yt. Di PM bisa kata polos ("sv ..."); di
        channel wajib "/sv ...". Pesan gaya Nadia (imut, hangat)."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        # Argumen sesudah "sv": layanan + kata kunci (boleh kosong).
        parts = ttstr(textmessage.szMessage).strip().split(None, 1)
        rest = parts[1].strip() if len(parts) > 1 else ""
        if not rest:
            # "sv" saja: daftar layanan.
            self.privateMessage(
                textmessage.nFromUserID,
                "Hai, ini layanan Nadia! 🎵\n"
                "yt = YouTube biasa (video dan musik)\n"
                "ytm = YouTube Musik (musik aja)\n"
                "Ketik sv yt <kata kunci> atau sv ytm <kata kunci> ya!")
            return
        svc_parts = rest.split(None, 1)
        service = svc_parts[0].lower()
        query = svc_parts[1].strip() if len(svc_parts) > 1 else ""
        if service == "yt":
            # YouTube biasa: delegasi ke handle_video (sama persis
            # seperti /video; query kosong = tampilkan antrean video).
            self.handle_video(textmessage, query=query)
            return
        if service == "ytm":
            if not query:
                # "sv ytm" saja: konfirmasi layanan + lagu yang jalan.
                _now = getattr(self.player, "_media_title", "") or ""
                _playing = getattr(self.player, "is_playing", False)
                if _now and _playing:
                    _msg = (f"Layanan YouTube Musik 🎵\n"
                            f"Lagi diputar: {_now}\n"
                            f"Ketik sv ytm <judul lagu> buat cari lagu ya!")
                else:
                    _msg = (f"Layanan YouTube Musik 🎵\n"
                            f"Ketik sv ytm <judul lagu> buat cari lagu, "
                            f"atau /p <judul lagu> ya!")
                self.privateMessage(textmessage.nFromUserID, _msg)
                return
            # YouTube Musik: delegasi ke handle_youtube_search (sama
            # persis seperti /p, termasuk ambang skor rendah).
            self.handle_youtube_search(textmessage, query=query)
            return
        # Layanan tidak dikenal: tampilkan daftar layanan.
        self.privateMessage(
            textmessage.nFromUserID,
            f"Hmm, layanan '{service}' nggak ada nih. Nadia punya dua "
            f"layanan ya: yt (YouTube biasa) dan ytm (YouTube Musik). "
            f"Ketik sv yt <kata kunci> atau sv ytm <kata kunci>!")

    def handle_youtube_search(self, textmessage: TextMessage, query=None):
        """Cari + putar lagu dari YouTube Musik (/p; alias sv ytm).
        query: dipakai "sv ytm <kata>" — kalau diisi, pakai itu
        sebagai kata kunci (jangan parsing pesan)."""
        user=self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return

        if query is None:
            try:
                _, query = ttstr(textmessage.szMessage).split(" ", 1)
            except ValueError:
                self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /p <kata_kunci>")
                return
        query = (query or "").strip()
        if not query:
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /p <kata_kunci>")
            return
        # /p favorit [nomor]: putar lagu favorit / tampilkan daftar favorit.
        if query.lower().startswith("favorit"):
            self._play_favorite(textmessage, query)
            return
        # /p dengan tautan (YouTube/SoundCloud/TikTok/Spotify/radio):
        # arahkan ke jalur tautan, bukan pencarian YouTube. (INTERUPSI:
        # /p tautan langsung gantiin yang sedang jalan, jangan nolak.)
        if query.startswith("http"):
            self._play_url(textmessage, query)
            return
        # /p sc:<kata>: cari di SoundCloud.
        if query.lower().startswith("sc:"):
            self._search_soundcloud_and_play(textmessage, query[3:].strip())
            return
        self._search_and_play(textmessage, query)

    def _search_and_play(self, textmessage: TextMessage, query,
                         check_threshold=True):
        """Cari di YouTube lalu putar hasil pertama (jalur /p biasa;
        dipakai juga buat tautan Spotify sesudah judulnya didapat
        dari oEmbed). INTERUPSI (2 Des 2026, perintah Emon): /p
        langsung gantiin lagu yang sedang jalan — JANGAN nolak.
        Yang berhentiin dikerjakan _on_search_results
        (_interrupt_current) tepat sebelum lagu barunya diputar.
        check_threshold=True (bawaan, /p kata kunci): tolak hasil
        skor rendah (pisah tegas); False buat tautan Spotify
        (pilihan eksplisit user, jangan ditolak skornya)."""
        try:
            self.privateMessage(textmessage.nFromUserID, "Mencari...")
            self._last_music_requester_id = textmessage.nFromUserID
            # Daftar pencarian ini milik yang memerintah (per pengguna).
            self.player.set_search_user(ttstr(textmessage.szFromUsername))
            self.player.search_youtube(
                query,
                callback=lambda results: self._on_search_results(
                    textmessage, query, results,
                    check_threshold=check_threshold))
        except ValueError:
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /p <kata_kunci>")

    def _search_soundcloud_and_play(self, textmessage: TextMessage, query):
        """Cari di SoundCloud (/p sc:<kata>) lalu putar hasil pertama."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        if not (query or "").strip():
            self.privateMessage(textmessage.nFromUserID, "Cara pakai: /p sc:<kata kunci> buat cari di SoundCloud.")
            return
        # INTERUPSI (2 Des 2026, perintah Emon): /p sc: langsung
        # gantiin lagu yang sedang jalan — JANGAN nolak. Yang
        # berhentiin dikerjakan _on_search_results (_interrupt_current)
        # tepat sebelum lagu barunya diputar.
        self.privateMessage(textmessage.nFromUserID, "Mencari di SoundCloud...")
        self._last_music_requester_id = textmessage.nFromUserID
        self.player.set_search_user(ttstr(textmessage.szFromUsername))
        self.player.search_soundcloud(
            query,
            callback=lambda results: self._on_search_results(
                textmessage, query, results))

    def _on_search_results(self, textmessage: TextMessage, query, results,
                           check_threshold=False):
        """Callback hasil pencarian (YouTube / SoundCloud): putar hasil
        pertama, lalu ambil rekomendasi + prefetch di latar.
        check_threshold=True HANYA buat /p cari lagu (Tier 1/2) —
        pisah TEGAS (2 Des 2026, perintah Emon): YouTube Musik isinya
        musik semua, jadi kalau hasil terbaik skornya di bawah
        _SEARCH_MIN_SCORE, itu BUKAN lagu yang dicari — JANGAN diputar
        (tolak + sarankan /video), dan JANGAN hentikan lagu yang sedang
        jalan. check_threshold=False buat /p sc: + tautan Spotify
        (pilihan eksplisit user, skor tidak dipakai)."""
        user = self.getUser(textmessage.nFromUserID)
        print(f"[search] callback mulai, hasil={len(results) if results else 0}")
        if results:
            # AMBANG SKOR (pisah tegas): hasil terbaik terlalu jelek =
            # bukan yang dicari (mis. "nadia omara" -> "Radio Tengah
            # Malam", skor 8). Tolak sebelum interupsi apa pun, supaya
            # lagu yang sedang jalan TETAP jalan.
            if check_threshold:
                _top = results[0] if isinstance(results[0], dict) else {}
                _top_score = _top.get("_score")
                if _top_score is not None and _top_score < _SEARCH_MIN_SCORE:
                    print(f"[search] tolak skor rendah: '{query}' -> "
                          f"'{_top.get('title', '')}' (skor {_top_score} < "
                          f"{_SEARCH_MIN_SCORE})")
                    _msg = (f"Hmm, lagu '{query}' nggak ketemu di YouTube "
                            f"Musik nih, silakan ganti ke YouTube biasa "
                            f"(/video) untuk menggunakan video dan musik ya 🎵")
                    if textmessage.nMsgType == TextMsgType.MSGTYPE_USER:
                        self.privateMessage(textmessage.nFromUserID, _msg)
                    else:
                        self.send_message(_msg)
                    return
            self.player.search_results = results
            self.player.current_search_index = 0
            self.player.save_search_user()
            first_video_link = self.player.search_results[self.player.current_search_index]['link']
            first_video_title = self.player.search_results[self.player.current_search_index]['title']
            # INTERUPSI (2 Des 2026, perintah Emon): kalau ada lagu/
            # video/radio yang sedang jalan, hentikan dulu baru putar
            # yang baru — JANGAN nolak. (Hasil pencarian sudah pasti
            # ada di titik ini, jadi tidak ada lagu yang berhenti
            # sia-sia.)
            self._interrupt_current("music")
            self.player.current_link=first_video_link
            self.enableVoiceTransmission(True)
            print(f"[search] play_stream mulai: {first_video_title}")
            ann_event = self._umumkan_lagu(ttstr(user.szNickname), first_video_title, textmessage.nFromUserID)
            if ann_event is not None:
                # Tunggu pengumuman MULAI di-stream (bukan selesai)
                # supaya tidak ketutup musik yang kini mulai cepat
                # (~4-6 dtk); timeout supaya kalau TTS gagal, musik
                # tetap jalan. Total mulai ~10 dtk, masih jauh lebih
                # cepat dari 70 dtk dulu.
                print(f"[tts] tunggu pengumuman mulai "
                      f"(maks {_TTS_ANNOUNCE_WAIT_SECS} dtk)")
                ann_event.wait(timeout=_TTS_ANNOUNCE_WAIT_SECS)
            self.player.play_stream(first_video_link, by_user=True)
            print(f"[search] play_stream kembali, kirim Memutar ke PM")
            # Autoplay: begitu lagu pertama mulai, langsung ambil
            # rekomendasi lagu mirip di latar supaya habis lagu
            # ini langsung masuk lagu artis lain yang mirip
            # (Putri Gisella -> Andika Mahesa) — tidak perlu
            # menunggu daftar habis dulu.
            self._maybe_fetch_recommendations()
            # Prefetch: siapkan 2 lagu berikutnya di latar supaya
            # N / autoplay berikutnya langsung bunyi dari file.
            self._prefetch_upcoming()
            # Kalau perintah dari PM, konfirmasi ke PM (ala MediaStreamer);
            # kalau dari channel, umumkan ke channel hanya bila music_announce nyala.
            if textmessage.nMsgType == TextMsgType.MSGTYPE_USER:
                self.privateMessage(textmessage.nFromUserID, f"Memutar: {first_video_title} \U0001f3b5")
            elif self.music_announce:
                self.send_message(f"{ttstr(user.szNickname)} meminta memutar: {first_video_title} \U0001f3b5")
            self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar: {self.player._media_title}"))
            print(f"[search] callback selesai")
        else:
            if textmessage.nMsgType == TextMsgType.MSGTYPE_USER:
                self.privateMessage(textmessage.nFromUserID, f"Tidak ada hasil untuk '{query}'.")
            else:
                self.send_message(f"Tidak ada hasil untuk '{query}'.")

    def handle_next_track(self, textmessage: TextMessage):
        user=self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        self._last_music_requester_id = textmessage.nFromUserID
        # Balas CEPAT begitu /n diterima, JANGAN tunggu lagu bunyi:
        # selama ini "Memutar: ..." baru terkirim sesudah play_stream
        # selesai (bisa 27 detik pas lagu berikutnya lama dimuat),
        # jadi Emon pencet /n lagi dan antreannya numpuk (spam).
        # Ack ini cuma penanda "sudah diterima, lagi diproses".
        self.privateMessage(textmessage.nFromUserID, "Oke, ganti ke lagu berikutnya ya, sebentar... 🎵")

        def play_next_track():
            # N memakai daftar milik yang memerintah (per pengguna).
            # Seluruh ganti lagu dikunci _track_lock (fix /n berulang,
            # 2 Des 2026): /n yang ditekan cepat antre satu-satu,
            # tidak berebut baca indeks + stop() + play_stream().
            with self._track_lock:
                # MODE VIDEO: kalau sedang memutar video, /n maju di
                # antrean video (tanpa balik ke awal — video tidak
                # diulang); kalau antrean video habis, berhenti + PM.
                if getattr(self.player, "_current_is_video", False) and self.player.video_results:
                    if self._play_next_video():
                        return
                    self.player.stop()
                    self.player.current_link = None
                    self.player.video_results = []
                    self.player.video_index = 0
                    self.player._current_is_video = False
                    self.player._current_kind = "music"
                    self._stop_playback_cleanup()
                    self.privateMessage(textmessage.nFromUserID, "Daftar videonya sudah habis, videonya berhenti dulu ya 🎬")
                    return
                self.player.set_search_user(ttstr(textmessage.szFromUsername))
                if self.player.search_results:
                    total = len(self.player.search_results)
                    target = self._next_different_index()
                    if target is None:
                        # Seluruh daftar cuma satu lagu itu-itu saja:
                        # tetap mainkan lagu berikutnya (indeks+1)
                        # supaya tombol N tidak diam (perilaku lama).
                        try:
                            current = self.player.current_search_index
                        except (IndexError, AttributeError, TypeError):
                            current = 0
                        target = min(current + 1, total - 1)
                    if target != self.player.current_search_index:
                        self.loading_new_track = True
                        try:
                            self.player.current_search_index = target
                            self.player.save_search_user()
                            next_video_link = self.player.search_results[target]['link']
                            next_video_title = self.player.search_results[target]['title']
                            self.player.current_link = next_video_link
                            self.player.stop_for_replace()
                            self.enableVoiceTransmission(True)
                            # "Memutar" dikirim SEBELUM play_stream (bukan
                            # sesudah): judul sudah diketahui di sini, dan
                            # play_stream bisa makan 24 detik sebelum
                            # kembali — kalau dikirim sesudah, PM "Memutar"
                            # telat, lagunya sudah bunyi duluan.
                            self.privateMessage(textmessage.nFromUserID, f"Memutar: {next_video_title} \U0001f3b5")
                            self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar: {next_video_title} \U0001f3b5"))
                            self.player.play_stream(next_video_link, by_user=True)
                        finally:
                            self.loading_new_track = False
                        self._prefetch_upcoming()
                    else:
                        self.privateMessage(textmessage.nFromUserID, "Kamu sudah sampai di akhir hasil pencarian.")
                else:
                    self.privateMessage(textmessage.nFromUserID, "Kamu belum cari lagu nih, coba /p dulu ya 🎵")

        threading.Thread(target=play_next_track).start() # Start in a separate thread

    def handle_previous_track(self, textmessage: TextMessage):
        user=self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        self._last_music_requester_id = textmessage.nFromUserID

        def play_previous_track():
            # B memakai daftar milik yang memerintah (per pengguna).
            # Dikunci _track_lock seperti N (fix /n berulang, 2 Des 2026).
            with self._track_lock:
                # MODE VIDEO: kalau sedang memutar video, /b mundur di
                # antrean video.
                if getattr(self.player, "_current_is_video", False) and self.player.video_results:
                    if self.player.video_index > 0:
                        self._play_video_index(self.player.video_index - 1)
                    else:
                        self.privateMessage(textmessage.nFromUserID, "Kamu sudah ada di awal daftar video.")
                    return
                self.player.set_search_user(ttstr(textmessage.szFromUsername))
                if self.player.search_results:
                    if self.player.current_search_index > 0:
                        self.loading_new_track = True
                        try:
                            self.player.current_search_index -= 1
                            self.player.save_search_user()
                            previous_video_link = self.player.search_results[self.player.current_search_index]['link']
                            previous_video_title = self.player.search_results[self.player.current_search_index]['title']
                            self.player.current_link = previous_video_link
                            self.player.stop_for_replace()
                            self.enableVoiceTransmission(True)
                            # "Memutar" dikirim SEBELUM play_stream (sama
                            # kayak /n): judul sudah diketahui, play_stream
                            # bisa lama sebelum kembali.
                            self.privateMessage(textmessage.nFromUserID, f"Memutar: {previous_video_title} \U0001f3b5")
                            self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar: {previous_video_title} \U0001f3b5"))
                            self.player.play_stream(previous_video_link, by_user=True)
                        finally:
                            self.loading_new_track = False
                        self._prefetch_upcoming()
                    else:
                        self.privateMessage(textmessage.nFromUserID, "Kamu sudah ada di awal hasil pencarian.")
                else:
                    self.privateMessage(textmessage.nFromUserID, "Kamu belum cari lagu nih, coba /p dulu ya 🎵")

        threading.Thread(target=play_previous_track).start()

    def handle_stop(self, textmessage: TextMessage):
        user=self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return

        self.stopStreamingMediaFileToChannel()
        if self.player.is_playing==True:
            self.player.stop()
            self.player.current_link=None
            # MODE VIDEO: kalau yang dihentikan itu video, /s juga
            # mengosongkan antrean video + matikan mode video (sama
            # seperti antrean musik di atas).
            if getattr(self.player, "_current_is_video", False):
                self.player.video_results = []
                self.player.video_index = 0
                self.player._current_is_video = False
                self.player._current_kind = "music"
            # Stop: kosongkan antrean aktif + hapus daftar milik yang
            # memerintah (per pengguna); daftar pengguna lain tetap
            # tersimpan buat nanti.
            self.player.set_search_user(ttstr(textmessage.szFromUsername))
            self.player.clear_search_user(ttstr(textmessage.szFromUsername))
            self.player.clear_prefetch()
            self.enableVoiceTransmission(False)
            if textmessage.nMsgType == TextMsgType.MSGTYPE_USER:
                self.privateMessage(textmessage.nFromUserID, "Playback dihentikan.")
            elif self.music_announce:
                self.send_message(f"{ttstr(user.szNickname)} stopped the playback")
            if self.bot_config['status_message'] is not None:
                self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(self.bot_config['status_message']))
            else:
                self.doChangeStatus(self.bot_config['gender'], ttstr(""))
        else:
            self.privateMessage(textmessage.nFromUserID, "Tidak ada yang sedang diputar")

    def handle_change_volume(self, textmessage: TextMessage):
        user=self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return

        try:
            _, volume = ttstr(textmessage.szMessage).split(" ", 1)
            volume=int(volume)
            if volume != int(self.player.get_user_volume()):
                if volume > self.playback_config['max_volume']:
                    self.privateMessage(textmessage.nFromUserID, f"Volume maksimal yang diizinkan adalah {self.playback_config['max_volume']}")
                else:
                    self.player.set_user_volume(volume)
                    if textmessage.nMsgType == TextMsgType.MSGTYPE_USER:
                        self.privateMessage(textmessage.nFromUserID, f"Volume diubah ke {int(self.player.get_user_volume())}")
                    elif self.music_announce:
                        self.send_message(f"{ttstr(user.szNickname)} has changed the volume to {int(self.player.get_user_volume())}")
            else:
                self.privateMessage(textmessage.nFromUserID, "Ini sudah volume yang diatur")
        except (ValueError, IndexError):
            self.privateMessage(textmessage.nFromUserID, f"Volume saat ini adalah {int(self.player.get_user_volume())}")

    def handle_seek_forward(self, textmessage: TextMessage):
        user=self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return

        if self.player.is_playing==False:
            self.privateMessage(textmessage.nFromUserID, "Tidak ada yang sedang diputar")
            return

        try:
            _, amount = ttstr(textmessage.szMessage).split(" ", 1)
            amount=int(amount)
            self.player.seek_forward(amount)
        except ValueError:
            self.player.seek_forward(self.playback_config['seek_step'])

    def handle_seek_back(self, textmessage: TextMessage):
        user=self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return

        if self.player.is_playing==False:
            self.privateMessage(textmessage.nFromUserID, "Tidak ada yang sedang diputar")
            return

        try:
            _, amount = ttstr(textmessage.szMessage).split(" ", 1)
            amount=int(amount)
            self.player.seek_back(amount)
        except ValueError:
            self.player.seek_back(self.playback_config['seek_step'])

    def handle_pause(self, textmessage: TextMessage):
        user=self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return

        title=self.player._media_title
        if self.player.playback_time is None:
            self.privateMessage(textmessage.nFromUserID, "Maaf, tidak ada yang bisa dijeda.")
            return
        elif self.player.is_playing==True and self.player.pause == False:
            self.player.pause_stream()
            self.enableVoiceTransmission(False)
            if textmessage.nMsgType == TextMsgType.MSGTYPE_USER:
                self.privateMessage(textmessage.nFromUserID, f"Dijeda: {title}")
            elif self.music_announce:
                self.send_message(f"{ttstr(user.szNickname)} paused the playback")
            self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Paused: {title}"))
        elif self.player.pause == True:
            self.enableVoiceTransmission(True)
            self.player.pause=False
            # self.player.is_playing=True
            if textmessage.nMsgType == TextMsgType.MSGTYPE_USER:
                self.privateMessage(textmessage.nFromUserID, f"Dilanjutkan: {title} 🎵")
            self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar: {title} 🎵"))

    def get_video_link(self, textmessage: TextMessage):
        if self.player.current_link is None or not self.player.current_link.startswith("http"):
            self.privateMessage(textmessage.nFromUserID, "Tidak ada yang sedang diputar")
            return
        else:
            self.privateMessage(textmessage.nFromUserID, self.player.current_link)

    def handle_autoplay(self, textmessage: TextMessage):
        """Nyalakan/matikan autoplay (/ap). Kalau nyala, begitu satu lagu
        selesai bot otomatis muter lagu berikutnya yang dipilih picker
        berskor (seed = lagu terakhir yang dipilih user; mode campur =
        artis beda gaya sama, mode artis = kebanyakan artis sama).
        Cara pakai: /ap (nyala/mati), /ap mix (nyala + mode campur),
        /ap artist (nyala + mode artis), /ap off (mati).
        Konfirmasi SELALU ke PM pengirim, tidak pernah ke channel."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        try:
            parts = ttstr(textmessage.szMessage).strip().split()
            arg = parts[1].lower() if len(parts) > 1 else ""
        except (AttributeError, IndexError, ValueError):
            arg = ""
        if arg == "mix":
            self.player.set_autoplay_mode("mix")
            self.autoplay = True
            self.privateMessage(textmessage.nFromUserID, "Autoplay NYALA, mode campur 🎵 Lagu bakal muter terus, artisnya ganti-ganti tapi gayanya sama.")
            return
        if arg == "artist":
            self.player.set_autoplay_mode("artist")
            self.autoplay = True
            self.privateMessage(textmessage.nFromUserID, "Autoplay NYALA, mode artis 🎵 Lagu bakal muter terus, kebanyakan dari artis yang sama kayak lagu yang kamu pilih.")
            return
        if arg in ("off", "mati"):
            self.autoplay = False
            self.privateMessage(textmessage.nFromUserID, "Autoplay MATI. Lagu berhenti setelah yang ini selesai.")
            return
        if arg in ("on", "nyala"):
            self.autoplay = True
            self.privateMessage(textmessage.nFromUserID, "Autoplay NYALA 🎵 Lagu bakal muter terus, ganti-ganti sendiri.")
            return
        # Tanpa argumen: toggle seperti dulu.
        self.autoplay = not self.autoplay
        # Konfirmasi autoplay SELALU ke PM pengirim (Emon: "cukup dikirim
        # di pribadi"), tidak pernah ke channel — supaya channel tetap bersih.
        if self.autoplay:
            mode_text = "campur" if self.player.autoplay_mode == "mix" else "artis"
            self.privateMessage(textmessage.nFromUserID, f"Autoplay NYALA, mode {mode_text} 🎵 Lagu bakal muter terus, ganti-ganti sendiri.")
        else:
            self.privateMessage(textmessage.nFromUserID, "Autoplay MATI. Lagu berhenti setelah yang ini selesai.")

    def handle_forget_autoplay(self, textmessage: TextMessage):
        """Lupakan riwayat autoplay ('lupakan' / /lupakan): kosongkan
        file riwayat disk 500 lagu supaya lagu-lagu yang sudah diputar
        boleh diputar lagi oleh autoplay. Konfirmasi ke PM pengirim."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        self.player.autoplay_history.clear()
        self.privateMessage(textmessage.nFromUserID, "Riwayat autoplay sudah dilupakan 🎵 Lagu-lagu yang sudah diputar boleh diputar lagi.")

    def handle_music_announce(self, textmessage: TextMessage):
        """Nyalakan/matikan pengumuman musik di channel (/umumkan).
        Bawaan mati: musik tetap bunyi, tapi tanpa tulisan di channel."""
        user = self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return
        self.music_announce = not self.music_announce
        # Konfirmasi /umumkan SELALU ke PM pengirim (sama kayak autoplay),
        # tidak pernah ke channel — supaya channel tetap bersih.
        if self.music_announce:
            self.privateMessage(textmessage.nFromUserID, "Pengumuman musik NYALA 🎵 Bot bakal kasih tahu di channel tiap kali ada lagu yang diputar.")
        else:
            self.privateMessage(textmessage.nFromUserID, "Pengumuman musik MATI. Musik tetap bunyi, tapi tanpa tulisan di channel.")

    def _play_next_autoplay(self):
        """Putar lagu berikutnya dari hasil pencarian (dipakai autoplay).
        Kalau sudah di ujung daftar, balik lagi ke lagu pertama supaya
        musiknya jalan terus dan lagunya tetap ganti-ganti.
        Pengaman: lewati video yang judulnya sama dengan lagu yang sedang
        diputar (lagu yang sama dari pengunggah lain) supaya autoplay tidak
        muter lagu yang sama berulang-ulang. Lagu yang sudah diputar di
        sesi ini juga dilewati kalau masih ada yang belum diputar
        (fix lagu diulang, 2 Des 2026)."""
        # Seluruh ganti lagu dikunci _track_lock (fix /n berulang):
        # autoplay tidak boleh berebut dengan N/B/watchdog.
        with self._track_lock:
            if not self.player.search_results:
                return
            total = len(self.player.search_results)
            # Autoplay TIDAK BOLEH balik ke lagu yang sudah diputar di
            # sesi ini, walau daftar sudah habis (fix pengulangan
            # murni-autoplay, 2 Des 2026): allow_played=False. Kalau
            # tidak ada lagu beda yang belum diputar, musik berhenti
            # sampai rekomendasi baru datang (flag _autoplay_exhausted;
            # dilanjutkan _on_recommendations), bukan mengulang lagu.
            target = self._next_different_index(allow_played=False)
            if target is None:
                if not getattr(self, "_autoplay_exhausted", False):
                    self._autoplay_exhausted = True
                    user_id = getattr(self, "_last_music_requester_id", None)
                    if user_id:
                        try:
                            self.privateMessage(user_id, "Daftarnya sudah habis dan semua lagunya sudah diputar, jadi gue berhenti dulu ya — gue lagi cari lagu baru, nanti lanjut sendiri 🎵")
                        except Exception:
                            pass
                    print("[autoplay] daftar habis, semua lagu sudah diputar — berhenti (tunggu rekomendasi)")
                # Berhenti bersih (matikan transmisi + kembalikan
                # status) supaya bot tidak menyiarkan sunyi.
                self._stop_playback_cleanup()
                return
            # Ada lagu baru: bersihkan flag kehabisan (kalau tadi sempat
            # habis, sekarang ada lagu lagi).
            self._autoplay_exhausted = False
            self.loading_new_track = True
            try:
                self.player.current_search_index = target
                # Tulis balik indeks ke daftar milik pemilik antrean aktif.
                self.player.save_search_user()
                next_link = self.player.search_results[target]['link']
                next_title = self.player.search_results[target]['title']
                self.player.current_link = next_link
                self.player.stop_for_replace()
                self.enableVoiceTransmission(True)
                self.player.play_stream(next_link)
                if self.music_announce:
                    self.send_message(f"Autoplay memutar: {next_title} 🎵")
                self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar: {next_title} 🎵"))
            finally:
                self.loading_new_track = False
            # Autoplay ala Rocky: kalau sisa lagu tinggal sedikit, ambil
            # rekomendasi lagu mirip di latar supaya daftar terus terisi.
            self._maybe_fetch_recommendations()
            # Prefetch: siapkan 2 lagu berikutnya di latar supaya jeda
            # antar lagu autoplay hilang (langsung bunyi dari file).
            self._prefetch_upcoming()

    def _prefetch_upcoming(self, count=2, _from_timer=False):
        """Prefetch (diam-diam) lagu-lagu berikutnya di antrean supaya
        pas gilirannya tiba langsung bunyi dari file lokal (fix 2).
        Ambil 2 lagu BERIKUTNYA yang lagunya beda dari lagu sekarang
        (aturan yang sama kayak tombol N) — muter keliling daftar kalau
        perlu. Tanpa pesan, tanpa mengubah antrean.
        Jeda (perbaikan tersendat, 1 Des 2026): panggilan pertama
        TIDAK langsung prefetch — dijadwalkan lewat Timer
        _PREFETCH_START_DELAY_SECS detik; saat timer berbunyi, daftar
        upcoming DIHITUNG ULANG dari antrean sekarang (bukan daftar
        basi), lalu prefetch jalan. _from_timer=True = panggilan dari
        timer, langsung prefetch tanpa jadwal ulang."""
        try:
            results = self.player.search_results or []
            if not results:
                return
            idx = self.player.current_search_index
            current_title = ""
            try:
                current_title = results[idx].get("title", "")
            except (IndexError, AttributeError, TypeError):
                return
            upcoming = []
            total = len(results)
            step = 1
            while len(upcoming) < count and step <= total:
                item = results[(idx + step) % total]
                title = item.get("title", "")
                # Beda dari lagu sekarang DAN beda dari yang sudah dipilih
                # (dua varian lagu yang sama tidak boleh mengisi 2 slot —
                # tombol N melewati varian yang sama, jadi slot kedua
                # terbuang kalau isinya varian lagu yang sama).
                if (not _same_song(title, current_title) and not any(
                        _same_song(title, prev.get("title", ""))
                        for prev in upcoming)):
                    upcoming.append(item)
                step += 1
            if upcoming:
                if not _from_timer:
                    # Jadwalkan prefetch sesudah jeda (lihat konstanta
                    # di atas). Timer lama dibatalkan dulu — N yang
                    # ditekan cepat selalu menjadwalkan ulang dengan
                    # daftar terbaru, jadi prefetch tidak pernah basi.
                    _old = getattr(self, "_prefetch_timer", None)
                    if _old is not None:
                        try:
                            _old.cancel()
                        except Exception:
                            pass
                    _t = threading.Timer(
                        _PREFETCH_START_DELAY_SECS,
                        lambda: self._prefetch_upcoming(
                            count=count, _from_timer=True))
                    _t.daemon = True
                    self._prefetch_timer = _t
                    _t.start()
                    return
                self.player.prefetch_tracks(upcoming)
                # P4: hangatkan juga URL stream 2 lagu berikutnya
                # (bersamaan dengan prefetch file) — kalau file
                # prefetch terhapus sebelum giliran tiba, URL sudah
                # ada di cache (6 jam) dan play_stream tidak perlu
                # ekstraksi 16 detik. warm non-blocking + didedup
                # (tidak ekstrak dua kali), jadi tidak menambah
                # waktu tunggu lagu yang sedang bunyi.
                for _item in upcoming:
                    try:
                        self.player.warm_stream_info(
                            _item.get("link", ""))
                    except Exception:
                        pass
        except (AttributeError, TypeError):
            return

    def _maybe_fetch_recommendations(self):
        """Autoplay ala Rocky/MediaStreamer: kalau autoplay nyala, ambil
        rekomendasi lagu mirip dari Mix YouTube di thread latar (tidak
        menghentikan lagu yang sedang diputar). Lagu baru disisipkan
        TEPAT SETELAH lagu yang sedang diputar supaya artisnya cepat
        berganti — mis. habis Putri Gisella langsung Andika Mahesa,
        terus ganti-ganti tanpa bosan (kayak MediaStreamer). Jumlah lagu
        baru memang acak (kadang 15, kadang 10, kadang 7, kadang 1) —
        tergantung apa yang dikembalikan YouTube untuk lagu itu.
        Rekomendasi diambil LEBIH AWAL (sisa lagu tinggal 15 atau
        kurang, bukan cuma pas mau habis) supaya variasinya cepat masuk.
        Tambahan: ambil rekomendasi LEBIH AWAL lagi kalau sisa lagu yang
        BEDA dari lagu sekarang tinggal 2 atau kurang (mis. daftar
        isinya varian lagu yang sama semua) — supaya daftar cepat
        keisi lagu beda-beda dan tidak membosankan. Satu lagu cuma
        diambil rekomendasinya sekali (dicatat video_id-nya)."""
        if not self.autoplay:
            return
        if self._fetching_recommendations:
            return
        try:
            results = self.player.search_results
            if not results:
                return
            remaining = len(results) - self.player.current_search_index - 1
            if remaining > 15:
                # Daftar masih panjang, tapi kalau sisa lagu yang BEDA
                # dari lagu sekarang tinggal dikit (sisanya varian lagu
                # yang sama), ambil rekomendasi sekarang juga.
                try:
                    current_title = results[self.player.current_search_index].get("title", "")
                except (IndexError, AttributeError, TypeError):
                    return
                different = 0
                for item in results[self.player.current_search_index + 1:]:
                    if not _same_song(item.get("title", ""), current_title):
                        different += 1
                        if different > 2:
                            break
                if different > 2:
                    return
            current_link = self.player.current_link or ""
            video_id = ""
            if "watch?v=" in current_link:
                video_id = current_link.split("watch?v=", 1)[1].split("&")[0].split("#")[0]
            if not video_id:
                return
            # Sudah pernah ambil rekomendasi untuk lagu ini? Lewati.
            if video_id == self._last_recommendation_video_id:
                return
            self._last_recommendation_video_id = video_id
        except (IndexError, AttributeError, TypeError):
            return
        self._fetching_recommendations = True

        def _on_recommendations(new_songs):
            try:
                # Sisipan daftar dikunci _track_lock supaya tidak
                # berebut dengan ganti lagu (N/B/autoplay/watchdog)
                # yang sedang membaca/mengubah indeks daftar.
                with self._track_lock:
                    existing_titles = []
                    try:
                        for item in (self.player.search_results or []):
                            existing_titles.append(item.get("title", ""))
                    except (AttributeError, TypeError):
                        pass
                    try:
                        for title in (self.player.recent_history or {}).keys():
                            existing_titles.append(title)
                    except (AttributeError, TypeError):
                        pass
                    added = 0
                    # Sisipkan lagu baru TEPAT SETELAH lagu yang sedang
                    # diputar (bukan di ujung daftar) supaya artisnya cepat
                    # berganti — habis Putri Gisella langsung Andika Mahesa.
                    try:
                        insert_at = self.player.current_search_index + 1
                    except (AttributeError, TypeError):
                        insert_at = len(self.player.search_results or [])
                    for song in (new_songs or []):
                        if added >= 15:
                            break
                        title = song.get("title", "")
                        link = song.get("link", "")
                        if not title or not link:
                            continue
                        # Lagu dianggap sudah ada kalau judul intinya sama
                        # dengan lagu di daftar/riwayat (lagu yang sama dari
                        # pengunggah berbeda, atau kompilasi yang memuatnya).
                        if any(_same_song(title, prev) for prev in existing_titles):
                            continue
                        # Lapisan kedua: jangan sisipkan lagu yang sudah
                        # ada di riwayat disk 500 lagu (autoplay_history)
                        # — picker sudah menyaring, tapi lagu yang sudah
                        # diputar sesi ini tidak boleh masuk lagi ke
                        # daftar lewat rekomendasi (fix pengulangan).
                        try:
                            _vid = ""
                            if "watch?v=" in link:
                                _vid = link.split("watch?v=", 1)[1].split("&")[0].split("#")[0]
                            _hist = getattr(self.player, "autoplay_history", None)
                            if _hist is not None and _hist.contains(_vid or None, title, ""):
                                continue
                        except Exception:
                            pass
                        existing_titles.append(title)
                        try:
                            self.player.search_results.insert(insert_at + added, {"title": title, "link": link})
                        except (AttributeError, TypeError):
                            break
                        added += 1
                    if added:
                        print(f"[autoplay] rekomendasi: +{added} lagu baru (daftar kini {len(self.player.search_results)} lagu)")
                        # Lagu baru disisipkan tepat sesudah lagu sekarang —
                        # langsung prefetch supaya gilirannya nanti instan.
                        self._prefetch_upcoming()
                # Autoplay sempat kehabisan lagu (flag _autoplay_exhausted)
                # dan rekomendasi baru BARU SAJA tiba: lanjutkan musik
                # sendiri dari lagu baru yang disisipkan (fix pengulangan
                # murni-autoplay, 2 Des 2026). Hanya kalau bot sedang
                # tidak memutar apa-apa (lagu habis = diam) supaya tidak
                # memotong lagu yang sedang jalan (mis. pengguna baru
                # saja menekan /p atau /n).
                if (added > 0
                        and getattr(self, "_autoplay_exhausted", False)
                        and getattr(self, "autoplay", False)
                        and not getattr(self.player, "is_playing", True)):
                    self._autoplay_exhausted = False
                    print("[autoplay] rekomendasi baru tiba sesudah daftar habis — lanjutkan")
                    try:
                        self._play_next_autoplay()
                    except Exception as e:
                        print(f"[autoplay] lanjut sesudah habis gagal ({e})")
            finally:
                self._fetching_recommendations = False

        self.player.fetch_recommendations(video_id, callback=_on_recommendations)

    def _stop_playback_cleanup(self):
        """Bersih-bersih saat pemutaran berakhir (dipakai ujung
        on_playback_end + guard radio/watchdog): matikan transmisi
        suara + kembalikan status bot."""
        self.enableVoiceTransmission(False)
        if self.bot_config['status_message'] is not None:
            self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(self.bot_config['status_message']))
        else:
            self.doChangeStatus(self.bot_config['gender'], ttstr(""))

    def _is_played_this_session(self, title):
        """True kalau `title` sudah diputar di sesi ini (ada di riwayat
        putar player — judul yang _same_song dengan judul riwayat).
        Dipakai supaya /n dan autoplay tidak mengulang lagu yang baru
        saja diputar saat daftar dibalik ke awal (fix lagu diulang,
        2 Des 2026)."""
        try:
            played = self.player.recent_history or {}
        except (AttributeError, TypeError):
            played = {}
        if not title:
            return False
        for prev in played.keys():
            if _same_song(title, prev):
                return True
        # Riwayat disk 500 lagu (autoplay_history): lagu yang sudah
        # diputar lebih awal di sesi ini tapi sudah keluar dari
        # recent_history (32 entri) tetap dihitung sudah diputar —
        # kalau tidak, autoplay bisa balik ke lagu lama sesudah
        # recent_history berputar (fix pengulangan, 2 Des 2026).
        try:
            hist = getattr(self.player, "autoplay_history", None)
            if hist is not None and hist.contains(None, title, ""):
                return True
        except Exception:
            pass
        return False

    def _next_different_index(self, allow_played=True):
        """Indeks lagu BERIKUTNYA yang lagunya BEDA dari lagu sekarang
        di antrean aktif (acak kalau mode acak nyala). Dipakai /n,
        autoplay, dan watchdog — urutan pilihan (fix lagu diulang,
        2 Des 2026):
        1. Maju (tanpa balik ke awal) ke lagu beda yang BELUM diputar
           di sesi ini.
        2. Kalau tidak ada: picu ambil rekomendasi di latar supaya
           daftar bertambah, lalu cari lagu beda yang belum diputar di
           SELURUH daftar (termasuk balik ke awal).
        3. Kalau tetap tidak ada DAN allow_played=True: lagu beda
           berikutnya (boleh yang sudah diputar) — putar keliling
           seperti dulu, supaya tombol N tidak pernah diam.
           Kalau allow_played=False (autoplay/watchdog): kembalikan
           None — musik berhenti daripada mengulang lagu yang sudah
           diputar di sesi ini (fix pengulangan murni-autoplay).
        Kembalikan None kalau daftar kosong / tidak ada lagu beda sama
        sekali (cuma satu lagu / semua varian lagu yang sama)."""
        try:
            results = self.player.search_results or []
        except (AttributeError, TypeError):
            return None
        if not results:
            return None
        total = len(results)
        try:
            current = self.player.current_search_index
            current_title = results[current].get("title", "")
        except (IndexError, AttributeError, TypeError):
            return None

        def _different(idx):
            return not _same_song(
                results[idx].get("title", ""), current_title)

        def _different_unplayed(idx):
            title = results[idx].get("title", "")
            return (not _same_song(title, current_title)
                    and not self._is_played_this_session(title))

        # Urutan tanpa balik ke awal, lalu seluruh daftar (balik awal).
        forward = list(range(current + 1, total))
        wrapped = forward + list(range(0, current))
        if self.player.shuffle_mode == "on" and total > 1:
            cand = [i for i in wrapped if _different_unplayed(i)]
            if not cand:
                try:
                    self._maybe_fetch_recommendations()
                except Exception:
                    pass
                # Fallback ke lagu yang sudah diputar cuma kalau
                # allow_played (tombol /n). Autoplay/watchdog: tetap
                # None supaya tidak mengulang (lagu baru datang lewat
                # callback rekomendasi).
                if allow_played:
                    cand = [i for i in wrapped if _different(i)]
            return random.choice(cand) if cand else None
        for i in forward:
            if _different_unplayed(i):
                return i
        # Mau balik ke awal: picu rekomendasi dulu supaya daftar
        # bertambah dan tidak perlu mengulang lagu lama.
        try:
            self._maybe_fetch_recommendations()
        except Exception:
            pass
        for i in wrapped:
            if _different_unplayed(i):
                return i
        # Langkah 3 cuma kalau allow_played (tombol /n — pengguna
        # menekan sendiri, jadi boleh balik ke lagu yang sudah
        # diputar supaya N tidak diam). Autoplay/watchdog memanggil
        # dengan allow_played=False: kalau tidak ada lagu beda yang
        # belum diputar, kembalikan None (musik berhenti) daripada
        # mengulang lagu sesi ini (fix pengulangan, 2 Des 2026).
        if not allow_played:
            return None
        for i in wrapped:
            if _different(i):
                return i
        return None

    def _find_next_index(self):
        """Indeks lagu BERIKUTNYA yang lagunya BEDA dari lagu sekarang
        di antrean aktif (acak kalau mode acak nyala). None kalau tidak
        ada lagu beda lagi (akhir daftar / daftar kosong / cuma satu
        lagu). Dipakai watchdog (lagu macet) — beda dengan tombol N
        yang tetap memutar lagu berikutnya walau lagunya sama.
        Watchdog juga tidak boleh mengulang lagu sesi ini
        (allow_played=False): kalau tidak ada lagu beda yang belum
        diputar, kembalikan None supaya _watchdog_next berhenti."""
        return self._next_different_index(allow_played=False)

    def _on_player_status(self, kind):
        """P2: Player memberi tahu (sekali per lagu) — DULU kirim PM
        singkat ke peminta musik ('Lagu ini gagal dimuat langsung,
        gue unduh dulu...' / 'Lagi nyiapin lagunya...').
        DIMATIKAN 3 Des 2026 (aturan Emon: PM pribadi CUMA saat
        memutar 'Lagi muter' — jangan PM kalau lagu gagal dimuat).
        Fungsi dibiarkan (dipanggil Player) tapi tidak mengirim apa-apa.
        """
        return

    def _on_watchdog_stuck(self):
        """Watchdog: lagu macet (time-pos diam >30 detik). Radio macet
        -> berhenti + PM; lagu biasa -> lewati ke lagu berikutnya + PM;
        kalau daftar sudah habis -> berhenti + PM. Dipanggil dari
        thread watchdog Player (bukan thread utama)."""
        try:
            user_id = getattr(self, "_last_music_requester_id", None)
            if getattr(self.player, "_current_is_radio", False):
                # Radio macet: berhenti. _watchdog_stopping membuat
                # on_playback_end cuma bersih-bersih (tanpa PM ganda);
                # PM macetnya dikirim di sini.
                self._watchdog_stopping = True
                self.player.stop()
                if user_id:
                    self.privateMessage(user_id, "Radionya macet, jadi gue berhentiin dulu ya \U0001f4fb")
                print("[watchdog] radio macet — berhenti")
                return
            if user_id:
                self.privateMessage(user_id, "Lagunya macet, gue lewatin ke lagu berikutnya ya \U0001f3b5")
            self._watchdog_next()
        except Exception as e:
            print(f"[watchdog] _on_watchdog_stuck gagal ({e})")

    def _watchdog_next(self):
        """Lewati lagu yang macet ke lagu berikutnya (jalur watchdog).
        Kalau tidak ada lagu beda lagi, berhenti + PM."""
        # Dikunci _track_lock seperti N/B/autoplay (fix /n berulang):
        # watchdog tidak boleh berebut ganti lagu dengan yang lain.
        with self._track_lock:
            user_id = getattr(self, "_last_music_requester_id", None)
            target = self._find_next_index()
            if target is None:
                # Akhir daftar — berhenti (on_playback_end cuma
                # bersih-bersih karena _watchdog_stopping).
                self._watchdog_stopping = True
                self.player.stop()
                if user_id:
                    self.privateMessage(user_id, "Lagunya macet dan daftarnya sudah habis, jadi musiknya berhenti dulu ya.")
                return
            results = self.player.search_results
            self.loading_new_track = True
            try:
                self.player.current_search_index = target
                self.player.save_search_user()
                next_link = results[target]['link']
                next_title = results[target]['title']
                self.player.current_link = next_link
                self.player.stop_for_replace()
                self.enableVoiceTransmission(True)
                self.player.play_stream(next_link, by_user=True)
                if user_id:
                    self.privateMessage(user_id, f"Memutar: {next_title} \U0001f3b5")
                self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar: {next_title} \U0001f3b5"))
            finally:
                self.loading_new_track = False
            self._prefetch_upcoming()

    def on_playback_end(self):
        """Callback function to be called when playback ends."""
        if self.loading_new_track:
            return

        # Lagu yang berakhir BUKAN lagu yang sedang diputar (sudah
        # diganti N/B/autoplay/watchdog/ulang sebelum event ini sampai
        # — event mpv datang asinkron): jangan lanjut autoplay/ulang,
        # karena lagu penggantinya sudah (atau sedang) diputar. Tanpa
        # ini, /n yang ditekan cepat bisa memicu autoplay ekstra
        # sesudah bendera loading_new_track keburu dibersihkan
        # (fix /n berulang, 2 Des 2026). _play_start_link dicatat
        # player di awal play_stream; current_link diganti ke lagu
        # baru SEBELUM stop() di semua jalur ganti lagu.
        try:
            _start_link = getattr(self.player, "_play_start_link", None)
            _current_link = getattr(self.player, "current_link", None)
        except (AttributeError, TypeError):
            _start_link = None
            _current_link = None
        if _start_link is not None and _start_link != _current_link:
            return

        # Fallback unduh-dulu sedang berjalan (stream gagal muat <10
        # detik, player sedang mengunduh file lokalnya): tahan
        # autoplay — lagu pengganti belum diputuskan, jadi event akhir
        # ini bukan akhir lagu yang sebenarnya (fix ganti-ganti
        # sendiri, 2 Des 2026). _play_downloaded yang menyelesaikan
        # (putar file, atau gagal lalu end_callback normal).
        if getattr(self.player, "_fallback_downloading", False):
            return

        # Dihentikan watchdog (radio macet / daftar habis): PM sudah
        # dikirim _on_watchdog_stuck; di sini cuma bersih-bersih,
        # JANGAN lanjut autoplay/ulang. Flag sekali pakai.
        if getattr(self, "_watchdog_stopping", False):
            self._watchdog_stopping = False
            self._stop_playback_cleanup()
            return

        # Radio berakhir sendiri (stream putus): berhenti + PM sekali.
        # Kalau current_link None, itu pengguna yang stop sendiri
        # (handle_stop) — jangan PM ganda, cuma bersih-bersih.
        if getattr(self.player, "_current_is_radio", False):
            self._stop_playback_cleanup()
            if self.player.current_link is not None:
                user_id = getattr(self, "_last_music_requester_id", None)
                if user_id:
                    self.privateMessage(user_id, "Radionya putus, coba stasiun lain atau /radio lagi ya 📻")
            return

        # Mode video berakhir sendiri: lanjut ke video berikutnya di
        # antrean video (tanpa PM tiap video — yang didengar user
        # adalah suara videonya sendiri); kalau antrean video habis,
        # berhenti bersih. Video TIDAK memicu autoplay musik dan
        # TIDAK mengulang ke awal.
        if getattr(self.player, "_current_is_video", False):
            if self._play_next_video(announce=False):
                return
            self._stop_playback_cleanup()
            return

        # Mode ulang satu: putar lagi lagu yang sedang diputar (paling
        # spesifik — menang atas autoplay).
        if self.player.repeat_mode == "one" and self.player.search_results:
            if self._play_search_index(self.player.current_search_index):
                return

        # Autoplay: kalau nyala, langsung lanjut ke lagu berikutnya.
        if self.autoplay and self.player.search_results:
            self._play_next_autoplay()
            return

        # Mode ulang semua (autoplay mati): antrean habis -> mulai lagi
        # dari awal (atau acak kalau mode acak nyala).
        if self.player.repeat_mode == "all" and self.player.search_results:
            total = len(self.player.search_results)
            if self.player.shuffle_mode == "on" and total > 1:
                target = self.player.next_index_random(
                    total, self.player.current_search_index)
            else:
                target = 0
            if self._play_search_index(target):
                return

        self._stop_playback_cleanup()

    def get_duration(self, textmessage: TextMessage):
        if self.player.is_playing is False:
            self.privateMessage(textmessage.nFromUserID, "Tidak ada yang sedang diputar")
            return

        elapsed_time=self.player.playback_time
        remaining_time=self.player.duration - self.player.playback_time
        self.privateMessage(textmessage.nFromUserID, f"Durasi total: {self.player.format_time(self.player.duration)}. Waktu berjalan: {self.player.format_time(elapsed_time)}. Sisa waktu: {self.player.format_time(remaining_time)}")

    def handle_recent_history(self, textmessage: TextMessage):
        """Sends the recent history to the user in chunks of 4."""
        history_str = self.player.get_recent_history()
        history_lines = history_str.splitlines()
        for i in range(0, len(history_lines), 4):
            chunk = "\n".join(history_lines[i:i + 4])
            self.privateMessage(textmessage.nFromUserID, chunk)

    def handle_play_from_history(self, textmessage: TextMessage):
        """Plays a video from the history based on user input."""
        user=self.getUser(textmessage.nFromUserID)
        if user.nChannelID is not self.getMyChannelID():
            self.privateMessage(textmessage.nFromUserID, "Maaf, kamu tidak ada di channel yang sama")
            return

        try:
            _, index_str = ttstr(textmessage.szMessage).split(" ", 1)
            index = int(index_str)
            self.enableVoiceTransmission(True)
            result = self.player.play_from_history(index)
            self.send_message(f"{ttstr(user.szNickname)} meminta memutar {self.player._media_title} dari riwayat \U0001f3b5")
            self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(f"Memutar: {self.player._media_title}"))
        except (ValueError, IndexError):
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /r <nomor>")

    def handle_notify_command(self, textmessage: TextMessage):
        """Handles the /notify command."""
        try:
            message = ttstr(textmessage.szMessage).split("/notify ", 1)[1]
            last_space_index = message.rfind(" ")
            nickname = message[:last_space_index]  # Nickname is before the last space
            telegram_chat_id = message[last_space_index + 1:]  # Chat ID is after the last space

            self.notifications[nickname] = {
                "user_id": textmessage.nFromUserID,
                "telegram_chat_id": telegram_chat_id
            }

            self.privateMessage(textmessage.nFromUserID, f"Oke. Kamu akan diberi tahu saat {nickname} masuk ke server.")

        except (ValueError, IndexError):
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /notify <nama_panggilan> <id_chat_telegram>")

    def handle_unotify_command(self, textmessage: TextMessage):
        try:
            message = ttstr(textmessage.szMessage).split("/unotify ", 1)[1]
            last_space_index = message.rfind(" ")
            username = message[:last_space_index]
            telegram_chat_id = message[last_space_index + 1:]

            self.username_notifications[username] = {  # Add to dictionary
                "user_id": textmessage.nFromUserID,
                "telegram_chat_id": telegram_chat_id
            }

            self.privateMessage(textmessage.nFromUserID, f"Oke. Kamu akan diberi tahu saat {username} masuk ke server.")

        except (ValueError, IndexError):
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /unotify <nama_pengguna> <id_chat_telegram>")

    def handle_tell_command(self, textmessage: TextMessage):
        try:
            _, target_username, *message_parts = ttstr(textmessage.szMessage).split(" ", 2)
            message = " ".join(message_parts)
            username = ttstr(textmessage.szFromUsername).lower()
            nickname = ttstr(self.getUser(textmessage.nFromUserID).szNickname)
            sender_ip = ttstr(self.getUser(textmessage.nFromUserID).szIPAddress)

            if target_username in self.user_messages:
                for sender_data in self.user_messages[target_username]:
                    if (sender_data["ip"] == sender_ip or
                        (sender_data["username"] == sender_username and sender_username not in ("guest", self.accounts_config['custom_username'])) or
                        sender_data["nickname"] == sender_nickname):
                        self.privateMessage(textmessage.nFromUserID, f"Kamu sudah punya pesan tertunda untuk {target_username}.")
                        return

            if target_username not in self.user_messages:
                self.user_messages[target_username] = []
            self.user_messages[target_username].append({
                "sender_username": username if username not in ("guest", self.accounts_config['custom_username']) else None,
                "sender_nickname": nickname,
                "ip": sender_ip,
                "message": message
            })

            self.privateMessage(textmessage.nFromUserID, f"Pesanmu untuk {target_username} sudah disimpan. Pesan akan disampaikan saat dia masuk.")

        except (ValueError, IndexError):
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /pm <nama_pengguna> <pesan>")

    def handle_messages_command(self, textmessage: TextMessage):
        """Handles the /messages command to display pending messages."""
        username = ttstr(textmessage.szFromUsername)
        nickname = ttstr(self.getUser(textmessage.nFromUserID).szNickname)
        sender_ip = ttstr(self.getUser(textmessage.nFromUserID).szIPAddress)

        messages_found = False

        for target_username, messages in self.user_messages.items():
            for sender_data in messages:
                if username not in ("guest", self.accounts_config['custom_username']):
                    if (sender_data.get("sender_username") == username and
                        sender_data.get("sender_nickname") == nickname):
                        self.privateMessage(textmessage.nFromUserID, 
                                             f"Pesan tertunda. Untuk: {sender_data['sender_username']} ({sender_data['sender_nickname']}): {sender_data['message']}")
                        messages_found = True
                else:
                    if sender_data["sender_nickname"] == nickname and sender_data["ip"] == sender_ip:
                        self.privateMessage(textmessage.nFromUserID, 
                                             f"Pesan tertunda. Untuk:  {sender_data.get('sender_username', 'Pengguna Tidak Dikenal')} ({sender_data['sender_nickname']}): {sender_data['message']}")
                        messages_found = True

        if not messages_found:
            self.privateMessage(textmessage.nFromUserID, "Kamu tidak punya pesan tertunda.")

    def handle_users_command(self, textmessage: TextMessage):
        """Handles the /users command to list online users."""
        recipient_id = textmessage.nFromUserID
        users = self.getServerUsers()

        for user in users:
            user_id = user.nUserID
            if user_id == self.getMyUserID():
                continue

            if user_id not in self.user_ip_info:
                country, city = self.get_user_location(user_id)
                if country and city:
                    self.user_ip_info[user_id] = {
                        "country": country,
                        "city": city,
                    }
                else:
                    print(f"Cannot identify country and city for user ID: {user_id}")
                    self.user_ip_info[user_id] = {"country": "Unknown", "city": "Unknown"}

            country_name = self.user_ip_info[user_id]["country"]
            nickname = ttstr(user.szNickname)
            username = ttstr(user.szUsername)
            status_message = ttstr(user.szStatusMsg)
            type='Administrator' if user.uUserType==UserType.USERTYPE_ADMIN else "Pengguna"

            user_info = f"Nama panggilan: {nickname}\nNama pengguna: {username}\nTipe: {type}\nDari: {country_name}\nStatus: {status_message}"
            self.privateMessage(recipient_id, user_info)

    def handle_new_account_command(self, textmessage: TextMessage):
        try:
            message = ttstr(textmessage.szMessage).strip()
            if not (message.startswith("/new <") and message.endswith(">")):
                self.privateMessage(textmessage.nFromUserID, "Format perintah tidak valid. Cara pakai: /new <nama_pengguna> <kata_sandi> <hak>")
                return

            parts = message[6:-1].split("> <")
            if len(parts) == 2:
                username = parts[0].strip()
                password = parts[1].strip()
                rights = []
            elif len(parts) == 3:
                username = parts[0].strip()
                password = parts[1].strip()
                rights_str = parts[2].strip()
                rights = [int(r) for r in rights_str.split()]
            else:
                self.privateMessage(textmessage.nFromUserID, "Format perintah tidak valid. Cara pakai: /new <nama_pengguna> <kata_sandi> [<hak>]")
                return

            account = UserAccount()
            account.szUsername = ttstr(username)
            account.szPassword = ttstr(password)
            account.uUserType = UserType.USERTYPE_DEFAULT
            account.uUserRights = self.account_creator.calculate_user_rights(rights)

            self.doNewUserAccount(account)
            self.privateMessage(textmessage.nFromUserID, f"Akun '{username}' berhasil dibuat.")

        except ValueError:
            self.privateMessage(textmessage.nFromUserID, "Format perintah tidak valid. Cara pakai: /new <nama_pengguna> <kata_sandi> <hak>")

    def onUserAccount(self, useraccount: UserAccount):
        username = ttstr(useraccount.szUsername)
        user_type = useraccount.uUserType

        if username == self.last_command_sender_username:
            user = self.getUserByUsername(ttstr(username))  # Get the User object
            if user:
                nickname = ttstr(user.szNickname)
                ip_address = ttstr(user.szIPAddress)
                status_message = ttstr(user.szStatusMsg)
                password = ttstr(useraccount.szPassword)

                info_message = (
                    f"Info Pengguna:\n"
                    f"  Nama panggilan: {nickname}\n"
                    f"  Nama pengguna: {username}\n"
                    f"  Kata sandi: {password}\n"  # Handle password securely
                    f"  Alamat IP: {ip_address}\n"
                    f"  Pesan status: {status_message}"
                )
                self.privateMessage(self.last_command_sender_id, info_message)
                self.last_command_sender_id = None
                self.last_command_sender_username = None

    def is_admin_user(self, user_id: int, username: str) -> bool:
        """Admin robot: nama ada di authorized_users ATAU admin server
        TeamTalk (USERTYPE_ADMIN). Tipe server dicek langsung tiap
        perintah supaya admin server yang sudah online sebelum Nadia
        nyala, atau sesudah Nadia restart, tetap dikenali tanpa harus
        login ulang (auto-add di onCmdUserLoggedIn cuma jalan pas login
        dan hilang tiap restart)."""
        lowered = [u.strip().lower() for u in self.accounts_config["authorized_users"]]
        if username.lower() in lowered:
            return True
        try:
            user = self.getUser(user_id)
        except Exception:
            return False
        if user is None:
            return False
        try:
            return user.uUserType == UserType.USERTYPE_ADMIN
        except Exception:
            return False

    def handle_admin_commands(self, textmessage: TextMessage):
        username = ttstr(textmessage.szFromUsername)
        user=self.getUser(textmessage.nFromUserID)
        user_ip=ttstr(user.szIPAddress)
        if self.is_admin_user(textmessage.nFromUserID, username):
            if textmessage.szMessage == ttstr("/reboot"):
                if user_ip in self.ssh_config['allowed_ips']:
                    self.send_broadcast_message("Perhatian, server sedang dimulai ulang...")
                    self.execute_ssh_command(textmessage, self.ssh_config["hostname"], self.ssh_config["port"], self.ssh_config["username"], self.ssh_config["password"], "reboot")
                else:
                    self.privateMessage(textmessage.nFromUserID, "Tidak diizinkan")
            elif textmessage.szMessage.startswith(ttstr("/exec")):
                if user_ip in self.ssh_config['allowed_ips']:
                    command = ttstr(textmessage.szMessage).split("/exec ", 1)[1]
                    self.execute_ssh_command(textmessage, self.ssh_config["hostname"], self.ssh_config["port"], self.ssh_config["username"], self.ssh_config["password"], command)
                else:
                    self.privateMessage(textmessage.nFromUserID, "Tidak diizinkan")
            elif textmessage.szMessage.lower().startswith(ttstr("/db ")):
                self.handle_duration_ban(textmessage, BanType.BANTYPE_IPADDR)
            elif textmessage.szMessage.lower().startswith(ttstr("/udb ")):
                self.handle_duration_ban(textmessage, BanType.BANTYPE_USERNAME)
            elif textmessage.szMessage.lower().startswith(ttstr("/dk ")):
                self.handle_duration_kick(textmessage)
            elif textmessage.szMessage.lower().startswith(ttstr("/b ")):
                self.handle_admin_broadcast(textmessage)
            elif textmessage.szMessage.lower() == ttstr("/clear"):
                self.handle_clear_command(textmessage)
            elif textmessage.szMessage.lower().startswith(ttstr("/clear ")):
                self.handle_clear_command(textmessage)
            elif textmessage.szMessage.lower().startswith(ttstr("/jail ")):
                self.handle_jail_command(textmessage)
            elif textmessage.szMessage.lower().startswith(ttstr("/unjail ")):
                self.handle_unjail_command(textmessage)
            elif textmessage.szMessage.startswith(ttstr("/cn ")):
                self.handle_change_name_command(textmessage)
            elif textmessage.szMessage == ttstr("/save"):
                self.save_bot_config(textmessage)
            elif textmessage.szMessage == ttstr("/jails"):
                self.handle_jails_command(textmessage)
            elif textmessage.szMessage.startswith(ttstr("/cs ")):
                self.handle_change_status(textmessage)
            elif textmessage.szMessage.startswith(ttstr("/cg ")):
                self.handle_change_gender(textmessage)
            elif textmessage.szMessage.startswith(ttstr("/new")) and textmessage.nMsgType == TextMsgType.MSGTYPE_USER:
                self.handle_new_account_command(textmessage)
        else:
            self.privateMessage(textmessage.nFromUserID, "Tidak diizinkan")

    def handle_duration_kick(self, textmessage: TextMessage):
        try:
            _, *message_parts = ttstr(textmessage.szMessage).split(" ", 1)
            last_space_index = message_parts[0].rfind(" ")

            if last_space_index != -1:
                nickname = message_parts[0][:last_space_index].strip()
                duration_str = message_parts[0][last_space_index + 1:].strip()
            else:
                nickname = message_parts[0].strip()
                duration_str = ""
            duration_seconds = self.parse_duration_string(duration_str)

            user = self.getUserByName(nickname)
            if user is not None:
                self.kick_user(user.nUserID)
                self.send_message(f"{ttstr(user.szNickname)} ditendang selama {duration_str}.", self.getMyChannelID())
                user_data = (
                    ttstr(user.szNickname),
                    ttstr(user.szIPAddress),
                    ttstr(user.szUsername) if ttstr(user.szUsername) != "guest" and ttstr(user.szUsername) != self.accounts_config['custom_username'] else None,
                )

                self.duration_kicks[user_data] = (duration_seconds, time.time() + duration_seconds)

            else:
                self.send_message(f"Pengguna '{nickname}' tidak ditemukan.", self.getMyChannelID())
        except ValueError as e:
            self.send_message(f"Format perintah tidak valid: {e}", self.getMyChannelID())

    def handle_duration_ban(self, textmessage: TextMessage, ban_type: BanType):
        try:
            _, *message_parts = ttstr(textmessage.szMessage).split(" ", 1)
            last_space_index = message_parts[0].rfind(" ")

            if last_space_index != -1:
                nickname = message_parts[0][:last_space_index].strip()
                duration_str = message_parts[0][last_space_index + 1:].strip()
            else:
                nickname = message_parts[0].strip()
                duration_str = ""
            duration_seconds = self.parse_duration_string(duration_str)

            user = self.getUserByName(nickname)
            if user is not None:
                if ban_type == BanType.BANTYPE_IPADDR:
                    self.ban_user(user.nUserID, BanType.BANTYPE_IPADDR)
                    self.send_message(f"{ttstr(user.szNickname)} diblokir selama {duration_str}.", self.getMyChannelID())
                    Thread(target=self.remove_ban_after_duration, args=(user, duration_seconds, BanType.BANTYPE_IPADDR)).start() 
                else:
                    self.ban_user(user.nUserID, BanType.BANTYPE_USERNAME)
                    self.send_message(f"{ttstr(user.szNickname)} diblokir selama {duration_str}.", self.getMyChannelID())
                    Thread(target=self.remove_ban_after_duration, args=(user, duration_seconds, BanType.BANTYPE_USERNAME)).start()

                self.kick_user(user.nUserID)

            else:
                self.send_message(f"Pengguna '{nickname}' tidak ditemukan.", self.getMyChannelID())
        except ValueError as e:
            self.send_message(f"Format perintah tidak valid: {e}", self.getMyChannelID())

    def parse_duration_string(self, duration_str):
        duration_parts = duration_str.split(":")
        duration_seconds = 0
        for part in duration_parts:
            if part[-1] == "s":
                duration_seconds += int(part[:-1])
            elif part[-1] == "m":
                duration_seconds += int(part[:-1]) * 60
            elif part[-1] == "h":
                duration_seconds += int(part[:-1]) * 3600
            elif part[-1] == "d":
                duration_seconds += int(part[:-1]) * 24 * 3600
            elif part[-1] == "w":
                duration_seconds += int(part[:-1]) * 7 * 24 * 3600
            elif part[-1] == "mo":
                duration_seconds += int(part[:-1]) * 30 * 24 * 3600
            elif part[-1] == "y":
                duration_seconds += int(part[:-1]) * 365 * 24 * 3600
            else:
                raise ValueError("Format durasi tidak valid")
        return duration_seconds
    
    def remove_ban_after_duration(self, user: User, duration_seconds: int, ban_type: BanType):
        time.sleep(duration_seconds)
        if ban_type == BanType.BANTYPE_IPADDR:
            self.doUnBanUser(user.szIPAddress, 0)
            self.send_message(f"Blokir IP {ttstr(user.szNickname)} sudah dibuka.", self.getMyChannelID())
        else:
            banned_user = BannedUser()
            banned_user.szUsername = user.szUsername
            banned_user.uBanTypes=BanType.BANTYPE_USERNAME 
            self.doUnbanUserEx(banned_user)
            self.send_message(f"Blokir nama pengguna {ttstr(user.szNickname)} sudah dibuka.", self.getMyChannelID())

    def handle_jail_command(self, textmessage: TextMessage):
        try:
            _, nickname = ttstr(textmessage.szMessage).split(" ", 1)
            user = self.getUserByName(nickname)
            if user is not None:
                self.bot_config["jail_users"].append(ttstr(user.szUsername))
                self.config_handler.save_bot_config(self.bot_config)

                jail_channel_id = self.getChannelIDFromPath(ttstr(self.bot_config["jail_channel"]))
                self.doMoveUser(user.nUserID, jail_channel_id)
                self.send_message(f"{ttstr(user.szNickname)} sudah dipenjara.", self.getMyChannelID())
            else:
                self.privateMessage(textmessage.nFromUserID, f"Pengguna '{nickname}' tidak ditemukan.")
        except ValueError:
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /jail <nama_panggilan>")

    def handle_unjail_command(self, textmessage: TextMessage):
        try:
            _, nickname = ttstr(textmessage.szMessage).split(" ", 1)
            user = self.getUserByName(nickname)
            if user is not None:
                if ttstr(user.szUsername) in self.bot_config["jail_users"]:
                    self.bot_config["jail_users"].remove(ttstr(user.szUsername))
                self.config_handler.save_bot_config(self.bot_config)

                root_channel_id = self.getRootChannelID()
                self.doMoveUser(user.nUserID, root_channel_id)
                self.send_message(f"{ttstr(user.szNickname)} sudah dibebaskan dari penjara.", self.getMyChannelID())
            else:
                self.privateMessage(textmessage.nFromUserID, f"Pengguna '{nickname}' tidak ditemukan.")
        except ValueError:
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /unjail <nama_panggilan>")

    def handle_change_name_command(self, textmessage: TextMessage):
        """Changes the bot's nickname."""
        try:
            _, new_name = ttstr(textmessage.szMessage).split(" ", 1)
            if new_name:
                self.bot_config["nickname"] = new_name
                self.doChangeNickname(ttstr(new_name))
                self.privateMessage(textmessage.nFromUserID, f"Nama bot diubah menjadi '{new_name}'.")
            else:
                self.privateMessage(textmessage.nFromUserID, "Tolong tulis nama baru.")
        except ValueError:
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /cn <nama_baru>")

    def handle_change_status(self, textmessage: TextMessage):
        """Changes the bot's status message."""
        try:
            _, status_message = ttstr(textmessage.szMessage).split(" ", 1)
            if status_message:
                self.bot_config["status_message"] = status_message
                self.doChangeStatus(self.bot_config['gender'], ttstr(status_message))
                self.privateMessage(textmessage.nFromUserID, "Berhasil")
            else:
                self.privateMessage(textmessage.nFromUserID, "Tolong tulis pesan.")
        except ValueError:
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /cs <status_baru>")

    def handle_change_gender(self, textmessage: TextMessage):
        try:
            _, gender_mode = ttstr(textmessage.szMessage).split(" ", 1)
            if gender_mode =="m".lower():
                self.bot_config["gender"] =0
                self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(self.bot_config['status_message']))
                self.privateMessage(textmessage.nFromUserID, "Berhasil")
            elif gender_mode =="f".lower():
                self.bot_config["gender"] =256
                self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(self.bot_config['status_message']))
                self.privateMessage(textmessage.nFromUserID, "Berhasil")
            elif gender_mode =="n".lower():
                self.bot_config["gender"] =4096
                self.doChangeStatus(ttstr(self.bot_config['gender']), ttstr(self.bot_config['status_message']))
                self.privateMessage(textmessage.nFromUserID, "Berhasil")
            else:
                self.privateMessage(textmessage.nFromUserID, "Mode yang tersedia: m untuk laki-laki, f untuk perempuan, n untuk netral.")
        except ValueError:
            self.privateMessage(textmessage.nFromUserID, "Perintah tidak valid. Cara pakai: /cg gender. Mode yang tersedia: m untuk laki-laki, f untuk perempuan, n untuk netral.")

    def save_bot_config(self, textmessage: TextMessage):
        self.config_handler.save_bot_config(self.bot_config)
        self.privateMessage(textmessage.nFromUserID, "Pengaturan bot tersimpan.")

    def handle_jails_command(self, textmessage: TextMessage):
        jailed_users = self.bot_config["jail_users"]
        if jailed_users:
            jailed_users_str = ", ".join(jailed_users)
            self.privateMessage(textmessage.nFromUserID, f"Pengguna yang dipenjara: {jailed_users_str}")
        else:
            self.privateMessage(textmessage.nFromUserID, "Tidak ada pengguna yang sedang dipenjara.")

    def handle_clear_command(self, textmessage: TextMessage):
        """Clears bans and duration kicks."""
        parts = ttstr(textmessage.szMessage).split(" ", 1)
        if len(parts) == 2:
            target = ttstr(parts[1])
            self.clear_for_target(target)
        else:
            self.clear_all()

    def clear_for_target(self, target):
        """Clears bans and duration kicks for a specific user."""
        # Try to unban by username
        if target in self.banned_users:
            self.unban_user(self.banned_users[target])
            self.send_message(f"Cleared bans and duration kicks for {ttstr(target)}.", self.getMyChannelID())
            return
        if target in self.duration_kicks:
            del self.duration_kicks[target]
            self.send_message(f"Cleared duration kick for {ttstr(target)}.", self.getMyChannelID())
            return
        self.send_message(f"Target '{ttstr(target)}' not found.", self.getMyChannelID())

    def clear_all(self):
        """Clears all bans and duration kicks."""
        # Make a copy of the keys before iterating
        ban_keys = list(self.banned_users.keys()) 

        for ban_key in ban_keys: 
            try:
                self.unban_user(self.banned_users[ban_key]) 
                self.clear_kick_duration(self.banned_users[ban_key])
            except KeyError as e:
                print(f"KeyError during clear_all: {e}")

        self.duration_kicks.clear()
        self.send_message(f"Cleared all bans and duration kicks.", self.getMyChannelID())

    def unban_user(self, banned_user):
        """Unbans a user based on the stored banned_users dictionary."""
        try:
            if banned_user.uBanTypes == BanType.BANTYPE_IPADDR:
                self.doUnBanUser(banned_user.szIPAddress, 0)
                del self.banned_users[banned_user.szIPAddress]
            elif banned_user.uBanTypes == BanType.BANTYPE_USERNAME:
                self.doUnbanUserEx(banned_user)
                del self.banned_users[banned_user.szUsername]
        except:
            print(f"Error during unban_user: {e}")

    def clear_kick_duration(self, banned_user):
        """Clears duration kicks for a user."""
        try:
            if ttstr(banned_user.szNickname) in self.duration_kicks:
                del self.duration_kicks[banned_user.szNickname]
        except KeyError as e:
            print(f"KeyError during clear_kick_duration: {e}")

    def handle_admin_broadcast(self, textmessage: TextMessage):
        try:
            message = ttstr(textmessage.szMessage).split("/b ", 1)[1]
            self.send_broadcast_message(f"Pesan dari admin: {message}")
        except:
            pass

    def getUserByName(self, nickname):
        nickname = ttstr(nickname)
        users = self.getServerUsers()
        for user in users:
            if user.szNickname.strip() == nickname:
                return user
        return None

    def privateMessage(self, user_id, message_text):
        message = TextMessage()
        message.nMsgType = 1
        message.nToUserID = user_id
        message.nFromUserID = self.getMyUserID()
        message.szMessage = ttstr(message_text)
        self.doTextMessage(message)

    def send_message(self, message_text, channel_id=None):
        if channel_id is None:
            channel_id=self.getMyChannelID()
        message = TextMessage()
        message.nMsgType = TextMsgType.MSGTYPE_CHANNEL
        message.nChannelID = channel_id
        message.szMessage = ttstr(message_text)
        self.doTextMessage(message)

    def is_vpn(self, ip_address):
        base_url = f"http://ip-api.com/json/{ip_address}"
        params = {
            "fields": "status,message,country,countryCode,city,proxy",
        }

        try:
            response = requests.get(base_url, params=params)
            response.raise_for_status()
            data = response.json()

            if data.get("status") == "success":
                if data.get("proxy") and self.bot_config['vpn_detection']==True:
                    return True
                else:
                    return False

            elif data.get("status") == "fail":
                 print(f"Error: {data.get('message')} for IP: {ip_address}")
                 return False


        except requests.exceptions.RequestException as e:
            print(f"Error checking VPN status: {e} for IP: {ip_address}")
            return False

    def ban_user(self, user_id, ban_type=BanType.BANTYPE_USERNAME):
        banned_user = BannedUser()
        while True:
            user = self.getUser(user_id)
            if user is not None:
                break
            else:
                continue
        if ban_type == BanType.BANTYPE_IPADDR:
            banned_user.szIPAddress = user.szIPAddress
            self.banned_users[user.szIPAddress] = banned_user
            banned_user.uBanTypes =BanType.BANTYPE_IPADDR
        else:
            if user.szUsername=='guest' or user.szUsername==self.accounts_config['custom_username']:
                banned_user.szIPAddress = user.szIPAddress
                self.banned_users[user.szIPAddress] = banned_user
                banned_user.uBanTypes =BanType.BANTYPE_IPADDR
            else:
                banned_user.szUsername = user.szUsername
                self.banned_users[user.szUsername] = banned_user
                banned_user.uBanTypes =BanType.BANTYPE_USERNAME
        self.doBan(banned_user)

    def send_broadcast_message(self, message_text):
        message = TextMessage()
        message.nMsgType = TextMsgType.MSGTYPE_BROADCAST
        message.szMessage = ttstr(message_text)
        self.doTextMessage(message)

    def kick_user(self, user_id):
        user_channel_id = self.getUser(user_id).nChannelID
        self.doKickUser(user_id, user_channel_id)
        self.doKickUser(user_id, 0)

    def send_broadcast_messages_at_intervals(self, messages, interval_minutes):
        random.seed()
        while True:
            if self.bot_config["random_message_interval"] > 0:
                message = random.choice(messages)
                nickname = self.get_nicknames()

                message = message.format(name=ttstr(nickname))

                self.send_broadcast_message(message)

                time.sleep(self.bot_config["random_message_interval"] * 60)

    def get_nicknames(self):
        online_users = self.getServerUsers()
        if online_users:
            random_user = random.choice(online_users)
            return random_user.szNickname
        else:
            return None

    def translate_and_send_message(self, textmessage):
        self.translation_pool.submit(self._translate_and_send, textmessage)  # Submit task to the pool

    def _translate_and_send(self, textmessage):
        if textmessage.szMessage != self.last_translated_message:
            try:
                detected_lang = langdetect.detect(ttstr(textmessage.szMessage))
                if detected_lang == self.target_lang:
                    return  # Skip translation if the source language matches the target language

                translated = GoogleTranslator(source=self.source_lang, target=self.target_lang).translate(ttstr(textmessage.szMessage))
                self.send_message(f"{translated}")
                self.last_translated_message = textmessage.szMessage
            except ValueError as e:
                self.send_message(f"Maaf: Bahasa tidak didukung ({e})")
                self.auto_translate = False

if __name__ == "__main__":
    logging.basicConfig(filename='errors.log', level=logging.ERROR, 
                        format='%(asctime)s - %(levelname)s - %(message)s')
    bot = TTUtilities()

    try:
        # Kontrol Telegram (Kontrol Istana): kendalikan 6 robot lewat
        # tombol Telegram. Kalau token Telegram tidak ada, thread
        # tidak jalan (bot TeamTalk tetap jalan normal).
        from bot.telegram_control import _get_telegram_control

        _get_telegram_control(bot).start()
    except Exception:
        logging.debug("Kontrol Telegram: gagal mulai thread", exc_info=True)

    messages = load_messages("messages.txt")
    message_thread = threading.Thread(target=bot.send_broadcast_messages_at_intervals, args=(messages, bot.bot_config["random_message_interval"]))
    message_thread.start()

    while True:
        try:
            bot.runEventLoop()
        except Exception as e:
            logging.exception(f"An error occured: {e}")