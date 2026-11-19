# シーズンくんボット (chousei_kun)

Discord向け予定合わせ・総取り管理ボット

## 主な機能

- **予定合わせ機能**: 日時候補のスタンプ投票による自動集計
- **総取り管理**: 総取り担当者のローテーション管理
- **ドロップ管理**: 高額ドロップ品の登録・分配システム
- **自動リマインド**: 締切1日前の自動催促

## ディレクトリ構成

```
chousei_kun_clean/
├── chousei_kun.py      # メインボットコード
├── README.md           # 本README
├── CLAUDE.md           # 開発者向けガイド
└── notes/              # Obsidianノート（開発記録等）
```

## インストール・セットアップ

### 1. 依存パッケージのインストール

```bash
pip install discord.py apscheduler python-dotenv
```

### 2. Discord Botの設定

1. [Discord Developer Portal](https://discord.com/developers/applications) で Bot を作成
2. **Privileged Gateway Intents** を有効化（メンバー一覧取得のため）
3. **Bot Token** を取得
4. `.env` ファイルを作成

```env
# .env
DISCORD_TOKEN=ここにBotトークンを貼り付け
```

### 3. Botの招待

適切な権限でサーバーに招待：
```
https://discord.com/oauth2/authorize?client_id=<BOT_ID>&scope=bot%20applications.commands&permissions=274877906944
```

## 更新手順

### ⚠️ 重要：旧環境からの更新時の注意点

#### 前提条件
- 旧環境（旧var）で稼働中のDBを置き換える場合は**必ずバックアップ**を取ってください
- Botの一時停止が必要な場合あり

#### 更新手順

```bash
# 1. 現在のバージョン確認
git pull origin main

# 2. Botを停止（必要なら）
# Ctrl+C で停止

# 3. データベースのバックアップ
cp schedule_bot.db schedule_bot.db.backup

# 4. 最新コードのデプロイ
git pull origin main

# 5. Botの再起動
python chousei_kun.py
```

#### データベース自動適合

本ボットは**自動スキーママイグレーション**を実装しています：
- アップデート時に自動でDBスキーマを最新版に適合
- 旧バージョンのDBでも問題なく動作

```
[DB] スキーマを vX → vY にマイグレーション中...
[DB] スキーママイグレーション完了
```

### 更新後の必須チェック

| チェック項目 | 手順 | 成功基準 |
|--------------|------|----------|
| 起動動作 | `python chousei_kun.py` | `✅ すべてのスケジュールチェックが完了し、Botが正常に起動しました！` |
| スキーマ適合 | 起動ログ | `[DB] スキーマ...` メッセージが出る |
| コマンド同期 | ディスコード | `/status` が選択肢に表示される |
| データ確認 | `/status` | 登録メンバー・スケジュールが正しく表示される |

## エラーハンドリング

### 既知のエラーパターン

| エラーコード | エラー種別 | 対処方法 |
|--------------|------------|----------|
| 40060 | Interaction has already been acknowledged | 同上 |
| 10062 | Unknown interaction | 無視（48時間経過の永続View） |

### エラー対策

#### Unknown interaction (10062) への対処

永続View（`timeout=None`）のボタンは**48時間後に期限切れ**になります：

```
# エラー発生時の対処
1. 対象のチャンネルで /commit コマンドを再実行
2. 新しい確定メッセージのボタンを使用
3. 必要に応じて /set_members でメンバー再登録
```

#### データベースエラー

```bash
# マイグレーション失敗時の対処
# 1. backupを復元
cp schedule_bot.db.backup schedule_bot.db

# 2. 手動でスキーマ修正
sqlite3 schedule_bot.db < schema.sql
```

## 操作コマンド一覧

| コマンド | 説明 |
|----------|------|
| `/chousei` | 予定合わせを開始 |
| `/status` | チャンネル情報を表示 |
| `/commit` | 締切無視で即時確定 |
| `/set_boss_time` | デフォルト開始時間を設定 |
| `/set_boss_name` | デフォルトボス名を設定 |
| `/set_announce_channel` | 通知先チャンネルを設定 |
| `/set_members` | 催促対象メンバーを登録 |
| `/set_total_raider` | 総取り担当者を設定 |
| `/set_drop_channel` | ドロップ配布通知先を設定 |
| `/add_drop_item` | ドロップ品を登録 |
| `/drop_item_list` | 登録ドロップ品を表示 |
| `/drop_status` | ドロップ管理状況を表示 |
| `/remove_drop_item` | ドロップ品を削除 |
| `/raider_cycle` | 総取りローテーションを表示 |
| `/swap_raider` | 緊急時の総取り担当者入れ替え |

## トラブルシューティング

### ボットが応答しない

```bash
# 1. ログ確認
tail -f chousei_kun.py.log

# 2. プロセス確認
ps aux | grep chousei_kun

# 3. ポート競合確認
netstat -ano | findstr :discord
```

### スラッシュコマンドが表示されない

1. Botに必要な権限が付与されているか確認
2. サーバー内で `/sync` コマンドを手動で実行
3. 24時間以上経過したら再度招待

### データが消えている

- DBファイル `schedule_bot.db` が存在するか確認
- バックアップから復元可能か検討

## ライセンス

MIT License

## 作者

Claude Codeによる開発