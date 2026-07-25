# chousei_kun（調整くん）

Discord上でゲームのボス討伐などの予定合わせを行うBotです。

## 機能

- 木〜水曜の1週間を対象に、絵文字リアクションによる参加可否投票
- 締切時刻に自動集計・日程確定
- 締切1日前の自動リマインダー
- 全員参加の日程がなければ、最有力候補を通知チャンネルに投げて確定操作
- `/commit` で締切を待たずに即時集計

## 環境構築

### 必要条件

- Python 3.11 以上
- Discord Bot のトークン（[Discord Developer Portal](https://discord.com/developers/applications) で取得）

### セットアップ

```bash
# 1. リポジトリをクローン
git clone https://github.com/near-the-one/chousei_kun.git
cd chousei_kun

# 2. 依存パッケージをインストール
pip install -r requirements.txt

# 3. .env ファイルをコピーして編集（初回起動時に自動作成もされます）
cp .env.example .env
```

### .env の設定項目

| 項目 | 説明 |
|---|---|
| `DISCORD_TOKEN` | Botトークン |

### 起動

```bash
python chousei_kun.py
```

## 使い方

### 初期設定

1. ボスごとにチャンネルを作成
2. `/set_boss_name` でデフォルトのボス名を設定
3. `/set_boss_time` でいつもの開始時間を設定（例: `21:00`）
4. `/set_members` で催促対象のメンバーを登録
5. （任意）`/set_announce_channel` で通知先チャンネルを設定

### 予定合わせの開始

```
/chousei 締切日時:6/1 16:40
```

オプション:
- `ボス名` — デフォルト名を上書きする場合
- `時間指定` — 今週だけ時間を変更する場合
- `対象日` — 対象週を指定する場合

### その他コマンド

| コマンド | 説明 |
|---|---|
| `/chousei` | 予定合わせを開始 |
| `/commit` | 締切を待たずに即時集計 |
| `/status` | 現在の登録情報と募集ステータスを確認 |
| `/set_boss_name` | デフォルトボス名を設定 |
| `/set_boss_time` | 開始時間を設定 |
| `/set_members` | メンバーを登録 |
| `/set_announce_channel` | 通知先チャンネルを設定（任意） |

## 仕組み

- データベース（SQLite）は初回起動時に自動生成されます
- Bot再起動後も未完了のスケジュールを自動で再開します
- 集計時に同一時刻の別ボス予定がある場合、重複を避けて次点候補を採用します