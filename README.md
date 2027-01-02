# Reels & Stories Auto-Editor Telegram Bot

A production-ready, modular Telegram bot (`aiogram` v3) that edits short videos (Reels & Stories) **locally** on modest hardware (**8 GB RAM, 7th-gen CPU, 512 GB SSD**) running 24/7.

## Features

**Cutting that sounds natural**
- Silero VAD, an RMS energy envelope and retained word times guide each cut.
- Long silences shortened to a natural pause (more room after a word than before the next); short pauses kept.
- Recognized filler sounds ("eee", "mmm", "uh", "эээ") can be removed. Unmatched short speech is preserved because it can be a reply.
- Spoken fillers that are also real words ("haligi", "anu", "anaqa", "xullas", "ну", "короче") are cut only
  when the speaker hesitates: the word stands alone between pauses or is doubled. "Anu odam keldi" stays.
- **Meaning-aware cuts:** immediately repeated phrases and retaken sentences drop the earlier take; with
  an AI provider key an LLM also removes false starts and off-script talk ("is it recording?", "qaytadan").
  Plans that would delete over 40% of the speech are rejected.
- Cut points snap to the frame grid. Natural and Studio use 15 ms fades at cuts.
- The camera (`CAMERAS` in `styles.py`) creeps closer inside every shot. Premium, Viral, Business, Vlog and
  the lively classic looks also switch to a closer shot at cuts and sentence ends; Podcast, Cinematic, Luxury,
  Minimal and Clean have one slow move that cuts don't interrupt. Close-ups move less, group shots stay still.
- Premium, Viral, Business and Luxury set the key word of a caption big on a row of its own (numbers bring their
  unit); words appear as they are said, in places that don't shift.
- Light sound effects (`sfx.py`, `SOUNDS` in `styles.py`) are made in code, sit 12 to 20 dB under the speaker and
  come at most every few seconds. They have a switch, and **Original** audio never gets them.
- YuNet samples up to 6–12 frames per second locally in batches of six. The tracker also protects the path between nearby detections. Face protection also runs
  when the original aspect ratio already fits and zoom is off. Fast movement or occlusion can
  still cause missed detections.

**Video notes and final checks**

- Telegram video notes stay centred over a blurred background across cuts. Their subtitles
  sit outside the circle. A local border check also recognises saved square notes and the
  top-aligned layout from earlier exports.
- After compression, the bot verifies file size, display dimensions and stream timing.
  It decodes the video and audio and samples the picture roughly four times per second.
  It checks the circle position, compares the encoded image with a reference subtitle
  layer, and checks text against detected faces or the protected picture area.
- If verification fails, the bot renders once more from the source using the saved
  words and cuts. Layout problems trigger simpler typography and separate caption space.
  Both checks run locally. A second rejected export is withheld. Brief obstructions,
  low contrast and missed face detections can still affect the visual checks.

**Choosing a look**

1. Send a video or open `/settings`. New users start in **Auto**. The bot chooses from eight
   looks using speech pace, keywords and duration. Existing preferences remain in effect.
2. Tap a look to read what it does. **Preview** plays a short bundled example. The Auto
   example compares all eight looks. The original six presets are under **6 classic styles**.
3. **Try on my video** renders up to ten seconds starting near the first speech detected in
   the opening two minutes. The preview uses the current settings, queues like a regular edit
   and leaves the panel open. Auto may choose another style based on the entire recording.
   Previews have a separate daily allowance, scaled by the number of ten-second
   clips in the maximum video duration. They do not use edit slots or earn referral rewards.
4. Tap **Start** to edit or **Save** in `/settings`. **Adjust → Text and subtitles** controls the
   caption style, position, font, size, animation and accent. Manual text and edit choices
   switch Auto to a custom look based on Premium. Format, audio, language, SRT and hook choices
   survive switching presets. A preset restores its own typography.

| Preset | Best for | Text and pace |
| --- | --- | --- |
| `premium` | Expert advice | Small Manrope around one large italic serif word in gold, slow zoom |
| `viral` | Short tips | Inter Display capitals, one huge lime word, quick shots, fast cuts |
| `podcast` | Interviews | Inter Display, steady white phrases, soft pauses, one slow camera |
| `cinematic` | Storytelling | Warm serif type word by word, muted colors, slow camera |
| `business` | Presentations | Onest, figures and key words twice the size |
| `vlog` | Everyday clips | Montserrat ExtraBold, a white box behind the spoken word |
| `stories` | Stories | Rounded translucent panels and natural pauses |
| `luxury` | Products | Serif type, one large gold word, slow camera |

A video caption containing a preset key, including `auto`, starts editing immediately.
The examples in [previews](previews/) show a desk scene made for this bot in code, without a person, edited
by the bot's own render graph. They do not process or upload a user's video. The face in `tests/face.mp4` is a
synthetic portrait from the [SFHQ sample grid](https://github.com/SelfishGene/SFHQ-dataset) by David Beniaguev
([license](tests/face-SFHQ-LICENSE.txt)).

**Audio modes**

Open **Adjust → Audio** on a video or in `/settings`. Your choice stays in effect when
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
- Caption groups use clause boundaries, pauses and connected words across all four languages.
  A second pass balances glyph widths. Quantities and units stay together where the style permits.
  Auto motion responds to pace, sustained vocal emphasis and punctuation. A manual animation
  choice overrides the adaptive entrance.
  Onest covers mixed lines when a selected font lacks Uzbek or Kazakh letters. The fonts and their
  OFL texts are bundled. Editor Serif is a renamed static bold instance of Playfair Display.
- Placement checks all sampled faces across each caption's lifetime, including cuts, zoom and
  foreground scaling. The algorithm prefers a stable position away from app controls. When no
  clear slot remains, it scales the picture to leave a separate subtitle band. If the optional
  hook would overlap a face or subtitle, it moves or is omitted. If the detector cannot run,
  new text-bearing jobs reserve the band.
- Karaoke and pill highlights follow the spoken word. Premium, Business and Luxury emphasize one
  key word per phrase. Minimal, Cinematic, Stories and Podcast keep phrases steady.
- A ready-to-copy post can accompany the hook when an AI provider is configured.
- `STT_VOCABULARY`: your own names and brands, passed to speech-to-text and to the subtitle check so they
  are spelled the same way every time.
- Whisper hallucination filter ("Субтитры сделал…", "thanks for watching"), Uzbek Cyrillic → Latin.
- One-to-one spelling corrections retain the original word times. For added or split words the bot
  checks the edited audio using the locally cached `WHISPER_MODEL` and the waveform. Without a cached
  model it estimates their timing from neighbouring words and pauses. No extra cloud call is needed.
- Optional `.srt` export preserves the corrected words and timestamps independently of visual effects.

**Correcting a finished video**

Under a newly captioned video, tap **✏️ Subtitrni tuzatish**, select a numbered passage by
timestamp and reply with its complete replacement (up to 20 words, 240 characters).
Correct more passages or restore individual originals, then tap **🎬 Videoni yangilash**.
Each render counts toward the editing limits. The bot reuses the original upload, cuts, framing
and word timestamps. It estimates timings for inserted or split words and updates the optional SRT.
The draft expires after 30 minutes of inactivity or a restart. Submitted edits survive restarts.

With `AFTER_VIDEO_BUTTONS=1`, the owner can edit for seven days in the original chat.
SQLite stores the timed text and render plan with the job. Expired plans are cleared on startup
and job completion. Large link videos that require a local copy can be edited while that copy
is available (six hours from download).

**Bot**
- The settings panel supports 9:16, 4:5 and 1:1 output. Choices are remembered per user (`/settings`).
- Interface in Uzbek, Russian, Kazakh and English: chosen on first `/start`, changed with `/language`.
  The "/" command menu follows that choice (not the Telegram app language); admins also see their commands there.
- Progress bar while editing, `/cancel`, `/stats` for admins.

### Admin statistics

In the Mini App, admins have a section of their own (Profil → Admin): figures for today, 7 and 30
days, failures, invites, Stars payments, people, bonus videos and a message to everyone. It asks the
bot directly, so it works only while the bot runs and `/camera` is on. The page is public but holds no
data: every call must carry Telegram's own signature and come from an admin (`app_admin.py`). Its days
start at 00:00 on the clock free videos go by; `/stats` counts back 24 hours at a time. Refunds,
messages with a photo or video, keys and updates stay in the chat.

Admins (`ADMIN_IDS` or `ADMIN_USERNAMES`, e.g. `ADMIN_USERNAMES=khissabcom,khissab`) can also type:

- `/stats` — users (total, new and active in 24 h / 7 / 30 days, stopped by the channel
  check), videos (done, failed, cancelled, video vs round note, average length and editing
  time), failure reasons grouped, commands and other messages people send, refused videos
  (too big, too long, limits), styles, caption styles, formats and languages used.
  `/stats 1` or `/stats 30` changes the period (default 7 days).
- `/fails` — the last 10 failed videos: type, length, size, step and the real error.
- `/invites` — invite leaderboard: for each person who brought friends by their `/invite`
  link, how many friends came, how many of them finished a video and how many finished
  videos they made (same count as `/stats`, previews not counted), and how many bonus videos
  that person really got for it (after the cap) and holds now. Totals on top.
  `/invites 30` = last 30 days, `/invites top 50` shows more people (default 20).
- **Automatic dashboard sync** is opt-in. In the private dashboard choose **Botni ulash**
  then **Buyruq olish**. Paste the whole command within ten minutes into the bot's private
  chat from the admin account pinned to `khissab`. The bot tries to delete this message.
  Keep the command private. A new pairing replaces the previous connection.
  `/dashboard status` reports the last upload. `/dashboard off` stops local uploads.
  To revoke the connection and clear the encrypted relay copy, disconnect on the site.
  The private dashboard keeps its last successfully loaded report until you delete it
  under **Fayl orqali boshqarish**. `/dashboard` alone still exports a sensitive JSON
  file for manual use.
- The bot checks for changes every three minutes, deferring while the video worker or
  queue is busy. A periodic refresh confirms an idle connection. A separate thread reads
  a SQLite snapshot, compresses it and encrypts it with AES-GCM before uploading via
  HTTPS. The bot needs no inbound network access. Its upload token and encryption key
  live in `.editorbot-sync.json` beside the database and must remain private. The bot
  uses the cryptography library already installed with trustme. Failures back off and
  retry independently of video jobs. The open dashboard checks every 45 seconds.
- Reports include Telegram IDs, usernames, names, job statistics and daily activity
  counts. They exclude preview jobs, personal messages, caption text, media handles,
  raw errors and credentials. Days are in UTC+5. Historic activity is limited by event
  retention and the bot's first/last seen records. The JSON limit is 12 MiB.

- `/users` — who uses the bot: @username (or Telegram name), id, videos sent and done, first
  and last time seen, the most recently active first (20 by default). `/users 50` shows more
  (up to 200, split over several messages), `/users top` sorts by videos, `/users new` by
  join date, `/users ali` or `/users @ali` searches by username or name, `/users 123456789`
  by id. `/stats` also shows the 5 users who sent the most videos.

- `/bonus @ali 5 <reason>` — gives bonus videos and tells the person how many and why. Several
  people at once: `/bonus @ali @vali 123456789 3 <reason>` (up to 20, by @username or id), or
  everyone who has not blocked the bot: `/bonus hammaga 1 <reason>`. Up to 100 videos per person
  per command. A preview shows who was found and the message; nothing is given before the
  button is pressed, and one preview gives only once. Each person reads the message in their bot
  language; the reason is translated with `AI_LIGHT` when somebody uses another language than
  Uzbek, and goes as written when AI is not available. It is a message about the person's own
  balance, so people who turned reminders off get it too. Afterwards the admin sees whom the
  message did not reach (they still have the videos). These videos are not counted in
  `/invites` and do not use up `REFERRAL_MAX_BONUS`.

- `/broadcast update` previews the built-in announcement about the eight new editing styles
  and improved subtitles. It works offline.
- `/broadcast <text>` translates a draft into Uzbek, Russian, Kazakh and English using
  `AI_LIGHT`. Only the draft text goes to the configured AI provider. Reply with
  `/broadcast` to translate a text message or the caption of a photo or video. Translated
  text is plain text. Media without a caption is copied unchanged. To set a new caption,
  reply with `/broadcast <text>`.
- To supply your own translations without AI, send one message with four language headers
  as shown below. Each version can span multiple lines.

  ```text
  /broadcast uz: Salom!
  ru: Привет!
  kk: Сәлем!
  en: Hello!
  ```

  Review the four versions and recipient count before confirming. Missing translations
  prevent sending. Each recipient gets one message in their selected interface language
  (default Uzbek). Users who turned reminders off or blocked the bot are skipped.

Anyone else who types `/stats`, `/fails`, `/users`, `/bonus`, `/invites`, `/ai`, `/update`, `/restart`, `/version`, `/setkey` or `/broadcast` gets no reply, as for an unknown command.

Set `STATS_DAILY_HOUR=21` to also get a short summary every day at 21:00.
Telegram user ids, @usernames and first/last names, command names and message types are
stored for statistics. Users who wrote before this update get their names the next time
they write, or when an admin opens `/users` (the bot asks Telegram for them);
the user count includes everyone who used the bot before, while commands and other
messages are counted from the update that added this. Events older than 6 months are dropped.
- Rotation-aware (iPhone portrait), blurred backdrop for landscape input.
- Bitrate capped to stay under Telegram's 50 MB bot upload limit; an output that still comes out too big is
  re-encoded once to fit. A failed render is retried once in a lighter mode (no zoom, no colour).
- Only @khissab has unlimited edits. Everyone else, including other admins, gets two free edits
  per calendar day (`FREE_VIDEOS_PER_DAY`, default 2), usable at any hour: they come at 00:00
  (`FREE_DAY_UTC_OFFSET`, default UTC+5, Kazakhstan) and do not pile up when unused. More edits come from video packs bought with Telegram Stars (`/buy`).
  The global queue capacity applies to everyone.
  Failed and cancelled jobs free their slots. The bot shows how long to wait before the next edit.
- Persistent SQLite queue with one sequential worker, rate limits and crash recovery; a video that kills the
  bot twice (for example, out of memory) is dropped with a message to the user instead of looping forever.
  API key rotation with cooldown and full local fallback.

**AI: many providers, one config, low cost** (see *AI providers* below)
- Groq, Gemini, Mistral, OpenRouter, OpenAI or any OpenAI-compatible API, each with its own rotated keys.
- Per-job model chains with automatic fallback when a model is retired, rate-limited or answers badly.
- Startup check of every model, admin alerts in Telegram instead of silent failures, `/ai` status command.
- Full review checks the audio twice after transcription. Transcripts and matching review requests are cached.
- Accurate captions with mixed languages: ElevenLabs Scribe or Groq Whisper for timing, then a model that
  hears the audio (Gemini) rewrites each sentence as actually spoken, in its own language and script.

## Project Structure

```text
editorbot/
├── bot.py            # aiogram v3 Telegram bot, validation, inline style picker, startup/shutdown
├── worker.py         # Single sequential background worker consuming SQLite jobs
├── editor.py         # VAD/energy cutting, retake removal, word-synced ASS captions, FFmpeg render
├── render_check.py   # Local checks on encoded streams and rendered frames
├── styles.py         # Cut profiles, caption styles, formats, EditOptions and presets
├── db.py             # Async SQLite queue, rate-limiting, usage events, crash recovery
├── retention.py      # reminders, /invite, /notify, /broadcast
├── script_bot.py     # /script: Reels script + 3 hooks from a topic (text or voice)
├── teleprompter.py   # Teleprompter: Mini App address with the text, page check, .html file
├── docs/teleprompter/ # The teleprompter page (GitHub Pages serves docs/)
├── miniapp.py        # Mini App: the button with the user's state, and what the page sends back
├── camera_bot.py     # /camera: videos from the Mini App, on and off
├── app_buttons.py    # App buttons in old messages get the bot's new address
├── app_upload.py     # The receiver for those videos (signed pass, pieces, checks)
├── app_links.py      # Videos from links inside the Mini App
├── app_chat.py       # The chat leads to the app's screens while the app is connected
├── app_api.py        # The live side of the Mini App: settings, scripts, editing progress, finished videos
├── tunnel.py         # Its free https address (Cloudflare Quick Tunnel)
├── app_admin.py      # The admins' section of the Mini App: figures, people, bonuses, messages to everyone
├── docs/app/         # The Mini App page (styles, settings, scripts, balance; admin.js = the admins' section)
├── stats.py          # /stats, /fails, /users and /invites text for admins
├── admins.py         # ADMIN_IDS + ADMIN_USERNAMES (pinned to the first account)
├── menu.py           # "/" command menu in each user's /language choice; admin commands for admins
├── ai_router.py      # Providers, per-job model chains, fallback, model check, alerts, cache, usage
├── ai_tasks.py       # AI jobs: cloud transcription, one-call edit/listen (cuts + word fixes + hook)
├── key_manager.py    # Per-provider API key rotation and shared error types
├── net_tls.py        # HTTPS trust: the PC's own certificates (truststore) + CA_BUNDLE
├── subscription.py   # Required channel subscription check (REQUIRED_CHANNEL)
├── bonus_bot.py      # /bonus: an admin gives bonus videos, the person gets a message with the reason
├── payments.py       # Video packs for Telegram Stars (/buy, /payments, /refund)
├── updater.py        # /update steps: git fetch/pull, pip, tests, rollback
├── update_bot.py     # /update, /restart, /version admin commands and the after-restart report
├── setkey_bot.py     # /setkey: admins write keys into .env from Telegram (env_edit.py edits the file)
├── run.py            # Supervisor: restarts the bot after /update, /restart or a crash; rolls back
├── install.sh        # One command: the bot on a fresh Linux server, systemd (README, "Doim yoniq serverga")
├── server_move.py    # Moves database, settings and keys from the old computer to the server
├── server_bot.py     # /server and /autostart
├── home.py           # One token, one running copy
├── told.py           # Which admin warnings were said already, so a start does not repeat them
├── autostart.py      # Windows: start.bat opens after signing in
├── start.bat / start.sh  # Start the bot through run.py (Windows / Linux, macOS)
├── fonts/            # Bundled caption families and their SIL OFL licenses
├── sfx.py            # Light sound effects, made in code
├── font_widths.py    # Advance widths for the new static fonts
├── previews/         # Pre-rendered sample videos for the Telegram picker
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
3. For both audio checks, configure `GEMINI_API_KEYS` or another audio-capable provider
   in `AI_LISTEN`. A separate transcription key such as `GROQ_API_KEYS` is optional.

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

`/update` runs the same tests through `run_tests.py`, which also writes which test is running.
If the run takes longer than 15 minutes, the bot names the test that was stuck, the slowest ones
and where it was waiting. Tests never use the internet or real API keys (CI also runs them on
Linux with the network switched off), so a slow network can't hold up an update.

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

## Odamlarni qaytarish (eslatma, taklif)

- **Eslatma**: `/start` bosib video yubormagan odamga bir marta (24 soatdan keyin), videolar
  qilib keyin jim bo'lgan odamga 7 kundan keyin qisqa eslatma va bitta foydali maslahat.
  Bir odamga 14 kunda bir martadan ko'p emas, javobsiz 3 tadan keyin to'xtaydi, 90 kundan
  ko'p jim bo'lganlarga yozilmaydi, faqat soat 10–20 orasida (kompyuter soati bo'yicha;
  boshqa vaqt mintaqasidagi serverda `REMINDER_UTC_OFFSET=5`). Har eslatmada
  "🔕 Eslatmalarni o'chirish" tugmasi bor, `/notify` bilan ham o'chadi va yoqiladi.
  Botni bloklaganlar belgilanadi va ularga boshqa yozilmaydi.
- **Taklif**: `/invite` do'stlarga yuborish uchun shaxsiy havola beradi. Shu havola orqali kirgan,
  hali birorta video qilmagan odamga darhol **+3 bonus video**, taklif qilganga esa o'sha do'st
  birinchi videosini xatosiz tayyorlagach **+3 bonus video** beriladi (bo'sh soxta akkauntlar
  bonus olib bermaydi). Oldin /start bosgan, lekin hali video
  qilmagan odam ham hisoblanadi; har kim bitta taklifni bir marta qabul qiladi; o'zini o'zi yoki
  o'zini taklif qilgan do'stini taklif qilib bo'lmaydi; bir odamda ko'pi bilan 30 ta
  bonus video turadi. Bonus videolar kunlik bepul video tugagach, Stars paketidan oldin
  ishlatiladi, muddati yo'q, montaj xato bilan tugasa yoki bekor qilinsa qaytadi.
  Sozlash: `REFERRAL_BONUS=3` (0 = bonus yo'q), `REFERRAL_MAX_BONUS=30`.
- **`/bonus @ali 5 sabab`** (admin): istalgan odamga bonus video beradi, bot unga nechta va nima
  uchun olganini yozadi. `/bonus hammaga 1 sabab` hammaga. Avval ko'rsatadi, tugma bosilgach beradi.
  Bu videolar taklif bonusining 30 talik chegarasiga kirmaydi.
- **Video ostida tugmalar**: "🔁 Boshqa uslubda" (shu videoni qayta yuklamasdan boshqa
  uslub tanlash) va "👥 Do'stga ulashish".
- **`/broadcast update`** — tayyor yangilanish e’loni. **`/broadcast matn`** orqali
  o‘z xabaringizni AI yordamida tarjima qilasiz. AI bo‘lmasa, har bir til matnini
  alohida qatordan `uz:`, `ru:`, `kk:`, `en:` bilan kiriting. Tasdiqlaganingizdan
  so‘ng har kim xabarni o‘zi tanlagan tilda oladi. Til tanlamaganlarga o‘zbekcha boradi.
- `/stats` da "🔁 Qaytish" bo'limi: qaytayotganlar, eslatmadan keyin qaytganlar, taklif
  bilan kelganlar, eslatmani o'chirgan va bloklaganlar.

Hammasi `.env` dagi "Bringing people back" bo'limida sozlanadi.

## Video paketlar (Telegram Stars)

`/buy` Telegram Stars bilan video paketlarni sotadi. Telegram botlar ichidagi raqamli xizmatlar
uchun faqat Stars'ga ruxsat beradi, shuning uchun BotFather'da hech narsa sozlash shart emas
(provider token yo'q, valyuta `XTR`).

- Standart paketlar: 4 video 100 ⭐, 12 video 250 ⭐, 30 video 500 ⭐ (`STARS_PACKS`).
- Paket videolari faqat bepul limit (soatlik/kunlik) tugaganda ishlatiladi, muddati yo'q.
  Montaj xato bilan tugasa yoki bekor qilinsa, video paketga qaytadi.
- Video faqat Telegram `successful_payment` yuborgandan keyin beriladi, har bir to'lov
  (`telegram_payment_charge_id`) bir marta.
- `/terms`, `/paysupport` (`PAY_SUPPORT`) Telegram talabi bo'yicha har doim ishlaydi.
- Adminlar: `/payments` (jami va oxirgi to'lovlar, `/payments <user id>`), `/refund <charge id>`
  (Stars'ni qaytaradi va ishlatilmagan videolarni olib qo'yadi).
- `PAYMENTS=0` sotishni o'chiradi; sotib olingan videolar baribir ishlaydi.
- Pulni chiqarish: Stars to'lovdan 21 kun o'tgach Fragment orqali chiqariladi.

## Ssenariy va hook yozish (/script)

`/script` mavzudan 30-60 soniyalik ssenariy yozadi. Mavzuni buyruq bilan birga (`/script kafe ochish`)
yoki keyingi xabarda matn yoki ovozli xabar qilib yuborsa bo'ladi.

- Javob: birinchi 3 soniya uchun 3 xil hook, hookdan keyin aytiladigan matn (nusxalash tugmasi bilan),
  post matni va heshteglar, qanday suratga olish.
- Til: (1) mavzuda so'ralgan til («..., ruscha yozing», «напиши на казахском», «in English»), (2) /script
  savoli ostidagi tugmalar bilan tanlangan til (`users.script_lang`, saqlanadi), (3) «Avto»: mavzu yozilgan
  til, juda qisqa bo'lsa ovozda gapirilgan til yoki bot tili. Tanlangan tilda boshqa alifboda javob kelsa,
  bir marta qayta so'raladi. Ssenariy ostidagi 🇺🇿 🇷🇺 🇰🇿 🇬🇧 tugmalari o'sha mavzuni boshqa tilda yozadi
  (yangi variant sifatida hisoblanadi) va shu tilni keyingi mavzular uchun saqlaydi.
- Ovozli mavzu: Telegram Opus ovozi FFmpeg bilan 16 kHz WAV qilinadi, avval audio model (`AI_LISTEN`,
  Gemini) eshitadi, bo'lmasa nutqni tanish zanjiri (`AI_TRANSCRIBE`). Tushunilgan matn ssenariy tepasida
  ko'rsatiladi, noto'g'ri bo'lsa «✍️ Yangi mavzu» bilan matn yoziladi.
- Matn botning montajiga moslab yoziladi: bir kishi telefonga bir dublda gapiradi, bot pauza va
  takrorlarni kesadi, har so'zni subtitr qiladi, hookni sarlavha qiladi. Oxirida videoni botga yuborish taklifi.
- «🔄 Boshqa variant» boshqa yondashuv va yangi hooklar bilan yozadi, «✍️ Yangi mavzu» yangisini so'raydi.
- Bepul, video krediti sarflanmaydi: kuniga `SCRIPTS_PER_DAY` ta (standart 3, har variant hisoblanadi,
  xato bo'lgan urinish hisoblanmaydi), kun `FREE_DAY_UTC_OFFSET` bo'yicha 00:00 da yangilanadi.
  `SCRIPTS_PER_DAY=0` buyruqni o'chiradi. Adminlar va `UNLIMITED_USERS` uchun limit yo'q.
- `REQUIRED_CHANNEL` yoqilgan bo'lsa, faqat kanal obunachilariga (har safar qayta tekshiriladi).
- Model: `AI_SCRIPT` zanjiri (standart Gemini Flash, keyin Flash-Lite, GPT-OSS 120B...). Bitta ssenariy
  taxminan 1 500 token. Model yaroqsiz javob bersa, bir marta qayta so'raladi.
- `/stats`: ssenariylar soni, necha kishi, boshqa variant, xatolar, limitga yetganlar, obunasiz so'raganlar.

## Teleprompter (/teleprompter)

Har ssenariy ostida «📜 Teleprompter» tugmasi bor: matn telefon ekranida o'zi aylanib turadi, odam
kameraga qarab o'qiydi. `/teleprompter` (yoki `/prompter`) xuddi shuni istalgan matn bilan qiladi:
matnni buyruq bilan birga, keyingi xabarda yoki biror xabarga javob qilib yuborsa bo'ladi. Bepul,
AI ishlatilmaydi, limit yo'q.

- Sahifa: `docs/teleprompter/index.html`, Telegram Mini App bo'lib ochiladi. Boshlash/pauza (3-2-1 bilan),
  tezlik (so'z/daqiqa), harf o'lchami, oyna (ko'zgu) rejimi, 3 ta hookdan birini tanlash,
  matnni o'zgartirish, qolgan vaqt, «Ovozga qarab yurish» (odam jim tursa matn ham kutadi).
- **Kamera bilan video olish** shu sahifaning o'zida, Telegram ichida ham: matn linzaga yaqin, ekranning
  yuqori yarmida yuradi. 1080p so'raladi, telefon bergani yoziladi (4K va telefonning o'z stabilizatsiyasi
  veb-sahifaga berilmaydi). Yozuv har soniyada telefon xotirasiga (IndexedDB) tushadi: qo'ng'iroq kelsa
  yoki ilova yopilsa ham video qoladi, yuborilmaganlari 7 kun turadi.
- Matn havolaning `#tp=` qismida boradi (siqilgan), serverga yuborilmaydi.
- **Bir marta yoqish kerak:** GitHub'da repo → Settings → Pages → Source: «Deploy from a branch»,
  Branch: `main`, papka `/docs` → Save. Sahifa `https://diyorbek-khisabiddinov.github.io/editorbot/teleprompter/`
  da ochiladi. BotFather'da hech narsa sozlash shart emas.
- Bot sahifa ishlayotganini o'zi tekshiradi (30 daqiqada bir). Sahifa hali yo'q bo'lsa, guruhda yoki
  matn juda uzun bo'lsa, tugma sahifani `.html` fayl qilib yuboradi: Android'da Chrome'da aylanadi, iPhone'da Telegram uni faqat oddiy matn qilib ko'rsatadi (aylanmaydi). iPhone uchun Pages yoqilgan bo'lishi kerak.
- `.env`: `TELEPROMPTER=0` o'chiradi, `TELEPROMPTER_URL=https://...` boshqa manzildagi nusxani ishlatadi.
- `/stats`: o'z matni bilan ochilgan va fayl qilib yuborilgan teleprompterlar soni.

## Mini App (/app)

Chatdagi matn maydoni ostida «📱 Ilova» tugmasi: bosh sahifa, uslub tanlash (namunalari bilan), sozlamalar,
ssenariy so'rash, balans va Stars paketlari, do'st taklifi, teleprompter. Video oldingidek chatga yuboriladi.
Server kerak emas, hamma buyruqlar avvalgidek ishlayveradi.

- Sahifa: `docs/app/index.html`, teleprompter bilan bitta GitHub Pages'da (Settings → Pages → `main`, `/docs`).
  Sahifa ochilmayotgan bo'lsa tugma chiqmaydi; admin `/app` yozsa, sababi aytiladi.
- Botdan sahifaga: sozlama va balans tugma havolasining `#app=` qismida boradi (serverga yuborilmaydi).
  Tugma yasalgan payt ham yoziladi: 10 daqiqadan eski raqamlar «... dagi holat» deb xira ko'rsatiladi.
- Sahifadan botga chat orqali: `Telegram.WebApp.sendData` (faqat shu turdagi tugmada ishlaydi, 4096 baytgacha, oynani yopadi).
  Bot har bir qiymatni tekshiradi; limit, kanal obunasi va narxlar faqat botda hal bo'ladi.
- Faqat o'zgargan sozlama yuboriladi, shuning uchun eski tugma yangi sozlamani bosib ketmaydi.
- Tugma `/start`, `/app`, til tanlash, `/settings` saqlash va to'lovdan keyin yangilanadi.
- `styles.py` o'zgarsa: `python miniapp.py` sahifadagi uslub jadvallarini yangilaydi (test eslatadi).
- `.env`: `MINI_APP=0` o'chiradi, `MINI_APP_URL=https://...` boshqa manzildagi nusxa.

### Hammasi ilova ichida

`/camera` yoqilgan bo'lsa, ilova bot bilan to'g'ridan to'g'ri gaplashadi (`app_api.py`) va chatga qaytarmaydi:

- **Bosh sahifa:** tepada bitta karta hozirgi holatni aytadi (yangi odamga oldin/keyin namunasi, yuborilyapti, montaj
  foizi, tayyor video, xato sababi), tagida doim o'sha tugma: «Videoni tanlash». Video qolmagan yoki kanalga obuna
  kerak bo'lsa, bu video tanlanishidan oldin aytiladi (`/app/state` dagi `sm`, tekshirishni bot qiladi).
- **Galereyadan video 3 bosishda:** «Videoni tanlash», video, «Montaj qilish». Orada video o'z uslubida ko'rinadi va
  oldindan yuborilib turadi. Yuborish kodi suflyor sahifasidagi bilan bir xil (`// <sending>` bo'lagi, test solishtiradi).
- **Ekranlar:** «Bosh», «Videolar»,
  «Uslub» (tayyor uslublar va 4 guruhli nozik sozlash), «Profil» (bot tili tepada, balans, paketlar, taklif). Tugma
  manzilidagi `&go=` kerakli ekranni ochadi: `vids`, `style`, `set`, `script`, `bal`, `inv` (taklif), `cam`
  (kamera), `v12` (12-video).
- **Tanlov o'zi saqlanadi**, bot bilan aloqa bor paytda «Saqlash» bosish kerak emas.
- **Ssenariy** ilovada chiqadi: hook tanlash, nusxa olish, boshqa variant, boshqa til, bir bosishda suflyorga.
- **Videolarim**: navbat, montaj foizi, tayyor videoni ko'rish, telefonga saqlash, boshqa uslubda qayta montaj, navbatdan olish.
  Tayyor video ilova uchun 24 soat turadi (diskda 5 GB dan kam joy qolsa, saqlanmaydi), chatga ham keladi.
- **Subtitrni tuzatish:** tayyor video ostidagi tugma gaplarni vaqti bilan ochadi. Vaqti bosilsa, o'sha joyi
  eshitiladi, matn joyida to'g'rilanadi, keyin hammasi bitta qayta montaj bo'lib ketadi (chatdagidek 1 ta video
  hisobidan). Yuborilmagan tuzatishlar telefonda qoladi.
- **Linkdan yuklash** (`app_links.py`): link ilovaga qo'yiladi, yuklanish foizi va tayyor video «Videolarim»da
  chiqadi: ko'rish, saqlash yoki montaj. Limitlar chatdagi link bilan bitta. Bir odamga oxirgi 5 ta video 24 soat
  turadi (diskda 5 GB dan kam joy qolsa, faqat oxirgisi).
- **Sozlama va balans** darrov saqlanadi va yangilanadi, oyna yopilmaydi.
- Matn maydonining chap tomonidagi tugma («Editor») ham ilovani ochadi. Tunnel manzili o'zgarganda bot uni o'zi yangilaydi.
- Kimligi har so'rovda tekshiriladi: `/app` tugmasida botning bir kunlik imzoli ruxsati, chap tugmada Telegram'ning
  o'zi imzolagan `initData`. Tayyor video havolasi ham imzoli va 6 soat ishlaydi. Bir odamga daqiqasiga 90 so'rov.
- **Hech bir tugma ilovadan o'zi chiqarmaydi.** Kompyuter o'chiq yoki `/camera` yoqilmagan bo'lsa, sababi ilovada
  aytiladi va qayta ulanish taklif qilinadi. «Chat orqali yuborish» (`sendData`, ilova yopiladi) alohida tugma,
  faqat odam o'zi bossa ishlaydi. Rad etish va xato sabablari ham ilovada chiqadi.
- Telegram'ning o'zi ilova ustida ochadigan oynalar qoladi: Stars to'lovi, kamera ruxsati, taklif uchun chat tanlash,
  videoni saqlash. Kanalga obuna bo'lish uchun kanal ochiladi, ilova yopilmaydi.
- Odamlarning buyruqlar menyusida faqat `/start` va `/app` qoladi. Qolgan buyruqlar yozilsa ishlayveradi, adminlar
  o'z buyruqlarini ko'radi. Sahifa ochilmayotgan bo'lsa (bot yonganda tekshiriladi), menyu to'liq chiqadi.

### Chat ilovaga olib boradi

Ilova botga ulangan paytda (`/camera` yoqilgan, manzil bor) shaxsiy chat qisqa javob beradi va kerakli ekranni
ochadigan tugma chiqaradi (`app_chat.py`). Ulanmagan bo'lsa yoki guruhda hammasi avvalgi ko'rinishda ishlaydi.

- `/start` (`start_view.py`): qisqa oldin/keyin klipi (`media/start_*.mp4`, har tilda, 110 KB), ikki qator matn va bitta
  tugma. Klip Telegram'ga bir marta yuklanadi, keyin `file_id` bilan ketadi. Klip ketmasa, xuddi shu matn va tugma o'zi
  boradi. Video qolmagan odamda tugma taklifni ochadi. Matn maydoni ostidagi eski katta tugma o'zi olib tashlanadi.
- «Start» bosishdan oldin ko'rinadigan matnni bot o'zi yozadi, @BotFather'da matn bo'lsa, unga tegmaydi.
- `/settings`, `/buy`, `/invite`, `/language`, `/teleprompter`, `/script` ilovaning o'z ekranini ochadi.
- **Chatga yuborilgan video** hali ham qabul qilinadi: «Boshlash», «Uslubni almashtirish» (ilovada) va 10 soniyalik
  namuna. Uslub «Boshlash» bosilgan paytda ilovada saqlangani bo'ladi.
- **Chatga yuborilgan link** ilovadagi «Videolar»ga yuklanadi. Boshqa matnga ilova tugmasi chiqadi.
- Tayyor video ostidagi tugma o'sha videoni ilovada ochadi (subtitr, uslub). Limit xabari paketlarga, eslatma va
  bonus xabari ilovaga olib boradi.
- Chatda qoladi: ssenariy mavzusini ovozda aytish, `/notify`, `/terms`, `/paysupport` va admin buyruqlari.

## Ilovadan montajga yuborish (/camera)

Ilovada olingan yoki galereyadan tanlangan video «Montajga yuborish» bosilganda to'g'ri shu kompyuterga
keladi, saqlangan uslub bilan navbatga tushadi va tayyor bo'lgach chatga yuboriladi. Kunlik limit, kanal
obunasi, bonus va Stars krediti chatdagi video bilan bir xil hisoblanadi. Limit tugagan bo'lsa, video 24 soat
kutadi, chatda «▶️ Montajni boshlash» tugmasi turadi.

- **Bir marta yoqish kerak:** admin botga `/camera` yozadi va Cloudflare shartlarini o'qib, «Roziman, yoqish»ni
  bosadi. Shundan keyingina `cloudflared` yuklanadi (GitHub'dagi rasmiy relizdan, SHA-256 tekshiriladi) va
  bepul Quick Tunnel ochiladi. Hisob, karta, domen kerak emas. `/camera` holatni ko'rsatadi va o'chiradi.
- Cloudflare Quick Tunnel'ni sinov uchun deb aytadi, uzluksizlikka kafolat bermaydi. Bot `/update` yoki `/restart`
  bilan qayta yonganda `cloudflared` ishlab turaveradi va manzil saqlanadi. Kompyuter o'chib yonsa, manzil
  o'zgaradi: bot uni menyudagi «Editor» tugmasiga va eski xabarlardagi ilova tugmalariga (har chatda oxirgi 5 tasi,
  30 kungacha) o'zi yozib chiqadi (`app_buttons.py`). Ilova ham oxirgi ishlagan manzilni telefonda eslab qoladi.
  O'z domeningiz bo'lsa: `APP_UPLOAD_URL`.
- Qabul qilgich (`app_upload.py`) faqat `127.0.0.1` da turadi. Har so'rovda foydalanuvchining bir kunlik imzoli
  ruxsati tekshiriladi, video bo'laklab keladi (bir vaqtda 4 tagacha 1 MB'lik
  bo'lak, aloqa uzilsa, faqat yetib bormagani qayta ketadi), turi va uzunligi FFmpeg
  bilan tekshiriladi. Ruxsat va manzil logga yozilmaydi.
- Oldindan yuborish: video olinayotgandayoq kompyuterga keta boshlaydi, «Montajga yuborish» bosilguncha montaj
  boshlanmaydi va limit sanalmaydi. Video qayta olinsa, nusxa darrov, yuborilmay qolsa, bir soatda o'chadi. Mobil
  internet aniqlansa, oldindan yuborilmaydi. Ilovadagi «Oldindan yuborish» sozlamasi bilan o'chiriladi.
- `.env`: `APP_UPLOAD=0`, `APP_UPLOAD_URL`, `APP_UPLOAD_PORT`, `APP_UPLOAD_MAX_MB` (standart 400).

## Required channel subscription

Set `REQUIRED_CHANNEL=@yourchannel` in `.env` and free videos (the daily ones, invite bonus videos
and free preview clips) are given only to people subscribed to that channel. The rest of the bot,
`/buy` and videos bought with Stars work for everyone, also for someone who left the channel.

The channel is checked again for every free video (no cache), so leaving the channel stops free
videos at once. A non-subscriber whose video would be free gets one message with both ways: the
channel link and "✅ Check" (subscribe for the daily free videos), or a button for the cheapest
Stars pack. A non-subscriber with bought videos simply uses one, with no message. Bonus videos of a
non-subscriber are kept and used once they subscribe.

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
- Threads (threads.com, threads.net, short `threads.com/share/...` links): yt-dlp can't open
  Threads, so the bot reads the public post page itself and takes the video from Meta's CDN.
  Share links are followed only while they stay on Threads. A post shown only to logged-in users
  needs a `threads.txt` cookies file (`/cookies`).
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

Without Docker (64-bit Linux, also a server set up by `install.sh`): leave `BOT_API_URL` empty. The bot
downloads the program from the release `bot-api-linux` and starts it by itself, like on Windows.

If the bot logs `Permission denied` when reading a download, make `data/bot-api` readable
for the user running the bot (e.g. `sudo chmod -R a+rX data/bot-api`).

Big files on a slow network: downloads and uploads get ~8 s per MB (at least 2 minutes), and a
result upload that times out is tried once more.

## 24/7 Production Deployment

### Doim yoniq serverga ko'chirish (`/server`)

Bot universitet yoki uydagi kompyuterga bog'liq bo'lmasligi uchun. Ubuntu 24.04 (yoki Debian 12) server
kerak: 4 yadro, 8 GB xotira yetadi. Dasturlash kerak emas, telefondan ham bo'ladi.

1. Eski kompyuterda bot ishlab tursin va yangi versiyada bo'lsin (`/update`). `/camera` yoqilgan bo'lsin:
   yangi server eski botga shu manzil orqali ulanadi.
2. Botga `/server` yuboring. U bitta qator beradi (3 soat ishlaydi, hech kimga bermang).
3. Serverga kiring (telefonda SSH ilovasi, masalan Termius: server manzili, `root`, parol), qatorni
   qo'ying va Enter bosing. Qolganini `install.sh` qiladi.
4. "✅ Bot shu serverda ishlayapti" chiqqach, botga bir marta `/camera` yuboring: Mini App uchun server
   yangi manzil oladi (Cloudflare shartlarini server uchun ham egasi qabul qiladi).

Nima bo'ladi: server hamma dasturni o'rnatadi, shundan keyingina eski bot yangi xabar olishni to'xtatadi,
navbatdagi videolarni tugatadi va bazani (foydalanuvchilar, bonuslar, Stars paketlari), `.env` ni,
Windows'da turgan kalitlarni va cookies'ni shifrlangan bitta faylda beradi. Kalit faqat o'sha qatorda,
Cloudflare faylni ocha olmaydi. Shu payt yozilgan xabarlar Telegram'da kutadi va yangi serverga keladi.
Eski kompyuterdagi baza joyida qoladi. Server oxirigacha yetmasa, eski bot 20 daqiqadan keyin o'zi davom
etadi. Uzilib qolsa, xuddi shu qatorni qayta yuboring.

Bitta tokenda ikki nusxa ishlamaydi (`home.py`): ko'chgan nusxa o'chadi va kompyuter keyin yonsa ham
yonmaydi. Baribir o'sha yerda yoqish uchun `start.bat --here` (Linux: `./start.sh --here`), shunda serverdagisi
o'zi o'chadi. `data` papkasini qo'lda nusxalamang, `/server` dan foydalaning.

Ko'chmaydigani: ilovadan yuborilgan, lekin hali montaj qilinmagan va qayta montajga saqlangan videolar
(24 soatlik nusxalar).

Serverda foydali buyruqlar:

```bash
sudo systemctl status editorbot
sudo journalctl -u editorbot -n 50
```

Kodsiz `install.sh` yangi, bo'sh bot o'rnatadi va tokenni so'raydi (yozilganda ko'rinmaydi).

Nimasi boshqacha: YouTube va Instagram server manzillarini ko'proq bloklaydi, link orqali yuklash uchun
`/cookies` kerak bo'lishi mumkin. AI kalitlari ishlamay qolsa, serverda nutqni tanish ham protsessorda
bajariladi va sekin.

### macOS (`launchd`)

Create `~/Library/LaunchAgents/com.editorbot.plist` pointing `ProgramArguments` to `/path/to/.venv/bin/python` and `/path/to/run.py` with `KeepAlive` set to `true`, then load it:

```bash
launchctl load -w ~/Library/LaunchAgents/com.editorbot.plist
```

### Windows (o'zi yonishi: `/autostart`)

Botga `/autostart` yuborib, **Yoqish** ni bosing: Windows'ning Startup papkasiga kichik fayl qo'yiladi va
kompyuter qayta yonib, shu foydalanuvchi bilan kirilganda `start.bat` o'zi ochiladi. Administrator huquqi
kerak emas; Task Manager → Startup apps da ko'rinadi. Kirish oynasida turgan kompyuterda bot yonmaydi,
buning uchun quyidagi xizmat (NSSM) yoki server kerak.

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

`AI_FULL_REVIEW=1` is the default. With an available listen provider, caption and SRT jobs
check the leveled speech and verify each draft against the original audio up to
`AI_LISTEN_MAX_MIN`. The result reports whether both passes completed. Mixed languages, names, numbers,
units and negations are part of the review. A malformed sentence count triggers one repair
attempt. Audio review falls back to text review, then the local transcript. Provider keys
are optional. With `AI_FULL_REVIEW=0`, the bot batches up to 45 seconds of missed speech,
requests text help for ambiguous retakes or suspicious transcription, and uses the light
chain for a hook alone. This option does not change the initial speech-to-text backend.
Bundled examples, styling, face tracking and caption positioning run locally. A personal
preview uses the same speech providers as a full edit, on the short excerpt only.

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

**Speech recognition and language switching**

- The transcription chain starts with the first available speech service. With no working
  speech-to-text provider the bot uses faster-whisper locally. Recognition and review have
  separate keys and can be enabled independently.
- The listen chain receives mono audio and numbered, timed lines. Full review sends two
  audio versions per window. The second request compares the original signal with the
  first draft and the transcription. Failed windows retain the best available draft.
  A partial review is identified in the result. No video frames are sent to these services.
- Auto asks the audio model for each sentence's language. It preserves code switches, with
  Uzbek and English in Latin and Russian and Kazakh in Cyrillic. Language selection is
  independent of the Telegram interface.
- Speech detected without transcript words is passed to the audio model with its time
  range. The model can fill these gaps even if the initial recognition failed.
- `AI_LISTEN_WINDOW_SEC` defaults to 60 seconds. Windows follow sentence boundaries. For
  multiple windows the text model considers the assembled transcript for cuts and the hook.
- `AI_WAIT_FOR_BEST_SEC` controls waiting on a temporary rate limit. Without a listen key
  the bot can use text review. Without keys the local models work after their first download.
- When every model of a step fails only because the services are busy or down for a moment
  (Gemini 503 "high demand", other 5xx, 429, timeouts, network drops), the bot waits
  `AI_RETRY_WAIT_SEC` (20 s), then twice that, and tries the chain again
  (`AI_RETRY_ROUNDS`, default 2), honouring a `Retry-After` the service sends. A step never
  spends more than `AI_RETRY_MAX_SEC` (120 s) on this. Refused keys and bad requests are not
  retried. The "failed on every model" admin alert comes only after the retries; if they
  failed, the next parts of the video fall back at once for 3 minutes instead of waiting again.

**Local models**

`WHISPER_MODEL` defaults to `large-v3-turbo`. For monolingual Uzbek and Kazakh, language
overrides default to [Whisper Small Uzbek](https://huggingface.co/yuldashev222/whisper-small-uz-v1-ct2)
and [Kazakh Whisper Turbo](https://huggingface.co/d1nagul00/kazakh-whisper-turbo-ct2).
Auto checks the script and can compare uncertain Uzbek and Kazakh readings. Explicit language
selection lets the matching reader run directly. A missing specialist falls back to the
multilingual model. One local speech model is held in memory at a time.

Model files download on first use and take about 3.4 GB total if all three are needed.
Set `WHISPER_MODEL_UZ=` and `WHISPER_MODEL_KK=` to disable these extra downloads. The general
model can be changed to `small` for a smaller footprint. Existing explicit settings remain
in effect. For offline use, cache the models before disconnecting.

**Usage**

A one-minute recording with full review may use one minute of initial cloud transcription
and roughly two minutes of audio review, plus text and retries. Repeated requests with matching
audio and settings can be served from cache. Use `/ai` to check the configured chains and
usage. Billing and free quotas depend on the selected providers.

### Live speech check

An admin can run `/ai test` in a private chat. In the server checkout the equivalent
is `python speech_check.py`. Both are opt-in. Normal tests, updates and startup never
send the samples. The check sends about 56 seconds of public [FLEURS recordings](tests/speech/README.md)
to configured speech services, including two audio checks per recording in full mode.
Provider usage may incur charges. It never reads user videos or writes to the production cache.

The report compares each language with its reference and gives word differences and
provider response counts. The CLI returns zero only when each language and normalized
transcript match and both listening passes succeeded. A warning can reflect spelling or
number formatting. Check the reported differences separately from provider failures.
If only the listen service is enabled, the check runs directly from audio without local STT.
