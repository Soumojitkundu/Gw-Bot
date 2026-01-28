import json
import time
import sqlite3
import logging
from typing import List, Optional, Tuple

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ChatMember,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("giveaway-bot")

# =========================
# CONFIG (EDIT THESE)
# =========================
BOT_TOKEN = "8405995333:AAH2AKp5F6XmipKH_FVTOYij5kcIgkskavg"  # <-- put your NEW token here (revoke old one)
DB_PATH = "giveaways.db"

GW_CHAT_ID = -1003866769479
GW_CHAT_LINK = "https://t.me/TheCouncilChat"

# =========================
# DB
# =========================
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = db()
    c = conn.cursor()
    c.execute("""
    CREATE TABLE IF NOT EXISTS giveaways (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER NOT NULL,
        post_chat_id INTEGER NOT NULL,
        post_message_id INTEGER NOT NULL,
        image_file_id TEXT,
        amount_text TEXT NOT NULL,
        description TEXT NOT NULL,
        channels_json TEXT NOT NULL,
        end_ts INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        winner_user_id INTEGER,
        winner_username TEXT
    )
    """)
    c.execute("""
    CREATE TABLE IF NOT EXISTS participants (
        gw_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        username TEXT,
        first_name TEXT,
        joined_ts INTEGER NOT NULL,
        PRIMARY KEY (gw_id, user_id)
    )
    """)
    conn.commit()
    conn.close()

def add_participant(gw_id: int, user_id: int, username: str, first_name: str) -> bool:
    conn = db()
    c = conn.cursor()
    try:
        c.execute(
            "INSERT INTO participants (gw_id, user_id, username, first_name, joined_ts) VALUES (?, ?, ?, ?, ?)",
            (gw_id, user_id, username, first_name, int(time.time()))
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()

def participant_count(gw_id: int) -> int:
    conn = db()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) AS cnt FROM participants WHERE gw_id = ?", (gw_id,))
    row = c.fetchone()
    conn.close()
    return int(row["cnt"])

def get_gw(gw_id: int):
    conn = db()
    c = conn.cursor()
    c.execute("SELECT * FROM giveaways WHERE id = ?", (gw_id,))
    row = c.fetchone()
    conn.close()
    return row

def set_gw_status(gw_id: int, status: str):
    conn = db()
    c = conn.cursor()
    c.execute("UPDATE giveaways SET status = ? WHERE id = ?", (status, gw_id))
    conn.commit()
    conn.close()

def set_winner(gw_id: int, user_id: int, username: Optional[str]):
    conn = db()
    c = conn.cursor()
    c.execute(
        "UPDATE giveaways SET winner_user_id = ?, winner_username = ? WHERE id = ?",
        (user_id, username, gw_id)
    )
    conn.commit()
    conn.close()

def list_participants(gw_id: int) -> List[sqlite3.Row]:
    conn = db()
    c = conn.cursor()
    c.execute("SELECT * FROM participants WHERE gw_id = ?", (gw_id,))
    rows = c.fetchall()
    conn.close()
    return rows

# =========================
# HELPERS
# =========================
def fmt_remaining(end_ts: int) -> str:
    rem = max(0, end_ts - int(time.time()))
    days = rem // 86400
    rem %= 86400
    hours = rem // 3600
    rem %= 3600
    minutes = rem // 60
    seconds = rem % 60
    return f"{days}d : {hours}h : {minutes}m : {seconds}s"

def normalize_chat_ref(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return ""
    if s.startswith("https://t.me/"):
        return s
    if s.startswith("@"):
        return s
    return "@" + s

def build_caption(gw_row) -> str:
    gw_id = gw_row["id"]
    amt = gw_row["amount_text"]
    desc = gw_row["description"]
    chans = json.loads(gw_row["channels_json"])
    end_ts = gw_row["end_ts"]
    status = gw_row["status"]
    pc = participant_count(gw_id)

    lines = []
    lines.append(f"🎉 <b>GIVEAWAY</b>  <code>#{gw_id}</code>")
    lines.append("")
    lines.append(f"💰 <b>Amount:</b> {amt}")
    lines.append(f"📝 <b>Description:</b> {desc}")
    lines.append("")
    lines.append("✅ <b>Join required:</b>")
    if chans:
        for i, ch in enumerate(chans, 1):
            lines.append(f"• {i}) {ch}")
    else:
        lines.append("• (No join required)")
    lines.append("")
    lines.append(f"👥 <b>Participants:</b> {pc}")

    if status == "active":
        lines.append(f"⏳ <b>Ends in:</b> {fmt_remaining(end_ts)}")
        lines.append("")
        lines.append("👇 Tap <b>Participate</b> to enter")
    else:
        winner_username = gw_row["winner_username"]
        lines.append("")
        lines.append("🛑 <b>Giveaway Ended</b>")
        if winner_username:
            lines.append(f"🏆 <b>Winner:</b> {winner_username}")
        else:
            lines.append("🏆 <b>Winner:</b> (not picked yet)")

    return "\n".join(lines)

def participate_keyboard(bot_username: str, gw_id: int) -> InlineKeyboardMarkup:
    url = f"https://t.me/{bot_username}?start=gw_{gw_id}"
    return InlineKeyboardMarkup([[InlineKeyboardButton("✅ Participate", url=url)]])

def ended_keyboard() -> Optional[InlineKeyboardMarkup]:
    return None

async def is_admin_of_fixed_chat(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    try:
        m = await context.bot.get_chat_member(GW_CHAT_ID, user_id)
        return m.status in ("administrator", "creator")
    except Exception:
        return False

async def is_member_of_required(
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int,
    req_list: List[str]
) -> Tuple[bool, List[str]]:
    missing = []
    for ref in req_list:
        chat_ref = ref

        # Convert https://t.me/username -> @username
        if chat_ref.startswith("https://t.me/") and "/+" not in chat_ref:
            username = chat_ref.replace("https://t.me/", "").split("?")[0].strip("/").strip()
            if username:
                chat_ref = "@" + username

        # Private invite links can't be checked reliably
        if "t.me/+" in chat_ref or "/+" in chat_ref:
            missing.append(ref + " (use @username for verification)")
            continue

        try:
            member = await context.bot.get_chat_member(chat_ref, user_id)
            if member.status in (ChatMember.LEFT, ChatMember.BANNED):
                missing.append(ref)
        except Exception:
            missing.append(ref)
    return (len(missing) == 0, missing)

# =========================
# JOBS
# =========================
async def refresh_gw_post(context: ContextTypes.DEFAULT_TYPE, gw_id: int):
    gw = get_gw(gw_id)
    if not gw:
        return

    caption = build_caption(gw)
    chat_id = gw["post_chat_id"]
    msg_id = gw["post_message_id"]

    try:
        if gw["status"] == "active":
            bot_username = (await context.bot.get_me()).username
            kb = participate_keyboard(bot_username, gw_id)
        else:
            kb = ended_keyboard()

        await context.bot.edit_message_caption(
            chat_id=chat_id,
            message_id=msg_id,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=kb
        )
    except Exception as e:
        log.warning("Failed to edit giveaway post: %s", e)

async def job_update_countdown(context: ContextTypes.DEFAULT_TYPE):
    gw_id = context.job.data["gw_id"]
    gw = get_gw(gw_id)
    if not gw or gw["status"] != "active":
        return
    await refresh_gw_post(context, gw_id)

async def job_end_check(context: ContextTypes.DEFAULT_TYPE):
    gw_id = context.job.data["gw_id"]
    gw = get_gw(gw_id)
    if not gw or gw["status"] != "active":
        return
    if int(time.time()) >= int(gw["end_ts"]):
        set_gw_status(gw_id, "ended")
        await refresh_gw_post(context, gw_id)

def schedule_jobs(app: Application, gw_id: int):
    # Update every 60 seconds
    app.job_queue.run_repeating(
        job_update_countdown,
        interval=60,
        first=60,
        data={"gw_id": gw_id},
        name=f"tick_{gw_id}",
    )
    # End check
    app.job_queue.run_repeating(
        job_end_check,
        interval=30,
        first=10,
        data={"gw_id": gw_id},
        name=f"end_{gw_id}",
    )

# =========================
# GIVEAWAY CREATION (DM ONLY)
# =========================
ASK_IMAGE, ASK_AMOUNT, ASK_DESC, ASK_ENDMIN, ASK_CH_COUNT, ASK_CH_LINKS = range(6)

async def create_gw_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    chat = update.effective_chat

    if chat.type != "private":
        await update.message.reply_text("❌ Use this command in my DM only.")
        return ConversationHandler.END

    if not await is_admin_of_fixed_chat(context, user.id):
        await update.message.reply_text("❌ Admins of TheCouncilChat only.")
        return ConversationHandler.END

    # Ensure bot is admin in the fixed chat (so it can edit post + verify members)
    try:
        me = await context.bot.get_me()
        bm = await context.bot.get_chat_member(GW_CHAT_ID, me.id)
        if bm.status not in ("administrator", "creator"):
            await update.message.reply_text(
                "⚠️ Please add this bot to TheCouncilChat and make it ADMIN first:\n"
                f"{GW_CHAT_LINK}"
            )
            return ConversationHandler.END
    except Exception:
        await update.message.reply_text(
            "⚠️ Please add this bot to TheCouncilChat and make it ADMIN first:\n"
            f"{GW_CHAT_LINK}"
        )
        return ConversationHandler.END

    context.user_data.clear()
    context.user_data["owner_id"] = user.id
    context.user_data["post_chat_id"] = GW_CHAT_ID

    await update.message.reply_text("✅ Verified admin. Now send the giveaway IMAGE (as photo).")
    return ASK_IMAGE

async def ask_image(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.photo:
        await update.message.reply_text("Please send a PHOTO image.")
        return ASK_IMAGE

    context.user_data["image_file_id"] = update.message.photo[-1].file_id
    await update.message.reply_text("Now send the giveaway AMOUNT (example: 100 USDT / 0.2 SOL / ₹500).")
    return ASK_AMOUNT

async def ask_amount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    if not text:
        await update.message.reply_text("Send amount as text.")
        return ASK_AMOUNT
    context.user_data["amount_text"] = text
    await update.message.reply_text("Send the giveaway DESCRIPTION (short).")
    return ASK_DESC

async def ask_desc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    if not text:
        await update.message.reply_text("Send a short description.")
        return ASK_DESC
    context.user_data["description"] = text
    await update.message.reply_text("Send duration in MINUTES (example: 60 for 1 hour, 1440 for 1 day).")
    return ASK_ENDMIN

async def ask_endmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        minutes = int((update.message.text or "").strip())
        if minutes <= 0:
            raise ValueError
    except Exception:
        await update.message.reply_text("Send a valid number of minutes, like 60 or 1440.")
        return ASK_ENDMIN

    context.user_data["end_ts"] = int(time.time()) + minutes * 60
    await update.message.reply_text("How many channels/groups must users join? (number)")
    return ASK_CH_COUNT

async def ask_ch_count(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        n = int((update.message.text or "").strip())
        if n < 0 or n > 25:
            raise ValueError
    except Exception:
        await update.message.reply_text("Send a valid number (0 to 25).")
        return ASK_CH_COUNT

    context.user_data["ch_count"] = n
    context.user_data["channels"] = []

    if n == 0:
        return await finalize_create(update, context)

    await update.message.reply_text(
        "Now send channel/group usernames/links one by one.\n"
        "Best: public @username (example: @mychannel).\n"
        f"Send 1/{n}:"
    )
    return ASK_CH_LINKS

async def ask_ch_links(update: Update, context: ContextTypes.DEFAULT_TYPE):
    n = context.user_data["ch_count"]
    channels = context.user_data["channels"]

    ref = normalize_chat_ref((update.message.text or "").strip())
    if not ref:
        await update.message.reply_text("Send a valid @username or link.")
        return ASK_CH_LINKS

    channels.append(ref)
    context.user_data["channels"] = channels

    if len(channels) < n:
        await update.message.reply_text(f"Send {len(channels)+1}/{n}:")
        return ASK_CH_LINKS

    return await finalize_create(update, context)

async def finalize_create(update: Update, context: ContextTypes.DEFAULT_TYPE):
    owner_id = context.user_data["owner_id"]
    post_chat_id = context.user_data["post_chat_id"]
    image_file_id = context.user_data["image_file_id"]
    amount_text = context.user_data["amount_text"]
    description = context.user_data["description"]
    channels = context.user_data.get("channels", [])
    end_ts = context.user_data["end_ts"]

    # Create DB row (post_message_id updated after sending)
    conn = db()
    c = conn.cursor()
    c.execute("""
        INSERT INTO giveaways (owner_id, post_chat_id, post_message_id, image_file_id, amount_text, description, channels_json, end_ts, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')
    """, (owner_id, post_chat_id, 0, image_file_id, amount_text, description, json.dumps(channels), end_ts))
    gw_id = c.lastrowid
    conn.commit()
    conn.close()

    bot_username = (await context.bot.get_me()).username
    caption = build_caption(get_gw(gw_id))

    msg = await context.bot.send_photo(
        chat_id=post_chat_id,
        photo=image_file_id,
        caption=caption,
        parse_mode=ParseMode.HTML,
        reply_markup=participate_keyboard(bot_username, gw_id),
    )

    conn = db()
    c = conn.cursor()
    c.execute("UPDATE giveaways SET post_message_id = ? WHERE id = ?", (msg.message_id, gw_id))
    conn.commit()
    conn.close()

    schedule_jobs(context.application, gw_id)

    await update.message.reply_text(f"✅ Giveaway created! ID: {gw_id}")
    return ConversationHandler.END

async def cancel_create(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Cancelled.")
    return ConversationHandler.END

# =========================
# PARTICIPATE (DM via deep link)
# =========================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if not args:
        await update.message.reply_text("Hi! Use the Participate button from a giveaway post to enter.")
        return

    token = args[0].strip()
    if not token.startswith("gw_"):
        await update.message.reply_text("Invalid start link.")
        return

    try:
        gw_id = int(token.replace("gw_", ""))
    except Exception:
        await update.message.reply_text("Invalid giveaway ID.")
        return

    gw = get_gw(gw_id)
    if not gw:
        await update.message.reply_text("Giveaway not found.")
        return
    if gw["status"] != "active":
        await update.message.reply_text("This giveaway already ended.")
        return

    user = update.effective_user
    req_list = json.loads(gw["channels_json"])

    ok, missing = await is_member_of_required(context, user.id, req_list)
    if not ok:
        buttons = []
        for ch in req_list:
            if ch.startswith("@"):
                url = f"https://t.me/{ch[1:]}"
            elif ch.startswith("https://t.me/"):
                url = ch
            else:
                url = "https://t.me/"
            buttons.append([InlineKeyboardButton(f"Join {ch}", url=url)])

        buttons.append([InlineKeyboardButton("🔄 I Joined, Check Again", callback_data=f"recheck:{gw_id}")])

        txt = "❌ You must join all required channels/groups first:\n\n"
        txt += "\n".join([f"• {x}" for x in missing])
        await update.message.reply_text(txt, reply_markup=InlineKeyboardMarkup(buttons))
        return

    inserted = add_participant(
        gw_id=gw_id,
        user_id=user.id,
        username=("@"+user.username) if user.username else (user.first_name or "User"),
        first_name=user.first_name or ""
    )

    if not inserted:
        await update.message.reply_text("✅ You are already entered in this giveaway.")
        return

    # Notify ONLY the giveaway creator (owner) in DM
    owner_id = int(gw["owner_id"])
    uname = ("@"+user.username) if user.username else (user.first_name or "User")
    await context.bot.send_message(
        chat_id=owner_id,
        text=f"✅ {uname} joined giveaway <code>#{gw_id}</code> successfully.",
        parse_mode=ParseMode.HTML
    )

    await refresh_gw_post(context, gw_id)
    await update.message.reply_text("✅ You have successfully entered the giveaway! Good luck 🍀")

async def recheck_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    try:
        _, gw_id_str = q.data.split(":")
        gw_id = int(gw_id_str)
    except Exception:
        await q.message.reply_text("Invalid request.")
        return

    gw = get_gw(gw_id)
    if not gw or gw["status"] != "active":
        await q.message.reply_text("Giveaway not found or already ended.")
        return

    user = update.effective_user
    req_list = json.loads(gw["channels_json"])

    ok, missing = await is_member_of_required(context, user.id, req_list)
    if not ok:
        await q.message.reply_text("❌ Still missing:\n" + "\n".join([f"• {x}" for x in missing]))
        return

    inserted = add_participant(
        gw_id=gw_id,
        user_id=user.id,
        username=("@"+user.username) if user.username else (user.first_name or "User"),
        first_name=user.first_name or ""
    )

    if not inserted:
        await q.message.reply_text("✅ You are already entered.")
        return

    # Notify ONLY the giveaway creator
    owner_id = int(gw["owner_id"])
    uname = ("@"+user.username) if user.username else (user.first_name or "User")
    await context.bot.send_message(
        chat_id=owner_id,
        text=f"✅ {uname} joined giveaway <code>#{gw_id}</code> successfully.",
        parse_mode=ParseMode.HTML
    )

    await refresh_gw_post(context, gw_id)
    await q.message.reply_text("✅ Successfully entered! Good luck 🍀")

# =========================
# ADMIN COMMANDS (fixed chat admins only)
# =========================
async def pick_winner_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat and update.effective_chat.type != "private":
        await update.message.reply_text("❌ Use this in DM only.")
        return
    if not await is_admin_of_fixed_chat(context, update.effective_user.id):
        await update.message.reply_text("❌ Admins only.")
        return

    try:
        gw_id = int(context.args[0])
    except Exception:
        await update.message.reply_text("Usage: /pick_winner_Classy <gw_id>")
        return

    gw = get_gw(gw_id)
    if not gw:
        await update.message.reply_text("Giveaway not found.")
        return

    parts = list_participants(gw_id)
    if not parts:
        await update.message.reply_text("No participants yet.")
        return

    import random
    w = random.choice(parts)
    winner_username = w["username"] or w["first_name"] or "Winner"

    set_winner(gw_id, int(w["user_id"]), winner_username)
    if gw["status"] == "active":
        set_gw_status(gw_id, "ended")

    await refresh_gw_post(context, gw_id)
    await update.message.reply_text(f"🏆 Winner picked: {winner_username}")

async def set_winner_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat and update.effective_chat.type != "private":
        await update.message.reply_text("❌ Use this in DM only.")
        return
    if not await is_admin_of_fixed_chat(context, update.effective_user.id):
        await update.message.reply_text("❌ Admins only.")
        return

    if len(context.args) < 2:
        await update.message.reply_text("Usage: /set_winner_Classy <gw_id> @username")
        return

    try:
        gw_id = int(context.args[0])
    except Exception:
        await update.message.reply_text("Invalid giveaway ID.")
        return

    target = context.args[1].strip().lower()
    if not target.startswith("@"):
        await update.message.reply_text("Send username like @someone")
        return

    gw = get_gw(gw_id)
    if not gw:
        await update.message.reply_text("Giveaway not found.")
        return

    parts = list_participants(gw_id)
    match = next((p for p in parts if (p["username"] or "").lower() == target), None)
    if not match:
        await update.message.reply_text("That user is not in the participant list.")
        return

    set_winner(gw_id, int(match["user_id"]), match["username"])
    if gw["status"] == "active":
        set_gw_status(gw_id, "ended")

    await refresh_gw_post(context, gw_id)
    await update.message.reply_text(f"🏆 Winner set: {match['username']}")

async def end_gw_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat and update.effective_chat.type != "private":
        await update.message.reply_text("❌ Use this in DM only.")
        return
    if not await is_admin_of_fixed_chat(context, update.effective_user.id):
        await update.message.reply_text("❌ Admins only.")
        return

    try:
        gw_id = int(context.args[0])
    except Exception:
        await update.message.reply_text("Usage: /end_gw_Classy <gw_id>")
        return

    gw = get_gw(gw_id)
    if not gw:
        await update.message.reply_text("Giveaway not found.")
        return
    if gw["status"] != "active":
        await update.message.reply_text("Already ended.")
        return

    set_gw_status(gw_id, "ended")
    await refresh_gw_post(context, gw_id)
    await update.message.reply_text("✅ Giveaway ended.")

# =========================
# MAIN
# =========================
def main():
    if not BOT_TOKEN or "PASTE_NEW_TOKEN_HERE" in BOT_TOKEN:
        raise RuntimeError("Set BOT_TOKEN at the top of the file.")

    init_db()

    app = Application.builder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("create_gw_Classy", create_gw_start)],
        states={
            ASK_IMAGE: [MessageHandler(filters.PHOTO, ask_image)],
            ASK_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_amount)],
            ASK_DESC: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_desc)],
            ASK_ENDMIN: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_endmin)],
            ASK_CH_COUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_ch_count)],
            ASK_CH_LINKS: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_ch_links)],
        },
        fallbacks=[CommandHandler("cancel", cancel_create)],
        allow_reentry=True,
    )

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CallbackQueryHandler(recheck_cb, pattern=r"^recheck:\d+$"))

    app.add_handler(conv)

    app.add_handler(CommandHandler("pick_winner_Classy", pick_winner_cmd))
    app.add_handler(CommandHandler("set_winner_Classy", set_winner_cmd))
    app.add_handler(CommandHandler("end_gw_Classy", end_gw_cmd))

    log.info("Bot running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
