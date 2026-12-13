import os
import json
import sqlite3
import urllib.request
import urllib.parse
import time

TOKEN = os.getenv("AI_CALENDAR_BOT_TOKEN")

if not TOKEN:
    raise RuntimeError("Не задан токен Telegram-бота")

API = f"https://api.telegram.org/bot{TOKEN}/"

db = sqlite3.connect("calendar.db")
db.execute("""
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER,
    task TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
""")
db.commit()


def telegram(method, data=None):
    body = urllib.parse.urlencode(data or {}).encode()
    request = urllib.request.Request(API + method, data=body)
    with urllib.request.urlopen(request, timeout=35) as response:
        return json.loads(response.read())


def send(chat_id, text):
    telegram("sendMessage", {
        "chat_id": chat_id,
        "text": text,
        "reply_markup": json.dumps({
            "keyboard": [
                ["📅 Сегодня", "➕ Добавить задачу"],
                ["❓ Помощь"]
            ],
            "resize_keyboard": True
        })
    })


def handle(message):
    chat_id = message["chat"]["id"]
    text = message.get("text", "").strip()

    if not text:
        return

    if text in ["/start", "/help", "❓ Помощь"]:
        send(chat_id,
             "👋 Добро пожаловать в AI Calendar!\n\n"
             "Я помогу организовать твой день.\n\n"
             "📌 Просто напиши задачу, например:\n"
             "Подготовить домашнее задание\n\n"
             "📅 Нажми «Сегодня», чтобы увидеть список задач.")
        return

    if text in ["/today", "📅 Сегодня"]:
        tasks = db.execute(
            "SELECT id, task FROM tasks WHERE chat_id=? ORDER BY id",
            (chat_id,)
        ).fetchall()

        if not tasks:
            send(chat_id, "🎉 Пока задач нет!")
        else:
            result = "📅 Твои задачи:\n\n"
            for number, task in tasks:
                result += f"{number}. {task}\n"
            send(chat_id, result)
        return

    if text == "➕ Добавить задачу":
        send(chat_id, "Напиши задачу одним сообщением.")
        return

    db.execute(
        "INSERT INTO tasks (chat_id, task) VALUES (?, ?)",
        (chat_id, text)
    )
    db.commit()

    send(chat_id, "✅ Задача добавлена!\n\n" + text)


def main():
    print("AI Calendar запущен!")
    offset = None

    while True:
        try:
            data = {"timeout": 25}
            if offset is not None:
                data["offset"] = offset

            updates = telegram("getUpdates", data)

            for update in updates.get("result", []):
                offset = update["update_id"] + 1
                if "message" in update:
                    handle(update["message"])

        except Exception as error:
            print("Ошибка:", error)
            time.sleep(3)


if __name__ == "__main__":
    main()
