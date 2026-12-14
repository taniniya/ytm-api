# ytm-api

YouTube Music を JSON API 化する、Linux サーバーで動くセルフホスト用サーバーです。
検索・曲情報・関連曲・同期歌詞・音声ストリーム（シーク対応）が
ログインなしで使えて、任意で自分のアカウントにログインすると
いいね・プレイリストも使えます。同梱の Web プレイヤー付き。

📖 **API の叩き方・仕様は [docs/API.md](docs/API.md) を見てください**
（全エンドポイント、curl 例、レスポンス例、ログイン手順、JS クライアント例）。

English: [README_EN.md](README_EN.md)

## 機能

- `GET /search` 曲検索
- `GET /track` 曲メタデータ
- `GET /related` 関連曲（ラジオ）
- `GET /lyrics` 同期歌詞（LRCLIB）＋プレーン歌詞
- `GET /stream` 音声ストリーム（yt-dlp 抽出＋プロキシ、Range 対応）
- ログイン（任意）: いいね一覧 / プレイリスト / いいね・解除
- `GET /player` 同梱 Web プレイヤー（Record Wall）
- ストリーム中継（任意）: VPS 等で抽出がブロックされる場合に
  自宅 IP の別インスタンスへ中継

## クイックスタート（Docker）

```bash
git clone https://github.com/taniniya/ytm-api.git
cd ytm-api
docker compose up -d --build
curl http://localhost:8000/health
# ブラウザで http://localhost:8000/player
```

## クイックスタート（素の Linux）

Python 3.11 以上が必要です。

```bash
git clone https://github.com/taniniya/ytm-api.git
cd ytm-api
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.main
# http://localhost:8000/health
```

systemd で常駐させる場合は [systemd/ytm-api.service](systemd/ytm-api.service)
を環境に合わせて編集して使ってください。

## 設定（環境変数）

[.env.example](.env.example) 参照。全部任意です。

| 変数 | 既定 | 説明 |
|---|---|---|
| `HOST` / `PORT` | `0.0.0.0` / `8000` | 待ち受け |
| `YTM_LANGUAGE` / `YTM_LOCATION` | `ja` / `JP` | 検索結果の言語・地域 |
| `CORS_ORIGINS` | `*` | 許可オリジン（カンマ区切り） |
| `YTM_CLIENT_SECRET_JSON` | - | ログイン用 OAuth クライアント JSON のパス |
| `YTM_ACCOUNTS_FILE` / `YTM_ACCOUNTS_KEY_FILE` | `./accounts.json` / `./accounts.key` | ID・パスワードログインの保存先（0600） |
| `HOME_STREAM_BASE` / `HOME_STREAM_TOKEN` | - | ストリーム中継先とそのトークン |
| `RELAY_TOKEN` | - | 中継を受ける側で必須にするトークン |

## ログイン設定（任意）

いいね・プレイリストを使う場合だけ必要です。自分の Google
OAuth クライアントを用意します（無料）。

1. [Google Cloud Console](https://console.cloud.google.com/) で
   プロジェクトを作成し、**YouTube Data API v3** を有効化
2. OAuth 同意画面を設定（外部 / テストモードで OK。
   自分のアカウントをテストユーザーに追加）
3. 認証情報 → OAuth クライアント ID を作成。
   アプリケーションの種類は **「テレビと入力制限付きデバイス」**
4. JSON をダウンロードしてサーバーに置き、
   `YTM_CLIENT_SECRET_JSON=/path/to/client_secret.json` を設定
   （リポジトリ直下に `client_secret.json` として置いても読まれます）
5. プレイヤーの「ログイン」ボタン、または
   [docs/API.md](docs/API.md) の手順でデバイスコード承認

トークンはクライアント側（プレイヤーの localStorage）にだけ
保存され、サーバーには保存・記録されません。

### ID・パスワードログイン（任意）

Google にサインインできない環境（学校等）向けに、サーバー登録型の
ID・パスワードログインもあります。Google ログイン済みのプレイヤーで
ID とパスワードを決めて「サーバーに登録」すると、以後 ID・パスワード
だけで同じアカウントのいいね・プレイリストが使えます。refresh token は
暗号化して `accounts.json`（0600、キーは `accounts.key`）に保存され、
パスワードはハッシュのみ保存されます。**パスワードを送るため HTTPS
での公開が必須**です。詳細は [docs/API.md](docs/API.md) 参照。

## ストリーム中継（任意）

VPS やクラウドの IP では、YouTube が yt-dlp の抽出を
bot 判定でブロックすることがあります（`/stream` が 502、
`/debug/extract` で確認できます）。その場合は:

1. 自宅の Linux マシン（住宅 IP）でもう1つ ytm-api を起動し、
   `RELAY_TOKEN=<長いランダム文字列>` を設定
   （`/stream` と `/auth/*` に `X-Stream-Token` が必須になります）
2. 公開側のサーバーに `HOME_STREAM_BASE=https://<自宅側のURL>` と
   `HOME_STREAM_TOKEN=<同じ文字列>` を設定
3. `/stream` と `/auth/*` は自宅側へ中継され、失敗時は
   ローカル抽出にフォールバックします

自宅側を外部から到達可能にする方法（Tailscale Funnel、
Cloudflare Tunnel、ポート開放等）は各自の環境に合わせてください。
`RELAY_TOKEN` は必ず設定してください。

## bot壁対策

自宅IPでも音楽トラック抽出が bot 判定 (LOGIN_REQUIRED) で
全滅することがあります。OAuth2デバイス承認 + tv_samsung +
signatureTimestamp 8桁化 + yt-dlp-ejs の組み合わせと実測結果を
[docs/BOTWALL.md](docs/BOTWALL.md) にまとめました。
`YTM_YTDLP_OAUTH_CACHE_DIR` / `YTM_NODE_BIN` で有効化できます。

## 注意

- これは非公式ツールです。YouTube / YouTube Music の利用規約の
  範囲で、自己責任で使ってください。個人利用を想定しています
- 音声 URL はサーバーがプロキシします。公開サーバーとして
  誰でも叩ける状態にすると帯域を消費されるので、
  公開範囲は自分で管理してください
- yt-dlp / ytmusicapi の仕様変更で動かなくなることがあります。
  その場合は `pip install -U yt-dlp ytmusicapi` を試してください
- 無保証です（MIT License）

## ライセンス

[MIT](LICENSE)
