import logging
import asyncio
from aiogram import Bot
from aiogram.types import Message, InlineKeyboardMarkup
from aiogram.exceptions import TelegramRetryAfter

from bot.storage import connections


class Ctx:
    def __init__(self, bot: Bot, msg: Message, conn):
        self.bot = bot
        self.msg = msg
        self.conn = conn
        self.owner = conn.user.id
        self.chat = msg.chat.id
        self.key = (self.owner, self.chat)

    async def send(self, text, reply_markup=None, parse_mode="HTML"):
        for attempt in range(3):
            try:
                return await self.bot.send_message(
                    self.chat, text[:4096],
                    business_connection_id=self.conn.id,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                )
            except TelegramRetryAfter as e:
                import asyncio
                await asyncio.sleep(e.retry_after + 0.5)
            except Exception:
                logging.exception("send failed")
                # fallback without parse_mode if HTML broken
                if parse_mode:
                    try:
                        return await self.bot.send_message(
                            self.chat, text[:4096],
                            business_connection_id=self.conn.id,
                            reply_markup=reply_markup,
                        )
                    except Exception:
                        pass
                raise

    async def edit(self, text, message_id=None, reply_markup=None, parse_mode="HTML"):
        try:
            await self.bot.edit_message_text(
                text[:4096],
                chat_id=self.chat,
                message_id=message_id or self.msg.message_id,
                business_connection_id=self.conn.id,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
            )
        except Exception:
            logging.exception("edit failed")
            try:
                await self.bot.edit_message_text(
                    text[:4096],
                    chat_id=self.chat,
                    message_id=message_id or self.msg.message_id,
                    business_connection_id=self.conn.id,
                    reply_markup=reply_markup,
                )
            except Exception:
                await self.send(text, reply_markup=reply_markup, parse_mode=None)

    async def reply(self, text, reply_markup=None):
        """Replace command message with result."""
        try:
            await self.edit(text, reply_markup=reply_markup)
        except Exception:
            await self.send(text, reply_markup=reply_markup)

    async def relay_onmute(self):
        """Copy the owner's message as the business bot, then drop the original.

        Other mute-bots skip messages with sender_business_bot, so the copy stays.
        """
        m = self.msg
        copied = False
        try:
            await self.bot.copy_message(
                chat_id=self.chat,
                from_chat_id=self.chat,
                message_id=m.message_id,
                business_connection_id=self.conn.id,
            )
            copied = True
        except Exception:
            text = m.text or m.caption
            if text:
                await self.bot.send_message(
                    self.chat,
                    text[:4096],
                    business_connection_id=self.conn.id,
                )
                copied = True
            else:
                logging.exception("onmute copy failed")
        if copied:
            try:
                await self.bot.delete_business_messages(
                    business_connection_id=self.conn.id,
                    message_ids=[m.message_id],
                )
            except Exception:
                pass
        return copied


    def delete_now(self, ids):
        """Schedule Telegram deletion immediately without awaiting it.

        This removes coroutine-wrapper/notification work from the hot path.
        Telegram's own API/network latency still determines when deletion completes.
        """
        if not ids:
            return None

        async def _delete():
            for i in range(0, len(ids), 100):
                await self.bot.delete_business_messages(
                    business_connection_id=self.conn.id,
                    message_ids=ids[i:i + 100],
                )

        task = asyncio.create_task(_delete())

        def _done(t):
            try:
                t.result()
            except Exception as e:
                logging.warning("fast delete failed: %s", e)

        task.add_done_callback(_done)
        return task

    async def delete(self, ids):
        if not ids:
            return True
        try:
            for i in range(0, len(ids), 100):
                await self.bot.delete_business_messages(
                    business_connection_id=self.conn.id,
                    message_ids=ids[i:i + 100],
                )
            return True
        except Exception as e:
            logging.warning("delete failed: %s", e)
            try:
                await self.bot.send_message(
                    self.conn.user_chat_id,
                    "Не смог удалить сообщения. Проверь права бота (нужно удаление всех сообщений).",
                )
            except Exception:
                pass
            return False
