"""Run locally with python -m src.setup_telegram after approving real delivery."""

import asyncio
import os
import secrets
import sys
from getpass import getpass

import uvicorn

from .alerts import bot_request


async def configure() -> bool:
    if not sys.stdin.isatty():
        print("Use an interactive terminal for private setup.")
        return False
    token = getpass("Bot token (hidden): ").strip()
    if not token:
        return False
    code = secrets.token_hex(4)
    print(f"Send this text to your bot in a private Telegram chat: /start {code}")
    input("Press Enter after sending it. ")
    try:
        response = await bot_request(token, "getUpdates", {"timeout": 0})
        messages = [item.get("message", {}) for item in response.json()["result"]]
        matches = {
            message["chat"]["id"] for message in messages
            if message.get("text") == f"/start {code}" and message["chat"]["type"] == "private"
        }
    except Exception:
        print("Could not read bot updates. Check the token and connection locally.")
        return False
    if len(matches) != 1:
        print("Could not identify one private chat. Run setup again.")
        return False
    answer = input("Enable real alerts for the private chat that sent this code? Type YES to confirm: ")
    if answer != "YES":
        return False
    os.environ["TELEGRAM_BOT_TOKEN"] = token
    os.environ["TELEGRAM_CHAT_ID"] = str(matches.pop())
    return True


if __name__ == "__main__" and asyncio.run(configure()):
    uvicorn.run("src.main:app", host="127.0.0.1", port=8000, workers=1)
