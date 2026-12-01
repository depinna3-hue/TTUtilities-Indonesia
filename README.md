# TTUtilities — Bahasa Indonesia (diperbaiki)

Bot TeamTalk 5: musik + penjaga server, berbahasa Indonesia.

Ini adalah **TTUtilities v2.2.3** buatan **BlindMasters team** (DiamondStar), yang sudah
diperbaiki dan diterjemahkan ke Bahasa Indonesia. Kode aslinya tetap milik BlindMasters;
yang diubah di sini hanya perbaikan bug dan terjemahan, dengan gaya sapaan imut ala Nadia.

## Yang diperbaiki dari versi asli

1. **Perintah admin jalan lagi.** Ada bug di cek admin (`TTUtilities.py`): daftar admin
   diubah jadi tulisan lalu dicek huruf per huruf, jadi tidak ada admin yang pernah
   dikenali dan semua perintah admin (`/b`, `/exec`, `/jail`, `/ban`, dll) diam-diam
   tidak jalan. Sudah diperbaiki jadi cek daftar yang benar.
2. **Broadcast saat orang masuk hanya untuk tamu.** User terdaftar tidak di-broadcast,
   hanya akun tamu (username kosong / `guest` / `Tamu`) yang disapa saat masuk. Setelan
   `detection_mode` tetap `2` (All Accounts) supaya cek keamanan berlaku ke semua akun,
   tapi sapaannya dibatasi ke tamu saja. Bot juga sudah dikecualikan dari broadcast
   dirinya sendiri saat start.
3. **Bahasa Indonesia.** Semua pesan yang dilihat user diterjemahkan ke Bahasa Indonesia
   (gaya imut ala Nadia untuk sapaan). Tidak ada lagi pesan Inggris.
4. **Cari lagu pakai yt-dlp.** Pencarian YouTube lama (`youtube-search-python`) sudah
   rusak dan tidak menemukan apa-apa. Sekarang pencarian memakai `ytsearch` dari yt-dlp,
   yang masih jalan. Perintahnya tetap `/p <judul lagu>`.
5. **Pengecualian `Stats`.** Robot `Stats` (sering login-logout tiap beberapa menit)
   dikecualikan dari broadcast lewat `TT_EXCLUDE_NICKNAMES=Stats`.

## Yang TIDAK ada di repo ini

File `TeamTalk_DLL/libTeamTalk5.so` (Linux, sekitar 101 MB) **tidak** ikut di-upload
karena GitHub menolak file di atas 100 MB. Ambil file itu dari paket TTUtilities asli
(folder `TeamTalk_DLL`) lalu taruh di folder `TeamTalk_DLL/` di sini. Tanpa file itu
bot tidak bisa jalan.

Pengguna Windows: pakai file `.py` di repo ini dengan DLL Windows kalian
(`TeamTalk5.dll`, `mpv.dll`) dari paket TTUtilities asli. Kode Python-nya sama.

## Kebutuhan

- Python 3
- mpv, ffmpeg, pulseaudio (Linux: `sudo apt install pulseaudio libmpv-dev mpv ffmpeg python3 python3-dev`)
- `pip install -r requirements.txt`

## Cara pakai

1. Salin `config_default.ini` menjadi `config.ini`, lalu isi:
   - `[server]`: alamat server, port, username, password bot.
   - `[bot]`: nickname, channel, dan lain-lain.
   - `[accounts]`: `authorized_users` = username admin, pisah koma (contoh: `admin,maca`).
     `detection_mode` = `2` supaya broadcast orang masuk jalan untuk semua akun.
   - `[exclusion]`: `nicknames` = `Stats` (atau nickname lain yang mau dikecualikan).
2. Jalankan: `python3 TTUtilities.py`
3. Di TeamTalk, ketik `/help` (PM ke bot) untuk daftar perintah.

Perintah yang sering dipakai: `/p <judul lagu>` (cari dan putar lagu),
`/b <pesan>` (broadcast ke server, admin saja), `/help` (daftar perintah).

## Kredit

- TTUtilities asli: **BlindMasters team** (DiamondStar). Lisensi dan atribusi asli
  tetap berlaku; lihat `changelog.txt` dan `readme.html`.
- Perbaikan + terjemahan Indonesia: Emon dan Luna (Muse), Desember 2026.
