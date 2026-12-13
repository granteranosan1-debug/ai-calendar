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
            except ValueError:pass
            break

    for word, weekday in WEEKDAYS.items():
        if re.search(rf"\b{word}\b", text):
            days = (weekday - current.weekday()) % 7
            if days == 0:
                days = 7
            if "следующ" in text and days < 7:
                days += 7
            target_date = current.date() + timedelta(days=days)
            break

    hour, minute = 9, 0

    time_match = re.search(
        r"\b(?:в\s*)?(\d{1,2})[:.](\d{2})\b",
        text
    )

    if time_match:
        hour = int(time_match.group(1))
        minute = int(time_match.group(2))
    else:
        simple_time = re.search(
            r"\bв\s+(\d{1,2})\s*(?:час(?:а|ов)?)?\b",
            text
        )
        if simple_time:
            hour = int(simple_time.group(1))

        if "утром" in text:
            hour = 9
        elif "днем" in text or "днём" in text:
            hour = 14
        elif "вечером" in text:
            hour = 19
        elif "ночью" in text:
            hour = 21

    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        hour, minute = 9, 0

    return datetime.combine(
        target_date,
        dt_time(hour, minute),
        TZ
    )

def clean_task_text(raw_text):
    text = raw_text.strip()

    patterns = [
        r"\bпослезавтра\b",
        r"\bзавтра\b",
        r"\bсегодня\b",
        r"\b(?:в|на)\s+(?:следующ(?:ий|ую|ее|ей)?\s+)?(?:понедельник\w*|вторник\w*|сред\w*|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*)\b",
        r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{4})?\b",
        r"\b\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\b",
        r"\b(?:в\s*)?\d{1,2}[:.]\d{2}\b",
        r"\bв\s+\d{1,2}\s*(?:час(?:а|ов)?)?\b",
        r"\b(?:утром|днем|днём|вечером|ночью)\b"
    ]

    for pattern in patterns:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)

    text = re.sub(r"\s+", " ", text).strip(" ,—-:;.")
    return text or raw_text.strip()

def add_task(chat_id, raw_text):
    due = parse_date_time(raw_text)
    task_text = clean_task_text(raw_text)

    db.execute(
        """INSERT INTO tasks
        (chat_id, task, due_at, reminder_sent)
        VALUES (?, ?, ?, 0)""",
        (chat_id, task_text, due.isoformat())
    )
    db.commit()

    send(
        chat_id,
        "✅ Задача добавлена!\n\n"
        f"📝 {task_text}\n"
        f"📅 {due.strftime('%d.%m.%Y')}\n"
        f"🕒 {due.strftime('%H:%M')} по Москве\n\n"
        "Я напомню тебе об этой задаче."
    )

def show_tasks(chat_id, start_date, end_date=None, title="Задачи"):
    if end_date is None:
        end_date = start_date

    start = datetime.combine(
        start_date, dt_time.min, TZ
    ).isoformat()

    end = datetime.combine(
        end_date + timedelta(days=1), dt_time.min, TZ
    ).isoformat()

    rows = db.execute(
        """SELECT id, task, due_at FROM tasks
        WHERE chat_id=? AND due_at>=? AND due_at<?
        ORDER BY due_at""",
        (chat_id, start, end)
    ).fetchall()

    if not rows:
        send(chat_id, f"{title}: задач пока нет.")
        return

    result = f"{title}:\n\n"

    for task_id, task, due_at in rows:
        due = datetime.fromisoformat(due_at).astimezone(TZ)
        result += (
            f"{due.strftime('%d.%m, %H:%M')} — "
            f"{task} (№{task_id})\n"
        )

    send(chat_id, result)

def handle(message):
    chat_id = message["chat"]["id"]
    text = message.get("text", "").strip()

    if not text:
        return

    if text in ["/start", "/help", "❓ Помощь"]:
        send(
            chat_id,
            "👋 Добро пожаловать в AI Calendar!\n\n"
            "Пиши задачи обычными словами:\n\n"
            "• Завтра в 15:00 сходить в спортзал\n"
            "• В следующую пятницу вечером купить подарок\n"
            "• 20.12 в 10:30 записаться к врачу\n\n"
            "Время календаря — московское (UTC+3)."
        )
        return

    if text in ["📅 Сегодня", "/today"]:
        show_tasks(chat_id,
            now_moscow().date(),
            title="📅 Сегодня"
        )
        return

    if text in ["☀️ Завтра", "/tomorrow"]:
        show_tasks(
            chat_id,
            now_moscow().date() + timedelta(days=1),
            title="☀️ Завтра"
        )
        return

    if text in ["📆 На неделю", "/week"]:
        today = now_moscow().date()
        show_tasks(
            chat_id,
            today,
            today + timedelta(days=6),
            title="📆 Ближайшие 7 дней"
        )
        return

    if text == "➕ Добавить задачу":
        send(
            chat_id,
            "Напиши задачу, например:\n"
            "Завтра в 15:00 тренировка."
        )
        return

    add_task(chat_id, text)

def send_due_reminders():
    now = now_moscow()

    rows = db.execute(
        """SELECT id, chat_id, task FROM tasks
        WHERE reminder_sent=0
        AND due_at IS NOT NULL
        AND due_at<=?""",
        (now.isoformat(),)
    ).fetchall()

    for task_id, chat_id, task in rows:
        try:
            send(
                chat_id,
                f"🔔 Напоминание!\n\nПора: {task}"
            )
            db.execute(
                "UPDATE tasks SET reminder_sent=1 WHERE id=?",
                (task_id,)
            )
            db.commit()
        except Exception as error:
            print("Ошибка напоминания:", error)

def main():
    print("AI Calendar запущен! Москва UTC+3")
    offset = None

    while True:
        try:
            send_due_reminders()

            data = {"timeout": 20}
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
