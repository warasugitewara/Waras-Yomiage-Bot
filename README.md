# 🎙️ Wara's Yomiage Bot

<p>
  <img alt="version" src="https://img.shields.io/badge/version-1.0.0-blue">
  <img alt="python" src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white">
  <img alt="discord.py" src="https://img.shields.io/badge/discord.py-2.7.1%2B-5865F2?logo=discord&logoColor=white">
  <img alt="voicevox" src="https://img.shields.io/badge/VOICEVOX-ENGINE-orange">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-green">
</p>

VOICEVOX を使った **ローカル完結型** の Discord 読み上げ (TTS) Bot です。

外部 TTS サービスに依存せず、VOICEVOX ENGINE を自前でホストすることで無駄な遅延を削減し、高いパフォーマンスと安定性を実現します。

> **コンセプト:** シンプル・高速・直感的・エコ

---

## ✨ 特徴

| | |
|---|---|
| 🚀 **低遅延** | ローカル VOICEVOX ENGINE と直結し、外部 API 待ちが発生しない |
| 🎭 **ユーザーごとのボイス設定** | メンバー全員が自分専用のスピーカー・スタイルを選択可能 |
| 📖 **サーバー独自の読み替え辞書** | 単語→読みの変換をサーバーごとに管理・インポート/エクスポート対応 |
| 🧹 **賢いメッセージ前処理** | URL・メンション・絵文字の整形、縦横スパム圧縮を自動処理 |
| 🔔 **Webhook 通知 / Uptime Kuma 連携** | 起動・エラーを Discord へ通知、死活監視にも対応 |
| ⚙️ **prefix / スラッシュコマンド両対応** | `!command` と `/command` のどちらでも操作可能 |

---

## 📋 目次

- [必要なもの](#requirements)
- [クイックスタート](#quickstart)
- [Proxmox LXC 環境構築（完全手順）](#proxmox-setup)
- [コマンド一覧](#commands)
- [VC 参加時の動作](#vc-behavior)
- [Webhook 通知（オプション）](#webhook)
- [Uptime Kuma 監視（オプション）](#uptime-kuma)
- [メッセージの前処理](#preprocessing)
- [systemd 設定（自動起動）](#systemd-config)
- [クレジット・利用規約](#credits)
- [データの取り扱い](#data-handling)
- [ライセンス](#license)

> 💡 GitHub公式アプリなど一部のビューアでは、上記のページ内リンクが正しく動作しない場合があります。その場合はブラウザ（Safari/Chromeなど）で開いてご覧ください。

---

<a id="requirements"></a>

## 必要なもの

| ツール | バージョン |
|---|---|
| Python | 3.11 以上 |
| [uv](https://docs.astral.sh/uv/)（推奨） | 最新版。pip でもセットアップ可能 |
| FFmpeg | 最新安定版 |
| VOICEVOX ENGINE | 最新版 |

---

<a id="quickstart"></a>

## クイックスタート

VOICEVOX ENGINE が既に手元で動く環境（ローカル PC など）向けの最短手順です。本番運用や Proxmox 上での構築は [Proxmox LXC 環境構築](#proxmox-setup) を参照してください。

### 1. VOICEVOX ENGINE を起動

[Releases](https://github.com/VOICEVOX/voicevox_engine/releases) から環境に合ったパッケージ（CPU のみの場合は `linux-cpu.zip` など）をダウンロードして展開します。

```bash
./run --host 127.0.0.1 --port 50021
```

### 2. Bot をセットアップ

```bash
git clone https://github.com/warasugitewara/Waras-Yomiage-Bot.git
cd Waras-Yomiage-Bot
uv sync --locked --no-dev   # .venv を作り、uv.lock どおりのバージョンを入れる
cp .env.example .env
# .env を編集して DISCORD_TOKEN を設定
```

> 💡 uv を使わない場合は `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` でも同じバージョンが入ります。`requirements.txt` は `uv.lock` から生成しているため、直接編集しないでください（依存を変えるときは `pyproject.toml` を編集して `uv lock` → `uv export --no-dev --no-hashes --no-emit-project -o requirements.txt`）。

### 3. Bot を起動

```bash
uv run --no-dev bot.py   # または .venv/bin/python bot.py
```

---

<a id="proxmox-setup"></a>

## 🖥️ Proxmox LXC 環境構築（完全手順）

<details>
<summary>クリックして展開（Proxmox 上に本番環境を構築する場合の完全手順）</summary>

### コンテナ作成（Proxmox Web UI）

#### 推奨リソース

| 項目 | 推奨値 | 最小値 | 備考 |
|---|---|---|---|
| CPU | 4 vCPU | 1 vCPU | VOICEVOX 合成は CPU 負荷が高め。1コアだと合成に時間がかかる場合がある |
| RAM | 2048 MB | 1024 MB | ENGINE 起動時ピーク ~800MB + Python Bot ~150MB + OS |
| Swap | 512 MB | 0 MB | モデル読み込み時のバッファとして推奨 |
| Disk | 10 GB | 6 GB | OS ~3GB・ENGINE ~2GB・ログ/余裕分 |
| ネットワーク | bridge (vmbr0) | — | Discord への外部通信が必須 |
| 回線速度（上り） | 1 Mbps (0.125 MB/s) 以上 | 0.5 Mbps | Discord 音声は Opus 64kbps ≈ 0.008 MB/s。余裕を持って 1 Mbps 推奨 |
| 回線速度（下り） | 1 Mbps (0.125 MB/s) 以上 | 0.5 Mbps | API・WebSocket 通信のみ。帯域はほぼ消費しない |

#### 手順

1. Proxmox Web UI → **ノード** → **local（またはストレージ）** → **CT Templates**
   「Templates」ボタン → `debian-13-standard` を検索して **Download**
2. **Create CT** をクリックし、以下を設定：

   | タブ | 設定項目 | 値 |
   |---|---|---|
   | General | Hostname | `yomiage-bot`（任意） |
   | General | Password | root パスワード |
   | General | Unprivileged container | ✅ ON |
   | Template | Template | `debian-13-standard_*.tar.zst` |
   | Disks | Disk size | `10` GB |
   | CPU | Cores | `4`（最小 `1`） |
   | Memory | Memory | `2048` MB |
   | Memory | Swap | `512` MB |
   | Network | IPv4 | DHCP または固定IP |
   | DNS | DNS | デフォルトのまま |

3. **Finish** → コンテナを選択して **Start**

### コンテナ内セットアップ

Proxmox の **Console** タブ、または SSH (`ssh root@<コンテナIP>`) で接続して作業します。

#### 1. システム更新 & 必須ツール導入

```bash
apt update && apt upgrade -y
apt install -y curl wget git p7zip-full ffmpeg python3 python3-pip python3-venv nano
```

#### 2. Python バージョン確認

```bash
python3 --version
# Python 3.11.x 以上であることを確認
```

#### 3. VOICEVOX ENGINE のインストール

CPU 版（GPU なし）のヘッドレスエンジンを使います。
最新版は **7z 分割形式**（`.7z.001`, `.7z.002`, ...）で配布されているため、`p7zip-full` で展開します。
* ※ 私はGPU演算のVMを別途用意しました。

```bash
mkdir -p /opt/voicevox_dl && cd /opt/voicevox_dl

# バージョンを変数にセット（必要に応じて書き換えてください）
# 最新版は https://github.com/VOICEVOX/voicevox_engine/releases で確認
VVOX_VER="0.25.1"
BASE_URL="https://github.com/VOICEVOX/voicevox_engine/releases/download/${VVOX_VER}/voicevox_engine-linux-cpu-x64-${VVOX_VER}"

# 分割ファイルをすべてダウンロード（存在するパートを順に取得、404 で終了）
n=1
while true; do
  part=$(printf "%03d" $n)
  echo "Downloading part ${part} ..."
  curl -f -L -o "voicevox_engine.7z.${part}" "${BASE_URL}.7z.${part}" || break
  n=$((n + 1))
done

# 分割 7z を展開（/opt/voicevox_engine に展開される）
7za x voicevox_engine.7z.001 -o/opt

# 展開先ディレクトリ名をバージョンに関係なく統一
mv /opt/voicevox_engine-linux-cpu-x64-* /opt/voicevox_engine 2>/dev/null || true
chmod +x /opt/voicevox_engine/linux-cpu-x64/run

# ダウンロード用ディレクトリを削除
cd /opt && rm -rf /opt/voicevox_dl

# 動作テスト（起動後 Ctrl+C で停止）
cd /opt/voicevox_engine/linux-cpu-x64
./run --host 127.0.0.1 --port 50021
# → "Application startup complete." が出れば OK
```

> ℹ️ バージョンアップ時は `VVOX_VER` の値を書き換えて同じ手順を実行してください。
> リリース一覧: [GitHub Releases](https://github.com/VOICEVOX/voicevox_engine/releases)

#### 4. Bot のセットアップ

```bash
cd /opt
git clone https://github.com/warasugitewara/Waras-Yomiage-Bot.git
cd Waras-Yomiage-Bot

# 仮想環境を作成して依存パッケージをインストール
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 設定ファイルを作成
cp .env.example .env
nano .env

# 専用ユーザーを作成し、書き込みが必要な data/ と .env だけを渡す（root で実行しない）
useradd --system --create-home --home-dir /var/lib/yomiage --shell /usr/sbin/nologin yomiage
mkdir -p data
chown -R yomiage:yomiage data
chown yomiage:yomiage .env && chmod 600 .env
```

#### 5. `.env` の設定

```env
DISCORD_TOKEN=your_token_here        # Discord Bot Token（必須）
VOICEVOX_URL=http://localhost:50021  # VOICEVOX ENGINE の URL
PREFIX=!y                            # コマンドプレフィックス
DEFAULT_SPEAKER=3                    # スピーカーID（3 = ずんだもん ノーマル）
DEFAULT_SPEED=1.0                    # 読み上げ速度（0.5〜2.0）
MAX_TEXT_LENGTH=100                  # 最大読み上げ文字数
# GUILD_ID=123456789012345678        # スラッシュコマンドをギルド限定で即時同期（任意）
# ERROR_WEBHOOK_URL=https://discord.com/api/webhooks/...  # Webhook 通知（任意）
# OWNER_IDS=123456789012345678       # オーナーユーザーID（カンマ区切りで複数可）（任意）
# BOT_STATUS=online                  # ステータス: online / idle / dnd / invisible（任意）
# HEALTH_ENABLED=true                # /health コマンドを有効化（デフォルト: 無効）
# UPTIME_KUMA_PUSH_URL=https://your-uptime-kuma/api/push/TOKEN?status=up&msg=OK&ping=  # Uptime Kuma 死活監視（任意）
# CUSTOM_URL_LABELS=example.com=例のURL  # 独自ドメインの URL の読み上げ方（カンマ区切りで複数可）（任意）
# ALLOWED_SPEAKERS=3,46,89            # 使用を許可するスピーカーID（カンマ区切り。未設定なら全員）（任意）
# VOICEVOX_FALLBACK_URL=http://localhost:50022  # 予備の VOICEVOX ENGINE（CPU 版など）の URL（任意）
# PRELOAD_SPEAKERS=false              # VC に入った人の声を先読みしない（デフォルト: 先読みする）（任意）
```

> ℹ️ 設定値は起動時にまとめて検証します。

> ℹ️ **合成に失敗したとき:** 読み上げは「`VOICEVOX_URL` で指定の声 → `VOICEVOX_FALLBACK_URL` で指定の声 → `VOICEVOX_URL` で `DEFAULT_SPEAKER` の声」の順に試します。GPU の VRAM 不足などで ENGINE が 5xx を返した声は、10 分間 `VOICEVOX_FALLBACK_URL` へ直接送ります。`VOICEVOX_FALLBACK_URL` が未設定なら 2 番目を飛ばします。ENGINE の 5xx は再試行しません（接続エラーとタイムアウトは従来どおり再試行します）。

> ℹ️ **読み上げを速くする仕組み:** 一度読んだ文は声・速度ごとに覚えておき、次からは合成せずに再生します（最大1000件・64MB。覚えた音声は裏で Opus に圧縮するので、音は同じまま多く覚えられます）。VOICEVOX は声ごとに最初の合成でモデルを読み込むため、Bot が VC に入ったときと人が VC に入ったときに、その人の声を先に読み込ませます（CPU 版 ENGINE の実測で最初の1件が約 0.8 秒速くなります）。GPU のメモリが足りない場合は `PRELOAD_SPEAKERS=false` で止められます。Linux・macOS では、標準より速いイベントループの uvloop を使います（Windows は uvloop が無いので標準のまま）。

> ℹ️ 範囲外の値（例: `DEFAULT_SPEED=3`）や形式の誤り（例: `OWNER_IDS` に数字以外）があると、原因の変数名を表示して起動を中止します。

<details>
<summary>主要なスピーカーID例（クリックで展開）</summary>

| キャラクター | スタイル: ID |
|---|---|
| ずんだもん | ノーマル: `3` / あまあま: `1` / ツンツン: `7` / セクシー: `5` / ささやき: `22` / ヒソヒソ: `38` / ヘロヘロ: `75` / なみだめ: `76` |
| 四国めたん | ノーマル: `2` / あまあま: `0` / ツンツン: `6` / セクシー: `4` / ささやき: `36` / ヒソヒソ: `37` |
| 春日部つむぎ | ノーマル: `8` |
| 雨晴はう | ノーマル: `10` |
| 波音リツ | ノーマル: `9` / クイーン: `65` |
| 玄野武宏 | ノーマル: `11` / 喜び: `39` / ツンギレ: `40` / 悲しみ: `41` |
| 白上虎太郎 | ふつう: `12` / わーい: `32` / びくびく: `33` / おこ: `34` / びえーん: `35` |
| 青山龍星 | ノーマル: `13` / 熱血: `81` / 不機嫌: `82` / 喜び: `83` / しっとり: `84` / かなしみ: `85` / 囁き: `86` |
| 冥鳴ひまり | ノーマル: `14` |
| 九州そら | ノーマル: `16` / あまあま: `15` / ツンツン: `18` / セクシー: `17` / ささやき: `19` |
| もち子さん | ノーマル: `20` / セクシー／あん子: `66` / 泣き: `77` / 怒り: `78` / 喜び: `79` / のんびり: `80` |
| 剣崎雌雄 | ノーマル: `21` |
| WhiteCUL | ノーマル: `23` / たのしい: `24` / かなしい: `25` / びえーん: `26` |
| 後鬼 | 人間ver.: `27` / ぬいぐるみver.: `28` / 人間（怒り）ver.: `87` / 鬼ver.: `88` |
| No.7 | ノーマル: `29` / アナウンス: `30` / 読み聞かせ: `31` |
| ちび式じい | ノーマル: `42` |
| 櫻歌ミコ | ノーマル: `43` / 第二形態: `44` / ロリ: `45` |
| 小夜/SAYO | ノーマル: `46` |
| ナースロボ＿タイプＴ | ノーマル: `47` / 楽々: `48` / 恐怖: `49` / 内緒話: `50` |
| †聖騎士 紅桜† | ノーマル: `51` |
| 雀松朱司 | ノーマル: `52` |
| 麒ヶ島宗麟 | ノーマル: `53` |
| 春歌ナナ | ノーマル: `54` |
| 猫使アル | ノーマル: `55` / おちつき: `56` / うきうき: `57` / つよつよ: `110` / へろへろ: `111` |
| 猫使ビィ | ノーマル: `58` / おちつき: `59` / 人見知り: `60` / つよつよ: `112` |
| 中国うさぎ | ノーマル: `61` / おどろき: `62` / こわがり: `63` / へろへろ: `64` |
| 栗田まろん | ノーマル: `67` |
| あいえるたん | ノーマル: `68` |
| 満別花丸 | ノーマル: `69` / 元気: `70` / ささやき: `71` / ぶりっ子: `72` / ボーイ: `73` |
| 琴詠ニア | ノーマル: `74` |
| Voidoll | ノーマル: `89` |
| ぞん子 | ノーマル: `90` / 低血圧: `91` / 覚醒: `92` / 実況風: `93` |
| 中部つるぎ | ノーマル: `94` / 怒り: `95` / ヒソヒソ: `96` / おどおど: `97` / 絶望と敗北: `98` |
| 離途 | ノーマル: `99` / シリアス: `101` |
| 黒沢冴白 | ノーマル: `100` |
| ユーレイちゃん | ノーマル: `102` / 甘々: `103` / 哀しみ: `104` / ささやき: `105` / ツクモちゃん: `106` |
| 東北ずん子 | ノーマル: `107` |
| 東北きりたん | ノーマル: `108` |
| 東北イタコ | ノーマル: `109` |
| あんこもん | ノーマル: `113` / つよつよ: `114` / よわよわ: `115` / けだるげ: `116` / ささやき: `117` |
| 夜語トバリ | ノーマル: `118` / 明るい: `119` / 哀しみ: `120` / 呆れ: `121` |
| 暁記ミタマ | ノーマル: `122` / 怒り: `123` / 哀しみ: `124` / ささやき: `125` |
| 里石ユカ | つぼみ: `126` |

> 💡 全スピーカー・スタイル一覧は `/myvoice list`、またはコンテナ内で `curl http://localhost:50021/speakers` で確認できます（ENGINE は `127.0.0.1` で待ち受けるため外部からは見えません）。

</details>

#### 6. systemd サービスの登録

```bash
# VOICEVOX ENGINE サービス
cat > /etc/systemd/system/voicevox.service << 'EOF'
[Unit]
Description=VOICEVOX ENGINE
After=network.target

[Service]
Type=simple
User=yomiage
Group=yomiage
WorkingDirectory=/opt/voicevox_engine/linux-cpu-x64
ExecStart=/opt/voicevox_engine/linux-cpu-x64/run --host 127.0.0.1 --port 50021
Restart=on-failure
RestartSec=5
# ENGINE はユーザー辞書などをホーム（/var/lib/yomiage）に書き込むため ProtectSystem=full にとどめる
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full

[Install]
WantedBy=multi-user.target
EOF

# Yomiage Bot サービス
cat > /etc/systemd/system/yomiage-bot.service << 'EOF'
[Unit]
Description=Waras Yomiage Bot
After=voicevox.service
Requires=voicevox.service

[Service]
Type=simple
User=yomiage
Group=yomiage
WorkingDirectory=/opt/Waras-Yomiage-Bot
ExecStart=/opt/Waras-Yomiage-Bot/.venv/bin/python bot.py
Restart=on-failure
RestartSec=10
# 書き込みは data/ のみ許可する
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/opt/Waras-Yomiage-Bot/data

[Install]
WantedBy=multi-user.target
EOF

# 有効化して起動
systemctl daemon-reload
systemctl enable --now voicevox
systemctl enable --now yomiage-bot
```

#### 7. 動作確認

```bash
# サービス状態の確認
systemctl status voicevox
systemctl status yomiage-bot

# リアルタイムログ
journalctl -u yomiage-bot -f

# VOICEVOX ENGINE が応答するか確認
curl http://localhost:50021/version
```

</details>

---

<a id="commands"></a>

## コマンド一覧

prefix（デフォルト `!`）と スラッシュコマンド（`/`）の両方に対応しています。

### 基本

| コマンド | 説明 |
|---|---|
| `!join` / `/join` | 実行者のVCに参加し、現在のテキストchを読み上げ対象に自動追加。接続時に「接続しました」と読み上げ |
| `!leave` / `/leave` | VCから退出し、全設定をリセット（エイリアス: `!quit`, `!stop`, `!bye`, `!exit`） |
| `!skip` / `/skip` | 現在再生中の読み上げをスキップ |

### ユーティリティ

| コマンド | 説明 |
|---|---|
| `!help` / `/help` | コマンド一覧を表示。`/help join` のように引数でコマンド詳細も表示 |
| `!about` / `/about` | ボット情報（バージョン・エンジン設定・音声クレジット・リポジトリ）を表示（エイリアス: `!status`） |
| `!ping` / `/ping` | WebSocket 遅延と応答時間を表示 |
| `!health` / `/health` | バージョン・Ping・サーバー数・メモリ・CPU・ネットワーク等を実行者のみに表示（`HEALTH_ENABLED=true` かつ `OWNER_IDS` のユーザーのみ使用可） |

### 音声設定（ユーザー個別）

| コマンド | 説明 |
|---|---|
| `!myvoice set <ID>` / `/myvoice set <ID>` | 自分の読み上げボイスをIDで設定 |
| `!myvoice list` / `/myvoice list` | 利用可能なスピーカー一覧をIDつきで表示 |
| `!myvoice info` / `/myvoice info` | 現在の自分のボイス設定を確認 |
| `!myvoice reset` / `/myvoice reset` | デフォルト（ずんだもん ノーマル）に戻す |
| `!voice <ID>` / `/voice <ID>` | `!myvoice set` の短縮形 |
| `!ignore me` / `/ignore me` | 自分のメッセージをこのサーバーで読み上げ対象外にする（もう一度実行で解除） |

> 💡 ボイス設定はユーザーごとに独立しています。未設定のユーザーは **ずんだもん ノーマル（ID: 3）** が使われます。

### 管理者向け

| コマンド | 権限 | 説明 |
|---|---|---|
| `!speed <値>` / `/speed <値>` | サーバー管理 | サーバー全体の読み上げ速度を変更（0.5〜2.0） |
| `!dict import` / `/dict import` | サーバー管理 | 辞書のインポート（詳細は「読み替え辞書」を参照） |
| `!reload_speakers` / `/reload_speakers` | サーバー管理 | VOICEVOXのスピーカー情報キャッシュを再取得（ENGINE更新後などに使用） |
| `!autojoin add <VC> [#ch]` / `/autojoin add <vc> [text]` | サーバー管理 | VC に人が入ったら自動参加して指定チャンネルを読み上げる（省略時は VC 内チャット）。実行者が閲覧できるチャンネルのみ指定可能 |
| `!autojoin remove <VC>` / `/autojoin remove <vc>` | サーバー管理 | 自動参加の登録を解除 |
| `!autojoin list` / `/autojoin list` | サーバー管理 | 自動参加 VC と読み上げ先を一覧表示 |
| `!ignore add <@user>` / `/ignore add <user>` | サーバー管理 | ユーザーのメッセージを読み上げ対象外にする（入退室アナウンスは対象外にならない） |
| `!ignore remove <@user>` / `/ignore remove <user>` | サーバー管理 | 読み上げ除外を解除 |
| `!ignore list` / `/ignore list` | サーバー管理 | 読み上げ除外ユーザーを一覧表示（実行者のみに表示） |
| `!readname <true\|false>` / `/readname <enabled>` | サーバー管理 | 「〇〇さん、本文」のように発言者名を付けて読み上げる（標準は OFF・同じ人の連続投稿では省略） |

> 💡 権限が足りない場合は、実行した本人にだけ案内メッセージが表示されます。
> `/speed`・`/autojoin`・`/readname`・`/reload_speakers` は、サーバー管理権限のないメンバーのスラッシュコマンド一覧には表示されません。サーバー設定 →「連携サービス」→ この Bot から表示する人をさらに絞り込めますが、実行には常にサーバー管理権限が必要です。`/dict import` と `/ignore add・remove・list` は、同じグループに誰でも使えるコマンドがあるため一覧に表示されますが、実行時に権限を確認します。

### オーナー向け

オーナーは `.env` の `OWNER_IDS` で登録したユーザーのみ使用できます。未設定の場合は使用不可です。

| コマンド | 説明 |
|---|---|
| `!owner export_users` / `/owner export_users` | 全ユーザーのボイス設定をJSONファイルとしてエクスポート |
| `!owner import_users` / `/owner import_users` | JSONファイルを添付してユーザーのボイス設定をインポート（デフォルト: マージ） |
| `!owner import_users true` / `/owner import_users replace:True` | 既存設定を全置換してインポート |

<details>
<summary>ユーザー設定 JSON フォーマット</summary>

```json
{
  "version": 1,
  "data": [
    { "user_id": "123456789012345678", "speaker_id": 46 },
    { "user_id": "987654321098765432", "speaker_id": 3  }
  ]
}
```

- `user_id`: Discord ユーザーID（数字文字列）
- `speaker_id`: VOICEVOX スピーカーID（整数）
- インポート時に不正なエントリ（user_id が数字以外、speaker_id が整数以外）は自動スキップされます

</details>

### チャンネル管理

| コマンド | 説明 |
|---|---|
| `!listen add [#ch]` / `/listen add [ch]` | 読み上げチャンネルを追加（省略時は現在のch）。実行者と VC 内の全員が閲覧できるチャンネルのみ追加可能（非公開スレッドは不可） |
| `!listen remove [#ch]` / `/listen remove [ch]` | 読み上げチャンネルから削除 |
| `!listen list` / `/listen list` | 登録済みチャンネルを一覧表示 |

### 読み替え辞書

辞書はサーバーごとに独立しています。

| コマンド | 説明 |
|---|---|
| `!dict add <単語> <読み>` / `/dict add` | 読み替えを追加（例: `!dict add w わら`） |
| `!dict remove <単語>` / `/dict remove` | 読み替えを削除 |
| `!dict list` / `/dict list` | 辞書の一覧を表示 |
| `!dict export` / `/dict export` | 辞書をJSONファイルとしてダウンロード |
| `!dict import` / `/dict import` | JSONファイルを添付して辞書をインポート（デフォルト: 既存にマージ・サーバー管理権限が必要） |
| `!dict import true` / `/dict import replace:True` | 既存辞書を全置換してインポート |

<details>
<summary>辞書 JSON フォーマット</summary>

エクスポートされるファイル形式：

```json
{
  "version": 1,
  "data": [
    { "word": "fk",    "reading": "ふぁっきゅー" },
    { "word": "Copilot",    "reading": "こぱいろっと" },
    { "word": "github","reading": "ぎっとはぶ"   }
  ]
}
```

インポート時は以下の3形式に対応しています：

| フォーマット | 条件 |
|---|---|
| **本Bot形式** | `data` 配列の要素が `word` / `reading` キーを持つ |
| **kuroneko TTS Bot 形式** | `data` 配列の要素が `before` / `after` キーを持つ |
| **シンプル形式** | `{"単語": "読み", ...}` のフラットなオブジェクト |

> 💡 kuroneko TTS Bot の辞書エクスポートファイルをそのままインポートできます。

</details>

---

<a id="vc-behavior"></a>

## VC 参加時の動作

- `/join` 実行時にボットは自動的に **スピーカーミュート（デフ）状態** で参加します
  Discord UI でヘッドホンに × アイコンが表示され、ボットがマイク入力を一切受け取らないことがわかります
- TTS の音声送信（読み上げ再生）はデフ状態でも問題なく動作します
- VCに人間が **誰もいなくなってから5秒後** に自動退出します（Bot はカウント外）
- `/autojoin add` で登録した VC に、Bot が未接続の状態で人が入ると自動参加し、登録したテキストチャンネル（省略時は VC 内チャット）を読み上げ対象に追加します
  Bot が別の VC に接続中の場合は自動参加しません

---

<a id="webhook"></a>

## Webhook 通知（オプション）

`.env` に `ERROR_WEBHOOK_URL` を設定すると、以下のイベントを Discord Webhook 経由で受け取れます。

| レベル | 通知タイミング |
|---|---|
| 🟢 **info** | Bot 起動完了（ログイン成功） |
| 🟡 **warning** | VOICEVOX 合成エラー・再生エラー・自動退出エラー・スラッシュコマンド同期エラー |
| 🔴 **error** | 起動失敗・Cog 読み込み失敗・コマンドエラー・イベントハンドラ内例外 |

同一通知は **30 秒以内に 1 回のみ送信**（スパム防止）。
`ERROR_WEBHOOK_URL` が未設定の場合は通知機能ごと無効になります。

### Webhook URL の取得方法

1. Discord サーバーの **チャンネル設定** → **連携サービス** → **ウェブフック**
2. **新しいウェブフック** を作成し、URL をコピー
3. `.env` に貼り付け：
   ```env
   ERROR_WEBHOOK_URL=https://discord.com/api/webhooks/xxxx/yyyy
   ```

---

<a id="uptime-kuma"></a>

## Uptime Kuma 監視（オプション）

`.env` に `UPTIME_KUMA_PUSH_URL` を設定すると、Bot が **60秒ごと** に Uptime Kuma の Push URL へリクエストを送信し、死活監視できます。

```env
UPTIME_KUMA_PUSH_URL=https://your-uptime-kuma/api/push/TOKEN?status=up&msg=OK&ping=
```

### 設定手順

1. Uptime Kuma で **新しいモニター** を作成
2. モニタータイプ: **Push** を選択
3. 生成された Push URL（`?status=up&msg=OK&ping=` 付き）をコピー
4. `.env` の `UPTIME_KUMA_PUSH_URL` に貼り付け
5. ハートビート間隔（Uptime Kuma 側）を **90秒以上** に設定（Bot は60秒ごとに送信）

起動時にログへ `[KUMA] ハートビート開始` と出力されれば正常に動作しています。

---

<a id="preprocessing"></a>

## メッセージの前処理

読み上げ前に以下の処理が自動で行われます：

| 処理 | 内容 |
|---|---|
| URL 分類 | URL → サービス名に置換（例: `GitHubリンク`、`YouTubeリンク`、`URLリンク`）。`.env` の `CUSTOM_URL_LABELS` で独自ドメインのラベルを追加可能（例: `example.com=例のURL,foo.org=フーのURL`。サブドメインも対象） |
| Discord の書式 | 見出し `#`・小さい文字 `-#`・引用 `>`・箇条書き `-`・強調 `**` `__` `~~` `*` `_` の記号を外して中身を読む。タイムスタンプ `<t:…>` は「日時」、コマンドのメンション `</join:…>` は `join`、埋め込みリンク `[文字](URL)` は文字だけ読む |
| メンション除去 | `@user`・`#channel`・ロールメンションを除去 |
| カスタム絵文字 | `<:smile:123>` → `smile` に変換 |
| 絵文字の連打 | 同じ絵文字が続いたら1回だけ読み、1メッセージで読む絵文字は **3つまで**（`<:smile:1>` ×10 → `smile`） |
| 読み替え辞書 | サーバーごとの辞書を適用（ASCII 単語は単語境界マッチ） |
| 縦方向スパム圧縮 | 同じ行が改行で **3行以上連続** する場合に最大3行に圧縮 |
| 改行正規化 | 改行（`\n`）を **半角スペース1つ** として扱う（遅延防止） |
| 記号の連打 | 記号（`?` `！` `・` `…` など）が続いたら種類が混ざっていても **最初の1つ** だけ残す（`え??????` → `え?`、`すごい!?!?` → `すごい!`）。括弧は残す。辞書に登録した記号（例: `?`→`はてな`）は辞書の読みで読む |
| 記号だけのメッセージ | `?????` や `・・・` のように読める文字がないメッセージは **読み上げない** |
| 横方向スパム圧縮 | 同一文字が **5文字以上連続** する場合に3文字に圧縮（`wwwww` → `www`）。数字は桁が変わるので縮めない（`100000円` はそのまま）。同じ2〜4文字の並びが5回以上続く場合と、空白で区切った同じ語が4回以上続く場合も3回に（`abababab` → `ababab`、`w w w w` → `w w w`） |
| 長文カット | `MAX_TEXT_LENGTH` 超の文章を「以下省略」でカット |

> 💡 縦横どちらのスパムにも対応しています。例えば `w` を20行貼っても「w w w」として読み上げます。

---

<a id="systemd-config"></a>

## systemd 設定（自動起動）

unit ファイルの定義は、[Proxmox LXC 環境構築](#proxmox-setup) の「6. systemd サービスの登録」にまとめています。Proxmox 以外の Debian / Ubuntu でも同じ内容で動作します。

- Bot・ENGINE とも専用ユーザー `yomiage` で実行し、root では実行しません（作成手順は「4. Bot のセットアップ」）。
- Bot は venv の Python（`.venv/bin/python`）で起動します。システムの `python3` では依存ライブラリが見つからず起動しません。
- ENGINE を Docker や別ホストで動かす場合は、`voicevox.service` を作らず、`yomiage-bot.service` の `After=` / `Requires=` を外して `.env` の `VOICEVOX_URL` を変更してください。

---

## thanks for readimg

- 「最近読み上げbotラグいなぁ」そうだ、自分で作れば良いんだ!! という所から始まりました。
- 私は**満別花丸**を愛用しております。オススメです。

### Super Extream Thanks

[VOICEVOX読み上げbot](https://tts.krnk.org) 今回のbot作成の原因となったbot

---

<a id="credits"></a>

## クレジット・利用規約

本 Bot の音声は [VOICEVOX](https://voicevox.hiroshiba.jp/) で合成しています。

**音声クレジット:** `VOICEVOX:ずんだもん`（デフォルトボイス）

ユーザーが `/myvoice set` で別のキャラクターを選択した場合、そのキャラクターの音声が使用されます（例: `VOICEVOX:四国めたん`）。
もち子さん・Voidoll・ユーレイちゃん・里石ユカは規約で指定された表記（例: `VOICEVOX:もち子(cv 明日葉よもぎ)`）を `/myvoice set`・`/myvoice info` で表示します。

- Bot を運用・利用する際は [VOICEVOX 利用規約](https://voicevox.hiroshiba.jp/term/) に加え、**使用する各キャラクター（音声ライブラリ）の利用規約** に従ってください。規約はキャラクターごとに異なります（各キャラクターの規約は [VOICEVOX 公式サイト](https://voicevox.hiroshiba.jp/) の各キャラクターページから確認できます）。
- 例: ずんだもん・四国めたん等は [東北ずん子・ずんだもんプロジェクト 音源利用規約](https://zunko.jp/con_ongen_kiyaku.html) が適用され、政治・宗教活動、虚偽情報の拡散目的などでの利用が禁止されています。
- 読み上げ内容はユーザーが投稿したテキストに依存します。Bot を導入するサーバーの管理者は、利用者にも上記規約の遵守を求めてください。
- **VC で聞いている人へのクレジット表示:** `/about` に、このBotで利用中のボイス（デフォルトと各ユーザーの設定）のクレジットを一覧表示します。あわせて、Bot の Discord プロフィール（Developer Portal → General Information の Description、または About Me）に「音声: VOICEVOX（各キャラクター）／クレジットは /about」と記載しておくことを推奨します。
- **法人・商用で運用する場合:** キャラクターによっては非商用限定（No.7・ユーレイちゃん）、企業が関わる利用は事前確認が必要（青山龍星・後鬼・もち子さん）、法人利用・商用利用は個別問い合わせ（Voidoll・ぞん子）などの条件があります。運用形態に合わせて各キャラクターの規約を確認し、`.env` の `ALLOWED_SPEAKERS` で使えるスピーカーを絞ってください。許可外の ID を設定済みのユーザーは、デフォルトのボイスで読み上げます。
- 本リポジトリは VOICEVOX ENGINE を同梱・再配布しません。ENGINE は [公式リリース](https://github.com/VOICEVOX/voicevox_engine/releases) から各自で取得してください。

---

<a id="data-handling"></a>

## データの取り扱い

本 Bot は読み上げのために、Discord の Message Content Intent を使用してメッセージ本文を取得します。

| データ | 保存先 | 内容 | 削除方法 |
|---|---|---|---|
| ボイス設定 | `data/users.json` | ユーザーID → スピーカーID | `/myvoice reset` |
| 読み上げチャンネル | `data/channels.json` | サーバーID → チャンネルID | `/listen remove` または `/leave` |
| 読み替え辞書 | `data/dict.json` | サーバーID → 単語・読み | `/dict remove` |
| 自動参加・除外ユーザー・名前読み上げ | `data/guild_settings.json` | サーバーID → VC・チャンネルID、除外ユーザーID、名前読み上げの ON/OFF | `/autojoin remove`・`/ignore remove`・`/ignore me`・`/readname false` |

- **メッセージ本文はディスクに保存しません。** 合成済み音声はメモリ上に一時キャッシュされ（最大1000件・64MB）、Bot の再起動で消去されます。
- **保持期間:** サーバーごとのデータ（`channels.json`・`dict.json`・`guild_settings.json`）は、Bot がそのサーバーから退出・キックされた時点で削除されます。ボイス設定（`users.json`）は全サーバー共通のため、本人が `/myvoice reset` するまで保持されます。
- `ERROR_WEBHOOK_URL` を設定した場合、エラー通知にサーバー名・ユーザー名・コマンド名・サーバーID・チャンネルID・エラーのトレースバックが含まれ、指定した Webhook に送信されます。
- 各 `data/*.json` には直近3世代のバックアップ（`.bak1`〜`.bak3`）が作成されます。削除後も、バックアップは次の保存で順に上書きされるまで残ります。
- 保存データは Bot を運用するホスト内にのみ保持され、第三者へ提供しません。
- **VOICEVOX ENGINE の場所:** 読み上げるテキストは `VOICEVOX_URL` の ENGINE（設定していれば `VOICEVOX_FALLBACK_URL` の ENGINE にも）に送信されます。ENGINE を別のホストで動かす場合は、そのホストにもメッセージ本文が届きます。`http://` で接続するのは同じホストか信頼できるプライベートネットワーク内に限り、それ以外では `https://`（リバースプロキシ等）を使用してください。

---

<a id="license"></a>

## ライセンス

[MIT](./LICENCE)
