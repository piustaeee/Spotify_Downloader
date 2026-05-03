# ─────────────────────────────────────────────────────────
#  config.example.py  —  TEMPLATE (safe to commit)
#
#  1. Copy this file:   cp config.example.py config.py
#  2. Fill in your Spotify keys
#  3. config.py is in .gitignore — it will NOT be pushed
# ─────────────────────────────────────────────────────────

SPOTIFY_CLIENT_ID     = "your_client_id_here"
SPOTIFY_CLIENT_SECRET = "your_client_secret_here"

DEFAULT_OUTPUT_DIR = "./Music"
AUDIO_FORMAT  = "mp3"        # "mp3" or "m4a"
AUDIO_QUALITY = "320"        # "128" / "192" / "256" / "320"
SLEEP_BETWEEN_DOWNLOADS = 1.5
