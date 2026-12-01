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
   rusak dan tidak menemukan apa-apa. Sekarang pencarian memakai yt-dlp lewat URL
   YouTube Music, dilengkapi `ytsearch` kalau hasilnya kurang dari 10. Perintahnya
   tetap `/p <judul lagu>`.
5. **Pengecualian `Stats`.** Robot `Stats` (sering login-logout tiap beberapa menit)
   dikecualikan dari broadcast lewat `TT_EXCLUDE_NICKNAMES=Stats`.

## Fitur baru (1 Desember 2026)

6. **Autoplay pakai picker berskor.** Autoplay (`/ap`) sekarang memilih lagu
   berikutnya dengan sistem skor (contoh dari Alpha Music Bot): kandidat dikumpulkan
   dari Mix lagu yang sedang diputar, Mix lagu terakhir, pencarian artis, dan
   pencarian judul mirip, lalu diberi skor — artis yang baru diputar dipenalti,
   bahasa yang beda dipenalti, artis yang sama/tetangga diberi bonus. Hanya lagu
   dengan skor minimal 25 yang dipilih. Mode `/ap mix` (artis ganti-ganti, bawaan)
   dan `/ap artist` (kebanyakan artis yang sama).
7. **Gerbang lagu Topic (contoh dari Parekoy Music Bot).** Jalur YouTube Music hanya
   menerima trek Topic resmi — video berita, tutorial, dan vlog tidak bisa masuk
   lewat autoplay.
8. **Riwayat anti-ulang 500 lagu.** Lagu yang sudah diputar disimpan di file
   `autoplay_history.txt` (per server) dan tidak akan diputar ulang. Perintah
   `lupakan` (PM atau `/lupakan` di channel) mengosongkan riwayat itu.
9. **Pencarian diurutkan berdasarkan kecocokan.** Hasil pencarian sekarang diberi
   skor kecocokan dengan kata yang dicari (judul + artis cocok, bonus lagu resmi,
   penalti live/karaoke/cover) — lagu yang dicari jadi nomor satu dan langsung
   diputar. Contoh: cari "putri gisella hari ini engkau di sana" langsung memutar
   lagu Putri Gisella itu, bukan versi live ngamen.
10. **Saringan video bukan-musik lengkap.** Judul hasil pencarian dan autoplay
    disaring dari kata penanda bukan-musik (berita, tutorial, vlog, podcast,
    karaoke, reaction, slowed/reverb, dan lain-lain) plus batas durasi 45–900 detik.
11. **Konfirmasi selalu ke PM.** Jawaban perintah (termasuk "Autoplay NYALA/MATI")
    selalu dikirim sebagai pesan pribadi ke pengirim, tidak pernah ke channel.
    Pergantian lagu autoplay juga tidak diumumkan di channel kecuali `/umumkan`
    dinyalakan (bawaan mati).
12. **Filter kata kasar.** Pesan di channel yang mengandung kata kasar (daftar di
    `blacklist.txt`, 201 kata) mendapat peringatan 1 dan 2, lalu ditendang pada
    peringatan ke-3. Bot dan admin dikecualikan; pesan pribadi (PM) tidak disaring.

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
