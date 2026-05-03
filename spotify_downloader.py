#!/usr/bin/env python3
"""
Spotify Playlist Downloader
────────────────────────────
1. Paste a public Spotify playlist URL
2. Fetches track details + thumbnails via Spotify Web API
3. Searches YouTube Music for the best matching audio stream
4. Tags files with ID3v2.3 metadata + album art via FFmpeg / mutagen
5. Saves organized files to your device

Requirements:
    pip install spotipy yt-dlp mutagen requests Pillow

External:
    ffmpeg  (must be in PATH)

Usage:
    python spotify_downloader.py
    python spotify_downloader.py --url "https://open.spotify.com/playlist/..." --out ./Music
"""

import argparse
import os
import re
import sys
import time
import unicodedata
import requests
import tempfile

try:
    import spotipy
    from spotipy.oauth2 import SpotifyClientCredentials
except ImportError:
    sys.exit("❌  Missing: pip install spotipy")

try:
    import yt_dlp
except ImportError:
    sys.exit("❌  Missing: pip install yt-dlp")

try:
    from mutagen.id3 import (
        ID3, ID3NoHeaderError,
        TIT2, TPE1, TPE2, TALB, TRCK, TDRC, TCON, APIC, COMM
    )
    from mutagen.mp3 import MP3
except ImportError:
    sys.exit("❌  Missing: pip install mutagen")

try:
    from PIL import Image
    import io as _io
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# ──────────────────────────────────────────────
# CONFIGURATION  ← Fill in your Spotify keys
# ──────────────────────────────────────────────
# Get free keys at https://developer.spotify.com/dashboard
# Set them here OR as environment variables:
#   SPOTIPY_CLIENT_ID  /  SPOTIPY_CLIENT_SECRET

SPOTIFY_CLIENT_ID     = os.getenv("SPOTIPY_CLIENT_ID",     "YOUR_CLIENT_ID_HERE")
SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIPY_CLIENT_SECRET", "YOUR_CLIENT_SECRET_HERE")

AUDIO_FORMAT   = "mp3"      # "mp3" or "m4a"
AUDIO_QUALITY  = "320"      # kbps for mp3; ignored for m4a (best)
DEFAULT_OUT    = "./Music"
SLEEP_BETWEEN  = 1.5        # seconds between downloads (be polite)
MAX_RETRIES    = 3


# ──────────────────────────────────────────────
# HELPERS
# ──────────────────────────────────────────────

def sanitize(name: str, max_len: int = 120) -> str:
    """Return a safe filename string."""
    name = unicodedata.normalize("NFKD", name)
    name = re.sub(r'[\\/*?:"<>|]', "_", name)
    name = re.sub(r'\s+', " ", name).strip()
    return name[:max_len]


def bar(current: int, total: int, width: int = 40) -> str:
    filled = int(width * current / total) if total else 0
    return f"[{'█' * filled}{'░' * (width - filled)}] {current}/{total}"


# ──────────────────────────────────────────────
# SPOTIFY
# ──────────────────────────────────────────────

def build_spotify_client() -> spotipy.Spotify:
    if "YOUR_CLIENT_ID" in SPOTIFY_CLIENT_ID:
        print("\n⚠️  Spotify credentials not set!")
        print("   Either edit SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET in this script,")
        print("   or export them as environment variables.\n")
        print("   Get free keys → https://developer.spotify.com/dashboard\n")
        sys.exit(1)
    auth = SpotifyClientCredentials(
        client_id=SPOTIFY_CLIENT_ID,
        client_secret=SPOTIFY_CLIENT_SECRET,
    )
    return spotipy.Spotify(auth_manager=auth)


def extract_playlist_id(url: str) -> str:
    m = re.search(r"playlist[/:]([A-Za-z0-9]+)", url)
    if not m:
        sys.exit(f"❌  Could not parse playlist ID from: {url}")
    return m.group(1)


def _spotify_get(token: str, url: str, params: dict = None) -> dict:
    """Raw GET — never passes market=None or additional_types (403 triggers)."""
    r = requests.get(url,
                     headers={"Authorization": f"Bearer {token}"},
                     params=params or {},
                     timeout=15)
    r.raise_for_status()
    return r.json()


def fetch_tracks(sp: spotipy.Spotify, playlist_id: str) -> list[dict]:
    """
    Fetch tracks via pure requests — bypasses spotipy's injected params
    (market=None, additional_types) that trigger Spotify's premium-owner 403.
    """
    token = sp.auth_manager.get_access_token(as_dict=False)

    # Playlist name
    try:
        data    = _spotify_get(token, f"https://api.spotify.com/v1/playlists/{playlist_id}",
                               params={"fields": "name"})
        pl_name = data.get("name", "Playlist")
    except Exception:
        pl_name = "Spotify Playlist"
    print(f"\n📋  Playlist : {pl_name}")

    # Tracks — manual pagination, no spotipy wrappers
    tracks = []
    url    = f"https://api.spotify.com/v1/playlists/{playlist_id}/tracks"
    params = {
        "limit":  100,
        "offset": 0,
        "fields": (
            "next,items(track(name,track_number,duration_ms,is_local,"
            "artists(name),album(name,release_date,total_tracks,images)))"
        ),
    }

    while url:
        page   = _spotify_get(token, url, params)
        for item in (page.get("items") or []):
            t = item.get("track")
            if not t or t.get("is_local"):
                continue
            album   = t.get("album", {})
            images  = album.get("images", [])
            artists = [a["name"] for a in t.get("artists", [])]
            tracks.append({
                "title":        t["name"],
                "artists":      artists,
                "artist_str":   ", ".join(artists),
                "album":        album.get("name", ""),
                "year":         (album.get("release_date") or "")[:4],
                "track_num":    t.get("track_number", 0),
                "total_tracks": album.get("total_tracks", 0),
                "thumbnail_url": images[0]["url"] if images else None,
                "duration_ms":  t.get("duration_ms", 0),
            })
        url    = page.get("next")
        params = {}

    print(f"   Found {len(tracks)} tracks\n")
    return tracks

# ──────────────────────────────────────────────
# YOUTUBE SEARCH + DOWNLOAD
# ──────────────────────────────────────────────

def build_search_query(track: dict) -> str:
    return f"{track['artist_str']} - {track['title']} audio"


def ydl_opts(out_path: str, fmt: str, quality: str) -> dict:
    postprocessors = []
    if fmt == "mp3":
        postprocessors.append({
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": quality,
        })
    else:
        postprocessors.append({
            "key": "FFmpegExtractAudio",
            "preferredcodec": "m4a",
        })

    return {
        "format": "bestaudio/best",
        "outtmpl": out_path,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "postprocessors": postprocessors,
        "retries": MAX_RETRIES,
        "socket_timeout": 30,
    }


def download_track(track: dict, out_dir: str, fmt: str, quality: str) -> str | None:
    """Search YT Music and download. Returns final file path or None on failure."""
    query   = build_search_query(track)
    search  = f"ytmsearch1:{query}"
    fname   = sanitize(f"{track['artist_str']} - {track['title']}")
    tmp_tpl = os.path.join(out_dir, fname)          # yt-dlp appends extension
    final   = f"{tmp_tpl}.{fmt}"

    if os.path.exists(final):
        print(f"   ⏭  Already exists, skipping.")
        return final

    opts = ydl_opts(tmp_tpl, fmt, quality)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([search])
        return final if os.path.exists(final) else None
    except Exception as exc:
        print(f"   ⚠️  Download failed: {exc}")
        return None


# ──────────────────────────────────────────────
# TAGGING
# ──────────────────────────────────────────────

def fetch_thumbnail(url: str) -> bytes | None:
    try:
        r = requests.get(url, timeout=10)
        r.raise_for_status()
        data = r.content
        if PIL_AVAILABLE:
            img = Image.open(_io.BytesIO(data)).convert("RGB")
            buf = _io.BytesIO()
            img.save(buf, format="JPEG", quality=90)
            return buf.getvalue()
        return data
    except Exception:
        return None


def tag_mp3(path: str, track: dict) -> None:
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()

    tags.add(TIT2(encoding=3, text=track["title"]))
    tags.add(TPE1(encoding=3, text=track["artist_str"]))
    tags.add(TPE2(encoding=3, text=track["artist_str"]))
    tags.add(TALB(encoding=3, text=track["album"]))
    if track["year"]:
        tags.add(TDRC(encoding=3, text=track["year"]))
    if track["track_num"]:
        trck = f"{track['track_num']}/{track['total_tracks']}" if track["total_tracks"] else str(track["track_num"])
        tags.add(TRCK(encoding=3, text=trck))

    if track["thumbnail_url"]:
        art = fetch_thumbnail(track["thumbnail_url"])
        if art:
            tags.add(APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,          # Cover (front)
                desc="Cover",
                data=art,
            ))

    tags.save(path, v2_version=3)


def tag_m4a(path: str, track: dict) -> None:
    """Tag M4A files using mutagen's MP4 support."""
    try:
        from mutagen.mp4 import MP4, MP4Cover
    except ImportError:
        return

    audio = MP4(path)
    audio["\xa9nam"] = [track["title"]]
    audio["\xa9ART"] = [track["artist_str"]]
    audio["aART"]    = [track["artist_str"]]
    audio["\xa9alb"] = [track["album"]]
    if track["year"]:
        audio["\xa9day"] = [track["year"]]
    if track["track_num"]:
        audio["trkn"] = [(track["track_num"], track["total_tracks"] or 0)]

    if track["thumbnail_url"]:
        art = fetch_thumbnail(track["thumbnail_url"])
        if art:
            audio["covr"] = [MP4Cover(art, imageformat=MP4Cover.FORMAT_JPEG)]

    audio.save()


def tag_file(path: str, track: dict, fmt: str) -> None:
    try:
        if fmt == "mp3":
            tag_mp3(path, track)
        else:
            tag_m4a(path, track)
        print(f"   🏷  Tagged successfully")
    except Exception as e:
        print(f"   ⚠️  Tagging failed: {e}")


# ──────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Spotify Playlist Downloader")
    parser.add_argument("--url",    help="Spotify playlist URL")
    parser.add_argument("--out",    default=DEFAULT_OUT, help=f"Output directory (default: {DEFAULT_OUT})")
    parser.add_argument("--format", choices=["mp3", "m4a"], default=AUDIO_FORMAT, dest="fmt")
    parser.add_argument("--quality", default=AUDIO_QUALITY, help="MP3 bitrate (default: 320)")
    args = parser.parse_args()

    print("╔══════════════════════════════════════╗")
    print("║   🎵  Spotify Playlist Downloader    ║")
    print("╚══════════════════════════════════════╝\n")

    # ── Step 1 : Get playlist URL
    url = args.url or input("🔗  Paste Spotify playlist URL: ").strip()
    playlist_id = extract_playlist_id(url)

    # ── Step 2 : Fetch tracks from Spotify
    sp     = build_spotify_client()
    tracks = fetch_tracks(sp, playlist_id)
    if not tracks:
        sys.exit("❌  No tracks found in playlist.")

    # ── Prepare output dir (named after playlist)
    playlist_name = sanitize(sp.playlist(playlist_id, fields="name")["name"])
    out_dir = os.path.join(args.out, playlist_name)
    os.makedirs(out_dir, exist_ok=True)
    print(f"📁  Saving to : {os.path.abspath(out_dir)}\n")

    # ── Steps 3-5 : Download → Tag → Save
    ok = failed = skipped = 0
    total = len(tracks)

    for i, track in enumerate(tracks, 1):
        print(f"\n{bar(i, total)}  {i}/{total}")
        print(f"🎵  {track['artist_str']} — {track['title']}")
        print(f"   🔍  Searching YouTube Music...")

        path = download_track(track, out_dir, args.fmt, args.quality)
        if not path:
            failed += 1
            continue

        tag_file(path, track, args.fmt)
        print(f"   ✅  Saved: {os.path.basename(path)}")
        ok += 1
        time.sleep(SLEEP_BETWEEN)

    # ── Summary
    print(f"\n{'─'*45}")
    print(f"✅  Done!  {ok} downloaded  |  {failed} failed  |  {skipped} skipped")
    print(f"📁  Output: {os.path.abspath(out_dir)}")
    print("─" * 45)


if __name__ == "__main__":
    main()
