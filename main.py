#!/usr/bin/env python3
# AI Calendar — простой Telegram-календарь с понятным вводом обычным текстом.
# Python 3.10+, стандартная библиотека.
# Переменная окружения: AI_CALENDAR_BOT_TOKEN (или BOT_TOKEN).
# Запускайте только один экземпляр бота с одним токеном.

import os
import re
import json
import time
import sqlite3
import threading
import urllib.parse
import urllib.request
from datetime import datetime, date, time as dtime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Moscow")
TOKEN = os.getenv("AI_CALENDAR_BOT_TOKEN") or os.getenv("BOT_TOKEN")
if not TOKEN:
    raise SystemExit("Не найден токен AI_CALENDAR_BOT_TOKEN или BOT_TOKEN.")
API = f"https://api.telegram.org/bot{TOKEN}/"
DB_FILE = os.getenv("AI_CALENDAR_DB", "ai_calendar.db")

db = sqlite3.connect(DB_FILE, check_same_thread=False)
db.row_factory = sqlite3.Row
lock = threading.RLock()

MENU = {
    "keyboard": [
        [{"text": "📅 Сегодня"}, {"text": "🌅 Завтра"}],
        [{"text": "🗓 Неделя"}, {"text": "📆 Месяц"}],
        [{"text": "➕ Добавить задачу"}, {"text": "🗑 Удалить задачу"}],
        [{"text": "📋 Все задачи"}, {"text": "🎓 Учебное расписание"}],
        [{"text": "➕ Добавить пару"}, {"text": "📝 Добавить отработку"}],
        [{"text": "❓ Помощь"}],
    ],
    "resize_keyboard": True
}


def now():
    return datetime.now(TZ)


def init_db():
    with lock:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS tasks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            due TEXT NOT NULL,
            done INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_state(
            chat_id INTEGER PRIMARY KEY,
            state TEXT NOT NULL DEFAULT '',
            draft_title TEXT NOT NULL DEFAULT '',
            draft_date TEXT NOT NULL DEFAULT '',
            expires_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS schedule_settings(
            chat_id INTEGER PRIMARY KEY,
            anchor_monday TEXT NOT NULL,
            current_number INTEGER NOT NULL DEFAULT 1,
            current_type TEXT NOT NULL DEFAULT 'round'
        );
        CREATE TABLE IF NOT EXISTS lessons(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            week_number INTEGER NOT NULL,
            week_type TEXT NOT NULL,
            weekday INTEGER NOT NULL,
            subject TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL DEFAULT '',
            room TEXT NOT NULL DEFAULT '',
            teacher TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS schedule_flow(
            chat_id INTEGER PRIMARY KEY,
            stage TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS one_off_lessons(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            lesson_date TEXT NOT NULL,
            subject TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL DEFAULT '',
            room TEXT NOT NULL DEFAULT '',
            teacher TEXT NOT NULL DEFAULT ''
        );
        """)
        # Миграция старой базы: добавляем срок жизни незавершённого диалога.
        columns = [row[1] for row in db.execute("PRAGMA table_info(user_state)").fetchall()]
        if "expires_at" not in columns:
            db.execute("ALTER TABLE user_state ADD COLUMN expires_at TEXT NOT NULL DEFAULT ''")
        db.commit()


def query(sql, params=(), one=False, all_rows=False):
    with lock:
        cur = db.execute(sql, params)
        result = cur.fetchone() if one else (cur.fetchall() if all_rows else None)
        db.commit()
        return result


def telegram(method, data=None, timeout=35):
    req = urllib.request.Request(API + method, data=urllib.parse.urlencode(data or {}).encode())
    with urllib.request.urlopen(req, timeout=timeout) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Telegram API error"))
    return result["result"]


def send(chat_id, text, keyboard=True, markup=None):
    data = {"chat_id": chat_id, "text": text}
    if markup is not None:
        data["reply_markup"] = json.dumps(markup, ensure_ascii=False)
    elif keyboard:
        data["reply_markup"] = json.dumps(MENU, ensure_ascii=False)
    telegram("sendMessage", data)


PENDING_TTL_MINUTES = 10


def set_state(chat_id, state, title="", day=""):
    expires = (now() + timedelta(minutes=PENDING_TTL_MINUTES)).isoformat() if state else ""
    query("""INSERT INTO user_state(chat_id,state,draft_title,draft_date,expires_at)
              VALUES(?,?,?,?,?)
              ON CONFLICT(chat_id) DO UPDATE SET
              state=excluded.state,draft_title=excluded.draft_title,
              draft_date=excluded.draft_date,expires_at=excluded.expires_at""",
          (chat_id, state, title, day, expires))


def get_state(chat_id):
    row = query("SELECT * FROM user_state WHERE chat_id=?", (chat_id,), one=True)
    if row and row["state"]:
        expires = row["expires_at"] if "expires_at" in row.keys() else ""
        if not expires or now() >= datetime.fromisoformat(expires):
            clear_state(chat_id)
            return None
    return row


def clear_state(chat_id):
    set_state(chat_id, "")


def parse_day(text):
    """Понимает даты, относительные дни и русские дни недели."""
    t = text.lower().replace("ё", "е")
    today = now().date()

    if re.search(r"\bпослезавтра\b", t):
        return today + timedelta(days=2)
    if re.search(r"\bзавтра\b", t):
        return today + timedelta(days=1)
    if re.search(r"\bсегодня\b", t):
        return today

    m = re.search(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?\b", t)
    if m:
        dd, mm = int(m.group(1)), int(m.group(2))
        try:
            if m.group(3):
                return date(int(m.group(3)), mm, dd)
            candidate = date(today.year, mm, dd)
            return date(today.year + 1, mm, dd) if candidate < today else candidate
        except ValueError:
            return None

    m = re.search(r"\b(20\d{2})-(\d{2})-(\d{2})\b", t)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    weekdays = [
        (r"понедельник(?:а|у|е)?", 0),
        (r"вторник(?:а|у|е)?", 1),
        (r"сред(?:а|у|ы|е)", 2),
        (r"четверг(?:а|у|е)?", 3),
        (r"пятниц(?:а|у|ы|е)", 4),
        (r"суббот(?:а|у|ы|е)", 5),
        (r"воскресень(?:е|я|ю)", 6),
    ]

    # Понедельник текущей календарной недели.
    this_monday = today - timedelta(days=today.weekday())

    for pattern, target in weekdays:
        if re.search(r"\b" + pattern + r"\b", t):
            this_week_date = this_monday + timedelta(days=target)

            # «Следующий вторник» / «во вторник следующей недели» —
            # день во второй календарной неделе относительно текущей.
            if re.search(r"\bследующ\w*\b", t):
                next_monday = this_monday + timedelta(days=7)
                return next_monday + timedelta(days=target)

            # «На этот вторник», «в эту среду», «на этой неделе в пятницу».
            # Если день этой недели уже прошёл, выбираем ближайший будущий
            # такой день, чтобы бот не создавал задачу задним числом.
            if re.search(r"\bэтот\w*\b|\bэту\b|\bэтой\s+недел", t):
                return this_week_date if this_week_date >= today else this_week_date + timedelta(days=7)

            # Просто «во вторник» — ближайший такой день, включая сегодня.
            delta = (target - today.weekday()) % 7
            return today + timedelta(days=delta)

    return None


def weekday_date_question(text):
    t = text.lower().replace("ё", "е")
    if not re.search(r"(какое число|какого числа|какая дата|число будет|дата будет)", t):
        return None
    return parse_day(t)


def parse_time(text):
    # Для времени используем точку: 15.30. Требуем «в», чтобы не путать
    # время с датой формата 15.12.
    m = re.search(r"\bв\s*([01]?\d|2[0-3])\.([0-5]\d)\b", text.lower())
    if not m:
        m = re.search(r"\b(?:в\s+)([01]?\d|2[0-3])\s*(?:час(?:а|ов)?|ч)\b", text.lower())
    if m:
        return int(m.group(1)), int(m.group(2)) if len(m.groups()) > 1 and m.group(2) else 0
    return None


def clean_title(text):
    text = re.sub(r"\b(сегодня|завтра|послезавтра)\b", " ", text, flags=re.I)
    text = re.sub(r"\bв\s*(?:[01]?\d|2[0-3])\.[0-5]\d\b", " ", text, flags=re.I)
    text = re.sub(r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{4})?\b", " ", text)
    text = re.sub(r"\b(понедельник|вторник|среду?|четверг|пятницу?|субботу?|воскресенье)\b", " ", text, flags=re.I)
    text = re.sub(r"^\s*(добавь|добавить|создай|запланируй|поставь|задача)\s*", "", text, flags=re.I)
    text = re.sub(r"^\s*(на|в)\s+", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip(" ,.!—-")
    return text


def add_task(chat_id, title, due):
    query("INSERT INTO tasks(chat_id,title,due,created) VALUES(?,?,?,?)",
          (chat_id, title, due.isoformat(), now().isoformat()))
    return query("SELECT last_insert_rowid() id", one=True)["id"]


def format_task(row):
    due = datetime.fromisoformat(row["due"])
    status = "✅" if row["done"] else "▫️"
    return f'{status} #{row["id"]}  {row["title"]}\n     {due.strftime("%d.%m.%Y, %H:%M")}'


def show_period(chat_id, start, end, heading):
    rows = query("SELECT * FROM tasks WHERE chat_id=? AND due>=? AND due<? AND done=0 ORDER BY due",
                 (chat_id, start.isoformat(), end.isoformat()), all_rows=True)
    if not rows:
        send(chat_id, heading + "\n\nНа этот период задач нет.")
    else:
        send(chat_id, heading + "\n\n" + "\n\n".join(format_task(r) for r in rows))


def show_all(chat_id):
    rows = query("SELECT * FROM tasks WHERE chat_id=? AND done=0 ORDER BY due LIMIT 100",
                 (chat_id,), all_rows=True)
    if not rows:
        send(chat_id, "Активных задач пока нет.")
    else:
        send(chat_id, "📋 Твои предстоящие задачи:\n\n" + "\n\n".join(format_task(r) for r in rows))


def help_message():
    return """Я постарался сделать календарь простым 🙂

Просто напиши задачу обычными словами:
• Завтра в 15.00 встреча с врачом
• Купить подарок 20.12 в 18.30
• В понедельник в 09.00 подготовить проект

Можно и без команды. Если даты или времени не хватит, я уточню.

Удаление:
• Удали встречу с врачом
• Удали задачу номер 12

Просмотр:
• кнопки «Сегодня», «Завтра», «Неделя», «Месяц»
• или команды /today, /tomorrow, /week, /month

Другие действия:
• «Выполнено 12» — завершить задачу
• «Верни 12» — снова сделать активной
• «Измени 12 на Подготовить доклад» — изменить название

Учебное расписание:
• /weeksetup — настроить номер и тип текущей недели
• /addlesson — добавить пару в недельное расписание
• /oneoff — добавить разовую отработку на дату
• /timetable — расписание занятий на неделю
• «Пары сегодня» / «Пары завтра»

Часовой пояс: Москва (UTC+3)."""


def start_add(chat_id, initial=""):
    title = clean_title(initial)
    day = parse_day(initial)
    tm = parse_time(initial)
    if title and day and tm:
        due = datetime.combine(day, dtime(tm[0], tm[1]), TZ)
        ident = add_task(chat_id, title, due)
        clear_state(chat_id)
        send(chat_id, f"✅ Добавил задачу #{ident}\n{title}\n{due.strftime('%d.%m.%Y в %H:%M')}")
        return
    if title:
        set_state(chat_id, "need_date_time", title)
        if day:
            set_state(chat_id, "need_time", title, day.isoformat())
            send(chat_id, f"Задача: «{title}».\nНа какую дату и время её поставить? Время можно написать, например, 16.30.")
        else:
            send(chat_id, f"Записал название: «{title}».\nНа какой день и во сколько поставить задачу? Например: завтра в 16.30.")
    else:
        set_state(chat_id, "need_title")
        send(chat_id, "Какую задачу добавить? Напиши её обычными словами.")


def find_delete_matches(chat_id, title):
    words = [w for w in re.findall(r"[а-яёa-z0-9]+", title.lower()) if len(w) > 2]
    if not words:
        return []
    conditions = " OR ".join(["lower(title) LIKE ?" for _ in words])
    params = [chat_id] + [f"%{w}%" for w in words]
    return query(f"SELECT * FROM tasks WHERE chat_id=? AND done=0 AND ({conditions}) ORDER BY due LIMIT 8",
                 tuple(params), all_rows=True)


def ask_delete(chat_id, text):
    m = re.search(r"(?:#|номер\s*)?(\d+)", text)
    if m and ("номер" in text.lower() or text.strip().startswith("#")):
        row = query("SELECT * FROM tasks WHERE chat_id=? AND id=? AND done=0", (chat_id, int(m.group(1))), one=True)
        if row:
            markup = {"inline_keyboard": [[
                {"text": "Да, удалить", "callback_data": f"del:{row['id']}"},
                {"text": "Отмена", "callback_data": "cancel"}
            ]]}
            send(chat_id, "Удалить эту задачу?\n\n" + format_task(row), keyboard=False, markup=markup)
        else:
            send(chat_id, "Не нашёл активную задачу с таким номером.")
        return
    title = re.sub(r"^\s*(удали|удалить|убери|убрать)\s*", "", text, flags=re.I).strip()
    if not title:
        set_state(chat_id, "need_delete")
        send(chat_id, "Какую задачу удалить? Напиши её название или номер.")
        return
    rows = find_delete_matches(chat_id, title)
    if not rows:
        send(chat_id, "Не нашёл похожую активную задачу. Проверь название или отправь «Все задачи».")
    elif len(rows) == 1:
        row = rows[0]
        markup = {"inline_keyboard": [[
            {"text": "Да, удалить", "callback_data": f"del:{row['id']}"},
            {"text": "Отмена", "callback_data": "cancel"}
        ]]}
        send(chat_id, "Ты хочешь удалить эту задачу?\n\n" + format_task(row), keyboard=False, markup=markup)
    else:
        buttons = [[{"text": f"#{r['id']} · {r['title'][:35]}", "callback_data": f"del:{r['id']}"}] for r in rows]
        buttons.append([{"text": "Отмена", "callback_data": "cancel"}])
        send(chat_id, "Нашёл несколько похожих задач. Нажми на ту, которую нужно удалить:", keyboard=False,
             markup={"inline_keyboard": buttons})



# ---------------- Учебное расписание ----------------
WEEKDAY_NAMES = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
WEEK_TYPES = {"круглая": "round", "круглую": "round", "круглой": "round", "round": "round",
              "квадратная": "square", "квадратную": "square", "квадратной": "square", "square": "square"}

def monday_of(d):
    return d - timedelta(days=d.weekday())

def set_schedule_anchor(chat_id, week_number, week_type, anchor_date=None):
    anchor = monday_of(anchor_date or now().date())
    query("""INSERT INTO schedule_settings(chat_id,anchor_monday,current_number,current_type)
              VALUES(?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET
              anchor_monday=excluded.anchor_monday,current_number=excluded.current_number,
              current_type=excluded.current_type""",
          (chat_id, anchor.isoformat(), week_number, week_type))

def get_week_info(chat_id, on_date=None):
    row = query("SELECT * FROM schedule_settings WHERE chat_id=?", (chat_id,), one=True)
    if not row:
        return None
    target_monday = monday_of(on_date or now().date())
    anchor = date.fromisoformat(row["anchor_monday"])
    offset = (target_monday - anchor).days // 7
    number = ((int(row["current_number"]) - 1 + offset) % 3) + 1
    # Независимый цикл типа: круглая, квадратная, круглая, квадратная...
    base_type = row["current_type"]
    week_type = base_type if offset % 2 == 0 else ("square" if base_type == "round" else "round")
    return number, week_type

def week_type_label(value):
    return "круглая 🔵" if value == "round" else "квадратная 🟪"


def bulk_schedule_items():
    items = []
    for number in (1, 2, 3):
        for day in range(7):
            items.append(("number", number, "any", day))
    for typ in ("round", "square"):
        for day in range(7):
            items.append(("type", 0, typ, day))
    return items

def bulk_prompt(item):
    kind, number, typ, day = item
    day_name = WEEKDAY_NAMES[day]
    if kind == "number":
        return f"Какие пары у тебя в {number} неделю, {day_name}?"
    return f"Какие пары в {week_type_label(typ)}, {day_name} (для всех номеров недель)?"

def start_bulk_schedule(chat_id):
    items = bulk_schedule_items()
    payload = {"index": 0, "items": []}
    query("INSERT INTO schedule_flow(chat_id,stage,payload) VALUES(?,?,?) ON CONFLICT(chat_id) DO UPDATE SET stage=excluded.stage,payload=excluded.payload",
          (chat_id, "bulk_schedule", json.dumps(payload, ensure_ascii=False)))
    send(chat_id, "🎓 Заполним расписание целиком.\n\nДля каждого дня напиши пары в формате:\n09.00-10.30 Математика; 10.40-12.10 История\n\nЕсли пар нет — напиши «нет». Можно указать только начало пары: 09.00 Математика.\n\n" + bulk_prompt(items[0]) + "\n\nВ любой момент можно написать /cancel.")

def parse_bulk_lessons(raw):
    if raw.strip().lower() in ("нет", "нет пар", "пусто", "-"):
        return []
    chunks = [x.strip() for x in re.split(r"[;\n]+", raw) if x.strip()]
    parsed = []
    for chunk in chunks:
        m = re.match(r"^([01]?\d|2[0-3])\.([0-5]\d)(?:\s*[-–]\s*([01]?\d|2[0-3])\.([0-5]\d))?\s+(.+)$", chunk)
        if not m:
            return None
        start = f"{int(m.group(1)):02d}.{m.group(2)}"
        end = f"{int(m.group(3)):02d}.{m.group(4)}" if m.group(3) else ""
        subject = m.group(5).strip()
        if not subject:
            return None
        parsed.append((start, end, subject))
    return parsed

def bulk_schedule_step(chat_id, data, raw):
    items = bulk_schedule_items()
    index = int(data.get("index", 0))
    parsed = parse_bulk_lessons(raw)
    if parsed is None:
        send(chat_id, "Не понял запись. Напиши так: 09.00-10.30 Математика; 10.40-12.10 История. Если пар нет — «нет».")
        return True
    kind, number, typ, day = items[index]
    for start, end, subject in parsed:
        data.setdefault("items", []).append({"number": number, "type": typ, "day": day, "start": start, "end": end, "subject": subject})
    index += 1
    if index >= len(items):
        saved = 0
        for lesson in data.get("items", []):
            exists = query("SELECT id FROM lessons WHERE chat_id=? AND week_number=? AND week_type=? AND weekday=? AND subject=? AND start_time=? AND end_time=?",
                (chat_id, lesson["number"], lesson["type"], lesson["day"], lesson["subject"], lesson["start"], lesson["end"]), one=True)
            if not exists:
                query("INSERT INTO lessons(chat_id,week_number,week_type,weekday,subject,start_time,end_time,room,teacher) VALUES(?,?,?,?,?,?,?,?,?)",
                    (chat_id, lesson["number"], lesson["type"], lesson["day"], lesson["subject"], lesson["start"], lesson["end"], "", ""))
                saved += 1
        query("DELETE FROM schedule_flow WHERE chat_id=?", (chat_id,))
        send(chat_id, f"✅ Полное расписание заполнено! Добавлено пар: {saved}.\n\nТеперь /timetable покажет расписание на текущую неделю. Если нужно изменить отдельную пару, напиши «добавить пару».")
        return True
    data["index"] = index
    query("UPDATE schedule_flow SET payload=? WHERE chat_id=?", (json.dumps(data, ensure_ascii=False), chat_id))
    send(chat_id, bulk_prompt(items[index]) + "\n\nНапоминание: формат 09.00-10.30 Предмет; 10.40-12.10 Другой предмет. Если пар нет — «нет».")
    return True

def start_schedule_setup(chat_id):
    query("INSERT INTO schedule_flow(chat_id,stage,payload) VALUES(?,?,?) ON CONFLICT(chat_id) DO UPDATE SET stage=excluded.stage,payload=excluded.payload",
          (chat_id, "setup_number", "{}"))
    send(chat_id, "Настроим календарь недель. Какая сейчас неделя по номеру? Напиши 1, 2 или 3.")

def start_lesson_flow(chat_id):
    query("INSERT INTO schedule_flow(chat_id,stage,payload) VALUES(?,?,?) ON CONFLICT(chat_id) DO UPDATE SET stage=excluded.stage,payload=excluded.payload",
          (chat_id, "lesson_number", "{}"))
    send(chat_id, "Для каких номеров недель добавить пару? Напиши 1, 2, 3 или несколько через запятую (например 2,3). Можно написать «любая».")

def start_oneoff_flow(chat_id):
    query("INSERT INTO schedule_flow(chat_id,stage,payload) VALUES(?,?,?) ON CONFLICT(chat_id) DO UPDATE SET stage=excluded.stage,payload=excluded.payload",
          (chat_id, "oneoff_subject", "{}"))
    send(chat_id, "📝 Добавление разовой отработки. Как называется предмет?")


def oneoff_flow_step(chat_id, raw):
    row = query("SELECT * FROM schedule_flow WHERE chat_id=?", (chat_id,), one=True)
    if not row or not row["stage"].startswith("oneoff_"):
        return False
    stage = row["stage"]
    try:
        data = json.loads(row["payload"] or "{}")
    except Exception:
        data = {}
    value = raw.strip()
    if value.lower() in ("отмена", "cancel", "/cancel"):
        query("DELETE FROM schedule_flow WHERE chat_id=?", (chat_id,))
        send(chat_id, "Добавление отработки отменено.")
        return True
    if stage == "oneoff_subject":
        if not value:
            send(chat_id, "Напиши название предмета.")
            return True
        data["subject"] = value
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("oneoff_date", json.dumps(data, ensure_ascii=False), chat_id))
        send(chat_id, "На какую дату поставить отработку? Напиши ДД.ММ.ГГГГ или «сегодня» / «завтра».")
        return True
    if stage == "oneoff_date":
        if value.lower() == "сегодня":
            d = now().date()
        elif value.lower() == "завтра":
            d = now().date() + timedelta(days=1)
        else:
            try:
                d = datetime.strptime(value, "%d.%m.%Y").date()
            except ValueError:
                send(chat_id, "Не понял дату. Напиши, например, 18.12.2026.")
                return True
        if d < now().date():
            send(chat_id, "Дата уже прошла. Укажи сегодняшнюю или будущую дату.")
            return True
        data["date"] = d.isoformat()
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("oneoff_time", json.dumps(data, ensure_ascii=False), chat_id))
        send(chat_id, "Укажи время через точку, например 09.00-10.30 или 09.00.")
        return True
    if stage == "oneoff_time":
        m = re.fullmatch(r"\s*([01]?\d|2[0-3])\.([0-5]\d)(?:\s*[-–]\s*([01]?\d|2[0-3])\.([0-5]\d))?\s*", value)
        if not m:
            send(chat_id, "Формат времени: 09.00-10.30 или 09.00.")
            return True
        data["start"] = f"{int(m.group(1)):02d}.{m.group(2)}"
        data["end"] = f"{int(m.group(3)):02d}.{m.group(4)}" if m.group(3) else ""
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("oneoff_room", json.dumps(data, ensure_ascii=False), chat_id))
        send(chat_id, "Укажи аудиторию или напиши «нет».")
        return True
    if stage == "oneoff_room":
        data["room"] = "" if value.lower() == "нет" else value
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("oneoff_teacher", json.dumps(data, ensure_ascii=False), chat_id))
        send(chat_id, "Укажи преподавателя или напиши «нет».")
        return True
    if stage == "oneoff_teacher":
        data["teacher"] = "" if value.lower() == "нет" else value
        query("INSERT INTO one_off_lessons(chat_id,lesson_date,subject,start_time,end_time,room,teacher) VALUES(?,?,?,?,?,?,?)",
              (chat_id, data["date"], data["subject"], data["start"], data.get("end", ""), data.get("room", ""), data.get("teacher", "")))
        query("DELETE FROM schedule_flow WHERE chat_id=?", (chat_id,))
        d = date.fromisoformat(data["date"])
        send(chat_id, f"✅ Разовая отработка добавлена!\n{d.strftime('%d.%m.%Y')} · {data['start']} · {data['subject']}\nОна появится только в этот день и автоматически исчезнет из расписания после него.")
        return True
    return False


def schedule_flow_step(chat_id, raw):
    row = query("SELECT * FROM schedule_flow WHERE chat_id=?", (chat_id,), one=True)
    if not row:
        return False
    stage = row["stage"]
    try:
        data = json.loads(row["payload"] or "{}")
    except Exception:
        data = {}
    value = raw.strip()
    if value.lower() in ("отмена", "cancel", "/cancel"):
        query("DELETE FROM schedule_flow WHERE chat_id=?", (chat_id,))
        send(chat_id, "Настройка отменена.")
        return True
    if stage == "setup_number":
        if value not in ("1", "2", "3"):
            send(chat_id, "Нужно указать 1, 2 или 3.")
            return True
        data["number"] = int(value)
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("setup_type", json.dumps(data), chat_id))
        send(chat_id, "Какая сейчас неделя по типу? Напиши «круглая» или «квадратная».")
        return True
    if stage == "setup_type":
        t = WEEK_TYPES.get(value.lower())
        if not t:
            send(chat_id, "Напиши «круглая» или «квадратная».")
            return True
        data["type"] = t
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("setup_date", json.dumps(data), chat_id))
        send(chat_id, "С какой даты считать эту неделю? Напиши дату понедельника в формате ДД.ММ.ГГГГ. Если сегодня понедельник — напиши «сегодня».")
        return True
    if stage == "setup_date":
        if value.lower() == "сегодня":
            d = now().date()
        else:
            try:
                d = datetime.strptime(value, "%d.%m.%Y").date()
            except ValueError:
                send(chat_id, "Не понял дату. Пример: 14.12.2026. Нужен понедельник.")
                return True
        if d.weekday() != 0:
            send(chat_id, "Укажи именно понедельник этой недели, чтобы расчёт не сбивался.")
            return True
        set_schedule_anchor(chat_id, data["number"], data["type"], d)
        query("DELETE FROM schedule_flow WHERE chat_id=?", (chat_id,))
        send(chat_id, f"✅ Готово! На неделе с {d.strftime('%d.%m.%Y')} установлено: неделя №{data['number']}, {week_type_label(data['type'])}. Дальше номер 1→2→3→1 и тип круглая↔квадратная будут рассчитываться независимо автоматически.")
        return True
    if stage == "lesson_number":
        if value.lower() in ("любая", "любой", "все", "все недели", "неважно"):
            data["numbers"] = [0]
        else:
            parts = [x.strip() for x in re.split(r"[,; ]+", value) if x.strip()]
            if not parts or any(x not in ("1", "2", "3") for x in parts):
                send(chat_id, "Укажи 1, 2, 3 или несколько через запятую, например 2,3. Можно написать «любая».")
                return True
            data["numbers"] = sorted(set(int(x) for x in parts))
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("lesson_type", json.dumps(data), chat_id))
        send(chat_id, "Какой тип недели? Напиши «круглая», «квадратная» или «любая» (если тип не важен).")
        return True
    if stage == "lesson_type":
        if value.lower() in ("любая", "любой", "все", "все недели", "неважно"):
            t = "any"
        else:
            t = WEEK_TYPES.get(value.lower())
        if not t:
            send(chat_id, "Напиши «круглая», «квадратная» или «любая».")
            return True
        data["type"] = t
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("lesson_day", json.dumps(data), chat_id))
        send(chat_id, "На какой день? Например: понедельник, вторник, среда...")
        return True
    if stage == "lesson_day":
        d = parse_weekday_only(value)
        if d is None:
            send(chat_id, "Не распознал день недели. Напиши, например, «понедельник».")
            return True
        data["day"] = d
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("lesson_subject", json.dumps(data), chat_id))
        send(chat_id, "Как называется предмет?")
        return True
    if stage == "lesson_subject":
        if not value:
            send(chat_id, "Напиши название предмета.")
            return True
        data["subject"] = value
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("lesson_time", json.dumps(data), chat_id))
        send(chat_id, "Укажи время пары через точку, например 09.00-10.30. Можно только начало: 09.00.")
        return True
    if stage == "lesson_time":
        m = re.fullmatch(r"\s*([01]?\d|2[0-3])\.([0-5]\d)(?:\s*[-–]\s*([01]?\d|2[0-3])\.([0-5]\d))?\s*", value)
        if not m:
            send(chat_id, "Формат времени: 09.00-10.30 или 09.00.")
            return True
        data["start"] = f"{int(m.group(1)):02d}.{m.group(2)}"
        data["end"] = f"{int(m.group(3)):02d}.{m.group(4)}" if m.group(3) else ""
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("lesson_room", json.dumps(data), chat_id))
        send(chat_id, "Укажи аудиторию или напиши «нет».")
        return True
    if stage == "lesson_room":
        data["room"] = "" if value.lower() == "нет" else value
        query("UPDATE schedule_flow SET stage=?,payload=? WHERE chat_id=?", ("lesson_teacher", json.dumps(data), chat_id))
        send(chat_id, "Укажи преподавателя или напиши «нет».")
        return True
    if stage == "lesson_teacher":
        data["teacher"] = "" if value.lower() == "нет" else value
        numbers = data.get("numbers", [data.get("number", 0)])
        types = ["round", "square"] if data["type"] == "any" else [data["type"]]
        for number in numbers:
            for typ in types:
                query("INSERT INTO lessons(chat_id,week_number,week_type,weekday,subject,start_time,end_time,room,teacher) VALUES(?,?,?,?,?,?,?,?,?)",
                      (chat_id, number, typ, data["day"], data["subject"], data["start"], data.get("end", ""), data.get("room", ""), data.get("teacher", "")))
        query("DELETE FROM schedule_flow WHERE chat_id=?", (chat_id,))
        number_label = "любая неделя" if numbers == [0] else "недели №" + ", №".join(str(n) for n in numbers)
        type_label = "круглая и квадратная" if data['type'] == "any" else week_type_label(data['type'])
        send(chat_id, f"✅ Добавил пару: {number_label}, {type_label}, {WEEKDAY_NAMES[data['day']]}, {data['start']} — {data['subject']}.")
        return True
    return False

def parse_weekday_only(text):
    t = text.lower().replace("ё", "е")
    patterns = [(r"понедельник",0),(r"вторник",1),(r"сред",2),(r"четверг",3),(r"пятниц",4),(r"суббот",5),(r"воскрес",6)]
    for pat, n in patterns:
        if re.search(pat, t): return n
    return None

def show_lessons(chat_id, d):
    # Разовые отработки доступны даже до настройки недельного цикла.
    query("DELETE FROM one_off_lessons WHERE chat_id=? AND lesson_date<?", (chat_id, now().date().isoformat()))
    oneoffs = query("SELECT * FROM one_off_lessons WHERE chat_id=? AND lesson_date=? ORDER BY start_time", (chat_id, d.isoformat()), all_rows=True)
    info = get_week_info(chat_id, d)
    rows = []
    if info:
        number, typ = info
        rows = query("SELECT * FROM lessons WHERE chat_id=? AND (week_number=0 OR week_number=?) AND (week_type='any' OR week_type=?) AND weekday=? ORDER BY start_time",
                     (chat_id, number, typ, d.weekday()), all_rows=True)
        header = f"🎓 {WEEKDAY_NAMES[d.weekday()].capitalize()}, {d.strftime('%d.%m.%Y')}\nНеделя №{number} · {week_type_label(typ)}"
    else:
        header = f"🎓 {WEEKDAY_NAMES[d.weekday()].capitalize()}, {d.strftime('%d.%m.%Y')}"
    if not rows and not oneoffs:
        note = "\n\nНедельное расписание ещё не настроено. Отправь /weeksetup." if not info else "\n\nПар на этот день пока нет."
        send(chat_id, header + note)
        return
    lines = []
    for i, r in enumerate(rows, 1):
        line = f"{i}. {r['start_time']}"
        if r["end_time"]: line += f"–{r['end_time']}"
        line += f" — {r['subject']}"
        if r["room"]: line += f"\n   Аудитория: {r['room']}"
        if r["teacher"]: line += f"\n   Преподаватель: {r['teacher']}"
        lines.append(line)
    for r in oneoffs:
        line = f"📝 Разовая отработка · {r['start_time']}"
        if r["end_time"]: line += f"–{r['end_time']}"
        line += f" — {r['subject']}"
        if r["room"]: line += f"\n   Аудитория: {r['room']}"
        if r["teacher"]: line += f"\n   Преподаватель: {r['teacher']}"
        lines.append(line)
    send(chat_id, header + "\n\n" + "\n\n".join(lines))

def show_timetable_week(chat_id, start=None):
    start = monday_of(start or now().date())
    parts = []
    for i in range(7):
        d = start + timedelta(days=i)
        info = get_week_info(chat_id, d)
        if not info: 
            send(chat_id, "Сначала настрой цикл недель: /weeksetup")
            return
        number, typ = info
        rows = query("SELECT * FROM lessons WHERE chat_id=? AND (week_number=0 OR week_number=?) AND (week_type='any' OR week_type=?) AND weekday=? ORDER BY start_time",
                     (chat_id, number, typ, d.weekday()), all_rows=True)
        oneoffs = query("SELECT * FROM one_off_lessons WHERE chat_id=? AND lesson_date=? ORDER BY start_time", (chat_id, d.isoformat()), all_rows=True)
        parts.append(f"{WEEKDAY_NAMES[i].capitalize()} — неделя №{number}, {week_type_label(typ)}")
        if rows or oneoffs:
            for r in rows:
                tm = r['start_time'] + ("–" + r['end_time'] if r['end_time'] else "")
                extra = (f" · {r['room']}" if r['room'] else "")
                parts.append(f"  {tm} — {r['subject']}{extra}")
            for r in oneoffs:
                tm = r['start_time'] + ("–" + r['end_time'] if r['end_time'] else "")
                extra = (f" · {r['room']}" if r['room'] else "")
                parts.append(f"  📝 {tm} — {r['subject']}{extra} (разовая отработка)")
        else:
            parts.append("  Пар нет")
    send(chat_id, "🗓 Учебное расписание на неделю\n\n" + "\n".join(parts))

def schedule_help(chat_id):
    send(chat_id, "🎓 Учебное расписание\n\n/weeksetup — указать текущую неделю №1/2/3, тип (круглая/квадратная) и понедельник начала отсчёта.\n/filltimetable — быстро заполнить всё расписание по дням для недель №1, №2, №3, затем для круглых и квадратных недель.\n/addlesson или «добавить пару» — добавить повторяющуюся пару; она появится в выбранные недели.\n/oneoff или «добавить отработку» — добавить разовую пару на конкретную дату; после этого дня она исчезнет.\n/timetable — расписание на текущую неделю.\n\nЧтобы посмотреть пары: «пары сегодня», «пары завтра» или «пары в следующий вторник».\n\nЦиклы независимы: номер 1→2→3→1, тип круглая↔квадратная. Команда /cancel отменяет текущий ввод.")


def handle_text(chat_id, text):
    # Удаляем завершившиеся разовые отработки при каждом обращении к боту.
    query("DELETE FROM one_off_lessons WHERE chat_id=? AND lesson_date<?", (chat_id, now().date().isoformat()))
    raw = text.strip()
    low = raw.lower()

    # Сначала обрабатываем отдельный диалог учебного расписания.
    if low == "/weeksetup":
        start_schedule_setup(chat_id); return
    if low in ("/filltimetable", "/bulk_schedule", "заполнить расписание"):
        start_bulk_schedule(chat_id); return
    # Быстрый запуск добавления пары из любого места диалога.
    # Повторная команда перезапускает только текущий ввод пары, не меняя расписание.
    if low in ("/addlesson", "добавить пару", "добавь пару", "новая пара", "➕ добавить пару"):
        start_lesson_flow(chat_id); return
    if low in ("/oneoff", "добавить отработку", "добавь отработку", "📝 добавить отработку"):
        start_oneoff_flow(chat_id); return
    if low == "/timetable" or raw == "🎓 Учебное расписание":
        show_timetable_week(chat_id); return
    if low in ("/schedule", "расписание занятий", "учебное расписание"):
        schedule_help(chat_id); return
    flow_row = query("SELECT * FROM schedule_flow WHERE chat_id=?", (chat_id,), one=True)
    if flow_row and flow_row["stage"].startswith("oneoff_"):
        if oneoff_flow_step(chat_id, raw): return
    if flow_row and flow_row["stage"] == "bulk_schedule":
        if raw.lower() in ("/cancel", "отмена", "cancel"):
            query("DELETE FROM schedule_flow WHERE chat_id=?", (chat_id,))
            send(chat_id, "Заполнение расписания отменено.")
            return
        try:
            bulk_data = json.loads(flow_row["payload"] or "{}")
        except Exception:
            bulk_data = {"index": 0, "items": []}
        if bulk_schedule_step(chat_id, bulk_data, raw): return
    if flow_row:
        if schedule_flow_step(chat_id, raw): return
    if re.search(r"\bпары\b", low):
        d = parse_day(raw) or now().date()
        show_lessons(chat_id, d); return

    state = get_state(chat_id)
    # Явная новая команда отменяет старый незавершённый вопрос.
    new_command = (
        raw in ("📅 Сегодня", "сегодня", "🌅 Завтра", "завтра", "🗓 Неделя", "неделя",
                "📆 Месяц", "месяц", "📋 Все задачи", "все задачи", "мои задачи",
                "➕ Добавить задачу", "добавить задачу", "добавь задачу", "➕ Добавить пару", "📝 Добавить отработку", "добавить пару", "добавить отработку",
                "🗑 Удалить задачу", "удалить задачу", "❓ Помощь", "помощь")
        or low.startswith(("/", "удали ", "удалить ", "убери ", "убрать ", "добавь ", "добавить ", "создай ", "запланируй "))
        or bool(re.search(r"\b(какое число|какого числа|какая дата|число будет)\b", low))
        or bool(parse_day(raw) and parse_time(raw) and clean_title(raw))
    )
    if state and state["state"] and new_command:
        clear_state(chat_id)
        state = None
    if state and state["state"]:
        if state["state"] == "need_title":
            if not raw.startswith("/") and raw not in ("📅 Сегодня", "🌅 Завтра", "🗓 Неделя", "📆 Месяц", "📋 Все задачи", "🗑 Удалить задачу", "❓ Помощь"):
                start_add(chat_id, raw)
                return
            clear_state(chat_id)
        elif state["state"] == "need_delete":
            clear_state(chat_id)
            if not raw.startswith("/") and raw not in ("📅 Сегодня", "🌅 Завтра", "🗓 Неделя", "📆 Месяц", "📋 Все задачи", "❓ Помощь"):
                ask_delete(chat_id, raw)
                return
        elif state["state"] in ("need_date_time", "need_time"):
            day = parse_day(raw)
            tm = parse_time(raw)
            if not day and tm and state["draft_date"]:
                day = date.fromisoformat(state["draft_date"])
            # Произвольный текст не считается ответом на старый вопрос.
            if day or tm:
                if not tm:
                    set_state(chat_id, "need_time", state["draft_title"], day.isoformat())
                    send(chat_id, f"Для «{state['draft_title']}» на {day.strftime('%d.%m.%Y')}. Во сколько? Например, 09.30.")
                    return
                if not day:
                    send(chat_id, "Укажи день и время, например: завтра в 09.30.")
                    return
                due = datetime.combine(day, dtime(tm[0], tm[1]), TZ)
                ident = add_task(chat_id, state["draft_title"], due)
                title = state["draft_title"]
                clear_state(chat_id)
                send(chat_id, f"✅ Добавил задачу #{ident}\\n{title}\\n{due.strftime('%d.%m.%Y в %H:%M')}")
                return
            clear_state(chat_id)

    if raw in ("📅 Сегодня", "сегодня"):
        d = now().date()
        show_period(chat_id, datetime.combine(d, dtime.min, TZ), datetime.combine(d + timedelta(days=1), dtime.min, TZ), "📅 Сегодня")
        return
    if raw in ("🌅 Завтра", "завтра"):
        d = now().date() + timedelta(days=1)
        show_period(chat_id, datetime.combine(d, dtime.min, TZ), datetime.combine(d + timedelta(days=1), dtime.min, TZ), "🌅 Завтра")
        return
    if raw in ("🗓 Неделя", "неделя", "расписание на неделю"):
        d = now().date()
        show_period(chat_id, datetime.combine(d, dtime.min, TZ), datetime.combine(d + timedelta(days=7), dtime.min, TZ), "🗓 Ближайшие 7 дней")
        return
    if raw in ("📆 Месяц", "месяц", "расписание на месяц"):
        d = now().date()
        show_period(chat_id, datetime.combine(d, dtime.min, TZ), datetime.combine(d + timedelta(days=31), dtime.min, TZ), "📆 Ближайшие 31 день")
        return
    asked_date = weekday_date_question(raw)
    if asked_date:
        names = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
        send(chat_id, f"📅 Ближайшая дата: {names[asked_date.weekday()]}, {asked_date.strftime('%d.%m.%Y')}.")
        return
    if raw in ("📋 Все задачи", "все задачи", "мои задачи"):
        show_all(chat_id)
        return
    if raw in ("➕ Добавить задачу", "добавить задачу", "добавь задачу"):
        start_add(chat_id)
        return
    if raw in ("🗑 Удалить задачу", "удалить задачу"):
        ask_delete(chat_id, "")
        return
    if raw in ("❓ Помощь", "/help", "помощь"):
        send(chat_id, help_message())
        return

    if low.startswith("/start") or low.startswith("/help"):
        send(chat_id, "Привет! Это AI Calendar — твой календарь.\n\n" + help_message())
    elif low.startswith("/today"):
        handle_text(chat_id, "сегодня")
    elif low.startswith("/tomorrow"):
        handle_text(chat_id, "завтра")
    elif low.startswith("/week"):
        handle_text(chat_id, "неделя")
    elif low.startswith("/month"):
        handle_text(chat_id, "месяц")
    elif low.startswith("/list"):
        show_all(chat_id)
    elif low.startswith("/add"):
        start_add(chat_id, raw[4:].strip())
    elif low.startswith("/delete"):
        ask_delete(chat_id, raw[7:].strip())
    elif re.match(r"^(удали|удалить|убери|убрать)\b", low):
        ask_delete(chat_id, raw)
    elif re.match(r"^(выполнено|сделал|готово)\s+#?\d+", low):
        ident = int(re.search(r"\d+", low).group())
        row = query("SELECT id FROM tasks WHERE chat_id=? AND id=?", (chat_id, ident), one=True)
        if row:
            query("UPDATE tasks SET done=1 WHERE chat_id=? AND id=?", (chat_id, ident))
            send(chat_id, f"✅ Задача #{ident} отмечена выполненной.")
        else:
            send(chat_id, "Не нашёл задачу с таким номером.")
    elif re.match(r"^(верни|возобнови)\s+#?\d+", low):
        ident = int(re.search(r"\d+", low).group())
        query("UPDATE tasks SET done=0 WHERE chat_id=? AND id=?", (chat_id, ident))
        send(chat_id, f"Задача #{ident} снова активна.")
    elif re.match(r"^(измени|переименуй)\s+#?\d+", low):
        m = re.match(r"^(?:измени|переименуй)\s+#?(\d+)\s+(?:на\s+)?(.+)$", raw, re.I)
        if not m:
            send(chat_id, "Напиши так: Измени 12 на Подготовить доклад.")
        else:
            query("UPDATE tasks SET title=? WHERE chat_id=? AND id=?", (m.group(2), chat_id, int(m.group(1))))
            send(chat_id, "Название задачи обновлено.")
    elif re.search(r"\b(какое число|какого числа|какая дата|число будет)\b", low):
        day = parse_day(raw)
        if day:
            names = ["понедельник", "вторник", "среду", "четверг", "пятницу", "субботу", "воскресенье"]
            send(chat_id, f"📅 {names[day.weekday()].capitalize()}, {day.strftime('%d.%m.%Y')}.")
        else:
            send(chat_id, "Уточни день недели, например: «Какое число будет в четверг?»")
    else:
        # Добавление естественной фразой: дата + время + название в любом порядке.
        day = parse_day(raw)
        tm = parse_time(raw)
        title = clean_title(raw)
        if day and tm and title:
            due = datetime.combine(day, dtime(tm[0], tm[1]), TZ)
            ident = add_task(chat_id, title, due)
            send(chat_id, f"✅ Добавил задачу #{ident}\n{title}\n{due.strftime('%d.%m.%Y в %H:%M')}")
        elif title and (day or tm):
            start_add(chat_id, raw)
        else:
            send(chat_id, "Не совсем понял запрос. Нажми «Добавить задачу» или напиши, например:\n«Завтра в 15.00 встреча с врачом».\n\nДля подсказки отправь «Помощь».")


def handle_callback(callback):
    data = callback.get("data", "")
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    callback_id = callback.get("id")
    try:
        if data.startswith("del:") and chat_id:
            ident = int(data.split(":", 1)[1])
            row = query("SELECT title FROM tasks WHERE chat_id=? AND id=? AND done=0", (chat_id, ident), one=True)
            if row:
                query("DELETE FROM tasks WHERE chat_id=? AND id=?", (chat_id, ident))
                telegram("answerCallbackQuery", {"callback_query_id": callback_id, "text": "Задача удалена"})
                send(chat_id, f"🗑 Удалил задачу «{row['title']}».")
            else:
                telegram("answerCallbackQuery", {"callback_query_id": callback_id, "text": "Задача уже не найдена"})
        else:
            telegram("answerCallbackQuery", {"callback_query_id": callback_id, "text": "Отменено"})
            if chat_id:
                send(chat_id, "Удаление отменено.")
    except Exception as exc:
        print("callback error:", repr(exc))


def main():
    init_db()
    print("AI Calendar запущен.")
    offset = None
    while True:
        try:
            params = {"timeout": 25, "allowed_updates": json.dumps(["message", "callback_query"])}
            if offset is not None:
                params["offset"] = offset
            updates = telegram("getUpdates", params, timeout=35)
            for update in updates:
                offset = update["update_id"] + 1
                if "callback_query" in update:
                    handle_callback(update["callback_query"])
                else:
                    msg = update.get("message") or {}
                    chat_id = (msg.get("chat") or {}).get("id")
                    text = msg.get("text", "")
                    if chat_id and text:
                        try:
                            handle_text(chat_id, text)
                        except Exception as exc:
                            print("message error:", repr(exc))
                            send(chat_id, "Не получилось обработать сообщение. Попробуй ещё раз или отправь «Помощь».")
                    elif chat_id and (msg.get("document") or msg.get("photo")):
                        send(chat_id, "📎 Файл получил. Автоматическое распознавание фото/PDF в этой сборке пока не подключено. Чтобы не внести пары с ошибками, используй /addlesson для ручного ввода; импорт из файла добавим следующим шагом.")
        except Exception as exc:
            print("polling error:", repr(exc))
            time.sleep(5)


if __name__ == "__main__":
    init_db()
    main()
