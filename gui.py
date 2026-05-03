#!/usr/bin/env python3
"""
Spotify Playlist Downloader — Modern GUI
─────────────────────────────────────────
Requirements:
    pip install customtkinter spotipy yt-dlp mutagen requests Pillow

Run:
    python gui.py
"""

import os
import sys
import re
import time
import threading
import unicodedata
import queue
import tkinter as tk
from tkinter import filedialog, messagebox

try:
    import customtkinter as ctk
except ImportError:
    sys.exit("❌  Missing: pip install customtkinter")

try:
    from PIL import Image, ImageTk, ImageDraw
    import io as _io
    PIL_OK = True
except ImportError:
    PIL_OK = False

try:
    import requests
except ImportError:
    sys.exit("❌  Missing: pip install requests")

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
        TIT2, TPE1, TPE2, TALB, TRCK, TDRC, APIC
    )
except ImportError:
    sys.exit("❌  Missing: pip install mutagen")

# ── Load private config ──────────────────────────────────
try:
    import config as cfg
    CLIENT_ID     = cfg.SPOTIFY_CLIENT_ID
    CLIENT_SECRET = cfg.SPOTIFY_CLIENT_SECRET
    DEFAULT_OUT   = cfg.DEFAULT_OUTPUT_DIR
    DEF_FORMAT    = cfg.AUDIO_FORMAT
    DEF_QUALITY   = cfg.AUDIO_QUALITY
    SLEEP_SEC     = cfg.SLEEP_BETWEEN_DOWNLOADS
except ImportError:
    CLIENT_ID = CLIENT_SECRET = ""
    DEFAULT_OUT = "./Music"
    DEF_FORMAT  = "mp3"
    DEF_QUALITY = "320"
    SLEEP_SEC   = 1.5

# ── Theme ────────────────────────────────────────────────
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("green")

ACCENT   = "#1DB954"       # Spotify green
BG_DARK  = "#0D0D0D"
BG_CARD  = "#181818"
BG_PANEL = "#121212"
TEXT_PRI = "#FFFFFF"
TEXT_SEC = "#A8A8A8"
DANGER   = "#E53E3E"
SUCCESS  = "#1DB954"

# ── Helpers ──────────────────────────────────────────────

def sanitize(name: str, max_len: int = 120) -> str:
    name = unicodedata.normalize("NFKD", name)
    name = re.sub(r'[\\/*?:"<>|]', "_", name)
    name = re.sub(r'\s+', " ", name).strip()
    return name[:max_len]


def extract_playlist_id(url: str):
    m = re.search(r"playlist[/:]([A-Za-z0-9]+)", url)
    return m.group(1) if m else None


def fetch_thumbnail_bytes(url: str):
    try:
        r = requests.get(url, timeout=8)
        r.raise_for_status()
        return r.content
    except Exception:
        return None


def make_round_image(data: bytes, size=(54, 54), radius=10):
    """Return a CTkImage with rounded corners from raw bytes."""
    if not PIL_OK or not data:
        return None
    try:
        img = Image.open(_io.BytesIO(data)).convert("RGBA").resize(size, Image.LANCZOS)
        mask = Image.new("L", size, 0)
        draw = ImageDraw.Draw(mask)
        draw.rounded_rectangle([0, 0, size[0]-1, size[1]-1], radius=radius, fill=255)
        img.putalpha(mask)
        return ctk.CTkImage(light_image=img, dark_image=img, size=size)
    except Exception:
        return None


# ── Spotify fetch (403-safe, pure requests — no spotipy for data) ───

def _spotify_get(token: str, url: str, params: dict = None) -> dict:
    """
    Raw GET to Spotify API.  Critically: we never pass `market=None` or
    `additional_types` — those trigger the premium-owner 403 check.
    """
    headers = {"Authorization": f"Bearer {token}"}
    r = requests.get(url, headers=headers, params=params or {}, timeout=15)
    r.raise_for_status()
    return r.json()


def fetch_playlist_safe(sp: spotipy.Spotify, pid: str) -> tuple[str, list]:
    """
    Fetch playlist name + tracks using raw HTTP only.
    Spotipy injects `market=None` and `additional_types` into every call,
    which Spotify's API now uses to enforce the premium-owner check.
    By calling requests directly we send ONLY the params we choose.
    """
    token = sp.auth_manager.get_access_token(as_dict=False)

    # ── Playlist name ──────────────────────────────────────────────
    try:
        data = _spotify_get(token, f"https://api.spotify.com/v1/playlists/{pid}",
                            params={"fields": "name"})
        pl_name = data.get("name", "Playlist")
    except Exception:
        pl_name = "Spotify Playlist"

    # ── Tracks — paginate manually, NO market / additional_types ──
    tracks = []
    url    = f"https://api.spotify.com/v1/playlists/{pid}/tracks"
    params = {
        "limit":  100,
        "offset": 0,
        # Only request the exact fields we need — no extras that trigger 403
        "fields": (
            "next,items(track(name,track_number,duration_ms,is_local,"
            "artists(name),album(name,release_date,total_tracks,images)))"
        ),
    }

    while url:
        try:
            page = _spotify_get(token, url, params)
        except Exception as e:
            raise RuntimeError(f"Spotify tracks fetch failed: {e}") from e

        for item in (page.get("items") or []):
            t = item.get("track")
            if not t or t.get("is_local"):
                continue
            album   = t.get("album", {})
            images  = album.get("images", [])
            thumb   = images[0]["url"] if images else None
            artists = [a["name"] for a in t.get("artists", [])]
            tracks.append({
                "title":         t["name"],
                "artists":       artists,
                "artist_str":    ", ".join(artists),
                "album":         album.get("name", ""),
                "year":          (album.get("release_date") or "")[:4],
                "track_num":     t.get("track_number", 0),
                "total_tracks":  album.get("total_tracks", 0),
                "thumbnail_url": thumb,
            })

        # next page — Spotify returns a full URL, offset not needed
        url    = page.get("next")
        params = {}   # next URL already contains all query params

    return pl_name, tracks


# ── Download worker ──────────────────────────────────────

def download_worker(sp, tracks, out_dir, fmt, quality, msg_q: queue.Queue, stop_evt: threading.Event):
    total = len(tracks)
    ok = failed = 0

    for i, track in enumerate(tracks):
        if stop_evt.is_set():
            msg_q.put(("stopped", i, total, ok, failed))
            return

        msg_q.put(("track_start", i, total, track))

        fname   = sanitize(f"{track['artist_str']} - {track['title']}")
        tmp_tpl = os.path.join(out_dir, fname)
        final   = f"{tmp_tpl}.{fmt}"

        if os.path.exists(final):
            msg_q.put(("track_skip", i+1, total, track, final))
            ok += 1
            continue

        # yt-dlp options
        pp = [{"key": "FFmpegExtractAudio",
               "preferredcodec": fmt,
               "preferredquality": quality if fmt == "mp3" else "0"}]
        opts = {
            "format": "bestaudio/best",
            "outtmpl": tmp_tpl,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "postprocessors": pp,
            "retries": 3,
            "socket_timeout": 30,
        }

        try:
            query = f"ytmsearch1:{track['artist_str']} - {track['title']} audio"
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([query])
        except Exception as e:
            msg_q.put(("track_fail", i+1, total, track, str(e)))
            failed += 1
            continue

        # Tag
        if os.path.exists(final):
            try:
                _tag(final, track, fmt)
            except Exception:
                pass
            msg_q.put(("track_ok", i+1, total, track, final))
            ok += 1
        else:
            msg_q.put(("track_fail", i+1, total, track, "File not found after download"))
            failed += 1

        time.sleep(SLEEP_SEC)

    msg_q.put(("done", total, total, ok, failed))


def _tag(path, track, fmt):
    if fmt == "mp3":
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.add(TIT2(encoding=3, text=track["title"]))
        tags.add(TPE1(encoding=3, text=track["artist_str"]))
        tags.add(TALB(encoding=3, text=track["album"]))
        if track["year"]:
            tags.add(TDRC(encoding=3, text=track["year"]))
        if track["track_num"]:
            trck = f"{track['track_num']}/{track['total_tracks']}" if track["total_tracks"] else str(track["track_num"])
            tags.add(TRCK(encoding=3, text=trck))
        art = fetch_thumbnail_bytes(track["thumbnail_url"]) if track.get("thumbnail_url") else None
        if art:
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=art))
        tags.save(path, v2_version=3)
    else:
        from mutagen.mp4 import MP4, MP4Cover
        audio = MP4(path)
        audio["\xa9nam"] = [track["title"]]
        audio["\xa9ART"] = [track["artist_str"]]
        audio["\xa9alb"] = [track["album"]]
        if track["year"]:
            audio["\xa9day"] = [track["year"]]
        art = fetch_thumbnail_bytes(track["thumbnail_url"]) if track.get("thumbnail_url") else None
        if art:
            audio["covr"] = [MP4Cover(art, imageformat=MP4Cover.FORMAT_JPEG)]
        audio.save()


# ════════════════════════════════════════════════════════
#  MAIN APP
# ════════════════════════════════════════════════════════

class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Spotidl")
        self.geometry("860x680")
        self.minsize(780, 600)
        self.configure(fg_color=BG_DARK)

        self._tracks         = []
        self._sp             = None
        self._playlist_name  = ""
        self._stop_evt       = threading.Event()
        self._msg_q          = queue.Queue()
        self._dl_thread      = None

        self._build_ui()
        self._poll_queue()

    # ── UI ───────────────────────────────────────────────

    def _build_ui(self):
        # ── Header ──
        header = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=0, height=64)
        header.pack(fill="x")
        header.pack_propagate(False)

        dot = ctk.CTkLabel(header, text="●", font=("Helvetica", 26), text_color=ACCENT)
        dot.pack(side="left", padx=(22, 6), pady=10)
        title = ctk.CTkLabel(header, text="Spotidl",
                              font=ctk.CTkFont(family="Helvetica", size=22, weight="bold"),
                              text_color=TEXT_PRI)
        title.pack(side="left", pady=10)
        sub = ctk.CTkLabel(header, text="Spotify Playlist Downloader",
                           font=("Helvetica", 12), text_color=TEXT_SEC)
        sub.pack(side="left", padx=12, pady=10)

        # ── Body ──
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=24, pady=20)

        # Left panel
        left = ctk.CTkFrame(body, fg_color=BG_CARD, corner_radius=14, width=320)
        left.pack(side="left", fill="y", padx=(0,14))
        left.pack_propagate(False)
        self._build_left(left)

        # Right panel
        right = ctk.CTkFrame(body, fg_color=BG_CARD, corner_radius=14)
        right.pack(side="left", fill="both", expand=True)
        self._build_right(right)

    def _build_left(self, parent):
        pad = {"padx": 20}

        ctk.CTkLabel(parent, text="Playlist URL", font=("Helvetica", 12, "bold"),
                     text_color=TEXT_SEC).pack(anchor="w", pady=(22,4), **pad)
        self.url_entry = ctk.CTkEntry(
            parent, placeholder_text="https://open.spotify.com/playlist/...",
            height=40, corner_radius=8,
            fg_color="#222", border_color="#333", text_color=TEXT_PRI,
            font=("Helvetica", 12))
        self.url_entry.pack(fill="x", **pad)

        self.fetch_btn = ctk.CTkButton(
            parent, text="  Fetch Playlist", height=42,
            font=ctk.CTkFont("Helvetica", 13, "bold"),
            fg_color=ACCENT, hover_color="#17a349", corner_radius=8,
            command=self._fetch_playlist)
        self.fetch_btn.pack(fill="x", pady=(10,0), **pad)

        # Divider
        ctk.CTkFrame(parent, height=1, fg_color="#2a2a2a").pack(fill="x", pady=20, **pad)

        # Settings
        ctk.CTkLabel(parent, text="Output Folder", font=("Helvetica", 12, "bold"),
                     text_color=TEXT_SEC).pack(anchor="w", pady=(0,4), **pad)
        out_row = ctk.CTkFrame(parent, fg_color="transparent")
        out_row.pack(fill="x", **pad)
        self.out_entry = ctk.CTkEntry(
            out_row, placeholder_text=DEFAULT_OUT,
            height=36, corner_radius=8,
            fg_color="#222", border_color="#333", text_color=TEXT_PRI,
            font=("Helvetica", 11))
        self.out_entry.pack(side="left", fill="x", expand=True, padx=(0,8))
        self.out_entry.insert(0, DEFAULT_OUT)
        ctk.CTkButton(out_row, text="…", width=36, height=36, corner_radius=8,
                      fg_color="#2a2a2a", hover_color="#333",
                      command=self._browse_out).pack(side="left")

        ctk.CTkLabel(parent, text="Format", font=("Helvetica", 12, "bold"),
                     text_color=TEXT_SEC).pack(anchor="w", pady=(16,4), **pad)
        self.fmt_var = ctk.StringVar(value=DEF_FORMAT.upper())
        fmt_row = ctk.CTkFrame(parent, fg_color="transparent")
        fmt_row.pack(fill="x", **pad)
        for f in ("MP3", "M4A"):
            ctk.CTkRadioButton(fmt_row, text=f, variable=self.fmt_var, value=f,
                               font=("Helvetica", 12), text_color=TEXT_PRI,
                               fg_color=ACCENT, hover_color="#17a349").pack(side="left", padx=(0,18))

        ctk.CTkLabel(parent, text="Quality (MP3)", font=("Helvetica", 12, "bold"),
                     text_color=TEXT_SEC).pack(anchor="w", pady=(16,4), **pad)
        self.qual_var = ctk.StringVar(value=DEF_QUALITY)
        self.qual_menu = ctk.CTkOptionMenu(
            parent, values=["128", "192", "256", "320"],
            variable=self.qual_var, height=36, corner_radius=8,
            fg_color="#222", button_color=ACCENT, button_hover_color="#17a349",
            text_color=TEXT_PRI, font=("Helvetica", 12))
        self.qual_menu.pack(fill="x", **pad)

        # Credentials
        ctk.CTkFrame(parent, height=1, fg_color="#2a2a2a").pack(fill="x", pady=20, **pad)
        ctk.CTkLabel(parent, text="Spotify Credentials", font=("Helvetica", 12, "bold"),
                     text_color=TEXT_SEC).pack(anchor="w", pady=(0,4), **pad)
        self.id_entry = ctk.CTkEntry(parent, placeholder_text="Client ID",
                                     height=36, corner_radius=8,
                                     fg_color="#222", border_color="#333",
                                     text_color=TEXT_PRI, font=("Helvetica", 11))
        self.id_entry.pack(fill="x", **pad)
        if CLIENT_ID and "your_client" not in CLIENT_ID:
            self.id_entry.insert(0, CLIENT_ID)

        self.sec_entry = ctk.CTkEntry(parent, placeholder_text="Client Secret",
                                      show="●", height=36, corner_radius=8,
                                      fg_color="#222", border_color="#333",
                                      text_color=TEXT_PRI, font=("Helvetica", 11))
        self.sec_entry.pack(fill="x", pady=(8,0), **pad)
        if CLIENT_SECRET and "your_client" not in CLIENT_SECRET:
            self.sec_entry.insert(0, CLIENT_SECRET)

    def _build_right(self, parent):
        # Status bar
        top = ctk.CTkFrame(parent, fg_color="transparent", height=50)
        top.pack(fill="x", padx=20, pady=(18,0))
        top.pack_propagate(False)

        self.status_label = ctk.CTkLabel(top, text="Paste a Spotify URL and click Fetch",
                                         font=("Helvetica", 13), text_color=TEXT_SEC,
                                         anchor="w")
        self.status_label.pack(side="left", fill="x", expand=True)

        self.dl_btn = ctk.CTkButton(
            top, text="⬇  Download All", height=38, width=150,
            font=ctk.CTkFont("Helvetica", 12, "bold"),
            fg_color="#2a2a2a", hover_color=ACCENT, corner_radius=8,
            state="disabled", command=self._start_download)
        self.dl_btn.pack(side="right")

        self.stop_btn = ctk.CTkButton(
            top, text="■  Stop", height=38, width=90,
            font=ctk.CTkFont("Helvetica", 12, "bold"),
            fg_color=DANGER, hover_color="#c53030", corner_radius=8,
            state="disabled", command=self._stop_download)
        self.stop_btn.pack(side="right", padx=(0,8))

        # Progress bar
        self.prog_bar = ctk.CTkProgressBar(parent, height=6, corner_radius=3,
                                           fg_color="#222", progress_color=ACCENT)
        self.prog_bar.pack(fill="x", padx=20, pady=(10,0))
        self.prog_bar.set(0)

        self.prog_label = ctk.CTkLabel(parent, text="",
                                       font=("Helvetica", 11), text_color=TEXT_SEC)
        self.prog_label.pack(anchor="w", padx=20, pady=(4,0))

        # Track list
        ctk.CTkLabel(parent, text="Tracks", font=("Helvetica", 12, "bold"),
                     text_color=TEXT_SEC).pack(anchor="w", padx=20, pady=(12,6))

        self.scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent", corner_radius=0)
        self.scroll.pack(fill="both", expand=True, padx=12, pady=(0,12))

        self._track_rows = []

    # ── Actions ──────────────────────────────────────────

    def _browse_out(self):
        d = filedialog.askdirectory()
        if d:
            self.out_entry.delete(0, "end")
            self.out_entry.insert(0, d)

    def _build_spotify(self):
        cid = self.id_entry.get().strip() or CLIENT_ID
        csec = self.sec_entry.get().strip() or CLIENT_SECRET
        if not cid or not csec or "your_client" in cid:
            messagebox.showerror("Credentials Missing",
                                 "Fill in your Spotify Client ID and Secret.\n"
                                 "Get them free at developer.spotify.com/dashboard")
            return None
        try:
            auth = SpotifyClientCredentials(client_id=cid, client_secret=csec)
            return spotipy.Spotify(auth_manager=auth)
        except Exception as e:
            messagebox.showerror("Auth Error", str(e))
            return None

    def _fetch_playlist(self):
        url = self.url_entry.get().strip()
        pid = extract_playlist_id(url)
        if not pid:
            messagebox.showerror("Invalid URL", "Could not find a playlist ID in that URL.")
            return

        sp = self._build_spotify()
        if not sp:
            return
        self._sp = sp

        self.fetch_btn.configure(state="disabled", text="Fetching…")
        self.status_label.configure(text="Connecting to Spotify…")
        self.update()

        def _work():
            try:
                pl_name, tracks = fetch_playlist_safe(sp, pid)
                self._msg_q.put(("fetched", pl_name, tracks))
            except Exception as e:
                self._msg_q.put(("fetch_err", str(e)))

        threading.Thread(target=_work, daemon=True).start()

    def _render_tracks(self, tracks):
        for w in self._track_rows:
            w.destroy()
        self._track_rows.clear()

        for i, tr in enumerate(tracks):
            row = ctk.CTkFrame(self.scroll, fg_color="#1f1f1f" if i % 2 == 0 else "#1a1a1a",
                               corner_radius=8, height=66)
            row.pack(fill="x", pady=2)
            row.pack_propagate(False)

            # Thumb placeholder
            thumb_lbl = ctk.CTkLabel(row, text="♪", width=54, height=54,
                                      fg_color="#2a2a2a", corner_radius=8,
                                      font=("Helvetica", 18), text_color=TEXT_SEC)
            thumb_lbl.pack(side="left", padx=(8,10), pady=6)

            if tr.get("thumbnail_url") and PIL_OK:
                def _load_thumb(url=tr["thumbnail_url"], lbl=thumb_lbl):
                    data = fetch_thumbnail_bytes(url)
                    img  = make_round_image(data)
                    if img:
                        lbl.configure(image=img, text="")
                        lbl._image = img
                threading.Thread(target=_load_thumb, daemon=True).start()

            # Info
            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(side="left", fill="both", expand=True, pady=10)
            ctk.CTkLabel(info, text=tr["title"], font=("Helvetica", 13, "bold"),
                         text_color=TEXT_PRI, anchor="w").pack(anchor="w")
            ctk.CTkLabel(info, text=f"{tr['artist_str']}  ·  {tr['album']}",
                         font=("Helvetica", 11), text_color=TEXT_SEC, anchor="w").pack(anchor="w")

            # Status badge
            badge = ctk.CTkLabel(row, text="QUEUED", width=70,
                                  font=("Helvetica", 10, "bold"),
                                  fg_color="#2a2a2a", corner_radius=6,
                                  text_color=TEXT_SEC)
            badge.pack(side="right", padx=12)
            tr["_badge"] = badge
            self._track_rows.append(row)

    def _start_download(self):
        if not self._tracks:
            return
        out = self.out_entry.get().strip() or DEFAULT_OUT
        sp_pl = sanitize(self._playlist_name or "Playlist")
        out_dir = os.path.join(out, sp_pl)
        os.makedirs(out_dir, exist_ok=True)

        fmt     = self.fmt_var.get().lower()
        quality = self.qual_var.get()

        self._stop_evt.clear()
        self.dl_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")

        self._dl_thread = threading.Thread(
            target=download_worker,
            args=(self._sp, self._tracks, out_dir, fmt, quality,
                  self._msg_q, self._stop_evt),
            daemon=True)
        self._dl_thread.start()

    def _stop_download(self):
        self._stop_evt.set()
        self.stop_btn.configure(state="disabled")
        self.status_label.configure(text="Stopping after current track…")

    # ── Queue polling ─────────────────────────────────────

    def _poll_queue(self):
        try:
            while True:
                msg = self._msg_q.get_nowait()
                self._handle_msg(msg)
        except queue.Empty:
            pass
        self.after(80, self._poll_queue)

    def _handle_msg(self, msg):
        kind = msg[0]

        if kind == "fetched":
            _, pl_name, tracks = msg
            self._tracks = tracks
            self._playlist_name = pl_name
            self.status_label.configure(text=f"📋  {pl_name}  —  {len(tracks)} tracks")
            self.fetch_btn.configure(state="normal", text="  Fetch Playlist")
            self.dl_btn.configure(state="normal", fg_color=ACCENT, hover_color="#17a349")
            self._render_tracks(tracks)
            self.prog_label.configure(text="Ready to download")

        elif kind == "fetch_err":
            _, err = msg
            messagebox.showerror("Spotify Error", err)
            self.fetch_btn.configure(state="normal", text="  Fetch Playlist")

        elif kind == "track_start":
            _, i, total, track = msg
            self.status_label.configure(
                text=f"⬇  {track['artist_str']} — {track['title']}")
            self.prog_bar.set(i / total)
            self.prog_label.configure(text=f"Track {i+1} of {total}")
            if i < len(self._tracks):
                badge = self._tracks[i].get("_badge")
                if badge:
                    badge.configure(text="↓ GET", fg_color="#1a3a2a", text_color=ACCENT)

        elif kind in ("track_ok", "track_skip"):
            _, i, total, track, path = msg
            idx = i - 1
            if idx < len(self._tracks):
                badge = self._tracks[idx].get("_badge")
                if badge:
                    lbl = "✓ DONE" if kind == "track_ok" else "⏭ SKIP"
                    badge.configure(text=lbl, fg_color="#1a3a1a", text_color=SUCCESS)

        elif kind == "track_fail":
            _, i, total, track, err = msg
            idx = i - 1
            if idx < len(self._tracks):
                badge = self._tracks[idx].get("_badge")
                if badge:
                    badge.configure(text="✗ FAIL", fg_color="#3a1a1a", text_color=DANGER)

        elif kind in ("done", "stopped"):
            _, total, _, ok, failed = msg
            self.prog_bar.set(1.0)
            icon = "✅" if kind == "done" else "⛔"
            self.status_label.configure(
                text=f"{icon}  Finished — {ok} downloaded, {failed} failed")
            self.prog_label.configure(text=f"Complete: {ok}/{total} tracks saved")
            self.dl_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")


# ════════════════════════════════════════════════════════
if __name__ == "__main__":
    app = App()
    app.mainloop()
