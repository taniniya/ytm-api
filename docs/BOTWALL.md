# YouTube bot壁対策 (2026-12-14 時点の実測)

自宅IPでも音楽トラック抽出が `Sign in to confirm you're not a bot`
(LOGIN_REQUIRED) で全滅することがある。実測で効いた/効かなかったもの:

## 効かなかったもの
- bgutil POトークン単体: GVS用であり、サインイン要求自体は消えない
- 全player_client (ios/android/tv/web/mweb/android_vr/visionos等) 無認証
- OAuthトークンをWEB contextに付ける: HTTP 400 invalid argument
  (デバイスフローのトークンはTVクライアント紐付け)

## 効いたもの (抽出成功まで)
1. `yt-dlp-youtube-oauth2` プラグインでデバイス承認
   - ただしプラグイン1.0.10は旧エンドポイント
     `youtube.com/o/oauth2` (JSON) を使いポーリングで400になる。
     標準の `oauth2.googleapis.com/device/code` / `/token`
     (form形式、428 authorization_pending) への差し替えが必要
   - Authorizationは `/youtubei/v1/player` のみに付ける
     (webpage/nextに付けると400)
2. yt-dlpの signatureTimestamp を8桁化 (`sts*1000`)
   - 5桁だと認証付きTVHTML5 playerが UNPLAYABLE「再読み込み」
   - 8桁で OK + フォーマット取得成功
   - `tools/patch_botwall.py` で適用
3. `yt-dlp-ejs` + Node.js (`--js-runtimes node:...`) で署名/nチャレンジ解決
4. クライアントは `tv_samsung` が安定

## 残る問題
抽出URL自体が googlevideo で 403 になる場合がある (GVS側)。
本実装は取得URLを実fetch検証し、403なら次の候補へ進む。
IPフラグが解ければ無認証候補で自動復旧する。

## 設定
- `YTM_YTDLP_OAUTH_CACHE_DIR`: トークンキャッシュのあるyt-dlp cache-dir
- `YTM_NODE_BIN`: Node.jsバイナリのパス
- bgutilは docker-compose の `bgutil` プロファイルで任意起動
  (`docker compose --profile bgutil up -d`)
