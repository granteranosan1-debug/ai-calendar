import os
import json
import sqlite3
import urllib.request
import urllib.parse
import urllib.error
import time
import re
from datetime import datetime, date, time as dt_time, timedelta
from zoneinfo import ZoneInfo

# Токен Telegram из секретов GitHub
TOKEN = os.getenv("AI_CALENDAR_BOT_TOKEN")

if not TOKEN:
    raise RuntimeError("Не задан токен Telegram-бота. Проверь секрет AI_CALENDAR_BOT_TOKEN.")

API = f"https://api.telegram.org/bot{TOKEN}/"
TZ = ZoneInfo("Europe/Moscow")

db = sqlite3.connect("calendar.db", check_same_thread=False)

db.execute("""
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    task TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
""")

def ensure_column(name, definition):
    columns = {row[1] for row in db.execute(
        "PRAGMA table_info(tasks)"
    ).fetchall()}
    if name not in columns:
        db.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")

ensure_column("due_at", "TEXT")
ensure_column("reminder_sent", "INTEGER DEFAULT 0")
db.commit()

WEEKDAYS = {
    "понедельник": 0, "понедельника": 0,
    "вторник": 1, "вторника": 1,
    "среда": 2, "среду": 2, "среды": 2,
    "четверг": 3, "четверга": 3,
    "пятница": 4, "пятницу": 4, "пятницы": 4,
    "суббота": 5, "субботу": 5,
    "воскресенье": 6
}

MONTHS = {
    "января": 1, "февраля": 2, "марта": 3,
    "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9,
    "октября": 10, "ноября": 11, "декабря": 12
}

def now_moscow():
    return datetime.now(TZ)

def telegram(method, data=None):
    body = urllib.parse.urlencode(data or {}).encode("utf-8")
    request = urllib.request.Request(API + method, data=body)

    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        details = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Ошибка Telegram API: {details}")

    if not result.get("ok"):
        raise RuntimeError(str(result))

    return result

def send(chat_id, text):
    keyboard = {
        "keyboard": [
            ["📅 Сегодня", "☀️ Завтра"],
            ["📆 На неделю", "➕ Добавить задачу"],
            ["❓ Помощь"]
        ],
        "resize_keyboard": True
    }

    telegram("sendMessage", {
        "chat_id": chat_id,
        "text": text,
        "reply_markup": json.dumps(keyboard, ensure_ascii=False)
    })

def parse_date_time(raw_text):
    text = raw_text.lower().replace("ё", "е")
    current = now_moscow()
    target_date = current.date()

    if "послезавтра" in text:
        target_date += timedelta(days=2)
    elif "завтра" in text:
        target_date += timedelta(days=1)

    date_match = re.search(
        r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?\b",
        text
    )

    if date_match:
        day = int(date_match.group(1))
        month = int(date_match.group(2))
        year = int(date_match.group(3) or current.year)

        try:
            candidate = date(year, month, day)
            if not date_match.group(3) and candidate < current.date():
                candidate = date(year + 1, month, day)
            target_date = candidate
        except ValueError:
            pass

    for month_name, month_number in MONTHS.items():
        match = re.search(
            rf"\b(\d{{1,2}})\s+{month_name}\b",
            text
        )
        if match:
            try:
                candidate = date(
                    current.year,
                    month_number,
                    int(match.group(1))
                )
                if candidate < current.date():
                    candidate = date(
                        current.year + 1,
                        month_number,
                        int(match.group(1))
                    )
                target_date = candidate
            except ValueError:
