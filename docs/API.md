# ytm-api API 仕様

YouTube Music を JSON API 化するセルフホストサーバーです。
ベースURLは自分のサーバーに置き換えてください（例: `http://localhost:8000`）。

- 認証なしで使えるもの: 検索 / 曲情報 / 関連曲 / 歌詞 / 音声ストリーム
- ログイン（任意）で使えるもの: いいね一覧 / ライブラリのプレイリスト / いいね・解除
- レスポンスは原則 JSON（UTF-8）。エラーも JSON `{"error": "..."}` 形式
- CORS は既定で全許可（`CORS_ORIGINS` で制限可）。ブラウザから直接叩けます

## 共通: 曲オブジェクト

検索・関連・いいね等の `results` 配列の要素はこの形です。

```json
{
  "videoId": "BryspbM6s3E",
  "title": "UNDEAD",
  "artist": "YOASOBI",
  "art": "https://yt3.googleusercontent.com/...=w120-h120-l90-rj",
  "duration": 183
}
```

| フィールド | 型 | 説明 |
|---|---|---|
| `videoId` | string | YouTube の動画ID。他のエンドポイントの `id` に渡す |
| `title` | string | 曲名 |
| `artist` | string | アーティスト名（複数は `, ` 区切り） |
| `art` | string | ジャケット画像URL |
| `duration` | number | 長さ（秒）。不明な場合は 0 |

---

## GET /health

死活確認。

```bash
curl http://localhost:8000/health
```

```json
{"ok": true, "ytmusicapi": true}
```

## GET /

サービス情報とエンドポイント一覧。`player` は同梱プレイヤーのパス。

## GET /player

同梱の Web プレイヤー（Record Wall）を返します。ブラウザで開くだけで
検索・再生・歌詞・いいね・ログインが使えます。

## GET /search

曲検索。

| パラメータ | 必須 | 既定 | 説明 |
|---|---|---|---|
| `q` | ○ | - | 検索キーワード |
| `limit` | - | 20 | 件数（1〜40） |

```bash
curl 'http://localhost:8000/search?q=YOASOBI%20UNDEAD&limit=2'
```

```json
{
  "query": "YOASOBI UNDEAD",
  "results": [
    {"videoId": "BryspbM6s3E", "title": "UNDEAD", "artist": "YOASOBI",
     "art": "https://yt3.googleusercontent.com/...", "duration": 183},
    {"videoId": "FQySyHugacs", "title": "ミスター", "artist": "YOASOBI",
     "art": "https://yt3.googleusercontent.com/...", "duration": 186}
  ]
}
```

## GET /track

曲1件のメタデータ。

| パラメータ | 必須 | 説明 |
|---|---|---|
| `id` | ○ | videoId（`watch?v=` 付きURLも可） |

```bash
curl 'http://localhost:8000/track?id=dQw4w9WgXcQ'
```

```json
{"videoId": "dQw4w9WgXcQ", "title": "Never Gonna Give You Up",
 "artist": "リック・アストリー",
 "art": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hq720.jpg?...", "duration": 214}
```

## GET /related （別名: /radio）

その曲を起点にしたラジオ（関連曲）。

| パラメータ | 必須 | 既定 | 説明 |
|---|---|---|---|
| `id` | ○ | - | videoId |
| `limit` | - | 25 | 件数（1〜50） |

```bash
curl 'http://localhost:8000/related?id=BryspbM6s3E&limit=2'
```

```json
{
  "videoId": "BryspbM6s3E",
  "results": [
    {"videoId": "M4-XU0a2hf0", "title": "勇者", "artist": "YOASOBI",
     "art": "https://yt3.googleusercontent.com/...", "duration": 195}
  ]
}
```

## GET /lyrics

歌詞。LRCLIB の同期歌詞を優先し、なければ YouTube Music の
プレーン歌詞を返します。

| パラメータ | 必須 | 説明 |
|---|---|---|
| `id` | ○ | videoId |

```bash
curl 'http://localhost:8000/lyrics?id=BryspbM6s3E'
```

```json
{
  "videoId": "BryspbM6s3E",
  "synced": true,
  "lines": [
    {"t": 0.32, "text": "1行目の歌詞"},
    {"t": 2.12, "text": "2行目の歌詞"}
  ],
  "plain": "1行目の歌詞\n2行目の歌詞\n...",
  "source": "lrclib",
  "title": "UNDEAD",
  "artist": "YOASOBI"
}
```

| フィールド | 説明 |
|---|---|
| `synced` | 同期歌詞があるか |
| `lines` | 同期歌詞。`t` は秒。なければ `null` |
| `plain` | プレーン歌詞。なければ `null` |
| `source` | `"lrclib"` / `"youtube-music"` / `null` |

## GET / HEAD /stream

音声ストリーム（m4a / `audio/mp4`）。サーバーが yt-dlp で抽出した
URL をプロキシするので、ブラウザはこのURLをそのまま `<audio>` に
渡せます。Range リクエスト対応（シーク可）。

| パラメータ | 必須 | 説明 |
|---|---|---|
| `id` | ○ | videoId |

```bash
curl -H 'Range: bytes=0-1023' 'http://localhost:8000/stream?id=BryspbM6s3E' -o part.m4a
# HTTP/1.1 206 Partial Content
# content-type: audio/mp4
# accept-ranges: bytes
# content-length: 1024
# content-range: bytes 0-1023/2959134
```

- Range なし / オープンエンド（`bytes=100-`）/ サフィックス
  （`bytes=-500`）も対応します
- 初回は抽出に数秒かかることがあります（結果は4時間キャッシュ）
- 抽出に失敗すると `502 {"error": "stream failed: ..."}`。
  VPS等のデータセンターIPでは YouTube に bot ブロックされることが
  あります。その場合は README の「ストリーム中継」を参照

## GET /debug/extract

このサーバーのIPから yt-dlp 抽出ができるかの診断用。
抽出URL自体は返さず、ホスト名だけ返します。

| パラメータ | 既定 | 説明 |
|---|---|---|
| `id` | - | videoId（必須） |
| `client` | - | yt-dlp の player client（`ios` / `android` / `tv` / `web` 等） |
| `nocheck` | 0 | 1 で `--no-check-certificates`（MITMプロキシ環境用） |

```bash
curl 'http://localhost:8000/debug/extract?id=BryspbM6s3E'
```

```json
{"ok": true, "url_host": "rr2---sn-....googlevideo.com",
 "elapsed_sec": 3.03, "stderr_tail": "", "returncode": 0}
```

---

## ログイン（任意）

自分の YouTube Music アカウントでログインすると、いいね・
プレイリストが使えます。方式はデバイスコード OAuth
（google.com/device）。サーバー側に自分の Google OAuth
クライアント設定が必要です（README の「ログイン設定」参照）。
未設定のサーバーでは `/auth/*` が `503` を返します。

トークンはサーバーに保存されません。クライアント側で保管し、
認証が必要なエンドポイントへ毎回
`Authorization: Bearer <access_token>` で渡してください。
（下記の ID・パスワード方式だけは例外で、refresh token を
暗号化してサーバーに保存します。）

### 手順

1. `POST /auth/code` でコードを取得
2. ユーザーに `user_code` と `verification_url` を表示し、
   ブラウザで承認してもらう
3. `interval` 秒おきに `POST /auth/token` をポーリング
   （`{"status": "pending"}` の間は待つ）
4. `{"status": "ok", ...}` が返ったらトークンを保存
5. 期限切れ（`expires_at` 経過、または `/me/*` が
   `401 {"error": "auth_expired"}`）になったら
   `POST /auth/refresh` で更新して再試行

### POST /auth/code

```bash
curl -X POST http://localhost:8000/auth/code
```

```json
{
  "user_code": "ABCD-EFGH",
  "verification_url": "https://www.google.com/device",
  "device_code": "（ポーリング用。ユーザーには見せない）",
  "interval": 5,
  "expires_in": 1800
}
```

### POST /auth/token

```bash
curl -X POST http://localhost:8000/auth/token \
  -H 'Content-Type: application/json' \
  -d '{"device_code": "..."}'
```

承認待ち: `{"status": "pending"}`

承認済み:

```json
{
  "status": "ok",
  "access_token": "...",
  "refresh_token": "...",
  "scope": "https://www.googleapis.com/auth/youtube",
  "expires_at": 1765000000
}
```

### POST /auth/refresh

```bash
curl -X POST http://localhost:8000/auth/refresh \
  -H 'Content-Type: application/json' \
  -d '{"refresh_token": "..."}'
```

```json
{"access_token": "...", "expires_at": 1765003600}
```

### ID・パスワードログイン（サーバー登録方式）

Google にサインインできない環境（学校の Chromebook 等）向け。
一度 Google ログインした端末で ID とパスワードを決めて登録すると、
以後は ID・パスワードだけで同じアカウントとして使えます。

- `POST /auth/register` — `{id, password, refresh_token}`。
  ID は半角英数字と `_ . -` で 3〜32 文字、パスワードは 6 文字以上。
  既存 ID の上書きには現在のパスワードが必要です（違えば `409`）。
  refresh token は Fernet で暗号化して `accounts.json`（0600）に保存され、
  復号キーは同フォルダの `accounts.key`（0600）に自動生成されます。
  パスワードは PBKDF2-HMAC-SHA256 ハッシュのみ保存されます。
  保存先は `YTM_ACCOUNTS_FILE` / `YTM_ACCOUNTS_KEY_FILE` で変更可。
- `POST /auth/password` — `{id, password}` →
  `{"ok": true, "id": "...", "session_token": "sess_...", "expires_at": ...}`。
  セッションは約12時間有効。失敗が続くと `429`（レート制限）。
  refresh token が失効していると `warning` フィールドが付きます
  （その場合は家で再ログイン → 再登録）。
- `POST /auth/session-refresh` — `{session_token}` でセッションを延長
  （トークンはローテーションされます）。
- `POST /auth/logout` — `{session_token}` でセッションを無効化。

`/me/*` には `Authorization: Bearer <session_token>` を渡してください。
サーバー側で保存済み refresh token から access token を取得して
同じように処理します。

**セキュリティ注意**: パスワードを送るので、必ず HTTPS で公開して
ください（LAN の http:// のまま使うとパスワードが平文で流れます）。
`accounts.json` と `accounts.key` はバックアップ対象に含める場合も
公開リポジトリ等に置かないでください。

### GET /me/liked

いいねした曲一覧。要 `Authorization: Bearer <access_token>`。

| パラメータ | 既定 | 説明 |
|---|---|---|
| `limit` | 200 | 件数（1〜500） |

```bash
curl http://localhost:8000/me/liked -H 'Authorization: Bearer <access_token>'
```

レスポンスは `/search` と同じ `{"results": [曲オブジェクト...]}` 形式。

### GET /me/playlists

ライブラリのプレイリスト一覧。

| パラメータ | 既定 | 説明 |
|---|---|---|
| `limit` | 50 | 件数（1〜100） |

```json
{
  "results": [
    {"playlistId": "PL...", "title": "お気に入り", "count": 42,
     "art": "https://yt3.googleusercontent.com/..."}
  ]
}
```

### GET /me/playlist

プレイリストの中身。

| パラメータ | 必須 | 既定 | 説明 |
|---|---|---|---|
| `id` | ○ | - | playlistId |
| `limit` | - | 200 | 件数（1〜500） |

```json
{"title": "お気に入り", "results": [曲オブジェクト...]}
```

### POST /me/rate

いいね / 低評価 / 解除。

```bash
curl -X POST http://localhost:8000/me/rate \
  -H 'Authorization: Bearer <access_token>' \
  -H 'Content-Type: application/json' \
  -d '{"videoId": "BryspbM6s3E", "rating": "LIKE"}'
```

`rating` は `LIKE` / `DISLIKE` / `INDIFFERENT`（解除）。
成功: `{"ok": true, "videoId": "...", "rating": "LIKE"}`

---

## エラー

すべて `{"error": "メッセージ"}` 形式です。

| ステータス | 意味 | 例 |
|---|---|---|
| 400 | パラメータ不正 | `{"error": "bad id"}` |
| 401 | ログイン必要 / トークン期限切れ | `{"error": "login required"}` / `{"error": "auth_expired"}` |
| 404 | 曲が見つからない | `{"error": "not found"}` |
| 416 | Range が範囲外 | `Content-Range: bytes */<total>` 付き |
| 502 | 上流（YouTube / LRCLIB / 抽出）失敗 | `{"error": "search failed: ..."}` |
| 503 | ログイン未設定のサーバー | `{"error": "login is not configured on this server"}` |

## クライアント例（JavaScript）

検索して1曲目を再生する最小例:

```js
const API = "http://localhost:8000"; // 自分のサーバーに置き換え

async function searchAndPlay(keyword) {
  const res = await fetch(`${API}/search?q=${encodeURIComponent(keyword)}&limit=10`);
  const { results } = await res.json();
  if (!results.length) return null;
  const track = results[0];
  console.log(track.title, "/", track.artist);

  const audio = new Audio(`${API}/stream?id=${track.videoId}`);
  await audio.play();

  // 関連曲（次の曲候補）
  const rel = await (await fetch(`${API}/related?id=${track.videoId}`)).json();
  // 同期歌詞
  const lyr = await (await fetch(`${API}/lyrics?id=${track.videoId}`)).json();
  if (lyr.synced) {
    // audio.currentTime に合わせて lyr.lines を表示
  }
  return { track, related: rel.results, lyrics: lyr };
}
```

ログイン付きの例（いいね一覧）:

```js
async function login() {
  const code = await (await fetch(`${API}/auth/code`, { method: "POST" })).json();
  alert(`${code.verification_url} でコード ${code.user_code} を入力してください`);
  while (true) {
    await new Promise(r => setTimeout(r, (code.interval || 5) * 1000));
    const tok = await (await fetch(`${API}/auth/token`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ device_code: code.device_code }),
    })).json();
    if (tok.status === "ok") {
      localStorage.setItem("ytm-auth", JSON.stringify(tok));
      return tok;
    }
  }
}

async function liked() {
  const auth = JSON.parse(localStorage.getItem("ytm-auth"));
  const res = await fetch(`${API}/me/liked`, {
    headers: { Authorization: `Bearer ${auth.access_token}` },
  });
  if (res.status === 401) { /* /auth/refresh して再試行 */ }
  return (await res.json()).results;
}
```
