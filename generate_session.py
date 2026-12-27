"""Запускайте ЛОКАЛЬНО на своём компьютере: печатает значение TELETHON_SESSION."""
import os

from dotenv import load_dotenv
from telethon.sessions import StringSession
from telethon.sync import TelegramClient

load_dotenv()
api_id = int(os.getenv("API_ID") or input("API_ID: "))
api_hash = os.getenv("API_HASH") or input("API_HASH: ")

# Telethon сам спросит телефон, код из Telegram и пароль 2FA
with TelegramClient(StringSession(), api_id, api_hash) as client:
    print("\nTELETHON_SESSION (никому не показывайте, это полный доступ к аккаунту):\n")
    print(client.session.save())
