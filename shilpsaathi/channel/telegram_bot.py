"""Telegram adapter: echoes text, stores media, and puts listings to the approval gate.

Normal photos (compressed by Telegram) are the default. Images sent as files are
also accepted and stored byte for byte.

With GEMINI_API_KEY set, photos followed by a voice note become a draft listing that the
Faithfulness Guard checks and the artisan approves, edits or rejects.

Run with: uv run python -m shilpsaathi.channel.telegram_bot
"""

import asyncio
import functools
import logging
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import TextIO

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.error import InvalidToken
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import BaseRequest

from shilpsaathi.agents.providers import build_model
from shilpsaathi.config import Config, ConfigError, load_config
from shilpsaathi.gate.content import ListingContent
from shilpsaathi.gate.db import open_database
from shilpsaathi.gate.service import Gate, Outcome, Refusal
from shilpsaathi.intake import Intake, Reply, read_back
from shilpsaathi.media import StoredMedia, image_extension, store_media

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SEND_GUIDE = "Send a photo or a voice note."
LATE_PHOTO = "Added to this item. Now answer my question above."
AI_OFF = "AI intake is off: photos and voice notes are only stored."
NEXT_STEP = "Send more photos, or a voice note about this item."
# The Bot API will not let a bot download a larger file.
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024

# M1 stands in for the AI steps with one made-up listing. The price is not based on any data.
DEMO_LISTING = ListingContent(
    maker_name="Demo Artisan (test persona)",
    title="Palm-leaf basket (demo listing)",
    story="This is made-up demo text. I weave these baskets at home from palm leaf.",
    price_low_inr=400,
    price_high_inr=550,
)
REFUSALS = {
    Refusal.UNKNOWN_BUTTON: "I don't recognise that button. Nothing changed.",
    Refusal.NOT_OWNER: "Only the artisan who owns this listing can decide. Nothing changed.",
    Refusal.SUPERSEDED: "This listing has changed since that message. Nothing changed.",
    Refusal.ALREADY_DECIDED: "You already decided on this listing. Nothing changed.",
    Refusal.NOT_PENDING: "This listing is not waiting for a decision. Nothing changed.",
    Refusal.EXPIRED: "This request has expired, so it can't be approved.",
}

log = logging.getLogger(__name__)


class _RedactingFormatter(logging.Formatter):
    """Removes the bot token and API keys from the final log line, tracebacks included."""

    def __init__(self, secrets: tuple[str, ...]):
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self._secrets = tuple(secret for secret in secrets if secret)

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        for secret in self._secrets:
            line = line.replace(secret, "<redacted>")
        return line


def configure_logging(
    token: str, stream: TextIO | None = None, secrets: tuple[str, ...] = ()
) -> None:
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(_RedactingFormatter((token, *secrets)))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # httpx logs every request URL at INFO, and Bot API URLs contain the token.
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _read_back(listing: ListingContent, minutes: float) -> str:
    """Every published field, so the artisan sees exactly what they are approving."""
    return (
        "Demo listing. Nothing is public until you tap Approve.\n\n"
        f"Maker: {listing.maker_name}\n"
        f"Title: {listing.title}\n"
        f"Story: {listing.story}\n"
        f"Price in rupees: {listing.price_low_inr} to {listing.price_high_inr}\n\n"
        f"This request expires in {minutes:g} minutes."
    )


def build_application(
    config: Config,
    request: BaseRequest | None = None,
    gate: Gate | None = None,
    intake: Intake | None = None,
) -> Application:
    """Without a gate, the bot has no /demo command and no approval buttons.

    Without an intake (no Gemini key), media is only stored. The intake keeps its sessions,
    so the same one must be passed each time the application is built.
    """
    if intake is not None and gate is None:
        raise ValueError("AI intake needs the approval gate")
    builder = Application.builder().token(config.telegram_bot_token)
    if request is not None:
        builder = builder.request(request).get_updates_request(request)
    app = builder.build()

    # New messages in private chats only: replies must never expose an artisan to a group.
    base = filters.UpdateType.MESSAGE & filters.ChatType.PRIVATE
    allowed = base & filters.User(user_id=config.artisan_ids, allow_empty=False)

    # Media, text and taps run as their own tasks, so one artisan's slow intake does not hold
    # up anyone else. Each artisan's own updates still run one at a time, in order.
    locks: dict[int, asyncio.Lock] = {}

    def one_at_a_time(handler):
        @functools.wraps(handler)
        async def run_in_turn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            user_id = update.effective_user.id if update.effective_user else None
            if user_id not in config.artisan_ids:  # strangers get no lock of their own
                await handler(update, context)
                return
            async with locks.setdefault(user_id, asyncio.Lock()):
                await handler(update, context)

        return run_in_turn

    async def refuse(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(
            f"This bot is private and nothing was stored. Your Telegram user ID is "
            f"{update.effective_user.id}. The operator can add it to ARTISAN_TELEGRAM_IDS."
        )

    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        off = "" if intake is not None else f" {AI_OFF}"
        await update.message.reply_text(f"Vanakkam! {SEND_GUIDE}{off}")

    async def echo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if intake is not None and intake.waiting_for(update.effective_user.id):
            await listen(update, text=update.message.text)
            return
        # Telegram caps a message at 4096 characters.
        await update.message.reply_text(f"You said: {update.message.text}"[:4096])

    async def download(message: Message, file_id: str) -> bytes:
        telegram_file = await message.get_bot().get_file(file_id)
        return bytes(await telegram_file.download_as_bytearray())

    async def store(data: bytes, ext: str) -> StoredMedia:
        return await asyncio.to_thread(store_media, config.media_dir, data, ext)

    async def confirm(message: Message, stored: StoredMedia, label: str, hint: str = "") -> None:
        await message.reply_text(
            f"{label} stored ({stored.size} bytes).\nsha256: {stored.sha256}{hint}"
        )

    async def keep_photo(update: Update, data: bytes, ext: str, label: str) -> None:
        stored = await store(data, ext)
        if intake is None:
            await confirm(update.message, stored, label)
            return
        late = intake.add_photo(update.effective_user.id, stored.sha256, stored.path,
                                sent_at=update.message.date)
        await confirm(update.message, stored, label, f"\n{LATE_PHOTO if late else NEXT_STEP}")

    async def photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        largest = update.message.photo[-1]  # Telegram lists sizes smallest first
        data = await download(update.message, largest.file_id)
        await keep_photo(update, data, "jpg", "Photo")

    async def voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        data = await download(update.message, update.message.voice.file_id)
        await confirm(update.message, await store(data, "ogg"), "Voice note")
        if intake is not None:
            await listen(update, audio=data, mime="audio/ogg")

    async def listen(update: Update, **said) -> None:
        """Model work runs in a thread; the gate stays on this one, next to its database."""
        user = update.effective_user
        reply: Reply = await asyncio.to_thread(intake.hear, user.id, user.full_name, **said)
        if reply.kind != "ready":
            sent = await update.message.reply_text(reply.text)
            intake.asked(user.id, sent.date)
            return
        submitted = intake.submit(gate, user.id, reply)
        if submitted.buttons is None:
            findings = "\n".join(f"- {finding}" for finding in submitted.findings)
            sent = await update.message.reply_text(
                "The Faithfulness Guard blocked this draft. Nothing was sent for approval.\n"
                f"{findings}\n\nSend a correction as a voice note or text, "
                "or send new photos to start again."[:4096]
            )
            intake.asked(user.id, sent.date)
            return
        buttons = submitted.buttons
        keyboard = InlineKeyboardMarkup(
            [[
                InlineKeyboardButton("Approve", callback_data=buttons.approve),
                InlineKeyboardButton("Edit", callback_data=buttons.edit),
                InlineKeyboardButton("Reject", callback_data=buttons.reject),
            ]]
        )
        *first, last = read_back(reply, config.approval_ttl_minutes)
        for part in first:
            await update.message.reply_text(part)
        await update.message.reply_text(last, reply_markup=keyboard)

    async def image_file(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        document = update.message.document
        if document.file_size and document.file_size > MAX_DOWNLOAD_BYTES:
            await update.message.reply_text(
                "That file is over 20 MB, so I can't download it. Send it as a normal photo."
            )
            return
        data = await download(update.message, document.file_id)
        ext = image_extension(data)
        if ext is None:
            await update.message.reply_text(
                "Nothing was stored. I can keep JPEG, PNG, WebP or HEIC image files."
            )
            return
        await keep_photo(update, data, ext, "Original image")

    async def demo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        version = gate.draft(update.effective_user.id, DEMO_LISTING)
        gate.check(version.version_id)
        buttons = gate.send_for_approval(version.version_id)
        keyboard = InlineKeyboardMarkup(
            [[
                InlineKeyboardButton("Approve", callback_data=buttons.approve),
                InlineKeyboardButton("Reject", callback_data=buttons.reject),
            ]]
        )
        await update.message.reply_text(
            _read_back(DEMO_LISTING, config.approval_ttl_minutes), reply_markup=keyboard
        )

    # The buttons stay in the chat after a decision. The gate decides what a later tap does.
    async def tap(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        user_id = query.from_user.id
        # Message filters do not apply to button taps, so access is checked here.
        private = query.message is not None and query.message.chat.type == "private"
        if user_id not in config.artisan_ids or not private or query.data is None:
            await query.answer("This bot is private. Nothing changed.", show_alert=True)
            return

        result = gate.tap(query.data, user_id)
        if result.outcome == Outcome.REFUSED:
            await query.answer(REFUSALS[result.refusal], show_alert=True)
        elif result.outcome == Outcome.EDIT_REQUESTED:
            await query.answer("Edit")
            if intake is not None and intake.waiting_for(user_id) == "follow_up":
                note = ("First answer my question about the other item, or send new photos to "
                        "start again. Nothing changed. Then tap Edit again.")
            elif intake is not None and intake.start_edit(user_id, result.listing_id):
                note = ("Send the change as a voice note or a text message. It makes a new "
                        "version, which you approve again.")
            else:
                note = ("I no longer have the notes for this listing. Nothing changed. "
                        "Send the photos and the voice note again.")
            await context.bot.send_message(user_id, note)
        elif result.outcome == Outcome.REJECTED:
            if intake is not None:
                intake.end_edit(user_id, result.listing_id)
            await query.answer("Rejected")
            await context.bot.send_message(user_id, "Rejected. Nothing was published.")
        else:
            # Safe to repeat, so a second tap also finishes an interrupted publish.
            listing_id = gate.commit(result.version_id, result.approval_id)
            if intake is not None:
                intake.end_edit(user_id, listing_id)
            repeat = result.outcome == Outcome.ALREADY_APPROVED
            headline = "Already approved" if repeat else "Approved"
            await query.answer(headline)
            await context.bot.send_message(
                user_id,
                f"{headline}. Your listing is published:\n"
                f"{config.public_base_url}/p/{listing_id}",
            )

    async def unsupported(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(f"I can't use that yet. {SEND_GUIDE}")

    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        log.error("failed to handle an update", exc_info=context.error)
        if isinstance(update, Update) and update.callback_query:
            await context.bot.send_message(
                update.effective_user.id,
                "Something went wrong and I could not confirm that. Please tap the button again.",
            )
        elif isinstance(update, Update) and update.effective_message:
            await update.effective_message.reply_text(
                "Something went wrong and I could not confirm that. Please send it again."
            )

    # Order matters: within a group only the first matching handler runs.
    app.add_handler(CommandHandler("start", start, filters=allowed))
    if gate is not None:
        app.add_handler(CommandHandler("demo", demo, filters=allowed))
        app.add_handler(CallbackQueryHandler(one_at_a_time(tap), block=False))
    for kind, handler in (
        (filters.PHOTO, photo),
        (filters.VOICE, voice),
        (filters.Document.IMAGE, image_file),
        (filters.TEXT & ~filters.COMMAND, echo),
    ):
        app.add_handler(MessageHandler(allowed & kind, one_at_a_time(handler), block=False))
    app.add_handler(MessageHandler(allowed, unsupported))
    app.add_handler(MessageHandler(base, refuse))
    app.add_error_handler(on_error)
    return app


def run(app: Application) -> None:
    try:
        app.run_polling(allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY])
    except InvalidToken:
        # The library's own message includes the token, so it is dropped here.
        raise SystemExit("Telegram rejected TELEGRAM_BOT_TOKEN. Check it in .env.") from None
    except Exception:
        # Left uncaught, Python would print the traceback without redaction.
        log.exception("the bot stopped unexpectedly")
        raise SystemExit(1) from None


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        raise SystemExit(str(error)) from None
    config = replace(
        config,
        media_dir=PROJECT_ROOT / config.media_dir,
        db_path=PROJECT_ROOT / config.db_path,
    )
    configure_logging(config.telegram_bot_token, secrets=(config.gemini_api_key, config.groq_api_key))
    if not config.artisan_ids:
        log.warning("ARTISAN_TELEGRAM_IDS is empty: nothing will be stored")
    gate = Gate(open_database(config.db_path), ttl_seconds=config.approval_ttl_minutes * 60)
    intake = None
    model = build_model(config)
    if model is not None:
        intake = Intake(
            model,
            PROJECT_ROOT / config.comps_path,
            config.labour_rate_inr,
            config.overhead_inr,
        )
    else:
        log.warning("GEMINI_API_KEY and GROQ_API_KEY are empty: %s", AI_OFF)
    run(build_application(config, gate=gate, intake=intake))


if __name__ == "__main__":
    main()
