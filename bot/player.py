import mpv
import os
import threading
import time
from bot.config_handler import ConfigHandler
import yt_dlp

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
        self.end_callback = None
        self.set_output_device()
        # Tanpa login OAuth2: plugin yt-dlp-youtube-oauth2 (username "oauth2")
        # memulai alur device-code interaktif dan macet menunggu kode, jadi
        # lagu tidak pernah diputar. Ekstraksi memakai cookies (kalau ada)
        # supaya YouTube tidak memblokir dengan bot-check.
        self.ydl = yt_dlp.YoutubeDL({
            'format': 'bestaudio[ext=m4a]/bestaudio/best', 
            'noplaylist': True,
            'extract-audio': True,
            'audio-format': 'm4a',
            **_YDL_COOKIES,
        })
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
            try:
                info = self.search_ydl.extract_info(f"ytsearch20:{query}", download=False)
                for entry in (info.get("entries") or []):
                    if not entry:
                        continue
                    video_id = entry.get("id", "")
                    link = (entry.get("webpage_url") or entry.get("url") or
                            (f"https://www.youtube.com/watch?v={video_id}" if video_id else ""))
                    title = entry.get("title") or ""
                    if link:
                        results.append({"title": title, "link": link})
            except Exception as e:
                print(f"Error searching YouTube: {e}")
            if callback:
                callback(results)

        threading.Thread(target=search_thread).start()  # Run search in a new thread

    def play_stream(self, link):
        """Plays the audio stream using yt_dlp."""
        try:
            info = self.ydl.extract_info(link, download=False)
            direct_link = info['url']  
            self.media_title = info['title']
            self.is_playing = True
            self.play(direct_link)
            self.current_link = link
            self.observe_property('idle-active', self._on_idle_active) 
            self.add_to_recent_history(self.media_title, link)

        except Exception as e:
            print(f"Error playing stream: {e}")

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