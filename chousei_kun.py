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
        await self.tree.sync()
        self.scheduler.start()
        
        # ⚠️ 永続Viewの再登録
        self.add_view(ConfirmationView(0, "", "", {}, []))
        self.add_view(MultiChoiceView(0, "", "", [], []))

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
    try:
        cursor.execute("ALTER TABLE schedules ADD COLUMN remind_sent INTEGER DEFAULT 0")
    except sqlite3.OperationalError:
        pass

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS members (
            channel_id INTEGER,
            user_id INTEGER,
            PRIMARY KEY (channel_id, user_id)
        )
    """)
    
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS boss_settings (
            channel_id INTEGER PRIMARY KEY,
            default_time TEXT,
            default_boss_name TEXT
        )
    """)
    try:
        cursor.execute("ALTER TABLE boss_settings ADD COLUMN default_boss_name TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        cursor.execute("ALTER TABLE boss_settings ADD COLUMN announce_channel_id INTEGER")
    except sqlite3.OperationalError:
        pass
        
    conn.commit()
    conn.close()

def save_boss_settings(channel_id, default_time=None, default_boss_name=None, announce_channel_id=None):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO boss_settings (channel_id, default_time, default_boss_name, announce_channel_id)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(channel_id) DO UPDATE SET
            default_time = COALESCE(?, default_time),
            default_boss_name = COALESCE(?, default_boss_name),
            announce_channel_id = COALESCE(?, announce_channel_id)
    """, (channel_id, default_time, default_boss_name, announce_channel_id,
          default_time, default_boss_name, announce_channel_id))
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

    async def _load_context_if_persistent(self, interaction: discord.Interaction) -> bool:
        if self.channel_id == 0:
            row = get_schedule_by_channel(interaction.channel_id)
            if not row:
                await interaction.response.edit_message(content="❌ この予定はすでに確定済みか、データが存在しません。", view=None)
                return False
            self.channel_id, _, _, _, self.boss_name, self.target_time, _ = row
            self.registered_uids = get_registered_members(self.channel_id)
        return True

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await self._load_context_if_persistent(interaction): return False
        if interaction.user.id not in self.registered_uids and interaction.guild.id not in self.registered_uids:
            await interaction.response.send_message("❌ あなたはこのボスの登録メンバーではないため、操作できません。", ephemeral=True)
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

        if top_choices:
            for i, choice in enumerate(top_choices[:4]):
                btn = discord.ui.Button(label=f"{choice['date']} で確定", style=discord.ButtonStyle.primary, custom_id=f"p_multi_select_{i}")
                btn.callback = self.make_callback(choice['date'])
                self.add_item(btn)

    async def _load_context_if_persistent(self, interaction: discord.Interaction) -> bool:
        if self.channel_id == 0:
            row = get_schedule_by_channel(interaction.channel_id)
            if not row:
                await interaction.response.edit_message(content="❌ この予定はすでに確定済みか、データが存在しません。", view=None)
                return False
            self.channel_id, _, _, dates_str, self.boss_name, self.target_time, _ = row
            self.registered_uids = get_registered_members(self.channel_id)
            self.top_choices = []
            for line in interaction.message.content.split("\n"):
                if line.startswith("・"):
                    d_match = re.search(r"・(.+?)\s+", line)
                    if d_match: self.top_choices.append({"date": d_match.group(1)})
        return True

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await self._load_context_if_persistent(interaction): return False
        if interaction.user.id not in self.registered_uids and interaction.guild.id not in self.registered_uids:
            await interaction.response.send_message("❌ あなたはこのボスの登録メンバーではないため、操作できません。", ephemeral=True)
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
    await interaction.response.send_message(f"✅ このチャンネルの対象として登録を完了しました！", ephemeral=True)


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

    await interaction.response.send_message(embed=embed)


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
        await interaction.response.send_message("❌ このチャンネルに現在進行中の予定合わせはありません。", ephemeral=True)
        return

    # 2. 先にユーザーへ受付メッセージを返す（タイムアウト対策）
    await interaction.response.send_message("⌛ 締め切り日時を無視して、即時集計・確定処理を実行します...", ephemeral=True)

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

        await announce_channel.send(
            f"🎉 **【日程確定のお知らせ】**\n"
            f"**【 {boss_name} 】** の予定が以下の日時に確定しました！{fallback_text}\n\n"
            f"⏰ 確定日時： **【 {final_choice['date']} {target_time} 】**\n"
            f"📊 回答数： {final_choice['votes']}名\n"
            f"{member_line}\n"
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
        await announce_channel.send(
            content=f"📢 {mentions_text}\n⚠️ **【確定保留・日程競合：{boss_name}】**\n"
                    f"以下の最有力候補日が同数ですが、全員が揃っている日程がありません。\n"
                    f"{choices_text}\n"
                    f"日程を選択するか、抽選ボタンを押してください。",
            view=view
        )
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
    except Exception:
        pass
    
if __name__ == "__main__":
    try:
        client.run(TOKEN)
    except Exception as e:
        print("===== FATAL ERROR =====")
        traceback.print_exc()
        print("=======================")