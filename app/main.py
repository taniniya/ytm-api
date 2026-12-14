"""ytm-api — a self-hostable YouTube Music API server.

Anonymous (no login, no cookies):
  search / track / related          -> ytmusicapi (InnerTube, WEB_REMIX)
  synced lyrics                     -> LRCLIB, ytmusicapi plain as fallback
  audio                             -> yt-dlp extracts a googlevideo URL,
                                       this server PROXIES it (the URLs are
                                       IP-bound and expire, so the browser
                                       must never see them) with full Range
                                       support for seeking.

Optional login (device-code OAuth, google.com/device): liked songs,
library playlists, like/unlike. Requires your own Google OAuth client
(TV / limited-input type) — see README. Tokens live only in the
client (player localStorage); this server stores and logs nothing.

Optional stream relay: if yt-dlp extraction is bot-blocked from your
host's IP (typical on datacenter/VPS IPs), point HOME_STREAM_BASE /
HOME_STREAM_TOKEN at a second instance of this same server running on
a residential IP; /stream and /auth/* are relayed to it.

Notes:
  * yt-dlp is preferred for stream extraction; raw InnerTube ANDROID
    player URLs are window-limited (only the first ~1 MiB is servable).
  * googlevideo rejects plain GETs and open-ended ranges on some URLs;
    only bounded ranges (bytes=A-B) are reliable, so open-ended / no-range
    requests are served as a sequence of bounded upstream chunks.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

try:
    from ytmusicapi import YTMusic
except Exception:  # pragma: no cover - import guard for /health diagnostics
    YTMusic = None

PORT = int(os.environ.get("PORT", "8000"))
HOST = os.environ.get("HOST", "0.0.0.0")
YTM_LANGUAGE = os.environ.get("YTM_LANGUAGE", "ja")
YTM_LOCATION = os.environ.get("YTM_LOCATION", "JP")
CORS_ORIGINS = [o.strip() for o in
                os.environ.get("CORS_ORIGINS", "*").split(",") if o.strip()]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

app = FastAPI(title="ytm-api", docs_url=None, redoc_url=None)

# Default allows everything (the bundled player also runs from
# file://, Origin: null). Restrict with CORS_ORIGINS if you like.
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "HEAD", "POST", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["Content-Range", "Content-Length", "Accept-Ranges",
                    "Content-Type"],
)

_ytm = None
_ytm_lock = __import__("threading").Lock()


def ytm():
    global _ytm
    if _ytm is None:
        with _ytm_lock:
            if _ytm is None:
                _ytm = YTMusic(language=YTM_LANGUAGE, location=YTM_LOCATION)
    return _ytm


# --------------------------------------------------------------------- tracks
def norm_track(t):
    """Normalize a ytmusicapi result / watch-playlist entry to our shape."""
    if not isinstance(t, dict):
        return None
    vid = t.get("videoId")
    if not vid:
        return None
    title = t.get("title") or ""
    artist = ""
    artists = t.get("artists")
    if isinstance(artists, list) and artists:
        artist = ", ".join(a.get("name", "") for a in artists if a.get("name"))
    if not artist:
        artist = t.get("artist") or t.get("author") or ""
    artist = str(artist).replace(" - Topic", "")
    thumbs = t.get("thumbnails") or t.get("thumbnail") or []
    if isinstance(thumbs, dict):
        thumbs = thumbs.get("thumbnails", [])
    art = ""
    if isinstance(thumbs, list) and thumbs:
        art = thumbs[-1].get("url", "") or ""
    if not art:
        art = "https://i.ytimg.com/vi/%s/hqdefault.jpg" % vid
    dur = t.get("duration_seconds")
    if dur is None:
        dstr = t.get("duration") or t.get("length") or ""
        m = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})", str(dstr).strip())
        if m and m.group(1):
            dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        else:
            m2 = re.fullmatch(r"(\d+):(\d{2})", str(dstr).strip())
            dur = int(m2.group(1)) * 60 + int(m2.group(2)) if m2 else 0
    return {"videoId": vid, "title": title, "artist": artist,
            "art": art, "duration": int(dur or 0)}


# --------------------------------------------------------------------- search
@app.get("/health")
@app.head("/health")
def health():
    return {"ok": True, "ytmusicapi": YTMusic is not None}


@app.get("/search")
def search(q: str = Query(..., min_length=1), limit: int = 20):
    try:
        res = ytm().search(q, filter="songs", limit=max(1, min(limit, 40)))
    except Exception as e:
        return JSONResponse({"error": "search failed: %s" % e}, status_code=502)
    out = [t for t in (norm_track(x) for x in res or []) if t]
    return {"query": q, "results": out[:max(1, min(limit, 40))]}


def _track_from_next(vid):
    """Track metadata from the InnerTube `next` response (RDAMVM mix).

    The FIRST playlistPanelVideoRenderer in the response is the track
    itself. This works from IPs where get_watch_playlist comes back
    empty (seen on some datacenter egress: /related, which uses the
    same endpoint, worked while the watch-playlist path returned
    nothing).
    """
    payload = {"context": WR_CTX, "videoId": vid,
               "playlistId": "RDAMVM" + vid, "isAudioOnly": True}
    req = urllib.request.Request(
        "https://music.youtube.com/youtubei/v1/next?key=" + MUSIC_KEY,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    items = []
    _walk(data, "playlistPanelVideoRenderer", items)
    for it in items:
        if it.get("videoId") != vid:
            continue
        byline = _runs_text(it.get("longBylineText"))
        artist = byline.split("•")[0].strip().replace(" - Topic", "")
        dur = 0
        m2 = re.fullmatch(r"(\d+):(\d{2})",
                          _runs_text(it.get("lengthText")).strip())
        if m2:
            dur = int(m2.group(1)) * 60 + int(m2.group(2))
        thumbs = (it.get("thumbnail") or {}).get("thumbnails") or []
        return {"videoId": vid,
                "title": _runs_text(it.get("title")),
                "artist": artist,
                "art": (thumbs[-1].get("url") if thumbs else
                        "https://i.ytimg.com/vi/%s/hqdefault.jpg" % vid),
                "duration": dur}
    return None


@app.get("/track")
def track(id: str = Query(...)):
    vid = _clean_id(id)
    if not vid:
        return JSONResponse({"error": "bad id"}, status_code=400)
    # InnerTube next first (works from the most IPs), then the watch
    # playlist's first entry, then get_song — which can be slow enough
    # that an edge proxy in front cuts the request, so it stays the
    # last resort.
    try:
        nt = _track_from_next(vid)
        if nt and nt["title"]:
            return nt
    except Exception:
        pass
    try:
        wp = ytm().get_watch_playlist(vid, limit=1)
        for t in (wp or {}).get("tracks", []):
            nt = norm_track(t)
            if nt and nt["videoId"] == vid:
                return nt
    except Exception:
        pass
    try:
        song = ytm().get_song(vid)
        vd = (song or {}).get("videoDetails", {})
        if vd:
            thumbs = vd.get("thumbnail", {}).get("thumbnails", [])
            return {"videoId": vid,
                    "title": vd.get("title", ""),
                    "artist": (vd.get("author", "") or "").replace(" - Topic", ""),
                    "art": (thumbs[-1].get("url") if thumbs else
                            "https://i.ytimg.com/vi/%s/hqdefault.jpg" % vid),
                    "duration": int(vd.get("lengthSeconds", 0) or 0)}
    except Exception as e:
        return JSONResponse({"error": "track failed: %s" % e}, status_code=502)
    return JSONResponse({"error": "not found"}, status_code=404)


MUSIC_KEY = "AIzaSyC9XL3ZjWddXya6X74dJoCTL-WEYFDNX30"
WR_CTX = {"client": {"clientName": "WEB_REMIX",
                     "clientVersion": "1.20250310.01.00",
                     "hl": YTM_LANGUAGE, "gl": YTM_LOCATION}}


def _walk(obj, key, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                out.append(v)
            _walk(v, key, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk(v, key, out)


def _runs_text(node):
    if isinstance(node, dict):
        return "".join(r.get("text", "") for r in node.get("runs", [])
                       if isinstance(r, dict))
    return ""


@app.get("/related")
@app.get("/radio")
def related(id: str = Query(...), limit: int = 25):
    vid = _clean_id(id)
    if not vid:
        return JSONResponse({"error": "bad id"}, status_code=400)
    # ytmusicapi 1.8.x get_watch_playlist(radio=True) crashes on the current
    # watch-next layout (KeyError: 'endpoint'), so call InnerTube "next"
    # directly with the RDAMVM radio mix.
    payload = {"context": WR_CTX, "videoId": vid,
               "playlistId": "RDAMVM" + vid, "isAudioOnly": True}
    try:
        req = urllib.request.Request(
            "https://music.youtube.com/youtubei/v1/next?key=" + MUSIC_KEY,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
    except Exception as e:
        return JSONResponse({"error": "related failed: %s" % e}, status_code=502)
    items = []
    _walk(data, "playlistPanelVideoRenderer", items)
    out, seen = [], {vid}
    for it in items:
        ivid = it.get("videoId")
        if not ivid or ivid in seen:
            continue
        seen.add(ivid)
        byline = _runs_text(it.get("longBylineText"))
        artist = byline.split("•")[0].strip().replace(" - Topic", "")
        dur = 0
        m2 = re.fullmatch(r"(\d+):(\d{2})",
                          _runs_text(it.get("lengthText")).strip())
        if m2:
            dur = int(m2.group(1)) * 60 + int(m2.group(2))
        thumbs = (it.get("thumbnail") or {}).get("thumbnails") or []
        out.append({"videoId": ivid,
                    "title": _runs_text(it.get("title")),
                    "artist": artist,
                    "art": (thumbs[-1].get("url") if thumbs else
                            "https://i.ytimg.com/vi/%s/hqdefault.jpg" % ivid),
                    "duration": dur})
        if len(out) >= max(1, min(limit, 50)):
            break
    return {"videoId": vid, "results": out}


# --------------------------------------------------------------------- lyrics
LRC_TAG = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
_lyrics_cache = {}


def parse_lrc(text):
    lines = []
    for raw in (text or "").splitlines():
        stamps = LRC_TAG.findall(raw)
        if not stamps:
            continue
        body = LRC_TAG.sub("", raw).strip()
        for mnt, sec in stamps:
            lines.append({"t": int(mnt) * 60 + float(sec), "text": body})
    lines.sort(key=lambda x: x["t"])
    return lines


def _get_json(url, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": "ytm-api/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def lrclib_lyrics(title, artist, duration):
    """Return (synced_lines, plain_text) from LRCLIB, either may be empty."""
    synced, plain = [], ""
    try:
        q = urllib.parse.urlencode({"track_name": title, "artist_name": artist,
                                    "duration": duration or 0})
        d = _get_json("https://lrclib.net/api/get?" + q)
        if d:
            if d.get("syncedLyrics"):
                synced = parse_lrc(d["syncedLyrics"])
            plain = d.get("plainLyrics") or ""
    except Exception:
        pass
    if not synced:
        try:
            q = urllib.parse.urlencode({"track_name": title,
                                        "artist_name": artist})
            arr = _get_json("https://lrclib.net/api/search?" + q)
            for d in arr or []:
                if d.get("syncedLyrics"):
                    synced = parse_lrc(d["syncedLyrics"])
                    if not plain:
                        plain = d.get("plainLyrics") or ""
                    break
        except Exception:
            pass
    return synced, plain


def ytm_plain_lyrics(vid):
    try:
        wp = ytm().get_watch_playlist(vid, limit=1)
        browse = (wp or {}).get("lyrics")
        if browse:
            res = ytm().get_lyrics(browse)
            if isinstance(res, dict):
                return res.get("lyrics") or ""
    except Exception:
        pass
    return ""


@app.get("/lyrics")
def lyrics(id: str = Query(...)):
    vid = _clean_id(id)
    if not vid:
        return JSONResponse({"error": "bad id"}, status_code=400)
    if vid in _lyrics_cache:
        return _lyrics_cache[vid]
    meta = {}
    try:
        r = track(id=vid)
        if isinstance(r, dict):
            meta = r
    except Exception:
        meta = {}
    title = meta.get("title", "")
    artist = meta.get("artist", "")
    duration = meta.get("duration", 0)
    synced, plain = ([], "")
    if title:
        synced, plain = lrclib_lyrics(title, artist, duration)
    if plain and LRC_TAG.search(plain):
        # LRCLIB sometimes ships the timestamped text as "plain" too.
        plain = "\n".join(
            LRC_TAG.sub("", ln).strip() for ln in plain.splitlines()).strip()
    source = "lrclib" if (synced or plain) else None
    if not plain:
        plain = ytm_plain_lyrics(vid)
        if plain:
            source = "youtube-music"
    out = {"videoId": vid, "synced": bool(synced),
           "lines": synced if synced else None,
           "plain": plain or None, "source": source,
           "title": title, "artist": artist}
    _lyrics_cache[vid] = out
    return out



# ------------------------------------------------------------- relay guard
# Set RELAY_TOKEN on an instance that other instances relay through
# (e.g. the residential-IP one): /stream and /auth/* then require the
# X-Stream-Token header. Unset = open (normal single-server setup).
_RELAY_TOKEN = os.environ.get("RELAY_TOKEN") or ""


def _relay_guard(request):
    if not _RELAY_TOKEN:
        return None
    if (request.headers.get("x-stream-token") or "") != _RELAY_TOKEN:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return None

# --------------------------------------------------------------------- stream
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")


def _clean_id(raw):
    raw = (raw or "").strip()
    if "watch?v=" in raw:
        raw = raw.split("watch?v=", 1)[1].split("&", 1)[0]
    return raw if _ID_RE.match(raw) else None


_stream_cache = {}  # vid -> (url, fetched_at, total_or_None)

_YTDLP_FMT = "140/139/bestaudio[ext=m4a]/bestaudio"
# Resolve the yt-dlp executable even when the venv bin dir is not on
# PATH (e.g. systemd ExecStart pointing straight at the venv python).
_YTDLP_BIN = (shutil.which("yt-dlp")
              or os.path.join(os.path.dirname(sys.executable), "yt-dlp"))


# Optional bot-wall countermeasures (see docs/BOTWALL.md):
# YTM_YTDLP_OAUTH_CACHE_DIR: yt-dlp cache dir holding a youtube-oauth2
#   token (device-flow approved). When present, an authenticated
#   tv_samsung attempt runs first.
# YTM_NODE_BIN: Node.js binary for yt-dlp-ejs challenge solving.
_OAUTH_CACHE_DIR = os.environ.get("YTM_YTDLP_OAUTH_CACHE_DIR", "")
_NODE_BIN = os.environ.get("YTM_NODE_BIN", "")


def _oauth_ready():
    return bool(_OAUTH_CACHE_DIR) and os.path.exists(os.path.join(
        _OAUTH_CACHE_DIR, "youtube-oauth2", "token_data.json"))


def _ytdlp_args(vid, client=None, nocheck=False, oauth=False):
    args = [_YTDLP_BIN, "-g", "-f", _YTDLP_FMT,
            "--no-warnings", "--socket-timeout", "10"]
    if _NODE_BIN and os.path.exists(_NODE_BIN):
        args += ["--js-runtimes", "node:" + _NODE_BIN]
    if oauth and _oauth_ready():
        args += ["--username", "oauth2", "--password", "",
                 "--cache-dir", _OAUTH_CACHE_DIR]
    if client:
        args += ["--extractor-args", "youtube:player_client=" + client]
    if nocheck:
        # Some egress proxies MITM TLS with a private CA that yt-dlp's
        # bundled certifi store does not trust.
        args += ["--no-check-certificates"]
    args.append("https://www.youtube.com/watch?v=" + vid)
    return args


def _ytdlp_extract(vid, client=None, nocheck=False, timeout=20, oauth=False):
    """One yt-dlp -g attempt; returns the URL or None."""
    out = subprocess.run(_ytdlp_args(vid, client, nocheck, oauth),
                         capture_output=True, text=True, timeout=timeout)
    lines = (out.stdout or "").strip().splitlines()
    if lines and lines[0].startswith("http"):
        return lines[0]
    return None


def _url_fetchable(url):
    """Extracted googlevideo URLs can still 403 on fetch (GVS/bot
    wall); only accept URLs that actually serve bytes."""
    try:
        with make_client(timeout=15) as c:
            with c.stream("GET", url, headers={
                    "User-Agent": UA, "Range": "bytes=0-0"}) as r:
                return r.status_code in (200, 206)
    except Exception:
        return False


def stream_url(vid):
    ent = _stream_cache.get(vid)
    if ent and time.time() - ent[1] < 4 * 3600:
        return ent[0]
    # Extraction is hard-bounded so slow attempts cannot hang the
    # request: at most 3 player-client attempts (default, ios, android)
    # of <=20s each inside a ~45s total budget, then — only if budget
    # remains — one --no-check-certificates retry of the default client
    # for MITM-proxy environments. First success wins and is cached for
    # 4h. (The tv client is diagnosable via /debug/extract.)
    deadline = time.time() + 45
    url = None
    attempts = ((("tv_samsung", True), (None, False), ("ios", False),
                 ("android", False)) if _oauth_ready()
                else ((None, False), ("ios", False), ("android", False)))
    for client, oauth in attempts:
        remaining = deadline - time.time()
        if remaining <= 2:
            break
        try:
            url = _ytdlp_extract(vid, client=client, oauth=oauth,
                                 timeout=min(25, remaining))
        except Exception:
            url = None
        if url and _url_fetchable(url):
            break
        url = None
    if not url:
        remaining = deadline - time.time()
        if remaining > 2:
            try:
                url = _ytdlp_extract(vid, nocheck=True, timeout=remaining)
            except Exception:
                url = None
    if not url:
        raise RuntimeError("yt-dlp could not extract a stream URL")
    _stream_cache[vid] = (url, time.time(), None)
    return url


@app.get("/debug/extract")
def debug_extract(id: str = Query(...), client: str = Query(None),
                  nocheck: int = Query(0)):
    """Diagnose yt-dlp extraction from this host's IP: ONE attempt, 40s.

    Returns only the extracted URL's host, never the full (signed) URL.
    ?client=ios|android|tv|web selects the yt-dlp player client.
    ?nocheck=1 adds --no-check-certificates (for MITM-proxy environments;
    not needed on a direct connection).
    """
    vid = _clean_id(id)
    if not vid:
        return JSONResponse({"error": "bad id"}, status_code=400)
    if client is not None and not re.fullmatch(r"[a-z0-9_]+", client):
        return JSONResponse({"error": "bad client"}, status_code=400)
    started = time.time()
    try:
        out = subprocess.run(_ytdlp_args(vid, client=client,
                                         nocheck=bool(nocheck)),
                             capture_output=True, text=True, timeout=40)
        lines = (out.stdout or "").strip().splitlines()
        url = lines[0] if lines and lines[0].startswith("http") else None
        return {"ok": bool(url),
                "url_host": (urllib.parse.urlparse(url).hostname
                             if url else None),
                "elapsed_sec": round(time.time() - started, 2),
                "stderr_tail": (out.stderr or "")[-800:],
                "returncode": out.returncode}
    except subprocess.TimeoutExpired as e:
        err = e.stderr
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        return {"ok": False, "url_host": None,
                "elapsed_sec": round(time.time() - started, 2),
                "stderr_tail": (err or "")[-800:],
                "returncode": None}


# Corporate egress proxies: httpx's trust_env chokes on some NO_PROXY
# values (IPv6 literals) and MITM proxies break certifi verification, so
# take the proxy URL explicitly when one is configured. With no proxy
# env set, requests go direct with full TLS verification.
_PROXY = (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
          or os.environ.get("ALL_PROXY") or os.environ.get("all_proxy"))


def make_client(timeout=60):
    kwargs = {"timeout": timeout, "follow_redirects": True,
              "trust_env": False}
    if _PROXY:
        kwargs["proxy"] = _PROXY
        kwargs["verify"] = False  # proxy MITMs TLS with a private CA
    return httpx.Client(**kwargs)


def _probe_total(url):
    """Total byte size via a 1-byte bounded range request."""
    with make_client(timeout=30) as c:
        with c.stream("GET", url, headers={"User-Agent": UA,
                                           "Range": "bytes=0-0"}) as r:
            cr = r.headers.get("content-range", "")
            if "/" in cr:
                tail = cr.rsplit("/", 1)[1]
                if tail.isdigit():
                    return int(tail)
            raise RuntimeError("no total in Content-Range: %r" % cr)


def _bounded_chunks(url, start, end):
    """Yield bytes for [start, end] using bounded 1 MiB upstream ranges."""
    pos = start
    with make_client(timeout=60) as c:
        while pos <= end:
            chunk_end = min(pos + 1048576 - 1, end)
            with c.stream("GET", url, headers={
                    "User-Agent": UA,
                    "Range": "bytes=%d-%d" % (pos, chunk_end)}) as r:
                if r.status_code not in (200, 206):
                    raise RuntimeError("upstream %s" % r.status_code)
                for data in r.iter_bytes(65536):
                    if data:
                        pos += len(data)
                        yield data
            # loop continues until pos > end


def _home_stream(request, vid):
    """Relay /stream from a second instance on a residential IP.

    YouTube often bot-blocks yt-dlp extraction from datacenter/VPS IPs,
    while extraction from a home IP works — so when HOME_STREAM_BASE /
    HOME_STREAM_TOKEN are configured, that instance (same code, with
    RELAY_TOKEN set) does the extraction and this instance only relays
    bytes. Returns None when unconfigured or the relay fetch fails
    (5xx / exception), so the caller falls back to local extraction.
    """
    base = (os.environ.get("HOME_STREAM_BASE") or "").rstrip("/")
    token = os.environ.get("HOME_STREAM_TOKEN") or ""
    if not base or not token:
        return None
    headers = {"X-Stream-Token": token, "User-Agent": UA}
    rng = (request.headers.get("range") or "").strip()
    if rng:
        headers["Range"] = rng
    client = make_client(timeout=120)
    try:
        resp = client.send(client.build_request(
            request.method, "%s/stream?id=%s" % (base, vid),
            headers=headers), stream=True)
    except Exception:
        client.close()
        return None
    if resp.status_code >= 500:
        resp.close()
        client.close()
        return None
    out_headers = {}
    for h in ("content-type", "content-range", "content-length",
              "accept-ranges"):
        if resp.headers.get(h):
            out_headers[h.replace("-", " ").title().replace(" ", "-")] = \
                resp.headers[h]
    if request.method == "HEAD":
        resp.close()
        client.close()
        return StreamingResponse(iter(()), status_code=resp.status_code,
                                 headers=out_headers, media_type=None)

    def gen():
        try:
            for data in resp.iter_bytes(65536):
                if data:
                    yield data
        finally:
            resp.close()
            client.close()

    return StreamingResponse(gen(), status_code=resp.status_code,
                             headers=out_headers, media_type=None)


@app.get("/stream")
@app.head("/stream")
def stream(request: Request, id: str = Query(...)):
    denied = _relay_guard(request)
    if denied is not None:
        return denied
    vid = _clean_id(id)
    if not vid:
        return JSONResponse({"error": "bad id"}, status_code=400)
    home = _home_stream(request, vid)
    if home is not None:
        return home
    try:
        url = stream_url(vid)
    except Exception as e:
        return JSONResponse({"error": "stream failed: %s" % e}, status_code=502)

    rng = (request.headers.get("range") or "").strip()
    bounded = re.fullmatch(r"bytes=(\d+)-(\d+)", rng)
    if bounded:
        # Reliable path: forward bounded ranges as-is.
        start, end = int(bounded.group(1)), int(bounded.group(2))

        def gen_bounded():
            with make_client(timeout=60) as c:
                with c.stream("GET", url, headers={
                        "User-Agent": UA, "Range": rng}) as r:
                    for data in r.iter_bytes(65536):
                        if data:
                            yield data

        try:
            with make_client(timeout=30) as c:
                head = c.send(c.build_request(
                    "GET", url, headers={"User-Agent": UA, "Range": rng}),
                    stream=True)
                status = head.status_code
                headers = {
                    "Content-Type": head.headers.get("content-type",
                                                     "audio/mp4"),
                    "Accept-Ranges": "bytes",
                }
                for h in ("content-length", "content-range"):
                    if head.headers.get(h):
                        headers[h.replace("-", " ").title().replace(" ", "-")] = \
                            head.headers[h]
                head.close()
        except Exception as e:
            return JSONResponse({"error": "upstream failed: %s" % e},
                                status_code=502)
        return StreamingResponse(gen_bounded(), status_code=status,
                                 headers=headers, media_type=None)

    # No range / open-ended / suffix range: serve via bounded chunks so
    # googlevideo never sees a request shape it rejects.
    try:
        total = _probe_total(url)
    except Exception as e:
        return JSONResponse({"error": "probe failed: %s" % e}, status_code=502)
    start, end, partial = 0, total - 1, False
    m_open = re.fullmatch(r"bytes=(\d+)-", rng)
    m_suf = re.fullmatch(r"bytes=-(\d+)", rng)
    if m_open:
        start, partial = int(m_open.group(1)), True
    elif m_suf:
        start, partial = max(0, total - int(m_suf.group(1))), True
    if start >= total:
        return JSONResponse({"error": "range not satisfiable"},
                            status_code=416,
                            headers={"Content-Range": "bytes */%d" % total})
    headers = {"Content-Type": "audio/mp4",
               "Accept-Ranges": "bytes",
               "Content-Length": str(end - start + 1)}
    if partial:
        headers["Content-Range"] = "bytes %d-%d/%d" % (start, end, total)
    if request.method == "HEAD":
        return StreamingResponse(iter(()), status_code=206 if partial else 200,
                                 headers=headers, media_type=None)
    return StreamingResponse(_bounded_chunks(url, start, end),
                             status_code=206 if partial else 200,
                             headers=headers, media_type=None)


# ------------------------------------------------------- YouTube Music login
# Device-code OAuth (google.com/device) so a player can sign in to a
# real YouTube Music account: liked songs, library playlists,
# like/unlike. Point YTM_CLIENT_SECRET_JSON at your own Google OAuth
# client file (TV / limited-input type). If this instance has no
# client file but a relay is configured, /auth/* proxies to the relay
# instance (where the secret lives) with the X-Stream-Token guard.
# Tokens are returned to the client and kept ONLY there; this server
# stores nothing and logs nothing.
# Authenticated calls take the access token per-request as
# "Authorization: Bearer <token>"; on expiry the player refreshes via
# /auth/refresh and retries. No-login endpoints above are unchanged.

_AUTH_SECRET_PATHS = (
    os.environ.get("YTM_CLIENT_SECRET_JSON") or "",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "client_secret.json"),
)


def _oauth_creds():
    """OAuthCredentials from the local client_secret.json, or None."""
    for path in _AUTH_SECRET_PATHS:
        if path and os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    inst = json.load(f).get("installed") or {}
                if inst.get("client_id") and inst.get("client_secret"):
                    from ytmusicapi.auth.oauth import OAuthCredentials
                    return OAuthCredentials(inst["client_id"],
                                            inst["client_secret"])
            except Exception:
                return None
    return None


def _home_json(path, body, headers=None, method="POST", timeout=30):
    """Call the home relay; (status, dict) or None if unconfigured."""
    base = (os.environ.get("HOME_STREAM_BASE") or "").rstrip("/")
    token = os.environ.get("HOME_STREAM_TOKEN") or ""
    if not base or not token:
        return None
    hdrs = {"X-Stream-Token": token, "User-Agent": UA}
    if headers:
        hdrs.update(headers)
    try:
        with make_client(timeout=timeout) as c:
            if method == "GET":
                r = c.get(base + path, headers=hdrs)
            else:
                r = c.post(base + path, json=body or {}, headers=hdrs)
        return r.status_code, r.json()
    except Exception as e:
        return 502, {"error": "home relay unreachable: %s" % e}


def _auth_unavailable():
    return JSONResponse(
        {"error": "login is not configured on this server"},
        status_code=503)


@app.post("/auth/code")
async def auth_code(request: Request):
    denied = _relay_guard(request)
    if denied is not None:
        return denied
    creds = _oauth_creds()
    if creds is None:
        proxied = _home_json("/auth/code", {})
        if proxied is None:
            return _auth_unavailable()
        return JSONResponse(proxied[1], status_code=proxied[0])
    try:
        code = creds.get_code()
    except Exception as e:
        return JSONResponse({"error": "device code failed: %s" % e},
                            status_code=502)
    return {
        "user_code": code.get("user_code"),
        "verification_url": code.get("verification_url")
        or "https://www.google.com/device",
        "device_code": code.get("device_code"),
        "interval": code.get("interval") or 5,
        "expires_in": code.get("expires_in") or 1800,
    }


@app.post("/auth/token")
async def auth_token(request: Request):
    denied = _relay_guard(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        body = {}
    device_code = (body or {}).get("device_code") or ""
    if not device_code:
        return JSONResponse({"error": "device_code required"},
                            status_code=400)
    creds = _oauth_creds()
    if creds is None:
        proxied = _home_json("/auth/token", {"device_code": device_code})
        if proxied is None:
            return _auth_unavailable()
        return JSONResponse(proxied[1], status_code=proxied[0])
    try:
        raw = creds.token_from_code(device_code)
    except Exception as e:
        return JSONResponse({"error": "token exchange failed: %s" % e},
                            status_code=502)
    err = raw.get("error")
    if err in ("authorization_pending", "slow_down"):
        return {"status": "pending"}
    if err or not raw.get("access_token"):
        return JSONResponse({"error": err or "no token returned"},
                            status_code=400)
    return {
        "status": "ok",
        "access_token": raw["access_token"],
        "refresh_token": raw.get("refresh_token"),
        "scope": raw.get("scope"),
        "expires_at": int(time.time()) + int(raw.get("expires_in") or 3600),
    }


@app.post("/auth/refresh")
async def auth_refresh(request: Request):
    denied = _relay_guard(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        body = {}
    refresh_token = (body or {}).get("refresh_token") or ""
    if not refresh_token:
        return JSONResponse({"error": "refresh_token required"},
                            status_code=400)
    creds = _oauth_creds()
    if creds is None:
        proxied = _home_json("/auth/refresh",
                             {"refresh_token": refresh_token})
        if proxied is None:
            return _auth_unavailable()
        return JSONResponse(proxied[1], status_code=proxied[0])
    try:
        raw = creds.refresh_token(refresh_token)
    except Exception as e:
        return JSONResponse({"error": "refresh failed: %s" % e},
                            status_code=502)
    if raw.get("error") or not raw.get("access_token"):
        return JSONResponse({"error": raw.get("error") or "refresh failed"},
                            status_code=401)
    return {
        "access_token": raw["access_token"],
        "expires_at": int(time.time()) + int(raw.get("expires_in") or 3600),
    }


# ------------------------------------------------- server-registered login
# ID + password login for places where Google sign-in is unavailable
# (school Chromebook). Flow: sign in with Google once at home, then
# register {id, password, refresh_token} from the player; the refresh
# token is stored ENCRYPTED (Fernet; key in a 0600 file next to the
# accounts file, never in the repo or logs) and the password only as a
# PBKDF2-HMAC-SHA256 hash. ID+password login verifies the hash
# (constant-time), exchanges the stored refresh token server-side, and
# returns an opaque session token (only its SHA-256 is stored, ~12h
# expiry). /me/* accepts the session token as Bearer and resolves it
# here, so likes/playlists/rate work exactly like Google login.
# Passwords/tokens are never logged. Use over HTTPS only (the Koyeb
# front end is HTTPS; on a LAN http:// origin the password would cross
# the network in clear text — the player warns about that).
# On an instance without the OAuth secret (Koyeb) these endpoints proxy
# to the home relay exactly like /auth/code etc.

import base64 as _b64
import threading
import hashlib as _hashlib
import hmac as _hmac
import secrets as _secrets

_ACCOUNTS_PATH = (os.environ.get("YTM_ACCOUNTS_FILE")
                  or os.path.join(os.getcwd(), "accounts.json"))
_ACCOUNTS_KEY_PATH = (os.environ.get("YTM_ACCOUNTS_KEY_FILE")
                      or os.path.join(os.path.dirname(_ACCOUNTS_PATH)
                                      or ".", "accounts.key"))
_SESSION_TTL = 12 * 3600
_accounts_lock = threading.Lock()
_login_fails = {}          # (id, ip) -> [failure timestamps]
_access_cache = {}         # session sha256 -> (access_token, expires_at)


def _fernet():
    from cryptography.fernet import Fernet
    if os.path.isfile(_ACCOUNTS_KEY_PATH):
        with open(_ACCOUNTS_KEY_PATH, "rb") as f:
            return Fernet(f.read().strip())
    key = Fernet.generate_key()
    fd = os.open(_ACCOUNTS_KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return Fernet(key)


def _accounts_load():
    try:
        with open(_ACCOUNTS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("accounts", {})
            data.setdefault("sessions", {})
            return data
    except Exception:
        pass
    return {"accounts": {}, "sessions": {}}


def _accounts_save(data):
    tmp = _ACCOUNTS_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, _ACCOUNTS_PATH)
    try:
        os.chmod(_ACCOUNTS_PATH, 0o600)
    except Exception:
        pass


def _pw_hash(password, salt=None):
    salt = salt or _secrets.token_bytes(16)
    dk = _hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600000)
    return {"salt": _b64.b64encode(salt).decode(),
            "hash": _b64.b64encode(dk).decode(), "iters": 600000}


def _pw_check(password, rec):
    try:
        dk = _hashlib.pbkdf2_hmac(
            "sha256", password.encode(),
            _b64.b64decode(rec["salt"]), int(rec.get("iters") or 600000))
        return _hmac.compare_digest(
            dk, _b64.b64decode(rec["hash"]))
    except Exception:
        return False


def _client_ip(request):
    xff = request.headers.get("x-forwarded-for") or ""
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "?"


def _rate_limited(key):
    now = time.time()
    fails = [t for t in _login_fails.get(key, []) if now - t < 600]
    _login_fails[key] = fails
    return len(fails) >= 5


def _rate_fail(key):
    _login_fails.setdefault(key, []).append(time.time())


def _valid_account_id(aid):
    return bool(re.fullmatch(r"[A-Za-z0-9_.\-]{3,32}", aid or ""))


def _proxy_account(request, path, body):
    """Proxy to home relay when this instance has no OAuth secret."""
    if _oauth_creds() is not None:
        return None
    proxied = _home_json(path, body,
                         headers={"X-Forwarded-For": _client_ip(request)},
                         timeout=60)
    if proxied is None:
        return _auth_unavailable()
    return JSONResponse(proxied[1], status_code=proxied[0])


async def _json_body(request):
    try:
        return await request.json() or {}
    except Exception:
        return {}


@app.post("/auth/register")
async def auth_register(request: Request):
    body = await _json_body(request)
    proxied = _proxy_account(request, "/auth/register", body)
    if proxied is not None:
        return proxied
    aid = str(body.get("id") or "").strip()
    password = str(body.get("password") or "")
    refresh = str(body.get("refresh_token") or "")
    if not _valid_account_id(aid):
        return JSONResponse(
            {"error": "IDは半角英数字と _ . - で3〜32文字にしてね"},
            status_code=400)
    if len(password) < 6:
        return JSONResponse({"error": "パスワードは6文字以上にしてね"},
                            status_code=400)
    if not refresh:
        return JSONResponse(
            {"error": "先にGoogleログインしてから登録してね"},
            status_code=400)
    with _accounts_lock:
        data = _accounts_load()
        existing = data["accounts"].get(aid)
        if existing and not _pw_check(password, existing["pw"]):
            key = (aid, _client_ip(request))
            if _rate_limited(key):
                return JSONResponse(
                    {"error": "試行回数が多すぎます。少し待ってね"},
                    status_code=429)
            _rate_fail(key)
            return JSONResponse(
                {"error": "そのIDは登録済み。パスワードが合えば上書きできるよ"},
                status_code=409)
        data["accounts"][aid] = {
            "pw": _pw_hash(password),
            "refresh_enc": _fernet().encrypt(refresh.encode()).decode(),
            "updated_at": int(time.time()),
        }
        _accounts_save(data)
    return {"ok": True, "id": aid, "updated": bool(existing)}


def _exchange_refresh(refresh):
    """(access_token, expires_at) or (None, error)."""
    creds = _oauth_creds()
    if creds is None:
        return None, "login is not configured on this server"
    try:
        raw = creds.refresh_token(refresh)
    except Exception as e:
        return None, "refresh failed: %s" % e
    if raw.get("error") or not raw.get("access_token"):
        return None, raw.get("error") or "refresh failed"
    return raw["access_token"], int(time.time()) + int(
        raw.get("expires_in") or 3600)


def _new_session(data, aid):
    token = "sess_" + _secrets.token_urlsafe(32)
    digest = _hashlib.sha256(token.encode()).hexdigest()
    now = int(time.time())
    data["sessions"] = {
        k: v for k, v in data["sessions"].items()
        if v.get("expires_at", 0) > now}
    data["sessions"][digest] = {"id": aid, "expires_at": now + _SESSION_TTL}
    return token, now + _SESSION_TTL


@app.post("/auth/password")
async def auth_password(request: Request):
    body = await _json_body(request)
    proxied = _proxy_account(request, "/auth/password", body)
    if proxied is not None:
        return proxied
    aid = str(body.get("id") or "").strip()
    password = str(body.get("password") or "")
    key = (aid, _client_ip(request))
    if _rate_limited(key):
        return JSONResponse(
            {"error": "試行回数が多すぎます。10分ほど待ってね"},
            status_code=429)
    with _accounts_lock:
        data = _accounts_load()
        rec = data["accounts"].get(aid)
        # Always run a hash check so unknown IDs cost the same time.
        ok = _pw_check(password, rec["pw"]) if rec else _pw_check(
            password, _pw_hash("dummy-password", b"\0" * 16))
        if not rec or not ok:
            _rate_fail(key)
            return JSONResponse(
                {"error": "IDかパスワードが違うよ"}, status_code=401)
        _login_fails.pop(key, None)
        token, expires_at = _new_session(data, aid)
        _accounts_save(data)
        refresh_enc = rec["refresh_enc"]
    # Best-effort exchange now so a dead refresh token (e.g. test-mode
    # 7-day expiry) is reported at login time; the session is still
    # issued and /me/* will surface the same error cleanly.
    warning = None
    try:
        refresh = _fernet().decrypt(refresh_enc.encode()).decode()
        access, access_exp = _exchange_refresh(refresh)
        if access:
            digest = _hashlib.sha256(token.encode()).hexdigest()
            _access_cache[digest] = (access, access_exp)
        else:
            warning = ("Google側のトークンが切れてるかも"
                       "（家で再ログイン→再登録してね）")
    except Exception:
        warning = "保存トークンを復号できませんでした"
    out = {"ok": True, "id": aid, "session_token": token,
           "expires_at": expires_at}
    if warning:
        out["warning"] = warning
    return out


@app.post("/auth/session-refresh")
async def auth_session_refresh(request: Request):
    body = await _json_body(request)
    proxied = _proxy_account(request, "/auth/session-refresh", body)
    if proxied is not None:
        return proxied
    token = str(body.get("session_token") or "")
    digest = _hashlib.sha256(token.encode()).hexdigest()
    with _accounts_lock:
        data = _accounts_load()
        sess = data["sessions"].get(digest)
        if not sess or sess.get("expires_at", 0) <= time.time():
            return JSONResponse({"error": "auth_expired"}, status_code=401)
        del data["sessions"][digest]
        _access_cache.pop(digest, None)
        new_token, expires_at = _new_session(data, sess["id"])
        _accounts_save(data)
    return {"ok": True, "id": sess["id"], "session_token": new_token,
            "expires_at": expires_at}


@app.post("/auth/logout")
async def auth_logout(request: Request):
    body = await _json_body(request)
    proxied = _proxy_account(request, "/auth/logout", body)
    if proxied is not None:
        return proxied
    token = str(body.get("session_token") or "")
    digest = _hashlib.sha256(token.encode()).hexdigest()
    with _accounts_lock:
        data = _accounts_load()
        data["sessions"].pop(digest, None)
        _access_cache.pop(digest, None)
        _accounts_save(data)
    return {"ok": True}


def _resolve_session(token):
    """Session token -> Google access token, or None."""
    digest = _hashlib.sha256(token.encode()).hexdigest()
    cached = _access_cache.get(digest)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    with _accounts_lock:
        data = _accounts_load()
        sess = data["sessions"].get(digest)
        if not sess or sess.get("expires_at", 0) <= time.time():
            return None
        rec = data["accounts"].get(sess["id"])
        if not rec:
            return None
        refresh_enc = rec["refresh_enc"]
    try:
        refresh = _fernet().decrypt(refresh_enc.encode()).decode()
    except Exception:
        return None
    access, access_exp = _exchange_refresh(refresh)
    if not access:
        return None
    _access_cache[digest] = (access, access_exp)
    return access


# The device-flow (TV / limited-input) OAuth token is tied to the
# TVHTML5 InnerTube client: authenticated browse under ytmusicapi's
# WEB_REMIX context returns HTTP 400 "invalid argument" with a real
# token (verified 2026-12-14; dummy tokens 401 either way, which hid
# it). TaniRadio's working likes sync uses raw TVHTML5 browse, so
# /me/* mirrors that instead of ytmusicapi.
_TV_CTX = {"client": {"clientName": "TVHTML5",
                      "clientVersion": "7.20240101.01.00",
                      "hl": "ja", "gl": "JP"}}


def _walk(obj, key, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                out.append(v)
            _walk(v, key, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk(v, key, out)


def _tile_info(tile):
    """(kind, id, title, subtitle, thumb) from a TV tileRenderer."""
    try:
        md = tile["metadata"]["tileMetadataRenderer"]
        run = md["title"]["runs"][0]
        title = run.get("text") or ""
        nav = run.get("navigationEndpoint") or {}
        kind = ident = None
        if (nav.get("watchEndpoint") or {}).get("videoId"):
            kind, ident = "song", nav["watchEndpoint"]["videoId"]
        else:
            bid = (nav.get("browseEndpoint") or {}).get("browseId") or ""
            if bid.startswith("VL"):
                kind, ident = "playlist", bid[2:]
        if not ident:
            return None
        lines = []
        for line in md.get("lines") or []:
            for item in (line.get("lineRenderer") or {}).get("items") or []:
                text = ((item.get("lineItemRenderer") or {})
                        .get("text") or {}).get("simpleText")
                if text:
                    lines.append(text)
        thumb = ""
        thumbs = ((tile.get("header") or {}).get("tileHeaderRenderer")
                  or {}).get("thumbnail", {}).get("thumbnails") or []
        if thumbs:
            thumb = thumbs[-1].get("url") or ""
        return kind, ident, title, lines, thumb
    except Exception:
        return None


class _TvAuthed:
    """Authenticated /me/* via TVHTML5 InnerTube (see note above)."""

    def __init__(self, token):
        self._token = token

    def _post(self, path, payload):
        req = urllib.request.Request(
            "https://music.youtube.com/youtubei/v1/%s?key=%s"
            % (path, MUSIC_KEY),
            data=json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + self._token,
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = (json.load(e).get("error") or {}).get(
                    "message") or ""
            except Exception:
                pass
            raise RuntimeError("HTTP %d: %s" % (e.code, detail))

    def _browse(self, browse_id, limit, want):
        out, seen, resp = [], set(), self._post(
            "browse", {"context": _TV_CTX, "browseId": browse_id})
        for _ in range(80):
            tiles = []
            _walk(resp, "tileRenderer", tiles)
            fresh = 0
            for tile in tiles:
                info = _tile_info(tile)
                if not info or info[0] != want or info[1] in seen:
                    continue
                seen.add(info[1])
                out.append(info)
                fresh += 1
                if len(out) >= limit:
                    return out
            conts = []
            _walk(resp, "nextContinuationData", conts)
            cont = next((c["continuation"] for c in conts
                         if isinstance(c, dict) and c.get("continuation")),
                        None)
            if not cont:
                items = []
                _walk(resp, "continuationItemRenderer", items)
                cont = next(
                    ((c.get("continuationEndpoint", {})
                      .get("continuationCommand", {}).get("token"))
                     for c in items
                     if (c.get("continuationEndpoint", {})
                         .get("continuationCommand", {}).get("token"))),
                    None)
            if not cont or not fresh and not tiles:
                break
            resp = self._post("browse",
                              {"context": _TV_CTX, "continuation": cont})
        return out

    @staticmethod
    def _song(info):
        _kind, vid, title, lines, thumb = info
        dur = next((x for x in lines
                    if re.fullmatch(r"(?:\d+:)?\d{1,2}:\d{2}", x)), "")
        artist = next((x for x in lines if x != dur), "")
        return {"videoId": vid, "title": title, "artist": artist,
                "duration": dur,
                "thumbnails": [{"url": thumb}] if thumb else []}

    def get_liked_songs(self, limit=200):
        return {"tracks": [self._song(i)
                           for i in self._browse("VLLM", limit, "song")]}

    def get_library_playlists(self, limit=50):
        out = []
        for _kind, pid, title, _lines, thumb in self._browse(
                "FEmy_youtube", limit, "playlist"):
            if pid == "LM":
                continue
            out.append({"playlistId": pid, "title": title, "count": None,
                        "thumbnails": [{"url": thumb}] if thumb else []})
        return out

    def get_playlist(self, playlist_id, limit=200):
        bid = playlist_id if playlist_id.startswith("VL") \
            else "VL" + playlist_id
        return {"title": "",
                "tracks": [self._song(i)
                           for i in self._browse(bid, limit, "song")]}

    def rate_song(self, video_id, rating):
        path = {"LIKE": "like/like", "DISLIKE": "like/dislike",
                "INDIFFERENT": "like/removelike"}[rating]
        self._post(path, {"context": _TV_CTX,
                          "target": {"videoId": video_id}})


def _ytm_authed(request):
    """TVHTML5 client bound to the caller's Bearer token, or None."""
    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        return None
    token = auth[7:].strip()
    if not token:
        return None
    if token.startswith("sess_"):
        # ID+password session: resolve to a Google access token here.
        token = _resolve_session(token)
        if not token:
            return None
    return _TvAuthed(token)


def _me_error(e):
    # Log the real exception (type+message only, never the token) so a
    # 502 is diagnosable from the journal instead of guesswork.
    print("me/* error: %s: %s" % (type(e).__name__, e), flush=True)
    if "401" in str(e) or "403" in str(e):
        return JSONResponse({"error": "auth_expired"}, status_code=401)
    return JSONResponse({"error": "request failed: %s" % e},
                        status_code=502)


@app.get("/me/liked")
def me_liked(request: Request, limit: int = 200):
    yt = _ytm_authed(request)
    if yt is None:
        return JSONResponse({"error": "login required"}, status_code=401)
    try:
        res = yt.get_liked_songs(limit=max(1, min(limit, 500)))
    except Exception as e:
        return _me_error(e)
    tracks = [t for t in (norm_track(x)
                          for x in (res or {}).get("tracks") or []) if t]
    return {"results": tracks}


@app.get("/me/playlists")
def me_playlists(request: Request, limit: int = 50):
    yt = _ytm_authed(request)
    if yt is None:
        return JSONResponse({"error": "login required"}, status_code=401)
    try:
        res = yt.get_library_playlists(limit=max(1, min(limit, 100)))
    except Exception as e:
        return _me_error(e)
    out = []
    for p in res or []:
        if not isinstance(p, dict) or not p.get("playlistId"):
            continue
        thumbs = p.get("thumbnails") or []
        out.append({
            "playlistId": p["playlistId"],
            "title": p.get("title") or "",
            "count": p.get("count"),
            "art": (thumbs[-1].get("url", "") if thumbs else ""),
        })
    return {"results": out}


@app.get("/me/playlist")
def me_playlist(request: Request, id: str = Query(...), limit: int = 200):
    yt = _ytm_authed(request)
    if yt is None:
        return JSONResponse({"error": "login required"}, status_code=401)
    try:
        res = yt.get_playlist(id, limit=max(1, min(limit, 500)))
    except Exception as e:
        return _me_error(e)
    tracks = [t for t in (norm_track(x)
                          for x in (res or {}).get("tracks") or []) if t]
    return {"title": (res or {}).get("title") or "", "results": tracks}


@app.post("/me/rate")
async def me_rate(request: Request):
    yt = _ytm_authed(request)
    if yt is None:
        return JSONResponse({"error": "login required"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    vid = _clean_id((body or {}).get("videoId") or "")
    rating = str((body or {}).get("rating") or "").upper()
    if not vid or rating not in ("LIKE", "DISLIKE", "INDIFFERENT"):
        return JSONResponse({"error": "videoId and rating required"},
                            status_code=400)
    try:
        yt.rate_song(vid, rating)
    except Exception as e:
        return _me_error(e)
    return {"ok": True, "videoId": vid, "rating": rating}


@app.get("/")
def root():
    return {"service": "ytm-api", "ok": True, "player": "/player",
            "endpoints": ["/health", "/search?q=", "/track?id=",
                          "/lyrics?id=", "/stream?id=", "/related?id=",
                          "/debug/extract?id=", "/auth/code", "/auth/token",
                          "/auth/refresh", "/me/liked", "/me/playlists",
                          "/me/playlist?id=", "/me/rate"]}


_PLAYER_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "static", "player.html")


@app.get("/player")
def player():
    if os.path.isfile(_PLAYER_FILE):
        return FileResponse(_PLAYER_FILE, media_type="text/html")
    return JSONResponse({"error": "player not bundled"}, status_code=404)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=HOST, port=PORT)
