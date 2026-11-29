# Reels & Stories Auto-Editor Telegram Bot

A production-ready, modular Telegram bot (`aiogram` v3) that edits short videos (Reels & Stories) **locally** on modest hardware (**8 GB RAM, 7th-gen CPU, 512 GB SSD**) running 24/7.

## Features

- **Natural Silence Trimming:** Preserves natural short pauses (`0.28s–0.42s`) and only shortens overly long silences, avoiding robotic jump-cuts.
- **Local AI Transcription & Subtitles:** Uses `faster-whisper` (`small`/`base`, `int8`) + `FFmpeg` to generate and burn clean 9:16 vertical subtitles.
- **3 Built-in Style Presets (`styles.py`):**
  - `reels_dynamic` — tighter rhythm, bold punchy subtitles
  - `reels_clean` — balanced pacing, minimal clean subtitles
  - `stories_natural` — conversational pacing, compact boxed subtitles
- **Persistent SQLite Queue (`db.py`):** Sequential single-worker processing (`pending` → `processing` → `done`/`failed`) with crash recovery on startup, user active-job & hourly rate limits, and max queue depth protection.
- **API Key Rotator (`key_manager.py`):** Optional lightweight LLM subtitle punctuation polish across multiple `API_KEYS` with per-key `429`/quota cooldown and safe local fallback.
- **Resource & Temp Safety:** Enforces `MAX_DURATION_SEC`, `MAX_FILE_MB`, `JOB_TIMEOUT_SEC`, per-job `tmp/job_<id>/` cleanup in `finally`, and startup cleanup of leftover temp directories.

## Project Structure

```text
editorbot/
├── bot.py            # aiogram v3 Telegram bot, validation, inline style picker, startup/shutdown
├── worker.py         # Single sequential background worker consuming SQLite jobs
├── editor.py         # FFmpeg + faster-whisper pipeline, natural silence trimming, ASS subtitles
├── styles.py         # Style presets (reels_dynamic, reels_clean, stories_natural)
├── db.py             # Async SQLite queue, rate-limiting, queue stats, crash recovery
├── key_manager.py    # Multi-key rotation with cooldown and safe local fallback
├── config.py         # .env loader, Settings dataclass, rotating file + console logging
├── requirements.txt  # Python dependencies
├── .env.example      # Environment configuration template
└── tests/
    └── test_core.py  # Unit tests for core logic
```

## Prerequisites

1. **Python 3.11+**
2. **FFmpeg & FFprobe** installed and available on `PATH`:
   - **Ubuntu/Debian:** `sudo apt update && sudo apt install -y ffmpeg`
   - **macOS:** `brew install ffmpeg`
   - **Windows:** `winget install Gyan.FFmpeg` (restart terminal after install)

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
# Edit .env and set BOT_TOKEN (and optionally API_KEYS, ADMIN_IDS, WHISPER_LANGUAGE)
```

## Running the Bot

```bash
python bot.py
```

Run unit tests:

```bash
python3 -m unittest discover -s tests -v
```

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
