# ytm-api

A self-hostable YouTube Music JSON API server for Linux.
Search, track metadata, related tracks, synced lyrics, and audio
streaming (with seeking) work without login; optionally sign in with
your own account for liked songs and library playlists.
A bundled web player is included.

📖 **API usage and full specification: [docs/API.md](docs/API.md)**
(Japanese; every endpoint with curl examples, sample responses,
the login flow, and a JS client example.)

日本語: [README.md](README.md)

## Quick start (Docker)

```bash
git clone https://github.com/taniniya/ytm-api.git
cd ytm-api
docker compose up -d --build
curl http://localhost:8000/health
# open http://localhost:8000/player
```

## Quick start (bare Linux)

Requires Python 3.11+.

```bash
git clone https://github.com/taniniya/ytm-api.git
cd ytm-api
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.main
```

See [systemd/ytm-api.service](systemd/ytm-api.service) for a systemd unit.

## Configuration (environment variables)

All optional; see [.env.example](.env.example).

| Variable | Default | Description |
|---|---|---|
| `HOST` / `PORT` | `0.0.0.0` / `8000` | Bind address |
| `YTM_LANGUAGE` / `YTM_LOCATION` | `ja` / `JP` | Result language / region |
| `CORS_ORIGINS` | `*` | Allowed origins (comma-separated) |
| `YTM_CLIENT_SECRET_JSON` | - | Path to your Google OAuth client JSON (login) |
| `HOME_STREAM_BASE` / `HOME_STREAM_TOKEN` | - | Stream relay target + token |
| `RELAY_TOKEN` | - | Require this token on `/stream` and `/auth/*` |

## Login setup (optional)

Only needed for liked songs / playlists. Create your own Google
OAuth client (free): enable **YouTube Data API v3**, configure the
consent screen (testing mode is fine; add yourself as a test user),
create an OAuth client ID of type **"TVs and Limited Input devices"**,
download the JSON, and point `YTM_CLIENT_SECRET_JSON` at it
(or drop it as `client_secret.json` in the repo root).
Then use the player's login button or the device-code flow in
[docs/API.md](docs/API.md). Tokens are stored only on the client;
the server stores and logs nothing.

## Stream relay (optional)

On datacenter/VPS IPs YouTube may bot-block yt-dlp extraction
(`/stream` returns 502; check with `/debug/extract`). Run a second
instance on a residential IP with `RELAY_TOKEN` set, and point the
public instance at it via `HOME_STREAM_BASE` / `HOME_STREAM_TOKEN`.
`/stream` and `/auth/*` are relayed, with local extraction as fallback.

## Disclaimer

Unofficial tool. Use within YouTube's Terms of Service, at your own
risk, for personal use. No warranty (MIT License).
