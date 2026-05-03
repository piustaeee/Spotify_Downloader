# 🎵 Spotidl — Spotify Playlist Downloader

A modern GUI app that downloads Spotify playlists as tagged MP3/M4A files via YouTube Music.

![Python](https://img.shields.io/badge/Python-3.10+-blue)
![License](https://img.shields.io/badge/License-MIT-green)

## Features

- 🎨 **Modern dark GUI** built with CustomTkinter
- 🔍 Fetches track metadata + album art from Spotify API
- 🎯 Matches tracks on YouTube Music (best audio quality)
- 🏷️ Injects **ID3v2.3 tags**: title, artist, album, year, track#, cover art
- 📁 Organizes files by playlist name
- ⏸️ Stop/resume support, skips already-downloaded tracks

## Setup

### 1. Install dependencies
```bash
pip install -r requirements.txt
```

### 2. Install FFmpeg
| OS | Command |
|----|---------|
| Windows | Download from [ffmpeg.org](https://ffmpeg.org), add to PATH |
| macOS | `brew install ffmpeg` |
| Linux | `sudo apt install ffmpeg` |

### 3. Configure Spotify credentials

Get free API keys at [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard)

```bash
cp config.example.py config.py
# Edit config.py and fill in your Client ID and Secret
```

> ⚠️ `config.py` is in `.gitignore` — your keys will never be committed.

### 4. Run
```bash
python gui.py
```

## Project Structure

```
spotidl/
├── gui.py                 # Main GUI application
├── spotify_downloader.py  # CLI version
├── config.example.py      # Template — safe to commit
├── config.py              # Your private keys ← git-ignored
├── requirements.txt
├── .gitignore
└── README.md
```

## CLI Usage

```bash
python spotify_downloader.py --url "https://open.spotify.com/playlist/..." --out ./Music
```

## Legal

This tool is for personal use only. Respect copyright laws and Spotify's Terms of Service.
