import logging
import os
from dataclasses import dataclass
from typing import Dict, Set

from dotenv import load_dotenv
from telegram import Update, Message, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import ChatMigrated, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


logging.basicConfig(
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

load_dotenv()


BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID")

if not BOT_TOKEN or not ADMIN_CHAT_ID:
    raise SystemExit("Set TELEGRAM_BOT_TOKEN and ADMIN_CHAT_ID environment variables")

ADMIN_CHAT_ID_INT = int(ADMIN_CHAT_ID)


@dataclass
class ForwardLink:
    user_chat_id: int
    user_message_id: int


link_by_admin_message: Dict[int, ForwardLink] = {}


class UserState:
    AWAITING_USER_ID = "awaiting_user_id"
    OPEN = "open"


user_state: Dict[int, str] = {}
closed_users: Set[int] = set()


def build_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("လိုင်းကျနေလို့ပါ(connection timeout)", callback_data="topic:connection")]]
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("Choose an option:", reply_markup=build_menu())


async def handle_menu_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()

    data = query.data or ""
    if data == "topic:connection":
        closed_users.discard(query.from_user.id)
        user_state[query.from_user.id] = UserState.AWAITING_USER_ID
        await query.message.reply_text(
            "စစ်ဆေးနိုင်ရန်အတွက် ကျေးဇူးပြုပြီး user_id ကို ပေးပေးပါရှင့်။ "
        )
    else:
        await query.message.reply_text("Please describe your request.")


async def handle_user_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return

    user = update.effective_user
    msg = update.effective_message
    state = user_state.get(user.id)

    # Safety: if somehow marked closed, force fresh start
    if user.id in closed_users and state == UserState.OPEN:
        user_state.pop(user.id, None)
        state = None

    if state is None:
        await msg.reply_text("Choose an option:", reply_markup=build_menu())
        return
    print(f"Received message from user {user.id} in state {state}: {msg.text}")
    if state == UserState.AWAITING_USER_ID:
        provided_user_id = msg.text or "(no user id provided)"
        header = (
            f"Connection problem from {user.full_name or user.username or 'user'} "
            f"(chat id: {user.id}) — reported user_id: {provided_user_id}"
        )
    else:
        header = (
            f"Follow-up from {user.full_name or user.username or 'user'} "
            f"(chat id: {user.id})"
        )
    try:
        forwarded: Message = await context.bot.send_message(
            chat_id=ADMIN_CHAT_ID_INT,
            text=f"{header}\n\n{msg.text_html}",
            parse_mode="HTML",
        )
    except ChatMigrated as exc:
        logger.error(
            "Admin chat migrated. Update ADMIN_CHAT_ID to %s", exc.new_chat_id
        )
        await msg.reply_text(
            "We're doing maintenance right now. Please try again in a bit."
        )
        return
    except TelegramError as exc:
        logger.exception("Failed to forward user message: %s", exc)
        await msg.reply_text(
            "We're doing maintenance right now. Please try again in a bit."
        )
        return

    user_state[user.id] = UserState.OPEN
    closed_users.discard(user.id)
    link_by_admin_message[forwarded.message_id] = ForwardLink(
        user_chat_id=msg.chat_id,
        user_message_id=msg.message_id,
    )

    await msg.reply_text(
        "ဝန်ဆောင်မှုကိုအသုံးပြုတဲ့အတွက် ကျေးဇူးတင်ပါတယ်။ အကြောင်းအရာကို adminထံ ပို့ပြီးဖြေကြားပေးပါမယ်ခင်ဗျ။"
        if state == UserState.AWAITING_USER_ID
        else "ခေတ္တစောင့်ပါ။ adminများမှ ဖြေကြားပေးပါမယ်ခင်ဗျ။"
    )
    logger.info("Forwarded message for user %s to admins (state=%s)", user.id, state)


async def handle_admin_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message or not message.reply_to_message:
        return

    original_id = message.reply_to_message.message_id
    link = link_by_admin_message.get(original_id)
    if not link:
        await message.reply_text("Cannot find the user for this reply.")
        return

    raw_text = message.text or ""
    text_html = message.text_html or ""
    stripped = raw_text.strip()
    print(f"Raw text {raw_text} -> Stripped text {stripped} ")
    is_solved = stripped.lower().startswith("solved")
    print(f"Admin reply to user {link.user_chat_id} (solved={is_solved}): {raw_text}")
    # Remove the solved prefix when sending to the user
    if is_solved:
        after_command = stripped.split(None, 1)[1] if len(stripped.split(None, 1)) > 1 else ""
        text_html = after_command

    await context.bot.send_message(
        chat_id=link.user_chat_id,
        text=("ဝန်ဆောင်မှုကိုအသုံးပြုတဲ့အတွက် ကျေးဇူးတင်ပါတယ်ရှင်။ " if is_solved else "Reply from admins:") + ("\n\n" + text_html if text_html else ""),
        parse_mode="HTML",
    )

    await message.reply_text("Sent to the user.")
    logger.info("Forwarded admin reply to user %s", link.user_chat_id)

    if is_solved:
        user_state.pop(link.user_chat_id, None)
        print(f"Marking session for user {link.user_chat_id} as solved and closed.")
        closed_users.add(link.user_chat_id)
        # remove all links for this user
        to_delete = [mid for mid, lnk in link_by_admin_message.items() if lnk.user_chat_id == link.user_chat_id]
        for mid in to_delete:
            link_by_admin_message.pop(mid, None)
        logger.info("Closed session for user %s via /solved", link.user_chat_id)


def main() -> None:
    application = Application.builder().token(BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CallbackQueryHandler(handle_menu_choice))
    application.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, handle_user_message)
    )
    application.add_handler(
        MessageHandler(
            filters.Chat(chat_id=ADMIN_CHAT_ID_INT) & filters.REPLY & ~filters.COMMAND,
            handle_admin_reply,
        )
    )

    logger.info("Bot is running. Waiting for updates...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
