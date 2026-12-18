# Reels & Stories Auto-Editor Telegram Bot

A production-ready, modular Telegram bot (`aiogram` v3) that edits short videos (Reels & Stories) **locally** on modest hardware (**8 GB RAM, 7th-gen CPU, 512 GB SSD**) running 24/7.

## Features

**Cutting that sounds natural**
- Speech map from Silero VAD refined with an RMS energy envelope, so word endings are never clipped.
- Long silences shortened to a natural pause (more room after a word than before the next); short pauses kept.
- Filler sounds ("eee", "mmm", "uh", "эээ") removed, including the ones Whisper does not transcribe.
- Spoken fillers that are also real words ("haligi", "anu", "anaqa", "xullas", "ну", "короче") are cut only
  when the speaker hesitates: the word stands alone between pauses or is doubled. "Anu odam keldi" stays.
- **Meaning-aware cuts:** immediately repeated phrases and retaken sentences drop the earlier take; with
  an AI provider key an LLM also removes false starts and off-script talk ("is it recording?", "qaytadan").
  Plans that would delete over 40% of the speech are rejected.
- Cut points snap to the frame grid. Natural and Studio use 15 ms fades at cuts.
- Optional punch-in zoom on cuts and sentence starts that hides jump cuts.
- **Face-aware framing:** the speaker's face is tracked (YuNet on onnxruntime, ~2 s per 2-minute video);
  the 9:16 crop and the punch-in zoom follow it, so an off-centre speaker stays in frame.

**Audio modes**

Open **More settings → Audio** on a video or in `/settings`. Your choice stays in effect when
switching styles. Existing users who disabled Clean audio start in Original.

- **Natural** is the default. A single gentle pass reduces audible background noise by up to
  5 dB. It skips quiet recordings and leaves voice EQ, compression and loudness levelling off.
- **Original** leaves the sound unprocessed, including at cut boundaries. Choose **Pauses →
  Don't cut** to keep the entire track. If the MP4 container supports it, the bot copies the
  uncut audio stream directly, even with zooms and subtitles. For cuts or incompatible codecs,
  the bot uses lossless ALAC at the source sample rate. This can increase file size and requires
  a player with ALAC support. Upload size retries only compress the video in this mode.
- **Studio** applies stronger denoising, voice EQ, levelling, compression and de-essing.
  It measures loudness before rendering and targets −14 LUFS.

**Subtitles that are correct and in sync**
- Captions are built *after* cutting from per-word timestamps, which are tightened to the voiced audio.
- Styles: karaoke (active word lights up), **pro pill** (a bright rounded box pops under the spoken word,
  2-3 words per line), single big word, **minimal** (sentence case, soft shadow, rises in), clean phrases,
  boxed (one rounded box per line). Montserrat Black/ExtraBold and Inter Display bundled (SIL OFL); they
  cover Latin, Cyrillic, Uzbek (oʻ, gʻ, ў, қ, ғ, ҳ) and Kazakh letters.
- Safe zones for 9:16: captions sit in the lower-middle, clear of the like/share buttons on the right and
  the caption + music bar at the bottom; the hook title sits in white rounded boxes near the top.
- Captions step off the speaker's face: the face the framing step already found (no extra detection, no AI)
  marks forehead-to-chin, and a caption that would cover it moves just under the chin or above the head,
  still inside the safe zone. Short phrases get slightly bigger letters, long ones shrink only as needed.
- Every subtitle style highlights the current word in your chosen color. The highlight clears
  during pauses, even while the phrase remains visible. AI keyword selection applies to the cover.
- Cover (oblojka): the sharpest of ~8 frames from the steadiest part of the video, framed and graded like
  the video, with the hook in big letters (one word in the accent colour) inside the middle 3:4 that
  Instagram's profile grid shows. Sent as a photo after the video; also used as the video's preview.
  Costs one short FFmpeg run (2 seconds of the source decoded). Turn off with the "Cover" setting.
- Ready post text (hook line, 1-2 sentences, call to action, 5-8 hashtags) comes as one block with
  Telegram's Copy button.
- Long words and lines shrink to fit the frame. A phrase can appear up to 50 ms early in the
  base color. The accent starts at the word timestamp.
- `STT_VOCABULARY`: your own names and brands, passed to speech-to-text and to the subtitle check so they
  are spelled the same way every time.
- Whisper hallucination filter ("Субтитры сделал…", "thanks for watching"), Uzbek Cyrillic → Latin.
- One-to-one spelling corrections retain the original word times. For added or split words the bot
  checks the edited audio using the locally cached `WHISPER_MODEL` and the waveform. Without a cached
  model it estimates their timing from neighbouring words and pauses. No extra cloud call is needed.
- Optional `.srt` export and AI hook title + ready-to-post caption. Multi-line hook titles and boxed
  captions get one even background box (libass >= 0.17; older libass draws an outline instead).

**Correcting a finished video**

Under a newly captioned video, tap **✏️ Subtitrni tuzatish**, select a numbered passage by
timestamp and reply with its complete replacement (up to 20 words, 240 characters).
Correct more passages or restore individual originals, then tap **🎬 Videoni yangilash**.
One render counts toward the usual limits. The bot reuses the original upload, cuts, framing
and word timestamps. It estimates timings for inserted or split words and updates the optional SRT.
The draft expires after 30 minutes of inactivity or a restart. Submitted edits survive restarts.

With `AFTER_VIDEO_BUTTONS=1`, the owner can edit for seven days in the original chat.
SQLite stores the timed text and render plan with the job. Expired plans are cleared on startup
and job completion. Large link videos that require a local copy can be edited while that copy
is available (six hours from download).

**Bot**
- Uzbek UI with one settings panel per video: 6 presets, captions, highlight colour, position, cut level,
  9:16 / 4:5 / 1:1, language, toggles. Choices are remembered per user (`/settings`).
- Interface in Uzbek, Russian, Kazakh and English: chosen on first `/start`, changed with `/language`.
  The "/" command menu follows that choice (not the Telegram app language); admins also see their commands there.
- Simple settings: one tap on a style, or "More settings" with one screen per option and a short explanation for each choice.
- Progress bar while editing, `/cancel`, `/stats` for admins.

### Admin statistics

Admins (`ADMIN_IDS` or `ADMIN_USERNAMES`, e.g. `ADMIN_USERNAMES=khissabcom,khissab`) can type:

- `/stats` — users (total, new and active in 24 h / 7 / 30 days, stopped by the channel
  check), videos (done, failed, cancelled, video vs round note, average length and editing
  time), failure reasons grouped, commands and other messages people send, refused videos
  (too big, too long, limits), styles, caption styles, formats and languages used.
  `/stats 1` or `/stats 30` changes the period (default 7 days).
- `/fails` — the last 10 failed videos: type, length, size, step and the real error.
- `/users` — who uses the bot: @username (or Telegram name), id, videos sent and done, first
  and last time seen, the most recently active first (20 by default). `/users 50` shows more
  (up to 200, split over several messages), `/users top` sorts by videos, `/users new` by
  join date, `/users ali` or `/users @ali` searches by username or name, `/users 123456789`
  by id. `/stats` also shows the 5 users who sent the most videos.

- `/broadcast <text>` — sends a message to everyone who started the bot, except people who
  turned reminders off or blocked the bot. Reply `/broadcast` to any message (photo, video,
  text) to send a copy of it. The bot first shows how many people will get it, with
  "Yuborish" / "Bekor qilish" buttons, then reports how many got it.

Anyone else who types `/stats`, `/fails`, `/users`, `/ai`, `/update`, `/restart`, `/version`, `/setkey` or `/broadcast` gets no reply, as for an unknown command.

Set `STATS_DAILY_HOUR=21` to also get a short summary every day at 21:00.
Telegram user ids, @usernames and first/last names, command names and message types are
stored for statistics. Users who wrote before this update get their names the next time
they write, or when an admin opens `/users` (the bot asks Telegram for them);
the user count includes everyone who used the bot before, while commands and other
messages are counted from the update that added this. Events older than 6 months are dropped.
- Rotation-aware (iPhone portrait), blurred backdrop for landscape input.
- Bitrate capped to stay under Telegram's 50 MB bot upload limit; an output that still comes out too big is
  re-encoded once to fit. A failed render is retried once in a lighter mode (no zoom, no colour).
- Persistent SQLite queue with one sequential worker, rate limits and crash recovery; a video that kills the
  bot twice (for example, out of memory) is dropped with a message to the user instead of looping forever.
  API key rotation with cooldown and full local fallback.

**AI: many providers, one config, low cost** (see *AI providers* below)
- Groq, Gemini, Mistral, OpenRouter, OpenAI or any OpenAI-compatible API, each with its own rotated keys.
- Per-job model chains with automatic fallback when a model is retired, rate-limited or answers badly.
- Startup check of every model, admin alerts in Telegram instead of silent failures, `/ai` status command.
- One AI request per video (cuts + subtitle fixes + hook), disk cache for transcripts and answers.
- Accurate captions with mixed languages: ElevenLabs Scribe or Groq Whisper for timing, then a model that
  hears the audio (Gemini) rewrites each sentence as actually spoken, in its own language and script.

## Project Structure

```text
editorbot/
├── bot.py            # aiogram v3 Telegram bot, validation, inline style picker, startup/shutdown
├── worker.py         # Single sequential background worker consuming SQLite jobs
├── editor.py         # VAD/energy cutting, retake removal, word-synced ASS captions, FFmpeg render
├── styles.py         # Cut profiles, caption styles, formats, EditOptions and presets
├── db.py             # Async SQLite queue, rate-limiting, usage events, crash recovery
├── retention.py      # reminders, /invite bonus, /notify, /broadcast
├── stats.py          # /stats, /fails and /users text for admins
├── admins.py         # ADMIN_IDS + ADMIN_USERNAMES (pinned to the first account)
├── menu.py           # "/" command menu in each user's /language choice; admin commands for admins
├── ai_router.py      # Providers, per-job model chains, fallback, model check, alerts, cache, usage
├── ai_tasks.py       # AI jobs: cloud transcription, one-call edit/listen (cuts + word fixes + hook)
├── key_manager.py    # Per-provider API key rotation and shared error types
├── net_tls.py        # HTTPS trust: the PC's own certificates (truststore) + CA_BUNDLE
├── subscription.py   # Required channel subscription check (REQUIRED_CHANNEL)
├── updater.py        # /update steps: git fetch/pull, pip, tests, rollback
├── update_bot.py     # /update, /restart, /version admin commands and the after-restart report
├── setkey_bot.py     # /setkey: admins write keys into .env from Telegram (env_edit.py edits the file)
├── run.py            # Supervisor: restarts the bot after /update, /restart or a crash; rolls back
├── start.bat / start.sh  # Start the bot through run.py (Windows / Linux, macOS)
├── fonts/            # Montserrat + Inter Display (SIL OFL) for captions, title and cover
├── models/           # YuNet face detector (MIT, OpenCV Zoo) for face-aware framing
├── config.py         # .env loader, Settings dataclass, rotating file + console logging
├── requirements.txt  # Python dependencies
├── .env.example      # Environment configuration template
└── tests/
    └── test_core.py  # Unit tests for core logic
```

## Prerequisites

1. **Python 3.11+**
2. **FFmpeg & FFprobe built with libass** (needed to burn subtitles):
   - **Ubuntu/Debian:** `sudo apt update && sudo apt install -y ffmpeg`
   - **macOS:** `brew install ffmpeg-full` (the plain `ffmpeg` formula has no libass; the bot auto-detects ffmpeg-full)
   - **Windows:** `winget install Gyan.FFmpeg` (restart terminal after install)
   The bot logs an error at startup if the `ass` filter is missing. At startup it also tries each audio
   clean-up filter (`arnndn`, `deesser`, `dynaudnorm`, ...) once: one that this FFmpeg build cannot run
   (old builds such as Ubuntu 20.04's 4.2 have no `arnndn`) is skipped, logged and reported to admins,
   instead of failing every video.
3. **Recommended:** at least one AI provider key (free Groq key in `GROQ_API_KEYS` is enough) for accurate
   transcription and AI editing. More providers = more free quota and automatic fallback.

## Setup

```bash
# 1. Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1

# 2. Install Python dependencies
pip install --upgrade pip
pip install -r requirements.txt

# 3. Configure environment
cp .env.example .env
# Edit .env and set BOT_TOKEN (and optionally GROQ_API_KEYS / other AI keys, ADMIN_IDS, WHISPER_LANGUAGE)
```

## Running the Bot

Start it through the supervisor, so it can be updated and restarted from Telegram:

```bash
./start.sh          # Linux / macOS
start.bat           # Windows (or double-click it)
```

Both run `run.py` with the project's `.venv` / `venv` Python if there is one. `python bot.py` still
works, but then `/update` and `/restart` cannot bring the bot back after it exits.

## Telegram'dan yangilash (/update)

Bot `start.bat` yoki `./start.sh` orqali yoqilgan bo'lsa, admin uni telefondan yangilaydi:

- `/update` — GitHub'da nima yangi borligini ko'rsatadi (commit nomlari) va "✅ Yangilash" tugmasini beradi.
  Bosilganda bot hozirgi video tugashini kutadi (navbatdagilar yo'qolmaydi), `git pull` qiladi,
  `requirements.txt` o'zgargan bo'lsa `pip install -r requirements.txt` qiladi, testlarni o'tkazadi
  va qayta ishga tushib "✅ Yangilandi" deb yozadi.
- Biror qadam o'tmasa (internet, pip, testlar), bot eski versiyada qoladi va sababini yozadi.
  Testlar shu kompyuterda o'tmasa, "Testsiz yangilash" tugmasi chiqadi.
- Yangi versiya ishga tushmasa yoki 30 soniya ichida yiqilsa, `run.py` avvalgi commit'ga qaytaradi,
  eski versiyani yoqadi va adminga xatoni yuboradi.
- Kompyuterda kuzatiladigan fayllar o'zgartirilgan bo'lsa (`git status`), bot yangilamaydi va qaysi
  fayllar ekanini yozadi. `.env`, `data/`, `logs/` git'da yo'q, ular hech qachon o'zgarmaydi.
- `/restart` — video tugashini kutib, botni qayta yoqadi. `/version` — hozirgi commit, Python,
  bot `start.bat`/`start.sh` orqali yoqilganmi va qaysi sertifikatlar ishlatilyapti.
- `/setkey NOM qiymat` — kalitni telefondan `.env` ga yozadi, kompyuterga borish shart emas:
  ```
  /setkey TELEGRAM_API_ID 1234567
  /setkey TELEGRAM_API_HASH 0123456789abcdef0123456789abcdef
  ```
  Bot kalit yozilgan xabarni chatdan darhol o'chiradi (u chat tarixida qolmasin), javobda faqat
  oxirgi 4 belgini ko'rsatadi, `.env` dagi faqat shu qatorni o'zgartiradi (boshqa qatorlar va
  izohlar joyida qoladi, eski fayl `data/.env.bak` da) va 20 soniyadan keyin, joriy video tugagach,
  o'zi qayta yonadi. Bir xabarda bir nechta kalit ham bo'ladi. Faqat `TELEGRAM_API_ID`,
  `TELEGRAM_API_HASH` va `..._API_KEYS` (Groq, Gemini va boshqalar) yoziladi: `BOT_TOKEN` va
  boshqa sozlamalar faqat kompyuterda. `/setkey GEMINI_API_KEYS +kalit` bor kalitlarga qo'shadi,
  `/setkey GROQ_API_KEYS -` o'chiradi, `/setkey` o'zi qaysi kalitlar borligini (yashirib) ko'rsatadi.
  Faqat bot bilan shaxsiy chatda ishlaydi.
- Bot qulab tushsa, `run.py` uni 5 soniyadan keyin qayta yoqadi (tez-tez qulasa, 5 daqiqagacha kutadi)
  va keyingi ishga tushishda adminga oxirgi xato qatorlarini yuboradi. Ctrl+C ikkalasini ham to'xtatadi.

Faqat `ADMIN_IDS` / `ADMIN_USERNAMES` adminlari ishlata oladi; boshqalarga bot javob bermaydi.

Run unit tests:

```bash
python3 -m unittest discover -s tests -v
```

## Universitet yoki ofis tarmog'i (SSL sertifikat xatosi)

Xato `CERTIFICATE_VERIFY_FAILED: self-signed certificate in certificate chain` bo'lsa, tarmoq
trafikni o'z sertifikati bilan qayta imzolayapti va bot AI xizmatlariga ulana olmaydi.

- Bot kompyuterning o'z sertifikatlariga ham ishonadi (`SYSTEM_CERTS=1`, `truststore` paketi orqali).
  Tarmoq sertifikati Windows'ga o'rnatilgan bo'lsa (ko'p universitet/ofis kompyuterlarida shunday),
  boshqa hech narsa kerak emas.
- Yetmasa: tarmoq adminlaridan root sertifikatni (.cer/.crt/.pem) olib, `.env` ga
  `CA_BUNDLE=C:\certs\university.cer` yozing va `/restart` qiling. Bir nechta fayl `;` bilan.
  Shu ro'yxat `/update` paytida pip va git'ga ham beriladi.
- Bunday xato chiqsa, adminlarga nima qilish kerakligi yoziladi. `/version` qaysi sertifikatlar
  ishlatilayotganini ko'rsatadi. Sertifikat tekshiruvi hech qachon o'chirilmaydi.

## Odamlarni qaytarish (eslatma, taklif, bonus)

- **Eslatma**: `/start` bosib video yubormagan odamga bir marta (24 soatdan keyin), videolar
  qilib keyin jim bo'lgan odamga 7 kundan keyin qisqa eslatma va bitta foydali maslahat.
  Bir odamga 14 kunda bir martadan ko'p emas, javobsiz 3 tadan keyin to'xtaydi, 90 kundan
  ko'p jim bo'lganlarga yozilmaydi, faqat soat 10–20 orasida (kompyuter soati bo'yicha;
  boshqa vaqt mintaqasidagi serverda `REMINDER_UTC_OFFSET=5`). Har eslatmada
  "🔕 Eslatmalarni o'chirish" tugmasi bor, `/notify` bilan ham o'chadi va yoqiladi.
  Botni bloklaganlar belgilanadi va ularga boshqa yozilmaydi.
- **Taklif**: `/invite` shaxsiy link beradi (`t.me/<bot>?start=r<id>`). Do'st shu link
  bilan kelib birinchi videosi tayyor bo'lsa, taklif qilgan odam 3 ta bonus video oladi
  (soatlik limitga qaramaydi). Bir odamda ko'pi bilan 30 ta bonus turadi, o'zini o'zi taklif
  qilish va eski foydalanuvchini "taklif qilish" hisoblanmaydi. Soatlik limitga yetgan odamga
  shu imkoniyat aytiladi.
- **Video ostida tugmalar**: "🔁 Boshqa uslubda" (shu videoni qayta yuklamasdan boshqa
  uslub tanlash) va "👥 Do'stga ulashish".
- **`/broadcast`** (adminlar uchun): yangilik haqida hammaga xabar.
- `/stats` da "🔁 Qaytish" bo'limi: qaytayotganlar, eslatmadan keyin qaytganlar, taklif
  bilan kelganlar, bonus ishlatilgani, eslatmani o'chirgan va bloklaganlar.

Hammasi `.env` dagi "Bringing people back" bo'limida sozlanadi.

## Required channel subscription

Set `REQUIRED_CHANNEL=@yourchannel` in `.env` and the bot works only for people subscribed to that
channel. Everyone else gets the channel link and a "✅ Check" button instead of the bot's answer.

1. Add the bot to the channel as an admin (no rights need to be turned on). Telegram shows a channel's
   members only to its admins.
2. Restart the bot. At start it checks that it is an admin there and sends `ADMIN_IDS` a message if not.

If the check cannot be made (bot not an admin, wrong channel name), users are let through rather than
locked out, and admins get one alert per hour. `ADMIN_IDS` never have to subscribe. Leave
`REQUIRED_CHANNEL` empty to turn the check off.

## Link orqali yuklash (Instagram, TikTok, YouTube...)

Send the bot a link to a Reel, TikTok, YouTube Short, X/Twitter, Facebook, Threads, VK, Pinterest,
Reddit or Likee video and it sends the video back. A "✂️ Montaj qilish" button under it opens the
usual editing panel, so a downloaded video is edited only when the user chooses to.

- Downloads use [yt-dlp](https://github.com/yt-dlp/yt-dlp) on their own small queue
  (`LINK_CONCURRENCY=1`), at low CPU priority, never in the editing queue, so editing is not slowed.
- Limits: one link at a time per user, `LINK_USER_HOURLY_LIMIT` per hour (admins have none),
  `LINK_MAX_DURATION_SEC` (10 min) and `LINK_MAX_PENDING` links waiting.
- The bot asks the site for the best H.264 version (up to 1080p) that already fits Telegram's
  upload limit: 50 MB on the cloud Bot API, up to 2 GB with the local server (see "Large Videos").
  Only when the site has no such version is the video converted (🔄, keeps the quality) or, if it
  is still too big, compressed (🗜). The message shows the download percent for big files.
- The "✂️ Montaj qilish" button works for link videos over 20 MB too: the bot keeps its own copy
  for 6 hours, so it does not need to get the file back from Telegram. Edited videos that come out
  over the upload limit are re-encoded (a second, harder pass at 720p if needed).
- The same link is resent from Telegram's copy for 72 hours without downloading it again.
- Only links to the sites above are fetched (no other addresses, no local network).
- Each failure gets a clear message (private, deleted, too long, site asks for login...).
  `/stats` shows a "📥 Linklar" block, and admins are told when a site keeps failing.

**Instagram, honestly:** Instagram often refuses downloads without login, more so after many
downloads from one IP. The bot then tries again with cookies and as a real browser, but to make
it steady give it cookies of a **spare** Instagram account (not your main one; it can get limited):

1. In a browser, log in to the spare account and install an extension that exports `cookies.txt`
   in Netscape format (for example "Get cookies.txt LOCALLY").
2. Export the cookies for instagram.com to a `.txt` file.
3. Send that file to the bot as an admin. It keeps only the lines for supported sites in
   `data/cookies/<site>.txt` and deletes your message. `/cookies` shows which sites have cookies;
   `/cookies delete instagram` removes them. (`INSTAGRAM_COOKIES_FILE=` in `.env` still works.)

Cookies expire after some weeks; when admins get "Instagram ... login" alerts, send a new file.
TikTok usually works without cookies. YouTube needs a JavaScript runtime: `deno` comes with
`requirements.txt` (installed by `/update`), and `/ytdlp` shows whether it is found.

**Keeping yt-dlp current.** Sites change and old yt-dlp versions stop working, so the bot updates
yt-dlp by itself (`YTDLP_AUTO_UPDATE=1`, the default): soon after start when it is 3+ days old,
then once a day, between downloads. If a new version does not start, the old one is put back.
Admins can also send `/ytdlp update`. `/ytdlp` shows the version, cookies, JavaScript runtime,
upload limit and the last errors.

Code: `downloader.py` (yt-dlp, retries, compressing, queue) and `link_bot.py` (Telegram handlers).
Set `LINK_DOWNLOADS=0` to turn the feature off.

## Large Videos (no 20 MB limit)

The bot itself limits only the video length (`MAX_DURATION_SEC`, 2:00 by default). Telegram's
cloud Bot API, however, lets bots download at most 20 MB and upload 50 MB, whatever `.env`
says (an old `MAX_FILE_MB=150` is lowered to 20 and admins are told). Bigger videos get a clear
message: send it with "Compress" on, or send its link. To take files up to 2 GB, run Telegram's
official local Bot API server next to the bot. `/version` shows which limit is in use.

### Windows (no Docker needed)

1. Get `api_id` and `api_hash` at <https://my.telegram.org> → *API development tools*
   (any app name, e.g. "editorbot"). Keep them secret, like the bot token.
2. Put them in `.env`:
   ```
   TELEGRAM_API_ID=1234567
   TELEGRAM_API_HASH=0123456789abcdef0123456789abcdef
   ```
   No access to the PC? Send them to the bot from your phone instead (admins only; the bot
   deletes your message and restarts itself):
   ```
   /setkey TELEGRAM_API_ID 1234567
   /setkey TELEGRAM_API_HASH 0123456789abcdef0123456789abcdef
   ```
3. `/update` (or restart the bot). That's all.

The bot then downloads the server program into the `bot-api` folder by itself
(`telegram-bot-api.exe` and its DLLs, built from Telegram's source by this repo's GitHub Actions,
workflow `bot-api-windows`, checked by SHA-256; `python get_bot_api.py` does the same by hand).
If GitHub has not published it yet, the bot tries again every 10 minutes for a day and restarts
itself after the current video once it is there. With the local server, old `MAX_FILE_MB=` /
`MAX_OUTPUT_MB=` values of 150 or less (left from the cloud setup) are ignored.

`run.py` (or the bot itself, when an older `run.py` is still running) starts the server
(on 127.0.0.1:8081 only, files in `data/bot-api-server`, started again if it stops) and points
the bot at it. A server that already answers on that port is used instead of starting a second
one. On its first start through the local server the bot logs itself out of Telegram's cloud
server once, as Telegram requires. If the local server does not answer within
`BOT_API_WAIT_SEC` (45 s), the bot keeps working through the cloud server (20 MB limit) and
admins get a message; restart once the server runs. `BOT_API_LOCAL_SERVER=0` switches this off.
Going back to the cloud server: remove the two lines, restart; Telegram may refuse the cloud
server for about 10 minutes after the move.

### Linux / macOS (Docker)

1. Get `api_id` and `api_hash` as above.
2. In `.env` set `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `BOT_API_URL=http://localhost:8081`
   and `BOT_API_FILES_DIR=./data/bot-api`. Remove any old `MAX_FILE_MB=20` / `MAX_OUTPUT_MB=48` lines.
3. `docker compose up -d`, then start the bot. File limits become 2000 MB automatically.
   (A `telegram-bot-api` program on PATH or in `bot-api/` is started by `run.py` like on Windows.)

If the bot logs `Permission denied` when reading a download, make `data/bot-api` readable
for the user running the bot (e.g. `sudo chmod -R a+rX data/bot-api`).

Big files on a slow network: downloads and uploads get ~8 s per MB (at least 2 minutes), and a
result upload that times out is tried once more.

## 24/7 Production Deployment

### Linux (`systemd`)

Create `/etc/systemd/system/editorbot.service`:

```ini
[Unit]
Description=Reels & Stories Auto-Editor Telegram Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/opt/editorbot
ExecStart=/opt/editorbot/.venv/bin/python /opt/editorbot/run.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
```

Enable and start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now editorbot
sudo journalctl -u editorbot -f
```

### macOS (`launchd`)

Create `~/Library/LaunchAgents/com.editorbot.plist` pointing `ProgramArguments` to `/path/to/.venv/bin/python` and `/path/to/run.py` with `KeepAlive` set to `true`, then load it:

```bash
launchctl load -w ~/Library/LaunchAgents/com.editorbot.plist
```

### Windows (NSSM / Task Scheduler)

Using [NSSM](https://nssm.cc/):

```powershell
nssm install editorbot C:\path\to\editorbot\.venv\Scripts\python.exe C:\path\to\editorbot\run.py
nssm set editorbot AppDirectory C:\path\to\editorbot
nssm set editorbot AppRestartDelay 5000
nssm start editorbot
```

Logs are written to `logs/bot.log` (rotating 5 MB × 5 files) and stdout.

When a video fails, users see a short friendly message; admins (`ADMIN_IDS`) get the real reason
(the step and the error) in a private message, or in the status message if they sent the video.
If a render fails, the bot retries in safe mode, then with simpler audio, then without burned-in
captions (the user is told), before giving up.
Silent audio (a muted round video note, or a clip whose speech was all cut) is not loudness-normalised,
because FFmpeg's `loudnorm` breaks on silence shorter than 3 s; a clip with no speech is still reframed
and cleaned, and the user is told nothing was cut or captioned.


## AI providers

All AI settings are in `.env` (see `.env.example`).

1. **Keys.** Put keys in `GROQ_API_KEYS`, `GEMINI_API_KEYS`, `MISTRAL_API_KEYS`, `OPENROUTER_API_KEYS`,
   `OPENAI_API_KEYS`, `ELEVENLABS_API_KEYS` (comma-separated; several keys of one provider are rotated). `;` or
   spaces between keys and quotes around them also work, and `GROQ_API_KEY` is used together with `GROQ_API_KEYS`.
   A key in `.env` wins over the same variable set in Windows. At start every key is checked once; a refused key is
   parked for 30 minutes and admins see only its last 4 characters and where it was read from. Any other
   OpenAI-compatible API: `AI_PROVIDER_<NAME>_URL=https://...` plus `<NAME>_API_KEYS`.
2. **Chains.** `AI_TRANSCRIBE`, `AI_LISTEN`, `AI_EDIT`, `AI_LIGHT` list `provider:model` entries tried in order.
   Providers without keys are skipped. Extra request fields: `groq:openai/gpt-oss-120b?reasoning_effort=medium`.
3. **Checks.** At start the bot lists each provider's models, skips the missing ones and tells the
   admins. A model retired later is switched off at its first error and reported. `/ai` shows the
   chains, cache hits and tokens used per model.

**Accurate words with mixed languages.** Whisper decides the language from the first 30 seconds
and writes the whole video in it, so when a speaker switches from Russian to Uzbek the words come out
wrong. The bot now:

1. transcribes with **ElevenLabs Scribe** when `ELEVENLABS_API_KEYS` is set (auto language, best on
   code-switched speech), else Groq Whisper large-v3, else local faster-whisper with per-segment
   language detection;
2. sends the audio (small 32 kbps MP3) and the timed sentences to **Gemini**, which listens and writes
   each sentence exactly as spoken, in the right language and script. Timing still comes from step 1,
   so captions stay in sync. Without a Gemini key, a text-only model fixes spelling instead;
3. writes Uzbek in Latin but leaves Russian and Kazakh phrases in Cyrillic (no more Latin-transliterated
   Russian), and keeps Kazakh letters (ә ғ қ ң ө ұ ү һ і).

**Every language, for free.** Whisper is weak on Kazakh and Uzbek (on FLEURS Kazakh large-v3 gets about
31% of words wrong), and Flash-Lite hears them worse than full Flash. So:

- the listen chain starts with full **Gemini Flash** (`gemini-3.6-flash`, then `gemini-3-flash-preview`), with
  `gemini-3.5-flash-lite` as the fallback, all on Google AI Studio's free tier. A model your key has no free
  quota for is skipped at its first answer (admins get one note), and a rate limit on one model no longer
  blocks the same key for the others;
- **speech that recognition missed** (VAD hears a phrase, speech-to-text wrote nothing, which happens a lot
  with Kazakh, Uzbek or a phrase in a second language) is sent to the same check, which writes what is said
  there, so it gets captions too. Even when speech-to-text returns nothing at all;
- **long videos are checked in parts** of `AI_LISTEN_WINDOW_SEC` (150 s): fewer misheard words, and the answer
  is never cut at the output limit. Cuts and the hook are then decided from the corrected text in one cheap request;
- a heard line may be much longer than the garbled one it replaces, up to what can be said in its time range;
- **more speech-to-text services, one after another**: ElevenLabs Scribe, **Gladia** Solaria-1 (Kazakh, Uzbek,
  Russian, language switching inside a video), **Deepgram** Nova-3 (Kazakh, Russian; skipped for Uzbek),
  Groq Whisper, **Cloudflare** Workers AI Whisper. A service without a key is skipped; one that runs out of
  free credit or its daily limit passes the video to the next one, and only then does local Whisper run;
- **quality never drops quietly**: when the best model only hit a per-minute limit, the bot waits it out
  (`AI_WAIT_FOR_BEST_SEC`, 65 s) instead of using a weaker model; only a daily limit or no free quota moves
  on. A fallback's answer or transcript is never cached, so the next time the best model is tried again.
  Deepgram's automatic language is used only for Kazakh/Russian/English it is sure about (Uzbek goes on).
- **auto language stays within the speaker's languages** (`AUTO_LANGUAGES`, default `uz,ru,kk,en`): a service
  that heard Uzbek as Turkish or Kazakh as Kyrgyz is asked again in the right language (or the next service is
  used), Gladia detects per sentence among exactly these, and the audio check decides each sentence's language
  from the sound itself, never outside this list.

Free keys: Gemini at aistudio.google.com/apikey (free limits are per Google project, so keys from 2-3
projects give 2-3 times the free requests), Groq at console.groq.com/keys (Whisper: 2 h of audio a day free),
Gladia at app.gladia.io (50 EUR free credit, ~178 h), Deepgram at console.deepgram.com ($200 free credit),
Cloudflare at dash.cloudflare.com (Workers AI: 10,000 free units a day, ~200 min of Whisper; key is
`ACCOUNT_ID:API_TOKEN`).
Offline fallback: `WHISPER_MODEL=large-v3-turbo` hears Kazakh and Uzbek much better than `small`
(about 1.5 GB RAM, about 2-3 times slower on CPU).

**What it costs.** For one minute of speech (about 150 words):

| Step | Model (default) | Tokens / audio | Paid price | Free tier |
|---|---|---|---|---|
| Transcription | ElevenLabs `scribe_v3` | 1 min audio | about $0.0033 | 5 hours |
| or | Groq `whisper-large-v3` | 1 min audio | about $0.0019 | yes |
| Listen (word check + cuts + hook) | Gemini `gemini-3.6-flash` (Lite as fallback) | ~1,900 audio + ~500 text in, ~900 out | about $0.003 | yes |
| or Edit, text only | Gemini `gemini-3.6-flash` (Groq `openai/gpt-oss-120b` next) | ~1,000 in + ~900 out | about $0.001 | yes |
| Same video sent again | cache | 0 | $0 | - |

So about **$0.005 per minute** with Groq + Gemini (best accuracy for the price), $0.0065 with Scribe +
Gemini, and $0 within free tiers.
Prices from the Groq, Google AI Studio and ElevenLabs pricing pages (Dec 2026); they change, check before relying on them.
