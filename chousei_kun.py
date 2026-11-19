import datetime
import re
import sqlite3
import random
import os
import sys
import discord
from discord import app_commands
from datetime import timedelta
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv

load_dotenv()

DB_FILE = "schedule_bot.db"
CURRENT_SCHEMA_VERSION = 3  # スキーマバージョン

TOKEN = os.getenv("DISCORD_TOKEN")

if not TOKEN:
    # .envが存在しない場合は自動生成
    if not os.path.exists(".env"):
        with open(".env", "w", encoding="utf-8") as f:
            f.write("DISCORD_TOKEN=ここにBotトークンを入力\n")
        print("[.env] ファイルを自動作成しました。Botトークンを設定してから再起動してください。")
        sys.exit(1)
    print("[.env] DISCORD_TOKEN が設定されていません。")
    sys.exit(1)


def get_schema_version():
    """現在のスキーマバージョンを取得"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT version FROM schema_version WHERE id = 1")
        result = cursor.fetchone()
        conn.close()
        return result[0] if result else 0
    except sqlite3.OperationalError:
        conn.close()
        return 0

def update_schema_version(version):
    """スキーマバージョンを更新"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS schema_version (
            id INTEGER PRIMARY KEY,
            version INTEGER,
            updated_at TEXT
        )
    """)
    cursor.execute("""
        INSERT OR REPLACE INTO schema_version (id, version, updated_at)
        VALUES (1, ?, ?)
    """, (version, datetime.datetime.now().isoformat()))
    conn.commit()
    conn.close()
    print(f"[DB] スキーマバージョンを {version} に更新しました")

def migrate_schema():
    """スキーマを最新版に段階的に適合させる"""
    current_version = get_schema_version()

    if current_version >= CURRENT_SCHEMA_VERSION:
        return  # すでに最新版

    print(f"[DB] スキーマを v{current_version} → v{CURRENT_SCHEMA_VERSION} にマイグレーション中...")
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    try:
        # v2: boss_settingsテーブルの拡張、drop_managementテーブル追加
        if current_version < 2:
            try:
                cursor.execute("ALTER TABLE boss_settings ADD COLUMN default_boss_name TEXT")
            except sqlite3.OperationalError:
                pass
            try:
                cursor.execute("ALTER TABLE boss_settings ADD COLUMN announce_channel_id INTEGER")
            except sqlite3.OperationalError:
                pass

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS drop_management (
                    channel_id INTEGER PRIMARY KEY,
                    total_raider_id INTEGER,
                    next_week_raider_id INTEGER,
                    backup_raider_id INTEGER,
                    reason TEXT,
                    announce_channel_id INTEGER,
                    raider_week_start TEXT
                )
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS drop_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel_id INTEGER,
                    item_name TEXT,
                    description TEXT,
                    created_at TEXT
                )
            """)

        # v3: drop_managementテーブルのraider_week_start追加
        if current_version < 3:
            try:
                cursor.execute("ALTER TABLE drop_management ADD COLUMN raider_week_start TEXT")
            except sqlite3.OperationalError:
                pass

        conn.commit()
        update_schema_version(CURRENT_SCHEMA_VERSION)
        print(f"[DB] スキーママイグレーション完了: v{current_version} → v{CURRENT_SCHEMA_VERSION}")
    except Exception as e:
        print(f"[DB] マイグレーションエラー: {e}")
        conn.close()
        raise

class MyClient(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.all())
        self.tree = app_commands.CommandTree(self)
        self.scheduler = AsyncIOScheduler(
            job_defaults={'misfire_grace_time': 60}
        )
        self.resume_done = False # 二重実行防止フラグ

    async def setup_hook(self):
        init_db()
        migrate_schema()  # スキーマ自動適合
        await self.tree.sync()
        self.scheduler.start()

        # ⚠️ 永続Viewの再登録
        self.add_view(ConfirmationView(0, "", "", {}, []))
        self.add_view(MultiChoiceView(0, "", "", [], []))
        self.add_view(DropReportView(0, 0, datetime.date.today().isoformat()))

    async def on_ready(self):
        print(f"Logged in as {self.user} (ID: {self.user.id})")
        if not self.resume_done:
            self.resume_done = True
            self.scheduler.add_job(resume_tasks, 'date', run_date=datetime.datetime.now() + timedelta(seconds=3))

client = MyClient()

NUM_EMOJIS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
WEEKDAYS_JP = ["月", "火", "水", "木", "金", "土", "日"]


# --- データベース関連の関数 ---

def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    # スキーマバージョンテーブルの確認
    current_ver = get_schema_version()

    # schedulesテーブル（v1）
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS schedules (
            channel_id INTEGER PRIMARY KEY,
            message_id INTEGER,
            deadline TEXT,
            dates_str TEXT,
            boss_name TEXT,
            target_time TEXT,
            remind_sent INTEGER DEFAULT 0
        )
    """)

    # membersテーブル（v1）
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS members (
            channel_id INTEGER,
            user_id INTEGER,
            PRIMARY KEY (channel_id, user_id)
        )
    """)

    # boss_settingsテーブル（v1）
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS boss_settings (
            channel_id INTEGER PRIMARY KEY,
            default_time TEXT
        )
    """)

    # drop_managementテーブル（v2以降）
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS drop_management (
            channel_id INTEGER PRIMARY KEY,
            total_raider_id INTEGER,
            next_week_raider_id INTEGER,
            backup_raider_id INTEGER,
            reason TEXT,
            announce_channel_id INTEGER
        )
    """)

    # drop_itemsテーブル（v2）
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS drop_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id INTEGER,
            item_name TEXT,
            description TEXT,
            created_at TEXT
        )
    """)

    # drop_reportsテーブル（v2）
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS drop_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            raider_id INTEGER,
            week_start TEXT,
            reported_at TEXT,
            result TEXT,
            notes TEXT
        )
    """)

    # drop_earningsテーブル（v2）
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS drop_earnings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id INTEGER,
            item_id INTEGER,
            raider_id INTEGER,
            week_start TEXT,
            sale_price INTEGER,
            buyer_type TEXT,
            buyer_id INTEGER,
            is_internal_buy INTEGER DEFAULT 0,
            distributed INTEGER DEFAULT 0,
            created_at TEXT
        )
    """)

    conn.commit()
    conn.close()

def save_boss_settings(channel_id, default_time=None, default_boss_name=None, announce_channel_id=None):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO boss_settings (channel_id, default_time, default_boss_name, announce_channel_id)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(channel_id) DO UPDATE SET
            default_time = COALESCE(excluded.default_time, boss_settings.default_time),
            default_boss_name = COALESCE(excluded.default_boss_name, boss_settings.default_boss_name),
            announce_channel_id = COALESCE(excluded.announce_channel_id, boss_settings.announce_channel_id)
    """, (channel_id, default_time, default_boss_name, announce_channel_id))
    conn.commit()
    conn.close()

def get_boss_settings(channel_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT default_time, default_boss_name, announce_channel_id FROM boss_settings WHERE channel_id = ?", (channel_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return row[0] or "21:00", row[1], row[2]
    return "21:00", None, None

def save_schedule(channel_id, message_id, deadline_dt, dates, boss_name, target_time):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    deadline_str = deadline_dt.strftime("%Y-%m-%d %H:%M:%S")
    dates_str = ",".join(dates)
    cursor.execute("INSERT OR REPLACE INTO schedules VALUES (?, ?, ?, ?, ?, ?, 0)", (channel_id, message_id, deadline_str, dates_str, boss_name, target_time))
    conn.commit()
    conn.close()

def update_remind_status(channel_id, status=1):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("UPDATE schedules SET remind_sent = ? WHERE channel_id = ?", (status, channel_id))
    conn.commit()
    conn.close()

def delete_schedule(channel_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM schedules WHERE channel_id = ?", (channel_id,))
    conn.commit()
    conn.close()

def get_registered_members(channel_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT user_id FROM members WHERE channel_id = ?", (channel_id,))
    rows = cursor.fetchall()
    conn.close()
    return [row[0] for row in rows]

def get_schedule_by_channel(channel_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT channel_id, message_id, deadline, dates_str, boss_name, target_time, remind_sent FROM schedules WHERE channel_id = ?", (channel_id,))
    row = cursor.fetchone()
    conn.close()
    return row


# --- ドロップ管理データ操作関数 ---

def save_drop_management(channel_id, total_raider_id=None, next_week_raider_id=None, backup_raider_id=None, reason=None, announce_channel_id=None, raider_week_start=None):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO drop_management (channel_id, total_raider_id, next_week_raider_id, backup_raider_id, reason, announce_channel_id, raider_week_start)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(channel_id) DO UPDATE SET
            total_raider_id = COALESCE(excluded.total_raider_id, drop_management.total_raider_id),
            next_week_raider_id = COALESCE(excluded.next_week_raider_id, drop_management.next_week_raider_id),
            backup_raider_id = COALESCE(excluded.backup_raider_id, drop_management.backup_raider_id),
            reason = COALESCE(excluded.reason, drop_management.reason),
            announce_channel_id = COALESCE(excluded.announce_channel_id, drop_management.announce_channel_id),
            raider_week_start = COALESCE(excluded.raider_week_start, drop_management.raider_week_start)
    """, (channel_id, total_raider_id, next_week_raider_id, backup_raider_id, reason, announce_channel_id, raider_week_start))
    conn.commit()
    conn.close()

def get_drop_management(channel_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT total_raider_id, next_week_raider_id, backup_raider_id, reason, announce_channel_id, raider_week_start FROM drop_management WHERE channel_id = ?", (channel_id,))
    row = cursor.fetchone()
    conn.close()
    return row

def save_drop_item(channel_id, item_name, description=None):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO drop_items (channel_id, item_name, description, created_at) VALUES (?, ?, ?, ?)",
                   (channel_id, item_name, description, datetime.datetime.now().isoformat()))
    item_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return item_id

def get_drop_items(channel_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT id, item_name, description, created_at FROM drop_items WHERE channel_id = ? ORDER BY created_at DESC", (channel_id,))
    rows = cursor.fetchall()
    conn.close()
    return rows

def get_drop_item(item_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT id, channel_id, item_name, description, created_at FROM drop_items WHERE id = ?", (item_id,))
    row = cursor.fetchone()
    conn.close()
    return row

def remove_drop_item(item_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM drop_items WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()

def save_drop_report(raider_id, week_start, result, notes=None):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO drop_reports (raider_id, week_start, reported_at, result, notes) VALUES (?, ?, ?, ?, ?)",
                   (raider_id, week_start, datetime.datetime.now().isoformat(), result, notes))
    report_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return report_id

def get_drop_reports(raider_id, limit=10):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT id, week_start, reported_at, result, notes FROM drop_reports WHERE raider_id = ? ORDER BY reported_at DESC LIMIT ?", (raider_id, limit))
    rows = cursor.fetchall()
    conn.close()
    return rows

def save_drop_earning(channel_id, item_id, raider_id, week_start, sale_price, buyer_type, buyer_id=None, is_internal_buy=False):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO drop_earnings (channel_id, item_id, raider_id, week_start, sale_price, buyer_type, buyer_id, is_internal_buy, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (channel_id, item_id, raider_id, week_start, sale_price, buyer_type, buyer_id, 1 if is_internal_buy else 0, datetime.datetime.now().isoformat()))
    earning_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return earning_id

def get_drop_earnings(channel_id, limit=10):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT de.id, di.item_name, de.raider_id, de.week_start, de.sale_price, de.buyer_type, de.buyer_id, de.is_internal_buy, de.created_at
        FROM drop_earnings de
        JOIN drop_items di ON de.item_id = di.id
        WHERE de.channel_id = ?
        ORDER BY de.created_at DESC
        LIMIT ?
    """, (channel_id, limit))
    rows = cursor.fetchall()
    conn.close()
    return rows

def get_drop_earnings_by_item(item_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT sale_price, buyer_type, buyer_id, is_internal_buy FROM drop_earnings WHERE item_id = ?", (item_id,))
    rows = cursor.fetchall()
    conn.close()
    return rows

def calculate_next_raider(channel_id, current_raider_id):
    """次週の総取り担当者を計算（登録メンバー順番で）"""
    members = get_registered_members(channel_id)
    if not members:
        return None

    # guild_id（@everyone）を除外
    members = [m for m in members]

    try:
        current_idx = members.index(current_raider_id) if current_raider_id in members else -1
    except ValueError:
        current_idx = -1

    # 次のメンバーを取得
    next_idx = (current_idx + 1) % len(members)
    return members[next_idx]


# --- 復活＆遅延タスク処理ロジック ---

async def resume_tasks():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT channel_id, message_id, deadline, dates_str, boss_name, target_time, remind_sent FROM schedules")
    rows = cursor.fetchall()
    conn.close()

    now = datetime.datetime.now()
    print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] 過去の未処理スケジュールをチェック中...")

    for row in rows:
        ch_id, msg_id, deadline_str, dates_str, b_name, t_time, remind_sent = row
        if remind_sent is None: remind_sent = 0
        try:
            deadline_dt = datetime.datetime.strptime(deadline_str, "%Y-%m-%d %H:%M:%S")
        except Exception as e:
            print(f"❌ 日付の読み込みに失敗したためスキップします ({deadline_str}): {e}")
            continue

        dates = dates_str.split(",")
        remind_dt = deadline_dt - timedelta(days=1)
        
        if deadline_dt <= now:
            print(f"⚠️ 【{b_name}】の締切（{deadline_str}）を過ぎています。遅延集計を行います。")
            try:
                await aggregate_results(ch_id, msg_id, dates, b_name, t_time)
            except Exception as e:
                print(f"❌ 【{b_name}】の遅延集計中にエラーが発生しました: {e}")
            continue
            
        client.scheduler.add_job(aggregate_results, 'date', run_date=deadline_dt, args=[ch_id, msg_id, dates, b_name, t_time], id=f"end_{ch_id}")
        if remind_dt > now:
            client.scheduler.add_job(remind_members, 'date', run_date=remind_dt, args=[ch_id, msg_id, dates, b_name], id=f"remind_{ch_id}")
        else:
            if remind_sent == 0:
                try:
                    await remind_members(ch_id, msg_id, dates, b_name)
                except Exception as e:
                    print(f"❌ 遅延リマインドエラー: {e}")

    print("✅ すべてのスケジュールチェックが完了し、Botが正常に起動しました！")


# --- 日付計算・便利関数 ---

def get_thursday_to_wednesday_from_date(base_date):
    days_to_subtract = (base_date.weekday() - 3) % 7
    start_thursday = base_date - timedelta(days=days_to_subtract)
    return [start_thursday + timedelta(days=i) for i in range(7)]

def get_next_thursday_to_wednesday():
    today = datetime.date.today()
    days_ahead = 3 - today.weekday()
    if days_ahead <= 0: days_ahead += 7
    start_thursday = today + timedelta(days=days_ahead)
    return [start_thursday + timedelta(days=i) for i in range(7)]

def parse_deadline(deadline_str):
    try:
        match = re.match(r"(\d+)/(\d+)\s+(\d+):(\d+)", deadline_str.replace(" ", " "))
        if match:
            m, d, h, minute = map(int, match.groups())
            current_year = datetime.datetime.now().year
            return datetime.datetime(current_year, m, d, h, minute)
    except Exception: return None
    return None

def parse_target_date(date_str):
    try:
        match = re.match(r"(\d+)/(\d+)", date_str)
        if match:
            m, d = map(int, match.groups())
            current_year = datetime.datetime.now().year
            return datetime.date(current_year, m, d)
    except Exception: return None
    return None

def create_member_mentions(uids, guild_id):
    if not uids: return ""
    return " ".join(["@everyone" if uid == guild_id else f"<@{uid}>" for uid in uids])


# --- インタラクティブUI（永続化対応ボタン群） ---

class ConfirmationView(discord.ui.View):
    def __init__(self, channel_id=0, boss_name="", target_time="", final_choice=None, registered_uids=None):
        super().__init__(timeout=None)
        self.channel_id = channel_id
        self.boss_name = boss_name
        self.target_time = target_time
        self.final_choice = final_choice or {}
        self.registered_uids = registered_uids or []
        self._context_loaded = False

    async def _load_context_if_persistent(self, interaction: discord.Interaction) -> bool:
        if self.channel_id == 0:
            row = get_schedule_by_channel(interaction.channel_id)
            if not row:
                if not interaction.response.is_done():
                    await interaction.response.send_message("❌ この予定はすでに確定済みか、データが存在しません。", ephemeral=True, view=None)
                else:
                    await interaction.followup.send("❌ この予定はすでに確定済みか、データが存在しません。", ephemeral=True, view=None)
                return False
            self.channel_id, _, _, _, self.boss_name, self.target_time, _ = row
            self.registered_uids = get_registered_members(self.channel_id)
            self._context_loaded = True
        return True

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await self._load_context_if_persistent(interaction):
            return False
        if interaction.user.id not in self.registered_uids and interaction.guild.id not in self.registered_uids:
            if not interaction.response.is_done():
                await interaction.response.send_message("❌ あなたはこのボスの登録メンバーではないため、操作できません。", ephemeral=True)
            else:
                await interaction.followup.send("❌ あなたはこのボスの登録メンバーではないため、操作できません。", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="このまま確定する", style=discord.ButtonStyle.success, custom_id="persistent_confirm_force")
    async def confirm_force(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._load_context_if_persistent(interaction)
        delete_schedule(self.channel_id)
        mentions = create_member_mentions(self.registered_uids, interaction.guild_id)
        member_line = f"👥 対象メンバー：{mentions}\n" if mentions else ""

        date_text = "指定の日時"
        match = re.search(r"最有力候補の\s*(.+?)\s+は", interaction.message.content)
        if match: date_text = match.group(1)
        elif "date" in self.final_choice: date_text = f"{self.final_choice['date']} {self.target_time}"

        await interaction.response.edit_message(content=f"✅ 予定が強制確定されました。", view=None)
        await interaction.channel.send(
            f"🎉 **【日程確定のお知らせ（保留解除）】**\n"
            f"**【 {self.boss_name} 】** の予定が以下の日時に確定しました！\n\n"
            f"⏰ 確定日時： **【 {date_text} 】**\n"
            f"{member_line}\n"
            f"メンバーの皆さんは時間の確認と確保をお願いします！⚔️"
        )

    @discord.ui.button(label="いいえ（調整し直す）", style=discord.ButtonStyle.danger, custom_id="persistent_confirm_cancel")
    async def confirm_cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._load_context_if_persistent(interaction)
        delete_schedule(self.channel_id)
        await interaction.response.edit_message(content=f"❌ 【{self.boss_name}】の予定確定はキャンセルされました。別途再調整を行ってください。", view=None)


class MultiChoiceView(discord.ui.View):
    def __init__(self, channel_id=0, boss_name="", target_time="", top_choices=None, registered_uids=None):
        super().__init__(timeout=None)
        self.channel_id = channel_id
        self.boss_name = boss_name
        self.target_time = target_time
        self.top_choices = top_choices or []
        self.registered_uids = registered_uids or []
        self._context_loaded = False

        if top_choices:
            for i, choice in enumerate(top_choices[:4]):
                btn = discord.ui.Button(label=f"{choice['date']} で確定", style=discord.ButtonStyle.primary, custom_id=f"p_multi_select_{i}")
                btn.callback = self.make_callback(choice['date'])
                self.add_item(btn)

    async def _load_context_if_persistent(self, interaction: discord.Interaction) -> bool:
        if self.channel_id == 0:
            row = get_schedule_by_channel(interaction.channel_id)
            if not row:
                if not interaction.response.is_done():
                    await interaction.response.send_message("❌ この予定はすでに確定済みか、データが存在しません。", ephemeral=True, view=None)
                else:
                    await interaction.followup.send("❌ この予定はすでに確定済みか、データが存在しません。", ephemeral=True, view=None)
                return False
            self.channel_id, _, _, dates_str, self.boss_name, self.target_time, _ = row
            self.registered_uids = get_registered_members(self.channel_id)
            self.top_choices = []
            for line in interaction.message.content.split("\n"):
                if line.startswith("・"):
                    d_match = re.search(r"・(.+?)\s+", line)
                    if d_match: self.top_choices.append({"date": d_match.group(1)})
            self._context_loaded = True
        return True

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await self._load_context_if_persistent(interaction):
            return False
        if interaction.user.id not in self.registered_uids and interaction.guild.id not in self.registered_uids:
            if not interaction.response.is_done():
                await interaction.response.send_message("❌ あなたはこのボスの登録メンバーではないため、操作できません。", ephemeral=True)
            else:
                await interaction.followup.send("❌ あなたはこのボスの登録メンバーではないため、操作できません。", ephemeral=True)
            return False
        return True

    def make_callback(self, date_str):
        async def callback(interaction: discord.Interaction):
            await self._load_context_if_persistent(interaction)
            delete_schedule(self.channel_id)
            mentions = create_member_mentions(self.registered_uids, interaction.guild_id)
            member_line = f"👥 対象メンバー：{mentions}\n" if mentions else ""

            await interaction.response.edit_message(content=f"✅ 選択された日程で確定しました。", view=None)
            await interaction.channel.send(
                f"🎉 **【日程確定のお知らせ（選択採用）】**\n"
                f"**【 {self.boss_name} 】** の予定が以下の日時に確定しました！\n\n"
                f"⏰ 確定日時： **【 {date_str} {self.target_time} 】**\n"
                f"{member_line}\n"
                f"メンバーの皆さんは時間の確認と確保をお願いします！⚔️"
            )
        return callback

    @discord.ui.button(label="🎲 抽選で決める", style=discord.ButtonStyle.secondary, custom_id="persistent_multi_lottery")
    async def lottery_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._load_context_if_persistent(interaction)
        if not self.top_choices:
            await interaction.response.send_message("❌ 抽選候補日のパースに失敗しました。", ephemeral=True)
            return
            
        delete_schedule(self.channel_id)
        chosen = random.choice(self.top_choices)
        mentions = create_member_mentions(self.registered_uids, interaction.guild_id)
        member_line = f"👥 対象メンバー：{mentions}\n" if mentions else ""

        await interaction.response.edit_message(content=f"🎲 抽選システムにより日程が決定しました。", view=None)
        await interaction.channel.send(
            f"🎉 **【日程確定のお知らせ（🎲ランダム抽選）】**\n"
            f"候補が同数のため、抽選により **【 {self.boss_name} 】** の予定が以下に決定しました！\n\n"
            f"⏰ 確定日時： **【 {chosen['date']} {self.target_time} 】**\n"
            f"{member_line}\n"
            f"メンバーの皆さんは時間の確認と確保をお願いします！⚔️"
        )


# --- コマンド群 ---

@client.tree.command(name="set_boss_time", description="このチャンネル（ボス）のいつもの開始時間を設定します")
@app_commands.describe(時間="例: 21:00, 22:30")
async def set_boss_time(interaction: discord.Interaction, 時間: str):
    if not re.match(r"^\d{1,2}:\d{2}$", 時間):
        await interaction.response.send_message("❌ 時間の形式が正しくありません。「21:00」のように入力してください。", ephemeral=True)
        return
    save_boss_settings(interaction.channel_id, default_time=時間)
    await interaction.response.send_message(f"✅ このチャンネルの基本開始時間を **【 {時間} 】** に設定しました！", ephemeral=True)


@client.tree.command(name="set_announce_channel", description="集計結果の通知先チャンネルを設定します")
@app_commands.describe(チャンネル="通知先チャンネル（省略するとクリア）")
async def set_announce_channel(interaction: discord.Interaction, チャンネル: discord.TextChannel = None):
    cid = チャンネル.id if チャンネル else None
    save_boss_settings(interaction.channel_id, announce_channel_id=cid)
    if チャンネル:
        await interaction.response.send_message(f"✅ 通知先チャンネルを **{チャンネル.mention}** に設定しました！", ephemeral=True)
    else:
        await interaction.response.send_message(f"✅ 通知先チャンネルの設定を解除しました（デフォルト: このチャンネルに通知されます）。", ephemeral=True)


@client.tree.command(name="set_boss_name", description="このチャンネルのデフォルトのボス名を設定します")
@app_commands.describe(ボス名="例: EXセレン→Cカロス")
async def set_boss_name(interaction: discord.Interaction, ボス名: str):
    save_boss_settings(interaction.channel_id, default_boss_name=ボス名)
    await interaction.response.send_message(f"✅ このチャンネルのデフォルトボス名を **【 {ボス名} 】** に設定しました！", ephemeral=True)


@client.tree.command(name="set_members", description="このチャンネルの催促対象メンバーを登録します")
@app_commands.describe(members_mention="メンションやロール（@everyone等含む）でメンバーを指定してください。")
async def set_members(interaction: discord.Interaction, members_mention: str):
    user_ids = []
    if "@everyone" in members_mention: user_ids.append(interaction.guild_id)
    extracted_ids = [int(uid) for uid in re.findall(r"<@&?!?(\d+)>", members_mention)]
    user_ids.extend(extracted_ids)

    if not user_ids:
        await interaction.response.send_message("❌ メンバーを指定してください。", ephemeral=True)
        return

    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM members WHERE channel_id = ?", (interaction.channel_id,))
    for uid in user_ids:
        cursor.execute("INSERT OR REPLACE INTO members VALUES (?, ?)", (interaction.channel_id, uid))
    conn.commit()
    conn.close()
    if not interaction.response.is_done():
        await interaction.response.send_message(f"✅ このチャンネルの対象として登録を完了しました！", ephemeral=True)
    else:
        await interaction.followup.send(f"✅ このチャンネルの対象として登録を完了しました！", ephemeral=True)


@client.tree.command(name="status", description="このチャンネルの登録情報と現在の募集ステータスを表示します")
async def status(interaction: discord.Interaction):
    ch_id = interaction.channel_id
    db_time, db_boss_name, db_announce_id = get_boss_settings(ch_id)
    registered_uids = get_registered_members(ch_id)

    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT deadline, boss_name, target_time FROM schedules WHERE channel_id = ?", (ch_id,))
    active_schedule = cursor.fetchone()
    conn.close()

    announce_text = f"<#{db_announce_id}>" if db_announce_id else f"未設定 (デフォルト: このチャンネル)"
    embed = discord.Embed(title=f"📋 【{interaction.channel.name}】チャンネル情報", color=discord.Color.blue())
    embed.add_field(name="⚔️ 登録ボス名", value=db_boss_name if db_boss_name else f"未登録 (現在のチャンネル名を使用: {interaction.channel.name})", inline=False)
    embed.add_field(name="⏰ 基本開始時間", value=f"{db_time} 〜", inline=True)
    embed.add_field(name="📢 通知先チャンネル", value=announce_text, inline=True)

    m_text = ", ".join([f"<@{uid}>" if uid != interaction.guild_id else "@everyone" for uid in registered_uids]) if registered_uids else "未登録"
    embed.add_field(name="👥 登録メンバー", value=m_text, inline=False)

    if active_schedule:
        dl, b_name, t_time = active_schedule
        embed.add_field(name="🔄 現在の募集ステータス", value=f"**進行中**\n・対象ボス: {b_name}\n・締切日時: {dl}\n・予定時間: {t_time}〜", inline=False)
    else:
        embed.add_field(name="🔄 現在の募集ステータス", value="停止中 (進行中の予定合わせはありません)", inline=False)

    # 総取り情報の表示
    drop_info = get_drop_management(ch_id)
    if drop_info:
        total_raider_id = drop_info[0]
        next_raider_id = drop_info[1]

        if total_raider_id:
            raider_member = interaction.guild.get_member(total_raider_id) if interaction.guild else None
            raider_name = raider_member.display_name if raider_member else f"ユーザー{total_raider_id}"

            if next_raider_id:
                next_member = interaction.guild.get_member(next_raider_id) if interaction.guild else None
                next_name = next_member.display_name if next_member else f"ユーザー{next_raider_id}"
                embed.add_field(name="🎮 総取り担当", value=f"現在: @{raider_name}\n次週: @{next_name}", inline=False)
            else:
                embed.add_field(name="🎮 総取り担当", value=f"@{raider_name}", inline=False)

        # 登録されている高額ドロップ品
        items = get_drop_items(ch_id)
        if items:
            item_names = "\n".join([f"• {item[2]}" for item in items])
            embed.add_field(name="📦 登録ドロップ品", value=item_names, inline=False)

    if not interaction.response.is_done():
        await interaction.response.send_message(embed=embed)
    else:
        await interaction.followup.send(embed=embed)


# --- ユーティリティ関数 ---
async def safe_send_response(interaction, content=None, embed=None, ephemeral=False, view=None):
    """インタラクション応答を安全に行う（期限切れ対応）"""
    try:
        if interaction.response.is_done():
            if content:
                await interaction.followup.send(content, ephemeral=ephemeral, view=view)
            elif embed:
                await interaction.followup.send(embed=embed, view=view)
        else:
            if content:
                await interaction.response.send_message(content, ephemeral=ephemeral, view=view)
            elif embed:
                await interaction.response.send_message(embed=embed, view=view)
    except discord.errors.NotFound:
        pass  # インタラクションが期限切れの場合は無視
    except Exception:
        pass


# --- 総取り関連コマンド ---

@client.tree.command(name="set_total_raider", description="このチャンネルの総取り担当者を設定します（自動計算）")
async def set_total_raider(interaction: discord.Interaction):
    ch_id = interaction.channel_id
    members = get_registered_members(ch_id)

    if not members:
        await interaction.response.send_message("❌ メンバーが登録されていません。先に `/set_members` を実行してください。", ephemeral=True)
        return

    # 現在の総取り担当を取得
    drop_info = get_drop_management(ch_id)
    current_raider_id = drop_info[0] if drop_info else None

    # 次の担当者を計算
    next_raider_id = calculate_next_raider(ch_id, current_raider_id) if current_raider_id else members[0]

    # 本週の担当者はランダムまたは指定なし
    if not current_raider_id:
        current_raider_id = interaction.user.id  # 現在実行者を一旦確定

    save_drop_management(
        channel_id=ch_id,
        total_raider_id=current_raider_id,
        next_week_raider_id=next_raider_id,
        raider_week_start=datetime.date.today().isoformat()
    )

    current_member = interaction.guild.get_member(current_raider_id) if interaction.guild else None
    current_name = current_member.display_name if current_member else f"ユーザー{current_raider_id}"

    next_member = interaction.guild.get_member(next_raider_id) if interaction.guild else None
    next_name = next_member.display_name if next_member else f"ユーザー{next_raider_id}"

    await interaction.response.send_message(
        f"✅ 総取り担当者を設定しました！\n"
        f"🎮 本週: @{current_name}\n"
        f"🎮 次週: @{next_name}"
    )


@client.tree.command(name="swap_raider", description="緊急時のため総取り担当者を入れ替えます")
async def swap_raider(interaction: discord.Interaction):
    ch_id = interaction.channel_id
    drop_info = get_drop_management(ch_id)

    if not drop_info or not drop_info[0]:
        await interaction.response.send_message("❌ 総取り設定が行なわれていません。", ephemeral=True)
        return

    current_raider_id = drop_info[0]
    backup_raider_id = drop_info[2]  # backup_raider_id
    next_raider_id = drop_info[1]

    if not backup_raider_id:
        await interaction.response.send_message("❌ バックアップ担当者が設定されていません。", ephemeral=True)
        return

    # 入れ替え
    temp = current_raider_id
    current_raider_id = backup_raider_id
    backup_raider_id = temp

    # 保存
    save_drop_management(
        channel_id=ch_id,
        total_raider_id=current_raider_id,
        backup_raider_id=backup_raider_id,
        reason="不慮のため"
    )

    current_member = interaction.guild.get_member(current_raider_id) if interaction.guild else None
    current_name = current_member.display_name if current_member else f"ユーザー{current_raider_id}"

    backup_member = interaction.guild.get_member(backup_raider_id) if interaction.guild else None
    backup_name = backup_member.display_name if backup_member else f"ユーザー{backup_raider_id}"

    await interaction.response.send_message(
        f"✅ 総取り担当者を入れ替えました！\n"
        f"🎮 担当者: @{current_name}\n"
        f"🎮 旧担当者: @{backup_name}\n"
        f"⚠️ 理由: 不慮のため"
    )


@client.tree.command(name="set_drop_channel", description="分配結果の通知先チャンネルを設定します")
@app_commands.describe(チャンネル="通知先チャンネル（省略するとクリア）")
async def set_drop_channel(interaction: discord.Interaction, チャンネル: discord.TextChannel = None):
    cid = チャンネル.id if チャンネル else None
    ch_id = interaction.channel_id

    # drop_managementテーブルのannounce_channel_idを更新
    save_drop_management(ch_id, announce_channel_id=cid)

    if チャンネル:
        await interaction.response.send_message(f"✅ 配分配信チャンネルを **{チャンネル.mention}** に設定しました！", ephemeral=True)
    else:
        await interaction.response.send_message(f"✅ 配分配信チャンネルの設定を解除しました。", ephemeral=True)


@client.tree.command(name="add_drop_item", description="高額ドロップ品を登録します")
@app_commands.describe(品名="例: EX装備箱", 説明="任意の説明")
async def add_drop_item(interaction: discord.Interaction, 品名: str, 説明: str = None):
    try:
        item_id = save_drop_item(interaction.channel_id, 品名, 説明)
        if not interaction.response.is_done():
            await interaction.response.send_message(f"✅ **【{品名}】** を登録しました！（ID: {item_id}）", ephemeral=True)
        else:
            await interaction.followup.send(f"✅ **【{品名}】** を登録しました！（ID: {item_id}）", ephemeral=True)
    except discord.errors.NotFound:
        pass  # Unknown interactionは無視


@client.tree.command(name="drop_item_list", description="登録されているドロップ品を表示します")
async def drop_item_list(interaction: discord.Interaction):
    items = get_drop_items(interaction.channel_id)

    if not items:
        if not interaction.response.is_done():
            await interaction.response.send_message("📋 登録されているドロップ品はありません。", ephemeral=True)
        else:
            await interaction.followup.send("📋 登録されているドロップ品はありません。", ephemeral=True)
        return

    embed = discord.Embed(title="📦 登録ドロップ品", color=discord.Color.blue())
    for item in items:
        embed.add_field(name=f"ID: {item[0]} - {item[1]}", value=item[2] or "（なし）", inline=False)

    if not interaction.response.is_done():
        await interaction.response.send_message(embed=embed)
    else:
        await interaction.followup.send(embed=embed)


@client.tree.command(name="remove_drop_item", description="登録されたドロップ品を削除します")
@app_commands.describe(品名="削除する品名")
async def remove_drop_item(interaction: discord.Interaction, 品名: str):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT id FROM drop_items WHERE channel_id = ? AND item_name = ?", (interaction.channel_id, 品名))
    row = cursor.fetchone()
    conn.close()

    if not row:
        await interaction.response.send_message(f"❌ **【{品名}】** は登録されていません。", ephemeral=True)
        return

    remove_drop_item(row[0])
    if not interaction.response.is_done():
        await interaction.response.send_message(f"✅ **【{品名}】** を削除しました。", ephemeral=True)
    else:
        await interaction.followup.send(f"✅ **【{品名}】** を削除しました。", ephemeral=True)


@client.tree.command(name="drop_status", description="ドロップ管理の状況を表示します")
async def drop_status(interaction: discord.Interaction):
    ch_id = interaction.channel_id
    drop_info = get_drop_management(ch_id)
    items = get_drop_items(ch_id)

    embed = discord.Embed(title="📦 ドロップ管理状況", color=discord.Color.green())

    if drop_info:
        if drop_info[0]:
            total_raider = interaction.guild.get_member(drop_info[0]) if interaction.guild else None
            total_name = total_raider.display_name if total_raider else f"ユーザー{drop_info[0]}"
            embed.add_field(name="現在の総取り", value=f"@{total_name}", inline=True)

            if drop_info[1]:
                next_raider = interaction.guild.get_member(drop_info[1]) if interaction.guild else None
                next_name = next_raider.display_name if next_raider else f"ユーザー{drop_info[1]}"
                embed.add_field(name="次週の総取り", value=f"@{next_name}", inline=True)

            if drop_info[3]:  # reason
                embed.add_field(name="備考", value=f"⚠️ {drop_info[3]}", inline=False)
        else:
            embed.add_field(name="総取り", value="未設定", inline=True)
    else:
        embed.add_field(name="総取り", value="未設定", inline=True)

    if items:
        item_list = "\n".join([f"• {item[1]}" for item in items])
        embed.add_field(name="登録ドロップ品", value=item_list, inline=False)
    else:
        embed.add_field(name="登録ドロップ品", value="なし", inline=False)

    if not interaction.response.is_done():
        await interaction.response.send_message(embed=embed)
    else:
        await interaction.followup.send(embed=embed)


@client.tree.command(name="raider_cycle", description="総取りローテーションを予測表示します")
async def raider_cycle(interaction: discord.Interaction):
    members = get_registered_members(interaction.channel_id)

    if not members:
        if not interaction.response.is_done():
            await interaction.response.send_message("❌ メンバーが登録されていません。", ephemeral=True)
        else:
            await interaction.followup.send("❌ メンバーが登録されていません。", ephemeral=True)
        return

    # ローテーション順序を表示
    embed = discord.Embed(title="🎮 総取りローテーション", color=discord.Color.purple())

    for i, member_id in enumerate(members):
        member = interaction.guild.get_member(member_id) if interaction.guild else None
        name = member.display_name if member else f"ユーザー{member_id}"
        role = ""
        if member_id == interaction.author.id:
            role = " (あなた)"
        embed.add_field(name=f"{i+1}位", value=f"@{name}{role}", inline=True)

    if not interaction.response.is_done():
        await interaction.response.send_message(embed=embed)
    else:
        await interaction.followup.send(embed=embed)


@client.tree.command(name="chousei", description="予定合わせを開始します")
@app_commands.describe(締切日時="例: 6/1 16:40", ボス名="省略するとDB登録名かチャンネル名", 時間指定="今週だけ時間変更する場合", 対象日="指定週(木〜水)を調整する場合")
async def chousei(interaction: discord.Interaction, 締切日時: str, ボス名: str = None, 時間指定: str = None, 対象日: str = None):
    end_time = parse_deadline(締切日時)
    if not end_time:
        await interaction.response.send_message("❌ 締切日時の形式が正しくありません。「6/1 16:40」のように入力してください。", ephemeral=True)
        return

    ch_id = interaction.channel_id
    db_time, db_boss_name, _ = get_boss_settings(ch_id)
    
    display_boss_name = ボス名 if ボス名 else (db_boss_name if db_boss_name else interaction.channel.name)
    target_time = 時間指定 if 時間指定 else db_time

    if 時間指定 and not re.match(r"^\d{1,2}:\d{2}$", 時間指定):
        await interaction.response.send_message("❌ 時間指定の形式が正しくありません。", ephemeral=True)
        return

    if 対象日:
        base_date = parse_target_date(対象日)
        if not base_date:
            await interaction.response.send_message("❌ 対象日の形式が正しくありません。", ephemeral=True)
            return
        dates = get_thursday_to_wednesday_from_date(base_date)
    else:
        dates = get_next_thursday_to_wednesday()

    if client.scheduler.get_job(f"end_{ch_id}"): client.scheduler.remove_job(f"end_{ch_id}")
    if client.scheduler.get_job(f"remind_{ch_id}"): client.scheduler.remove_job(f"remind_{ch_id}")

    date_strings = [f"{d.strftime('%m/%d')}({WEEKDAYS_JP[d.weekday()]})" for d in dates]

    embed = discord.Embed(title=f"⚔️ 【{display_boss_name}】 予定合わせのお知らせ", color=discord.Color.red())
    embed.add_field(name="⌛ 締切日時", value=end_time.strftime("%Y/%m/%d %H:%M"), inline=False)
    embed.add_field(name="⏰ 予定時間帯", value=f"実施日の {target_time} 〜", inline=False)
    
    date_text = "".join([f"{NUM_EMOJIS[i]} : {d_str}\n" for i, d_str in enumerate(date_strings)])
    embed.add_field(name="候補日（木〜水）", value=date_text, inline=False)
    
    registered_uids = get_registered_members(ch_id)
    mentions_text = create_member_mentions(registered_uids, interaction.guild_id)

    await interaction.response.send_message(embed=embed)
    message = await interaction.original_response()

    if mentions_text:
        await interaction.channel.send(f"📢 対象メンバー：{mentions_text}\n予定の回答をお願いします！")

    for i in range(len(date_strings)): await message.add_reaction(NUM_EMOJIS[i])
    save_schedule(ch_id, message.id, end_time, date_strings, display_boss_name, target_time)

    client.scheduler.add_job(aggregate_results, 'date', run_date=end_time, args=[ch_id, message.id, date_strings, display_boss_name, target_time], id=f"end_{ch_id}",replace_existing=True)
    remind_time = end_time - timedelta(days=1)
    if remind_time > datetime.datetime.now():
        client.scheduler.add_job(remind_members, 'date', run_date=remind_time, args=[ch_id, message.id, date_strings, display_boss_name], id=f"remind_{ch_id}")

@client.tree.command(name="commit", description="締め切り日時を無視して、今すぐ集計・確定処理を行います")
async def force_aggregate(interaction: discord.Interaction):
    ch_id = interaction.channel_id

    # 1. データベースから現在の進行中のスケジュールを取得
    row = get_schedule_by_channel(ch_id)
    if not row:
        if not interaction.response.is_done():
            await interaction.response.send_message("❌ このチャンネルに現在進行中の予定合わせはありません。", ephemeral=True)
        else:
            await interaction.followup.send("❌ このチャンネルに現在進行中の予定合わせはありません。", ephemeral=True)
        return

    # 2. 先にユーザーへ受付メッセージを返す（タイムアウト対策）
    if not interaction.response.is_done():
        await interaction.response.send_message("⌛ 締め切り日時を無視して、即時集計・確定処理を実行します...", ephemeral=True)
    else:
        await interaction.followup.send("⌛ 締め切り日時を無視して、即時集計・確定処理を実行します...", ephemeral=True)

    # 3. データのバラし処理
    ch_id, msg_id, deadline_str, dates_str, b_name, t_time, _ = row
    date_strings = dates_str.split(",")

    # 4. バックグラウンドで待機中だった自動タイマー（催促・集計）を解除
    if client.scheduler.get_job(f"end_{ch_id}"):
        client.scheduler.remove_job(f"end_{ch_id}")
    if client.scheduler.get_job(f"remind_{ch_id}"):
        client.scheduler.remove_job(f"remind_{ch_id}")

    # 5. 自動集計システムを今すぐ直接叩き起こす
    await aggregate_results(ch_id, msg_id, date_strings, b_name, t_time)
    
# --- 1日前の自動催促システム ---
async def remind_members(channel_id, message_id, date_strings, boss_name):
    update_remind_status(channel_id, 1)
    channel = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
    if not channel: return
    try: message = await channel.fetch_message(message_id)
    except discord.NotFound: return

    registered_uids = get_registered_members(channel_id)
    if not registered_uids: return

    voted_uids = set()
    for emoji in NUM_EMOJIS[:len(date_strings)]:
        reaction = discord.utils.get(message.reactions, emoji=emoji)
        if reaction:
            async for user in reaction.users():
                if not user.bot: voted_uids.add(user.id)

    if channel.guild.id in registered_uids:
        await channel.send(f"📢 @everyone 【{boss_name}】締め切り1日前になりました！投票をお願いします！⚔️\nhttps://discord.com/channels/{channel.guild.id}/{channel.id}/{message_id}")
    else:
        remind_targets = [uid for uid in registered_uids if uid not in voted_uids]
        if remind_targets:
            mention_text = " ".join([f"<@{uid}>" for uid in remind_targets])
            await channel.send(f"📢 【{boss_name}】締め切り1日前になりました！\n{mention_text}\n投票をお願いします！⚔️\nhttps://discord.com/channels/{channel.guild.id}/{channel.id}/{message_id}")


# --- 自動集計システム ---

async def aggregate_results(channel_id, message_id, date_strings, boss_name, target_time):
    # 週次開始日を計算（Thursdayから始まるため）
    today = datetime.date.today()
    days_ahead = 3 - today.weekday()  # Thursday
    if days_ahead <= 0:
        days_ahead += 7
    week_start = today + datetime.timedelta(days=days_ahead)

    _, _, db_announce_id = get_boss_settings(channel_id)
    if db_announce_id:
        announce_channel = client.get_channel(db_announce_id) or await client.fetch_channel(db_announce_id)
    else:
        announce_channel = None
    origin_channel = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
    if not origin_channel: return
    if not announce_channel:
        announce_channel = origin_channel

    try: message = await origin_channel.fetch_message(message_id)
    except discord.NotFound:
        delete_schedule(channel_id)
        await announce_channel.send(f"⚠️ 【{boss_name}】のメッセージが見つからなかったため、集計に失敗しました。")
        return

    registered_uids = get_registered_members(channel_id)

    results = []
    for i, emoji in enumerate(NUM_EMOJIS[:len(date_strings)]):
        reaction = discord.utils.get(message.reactions, emoji=emoji)
        voted_users = []
        if reaction:
            async for u in reaction.users():
                if not u.bot: voted_users.append(u.id)
        results.append({
            "date": date_strings[i],
            "votes": len(voted_users),
            "users": voted_users,
            "index": i
        })

    occupied_datetimes = set()
    async for msg in announce_channel.history(limit=50):
        if msg.author == client.user and "確定しました！" in msg.content:
            match = re.search(r"【\s*(\d{2}/\d{2}\(.+?\))\s+(\d{2}:\d{2})\s*】", msg.content)
            if match: occupied_datetimes.add(f"{match.group(1)} {match.group(2)}")

    available_results = [r for r in results if f"{r['date']} {target_time}" not in occupied_datetimes]
    if not available_results: available_results = results

    available_results.sort(key=lambda x: (-x["votes"], x["index"]))
    max_votes = available_results[0]["votes"]

    if max_votes == 0:
        delete_schedule(channel_id)
        mentions = create_member_mentions(registered_uids, origin_channel.guild.id)
        member_line = f"👥 対象メンバー：{mentions}\n" if mentions else ""
        await announce_channel.send(f"🔒 **【集計結果：{boss_name}】**\n{member_line}締め切り時間を迎えましたが、投票がありませんでした。")
        return

    top_choices = [r for r in available_results if r["votes"] == max_votes]

    all_present_choices = []
    for choice in top_choices:
        is_all_present = True
        for member_id in registered_uids:
            if member_id == origin_channel.guild.id: continue
            if member_id not in choice["users"]:
                is_all_present = False
                break
        if is_all_present:
            all_present_choices.append(choice)

    mentions_text = create_member_mentions(registered_uids, origin_channel.guild.id)
    member_line = f"👥 対象メンバー：{mentions_text}\n" if mentions_text else ""

    if all_present_choices:
        final_choice = all_present_choices[0]
        delete_schedule(channel_id)
        is_fallback = final_choice["date"] != results[0]["date"]
        fallback_text = " ⚠️（他ボスと日時重複のため次点を採用）" if is_fallback else ""

        # 総取り担当情報取得
        drop_info = get_drop_management(channel_id)
        raider_line = ""
        if drop_info:
            _, next_raider_id, _, _, _, _ = drop_info
            if drop_info[0]:  # total_raider_id が設定されていれば
                raider_member = origin_channel.guild.get_member(drop_info[0]) if origin_channel else None
                raider_name = raider_member.display_name if raider_member else f"ユーザー{drop_info[0]}"
                if next_raider_id:
                    next_member = origin_channel.guild.get_member(next_raider_id) if origin_channel else None
                    next_name = next_member.display_name if next_member else f"ユーザー{next_raider_id}"
                    raider_line = f"\n🎮 総取り担当： @{raider_name} (@{next_name})"

        raider_line_final = ""
        if drop_info and drop_info[0]:
            raider_member = origin_channel.guild.get_member(drop_info[0]) if origin_channel and origin_channel.guild else None
            raider_name = raider_member.display_name if raider_member else f"ユーザー{drop_info[0]}"

            if drop_info[3]:  # reason がある場合（不慮）
                raider_line_final = f"⚠️ 担当者不在: @{raider_name}\n"
                if drop_info[1]:  # next_week_raider_id
                    next_member = origin_channel.guild.get_member(drop_info[1]) if origin_channel and origin_channel.guild else None
                    next_name = next_member.display_name if next_member else f"ユーザー{drop_info[1]}"
                    raider_line_final += f"🎮 次週総取り: @{next_name}"
            else:
                if next_raider_id:
                    next_member = origin_channel.guild.get_member(next_raider_id) if origin_channel and origin_channel.guild else None
                    next_name = next_member.display_name if next_member else f"ユーザー{next_raider_id}"
                    raider_line_final = f"🎮 総取り担当: @{raider_name} (@{next_name})"
                else:
                    raider_line_final = f"🎮 総取り担当: @{raider_name}"

        await announce_channel.send(
            f"🎉 **【日程確定のお知らせ】**\n"
            f"**【 {boss_name} 】** の予定が以下の日時に確定しました！{fallback_text}\n\n"
            f"⏰ 確定日時： **【 {final_choice['date']} {target_time} 】**\n"
            f"📊 回答数： {final_choice['votes']}名\n"
            f"{member_line}"
            f"{raider_line_final}\n"
            f"メンバーの皆さんは時間の確認と確保をお願いします！⚔️"
        )
        return

    def get_missing_names(choice):
        missing = []
        for uid in registered_uids:
            if uid == origin_channel.guild.id: continue
            if uid not in choice["users"]:
                member_obj = origin_channel.guild.get_member(uid)
                missing.append(member_obj.display_name if member_obj else f"不明なユーザー({uid})")
        return "、".join(missing) if missing else "一部のメンバー"

    if len(top_choices) == 1:
        final_choice = top_choices[0]
        missing_names = get_missing_names(final_choice)
        
        view = ConfirmationView(channel_id, boss_name, target_time, final_choice, registered_uids)
        await announce_channel.send(
            content=f"📢 {mentions_text}\n⚠️ **【確定保留：{boss_name}】**\n"
                    f"最有力候補の **{final_choice['date']} {target_time}** は **[{missing_names}]** さんが参加できませんが、このまま確定しますか？",
            view=view
        )
    else:
        view = MultiChoiceView(channel_id, boss_name, target_time, top_choices, registered_uids)
        choices_text = "\n".join([f"・{c['date']} {target_time} (スタンプ:{c['votes']}個)" for c in top_choices])
        confirm_msg = await announce_channel.send(
            content=f"📢 {mentions_text}\n⚠️ **【確定保留・日程競合：{boss_name}】**\n"
                    f"以下の最有力候補日が同数ですが、全員が揃っている日程がありません。\n"
                    f"{choices_text}\n"
                    f"日程を選択するか、抽選ボタンを押してください。",
            view=view
        )

    # 総取り報告ボタンを追加（総取り担当者がチャンネルの場合のみ）
    drop_info = get_drop_management(channel_id)
    if drop_info and drop_info[0]:  # total_raider_id がいる場合
        # 総取り担当者が確定通知を送ったチャンネルか確認
        raider_id = drop_info[0]
        # week_startは関数冒頭で計算済み
        raider_week_start = drop_info[5] if len(drop_info) > 5 else datetime.date.today().isoformat()
        report_view = DropReportView(channel_id, raider_id, raider_week_start)
        await announce_channel.send(
            f"📢 {create_member_mentions([raider_id], origin_channel.guild.id) if origin_channel else ''}"
            f"\n🎮 **総取り報告** @:{raider_id if raider_id != origin_channel.guild.id else '担当者'}",
            view=report_view
        )


# --- 総取り報告View ---
class DropReportView(discord.ui.View):
    def __init__(self, channel_id, raider_id, week_start):
        super().__init__(timeout=None)
        self.channel_id = channel_id
        self.raider_id = raider_id
        self.week_start = week_start

    @discord.ui.button(label="🎁 拾えた", style=discord.ButtonStyle.success, custom_id="persistent_drop_success")
    async def drop_success(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.raider_id:
            if not interaction.response.is_done():
                await interaction.response.send_message("❌ 担当者のみが報告できます。", ephemeral=True)
            else:
                await interaction.followup.send("❌ 担当者のみが報告できます。", ephemeral=True)
            return

        save_drop_report(self.raider_id, self.week_start, "success")

        # 高額ドロップ品リスト取得
        items = get_drop_items(self.channel_id)
        if items:
            # 販売モーダルを表示（send_message後のsend_modalは不可のため、この段階でモーダル表示）
            modal = DropSellModal(self.channel_id, self.raider_id, self.week_start, items)
            await interaction.response.send_modal(modal)
        else:
            await interaction.response.send_message("✅ 拾いましたと報告しました。", ephemeral=True)

    @discord.ui.button(label="❌ 拾えなかった", style=discord.ButtonStyle.danger, custom_id="persistent_drop_fail")
    async def drop_fail(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.raider_id:
            if not interaction.response.is_done():
                await interaction.response.send_message("❌ 担当者のみが報告できます。", ephemeral=True)
            else:
                await interaction.followup.send("❌ 担当者のみが報告できます。", ephemeral=True)
            return

        save_drop_report(self.raider_id, self.week_start, "failed")
        if not interaction.response.is_done():
            await interaction.response.send_message("✅ 拾えなかったと報告しました。", ephemeral=True)
        else:
            await interaction.followup.send("✅ 拾えなかったと報告しました。", ephemeral=True)


class DropSellModal(discord.ui.Modal, title="販売情報登録"):
    def __init__(self, channel_id, raider_id, week_start, items):
        super().__init__()
        self.channel_id = channel_id
        self.raider_id = raider_id
        self.week_start = week_start
        self.items = items

        # ドロップ品選択用のプルダウン（モーダル内では選択肢をテキスト入力で代替）
        item_text = "\\n".join([f"{i[0]}. {i[1]}" for i in items]) if items else "登録なし"

        self.item_input = discord.ui.TextInput(
            label="品名（品目番号を入力）",
            placeholder=item_text[:200] if item_text else "登録なし",
            style=discord.TextInputStyle.short,
            required=True,
            max_length=100
        )
        self.add_item(self.item_input)

        self.price = discord.ui.TextInput(
            label="手取り金額",
            placeholder="例: 50000",
            style=discord.TextInputStyle.short,
            required=True
        )
        self.add_item(self.price)

        self.buyer_type = discord.ui.TextInput(
            label="買い手種別",
            placeholder="external または member",
            style=discord.TextInputStyle.short,
            required=True
        )
        self.add_item(self.buyer_type)

        self.internal_buyer = discord.ui.TextInput(
            label="メンバー内買取の場合：買い手ユーザーID",
            placeholder="指定しない場合は空欄",
            style=discord.TextInputStyle.short,
            required=False
        )
        self.add_item(self.internal_buyer)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            # 品名からアイテムIDを検索
            item_name = self.item_input.value
            item_id = None
            for item in self.items:
                if item[1] == item_name:
                    item_id = item[0]
                    break

            if not item_id:
                if not interaction.response.is_done():
                    await interaction.response.send_message("❌ 指定の品名は見つかりませんでした。", ephemeral=True)
                else:
                    await interaction.followup.send("❌ 指定の品名は見つかりませんでした。", ephemeral=True)
                return

            sale_price = int(self.price.value)
            buyer_type = self.buyer_type.value.lower()

            buyer_id = None
            is_internal = False
            if buyer_type == "member" and self.internal_buyer.value:
                buyer_id = int(self.internal_buyer.value)
                is_internal = True

            save_drop_earning(self.channel_id, item_id, self.raider_id, self.week_start, sale_price, buyer_type, buyer_id, is_internal)

            # 配分配信チャンネルで通知
            drop_config = get_drop_management(self.channel_id)
            announce_channel = None
            if drop_config and drop_config[4]:  # announce_channel_id
                announce_channel = client.get_channel(drop_config[4]) or await client.fetch_channel(drop_config[4])

            if announce_channel:
                members = get_registered_members(self.channel_id)
                member_mentions = create_member_mentions([m for m in members if m != self.raider_id and m != (buyer_id if buyer_type == "member" else None)], interaction.guild.id if interaction.guild else 0)

                await announce_channel.send(
                    f"📢 **【分配】{item_name}**\n"
                    f"💰 手取り金額: {sale_price}円\n"
                    f"1人当たり: {sale_price // max(1, len([m for m in members if m != self.raider_id]))}円\n"
                    f"支払い元: {member_mentions}\n"
                    f"支払い先: <@{self.raider_id}> ({sale_price}円)"
                )

            if not interaction.response.is_done():
                await interaction.response.send_message("✅ 販売情報を登録しました。", ephemeral=True)
            else:
                await interaction.followup.send("✅ 販売情報を登録しました。", ephemeral=True)
        except Exception as e:
            if not interaction.response.is_done():
                await interaction.response.send_message(f"❌ 登録エラー: {e}", ephemeral=True)
            else:
                await interaction.followup.send(f"❌ 登録エラー: {e}", ephemeral=True)

import traceback

@client.tree.error
async def on_app_command_error(interaction, error):
    print("===== COMMAND ERROR =====")
    traceback.print_exception(
        type(error),
        error,
        error.__traceback__
    )
    print("=========================")

    # Unknown interaction (404/10062) の特殊処理
    if isinstance(error, discord.errors.NotFound) and "Unknown interaction" in str(error):
        return  # 既に期限切れのインタラクションは無視

    # interactionオブジェクト自体が無効化されている場合の対策
    try:
        if interaction.response.is_done():
            await interaction.followup.send(
                "❌ コマンド実行中にエラーが発生しました。",
                ephemeral=True
            )
        else:
            await interaction.response.send_message(
                "❌ コマンド実行中にエラーが発生しました。",
                ephemeral=True
            )
    except discord.errors.NotFound:
        # interaction自体が期限切れの場合は無視
        pass
    except Exception:
        pass


# 補足: 永続Viewは48時間で期限切れになります
# 長時間稼働させる場合は、定期的な再登録を検討してください

if __name__ == "__main__":
    try:
        client.run(TOKEN)
    except Exception as e:
        print("===== FATAL ERROR =====")
        traceback.print_exc()
        print("=======================")