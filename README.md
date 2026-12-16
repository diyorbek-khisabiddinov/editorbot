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
- Cut points snapped to the frame grid (no A/V drift), 15 ms audio fades at every cut (no clicks).
- Optional punch-in zoom on cuts and sentence starts that hides jump cuts.
- **Face-aware framing:** the speaker's face is tracked (YuNet on onnxruntime, ~2 s per 2-minute video);
  the 9:16 crop and the punch-in zoom follow it, so an off-centre speaker stays in frame.

**Subtitles that are correct and in sync**
- Captions are built *after* cutting from per-word timestamps, which are tightened to the voiced audio.
- Styles: karaoke (active word lights up), single big word, clean phrases, boxed. Montserrat font bundled (OFL).
- Long words and lines are shrunk to fit the frame instead of running off the edge; captions appear 50 ms
  before the word is heard, as the eye expects.
- `STT_VOCABULARY`: your own names and brands, passed to speech-to-text and to the subtitle check so they
  are spelled the same way every time.
- Whisper hallucination filter ("Субтитры сделал…", "thanks for watching"), Uzbek Cyrillic → Latin.
- With an AI provider key: cloud `whisper-large-v3` transcription and LLM spelling/punctuation fixes, aligned back
  onto word timings with difflib so the text never drifts.
- Optional `.srt` export and AI hook title + ready-to-post caption. Multi-line hook titles and boxed
  captions get one even background box (libass >= 0.17; older libass draws an outline instead).

**Bot**
- Uzbek UI with one settings panel per video: 4 presets, captions, highlight colour, position, cut level,
  9:16 / 4:5 / 1:1, language, toggles. Choices are remembered per user (`/settings`).
- Interface in Uzbek, Russian, Kazakh and English: chosen on first `/start`, changed with `/language`.
- Simple settings: one tap on a style, or "More settings" with one screen per option and a short explanation for each choice.
- Progress bar while editing, `/cancel`, `/stats` for admins.

### Admin statistics

Admins (`ADMIN_IDS` or `ADMIN_USERNAMES`, e.g. `ADMIN_USERNAMES=khissabcom`) can type:

- `/stats` — users (total, new and active in 24 h / 7 / 30 days, stopped by the channel
  check), videos (done, failed, cancelled, video vs round note, average length and editing
  time), failure reasons grouped, commands and other messages people send, refused videos
  (too big, too long, limits), styles, caption styles, formats and languages used.
  `/stats 1` or `/stats 30` changes the period (default 7 days).
- `/fails` — the last 10 failed videos: type, length, size, step and the real error.

Anyone else who types `/stats`, `/fails` or `/ai` gets no reply, as for an unknown command.

Set `STATS_DAILY_HOUR=21` to also get a short summary every day at 21:00.
Only Telegram user ids, command names and message types are stored (no texts or files);
the user count includes everyone who used the bot before, while commands and other
messages are counted from the update that added this. Events older than 6 months are dropped.
- Rotation-aware (iPhone portrait), blurred backdrop for landscape input.
- Sound: RNNoise voice denoiser (FFmpeg `arnndn`, bundled model) whose strength follows the room's measured
  noise floor (none on a clean mic; FFT denoiser if the model file is missing), a speech leveller that lifts
  quiet sentences, compressor, gentle de-esser, and two-pass loudness to exactly -14 LUFS.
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
├── stats.py          # /stats and /fails text for admins
├── admins.py         # ADMIN_IDS + ADMIN_USERNAMES (pinned to the first account)
├── ai_router.py      # Providers, per-job model chains, fallback, model check, alerts, cache, usage
├── ai_tasks.py       # AI jobs: cloud transcription, one-call edit/listen (cuts + word fixes + hook)
├── key_manager.py    # Per-provider API key rotation and shared error types
├── subscription.py   # Required channel subscription check (REQUIRED_CHANNEL)
├── fonts/            # Montserrat (SIL OFL) used for captions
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

```bash
python bot.py
```

Run unit tests:

```bash
python3 -m unittest discover -s tests -v
```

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
- A video Telegram cannot play or that is over Telegram's upload limit (50 MB without a local Bot
  API server) is re-encoded to H.264 and compressed to fit. The same link is resent from
  Telegram's copy for 72 hours without downloading it again.
- Only links to the sites above are fetched (no other addresses, no local network).
- Each failure gets a clear message (private, deleted, too long, site asks for login...).
  `/stats` shows a "📥 Linklar" block, and admins are told when a site keeps failing.

**Instagram, honestly:** Instagram often refuses downloads without login, more so after many
downloads from one IP. The bot then tries again with cookies and as a real browser, but to make
it steady give it cookies of a **spare** Instagram account (not your main one; it can get limited):

1. In a browser, log in to the spare account and install an extension that exports `cookies.txt`
   in Netscape format (for example "Get cookies.txt LOCALLY").
2. Export the cookies for instagram.com to a file, e.g. `data/instagram_cookies.txt`.
3. In `.env`: `INSTAGRAM_COOKIES_FILE=data/instagram_cookies.txt`, then restart the bot.

Cookies expire after some weeks; when admins get "Instagram ... login" alerts, export them again.
TikTok usually works without cookies. YouTube may also need [deno](https://deno.com) installed
(`/ytdlp` shows whether it is found).

**Keeping yt-dlp current.** Sites change and old yt-dlp versions stop working, so update it about
once a month: `python -m pip install -U "yt-dlp[default,curl-cffi]"`, or send the bot `/ytdlp update`
(admins only). `/ytdlp` shows the version, cookies and the last errors. The bot warns admins when
yt-dlp is older than `YTDLP_MAX_AGE_DAYS`; `YTDLP_AUTO_UPDATE=1` makes it update by itself daily.

Code: `downloader.py` (yt-dlp, retries, compressing, queue) and `link_bot.py` (Telegram handlers).
Set `LINK_DOWNLOADS=0` to turn the feature off.

## Large Videos (no 20 MB limit)

The bot itself limits only the video length (`MAX_DURATION_SEC`, 2:00 by default). Telegram's
cloud Bot API, however, lets bots download at most 20 MB and upload 50 MB. To lift that to 2 GB,
run the official Bot API server locally (`docker-compose.yml`):

1. Get `api_id` and `api_hash` at <https://my.telegram.org> → *API development tools*.
2. In `.env` set `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `BOT_API_URL=http://localhost:8081`
   and `BOT_API_FILES_DIR=./data/bot-api`. Remove any old `MAX_FILE_MB=20` / `MAX_OUTPUT_MB=48` lines.
3. Once, log the bot out of the cloud server: `curl https://api.telegram.org/bot<BOT_TOKEN>/logOut`.
4. `docker compose up -d`, then start the bot. File limits become 2000 MB automatically.

If the bot logs `Permission denied` when reading a download, make `data/bot-api` readable
for the user running the bot (e.g. `sudo chmod -R a+rX data/bot-api`).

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
ExecStart=/opt/editorbot/.venv/bin/python /opt/editorbot/bot.py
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

Create `~/Library/LaunchAgents/com.editorbot.plist` pointing `ProgramArguments` to `/path/to/.venv/bin/python` and `/path/to/bot.py` with `KeepAlive` set to `true`, then load it:

```bash
launchctl load -w ~/Library/LaunchAgents/com.editorbot.plist
```

### Windows (NSSM / Task Scheduler)

Using [NSSM](https://nssm.cc/):

```powershell
nssm install editorbot C:\path\to\editorbot\.venv\Scripts\python.exe C:\path\to\editorbot\bot.py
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
   `OPENAI_API_KEYS`, `ELEVENLABS_API_KEYS` (comma-separated; several keys of one provider are rotated). Any other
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
   Russian).

**What it costs.** For one minute of speech (about 150 words):

| Step | Model (default) | Tokens / audio | Paid price | Free tier |
|---|---|---|---|---|
| Transcription | ElevenLabs `scribe_v3` | 1 min audio | about $0.0033 | 5 hours |
| or | Groq `whisper-large-v3` | 1 min audio | about $0.0019 | yes |
| Listen (word check + cuts + hook) | Gemini `gemini-3.5-flash-lite` | ~1,900 audio + ~500 text in, ~900 out | about $0.003 | yes |
| or Edit, text only | Groq `openai/gpt-oss-120b`, low reasoning | ~1,000 in + ~900 out | about $0.001 | yes |
| Same video sent again | cache | 0 | $0 | - |

So about **$0.005 per minute** with Groq + Gemini (best accuracy for the price), $0.0065 with Scribe +
Gemini, and $0 within free tiers.
Prices from the Groq, Google AI Studio and ElevenLabs pricing pages (Dec 2026); they change, check before relying on them.
