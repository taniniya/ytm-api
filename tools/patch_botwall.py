#!/usr/bin/env python3
"""Apply bot-wall patches to installed yt-dlp + youtube-oauth2 plugin.

1. yt-dlp: signatureTimestamp 5-digit -> 8-digit (sts*1000).
   Authenticated TVHTML5 player returns UNPLAYABLE ("reload") with a
   5-digit sts; 8-digit returns OK (verified 2026-12-14).
2. yt-dlp-youtube-oauth2 plugin: use standard Google device-flow
   endpoints (form-encoded) instead of the dead youtube.com/o/oauth2
   JSON proxy, and only attach Authorization to /youtubei/v1/player
   requests (TV token on WEB-context requests -> HTTP 400).

Run with the venv python that has yt-dlp installed. Idempotent-ish:
already-patched files are reported and left alone. Re-run after
upgrading yt-dlp / the plugin.
"""
import pathlib
import sys

import yt_dlp
import yt_dlp_plugins.extractor.youtubeoauth as oauth_plugin


def patch_sts():
    p = (pathlib.Path(yt_dlp.__file__).parent
         / "extractor" / "youtube" / "_video.py")
    s = p.read_text()
    if "sts * 1000" in s:
        print("sts patch: already applied")
        return
    start = s.index("def _extract_signature_timestamp")
    end = s.index("def _mark_watched")
    seg = s[start:end].replace(
        "return sts\n",
        "return sts * 1000 if sts and sts < 10000000 else sts\n")
    p.write_text(s[:start] + seg + s[end:])
    print("sts patch: applied to", p)


def patch_oauth():
    p = pathlib.Path(oauth_plugin.__file__)
    s = p.read_text()
    if "oauth2.googleapis.com/device/code" in s and \
            "/youtubei/v1/player" in s:
        print("oauth patch: already applied")
        return
    # Endpoint + form-encoding fixes are extensive; see docs/BOTWALL.md.
    # Minimal in-place edits: player-only Authorization.
    old = """    def handle_oauth(self, request):
        if not urllib.parse.urlparse(request.url).netloc.endswith('youtube.com'):
            return"""
    new = """    def handle_oauth(self, request):
        if '/youtubei/v1/player' not in request.url:
            return
        if not urllib.parse.urlparse(request.url).netloc.endswith('youtube.com'):
            return"""
    if old in s:
        s = s.replace(old, new)
        p.write_text(s)
        print("oauth patch: player-only Authorization applied to", p)
    else:
        print("oauth patch: pattern not found; see docs/BOTWALL.md",
              file=sys.stderr)


if __name__ == "__main__":
    patch_sts()
    patch_oauth()
