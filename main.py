#!/usr/bin/env python3
# AI Calendar — Telegram-бот календаря без внешней ИИ-модели.
# Python 3.10+, только стандартная библиотека.
#
# Переменная окружения: AI_CALENDAR_BOT_TOKEN (или BOT_TOKEN).
# Важно: запускайте только один экземпляр бота с одним токеном.

import os
import re
import csv
import io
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
API = f"https://api.telegram.org/bot{TOKEN}/"
DB_FILE = os.getenv("AI_CALENDAR_DB", "ai_calendar.db")
POLL_TIMEOUT = 25

if not TOKEN:
    raise SystemExit("Не найден токен. Добавьте AI_CALENDAR_BOT_TOKEN в Secrets/переменные окружения.")

db_lock = threading.RLock()
db = sqlite3.connect(DB_FILE, check_same_thread=False)
db.row_factory = sqlite3.Row


def now():
    return datetime.now(TZ)


def init_db():
    with db_lock:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS tasks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            due TEXT NOT NULL,
            done INTEGER NOT NULL DEFAULT 0,
            priority TEXT NOT NULL DEFAULT 'Средний',
            category TEXT NOT NULL DEFAULT 'Личное',
            note TEXT NOT NULL DEFAULT '',
            repeat TEXT NOT NULL DEFAULT '',
            reminded INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS notes(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS shopping(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            item TEXT NOT NULL,
            bought INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS goals(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            target INTEGER NOT NULL DEFAULT 1,
            progress INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings(
            chat_id INTEGER PRIMARY KEY,
            reminder_minutes INTEGER NOT NULL DEFAULT 15,
            morning_time TEXT NOT NULL DEFAULT '08:00',
            evening_time TEXT NOT NULL DEFAULT '20:00',
            last_morning TEXT NOT NULL DEFAULT '',
            last_evening TEXT NOT NULL DEFAULT ''
        );
        """)
        db.commit()


def sql(query, params=(), one=False, all_rows=False):
    with db_lock:
        cur = db.execute(query, params)
        rows = cur.fetchall() if all_rows else (cur.fetchone() if one else None)
        db.commit()
        return rows


def api(method, data=None, timeout=35):
    payload = urllib.parse.urlencode(data or {}).encode()
    req = urllib.request.Request(API + method, data=payload)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Telegram API error"))
    return result["result"]


def send(chat_id, text, reply_markup=None):
    data = {"chat_id": chat_id, "text": text}
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    try:
        api("sendMessage", data)
    except Exception as exc:
        print("send error:", exc)


def send_document(chat_id, filename, content, caption=""):
    boundary = "----AICalendarBoundary"
    body = []
    def field(name, value):
        body.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    field("chat_id", str(chat_id))
    if caption:
        field("caption", caption)
    body.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode())
    body.append(content if isinstance(content, bytes) else content.encode("utf-8"))
    body.append(f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(API + "sendDocument", data=b"".join(body),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=60) as response:
        result = json.loads(response.read().decode())
    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Не удалось отправить файл"))


def get_settings(chat_id):
    row = sql("SELECT * FROM settings WHERE chat_id=?", (chat_id,), one=True)
    if not row:
        sql("INSERT OR IGNORE INTO settings(chat_id) VALUES(?)", (chat_id,))
        row = sql("SELECT * FROM settings WHERE chat_id=?", (chat_id,), one=True)
    return row


def parse_datetime(text):
    """Поддерживает: сегодня/завтра/послезавтра, DD.MM[.YYYY], YYYY-MM-DD и время HH:MM."""
    raw = text.strip().lower()
    current = now()
    day = current.date()
    if "послезавтра" in raw:
        day += timedelta(days=2)
    elif "завтра" in raw:
        day += timedelta(days=1)
    else:
        m = re.search(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?\b", raw)
        iso = re.search(r"\b(20\d{2})-(\d{2})-(\d{2})\b", raw)
        if m:
            dd, mm, yy = int(m.group(1)), int(m.group(2)), int(m.group(3) or current.year)
            day = date(yy, mm, dd)
        elif iso:
            day = date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
    tm = re.search(r"\b(?:в\s*)?([01]?\d|2[0-3]):([0-5]\d)\b", raw)
    hour, minute = (int(tm.group(1)), int(tm.group(2))) if tm else (9, 0)
    return datetime.combine(day, dtime(hour, minute), TZ)


def human_dt(value):
    dt = datetime.fromisoformat(value)
    return dt.strftime("%d.%m.%Y в %H:%M")


def task_line(row):
    status = "✅" if row["done"] else "▫️"
    return f'{status} #{row["id"]} — {row["title"]}\n   {human_dt(row["due"])} | {row["priority"]} | {row["category"]}'


def list_tasks(chat_id, start=None, end=None, include_done=False):
    query = "SELECT * FROM tasks WHERE chat_id=?"
    params = [chat_id]
    if start:
        query += " AND due>=?"
        params.append(start.isoformat())
    if end:
        query += " AND due<?"
        params.append(end.isoformat())
    if not include_done:
        query += " AND done=0"
    query += " ORDER BY due LIMIT 150"
    return sql(query, tuple(params), all_rows=True)


def show_tasks(chat_id, rows, heading):
    if not rows:
        send(chat_id, heading + "\n\nПока задач нет.")
    else:
        send(chat_id, heading + "\n\n" + "\n\n".join(task_line(r) for r in rows))


def add_task(chat_id, title, due):
    sql("INSERT INTO tasks(chat_id,title,due,created) VALUES(?,?,?,?)",
        (chat_id, title.strip(), due.isoformat(), now().isoformat()))
    row = sql("SELECT last_insert_rowid() AS id", one=True)
    return row["id"]


def help_text():
    return """📅 AI Calendar — команды

РАСПИСАНИЕ
/today — задачи на сегодня
/tomorrow — задачи на завтра
/week — расписание на 7 дней
/month — расписание на месяц
/list — все незавершённые задачи
/search текст — поиск задач

ЗАДАЧИ
/add Название | завтра 18:30 — добавить задачу
/delete ID — удалить задачу
/done ID — отметить выполненной
/undo ID — вернуть в активные
/edit ID | Новый текст — изменить название
/move ID | 15.12 14:00 — перенести дату и время
/priority ID | Высокий — приоритет
/category ID | Учёба — категория
/note ID | Текст — заметка к задаче
/repeat ID | daily/weekly/monthly/off — повтор

ДОПОЛНИТЕЛЬНО
/shopping — список покупок
/buy Название — добавить покупку
/bought ID — отметить покупку
/notes — заметки
/newnote Заголовок | текст — новая заметка
/goals — цели
/goal Название | число — создать цель
/progress ID | число — установить прогресс
/stats — статистика
/timer минуты | название — таймер
/stopwatch — запустить секундомер
/stoptimer — остановить таймер/секундомер
/summary — сводка на сегодня
/remind минуты — напоминать за N минут
/export — выгрузить задачи в CSV
/backup — резервная копия данных
/help — эта справка

Даты: сегодня, завтра, послезавтра, 15.12, 15.12.2026.
Время: 09:30. Часовой пояс: Москва (UTC+3).

Пример: /add Подготовить проект | завтра 17:00"""


def split_pipe(value):
    parts = [p.strip() for p in value.split("|", 1)]
    return parts[0], parts[1] if len(parts) > 1 else ""


def get_task(chat_id, task_id):
    return sql("SELECT * FROM tasks WHERE id=? AND chat_id=?", (task_id, chat_id), one=True)


def handle(chat_id, text):
    text = text.strip()
    if not text:
        return
    if not text.startswith("/"):
        # Удобный короткий формат без отдельной команды.
        m = re.match(r"^(.*)\s+\|\s+(сегодня|завтра|послезавтра|\d{1,2}[./]\d{1,2}.*)$", text, re.I)
        if m:
            title, when = m.group(1).strip(), m.group(2).strip()
            if title:
                task_id = add_task(chat_id, title, parse_datetime(when))
                send(chat_id, f"Добавил задачу #{task_id}: {title}\n{human_dt(parse_datetime(when))}")
            return
        send(chat_id, "Я пока понимаю команды из списка. Отправь /help — там есть примеры.")
        return

    command, _, arg = text.partition(" ")
    command = command.split("@")[0].lower()
    arg = arg.strip()

    if command in ("/start", "/help"):
        send(chat_id, "Привет! Я AI Calendar — календарь и планировщик.\n\n" + help_text())
    elif command == "/today":
        d = now().date()
        show_tasks(chat_id, list_tasks(chat_id, datetime.combine(d, dtime.min, TZ), datetime.combine(d + timedelta(days=1), dtime.min, TZ)), "📌 Сегодня")
    elif command == "/tomorrow":
        d = now().date() + timedelta(days=1)
        show_tasks(chat_id, list_tasks(chat_id, datetime.combine(d, dtime.min, TZ), datetime.combine(d + timedelta(days=1), dtime.min, TZ)), "📌 Завтра")
    elif command == "/week":
        start = datetime.combine(now().date(), dtime.min, TZ)
        show_tasks(chat_id, list_tasks(chat_id, start, start + timedelta(days=7)), "🗓 Расписание на 7 дней")
    elif command == "/month":
        start = datetime.combine(now().date(), dtime.min, TZ)
        show_tasks(chat_id, list_tasks(chat_id, start, start + timedelta(days=31)), "🗓 Расписание на ближайшие 31 день")
    elif command == "/list":
        show_tasks(chat_id, list_tasks(chat_id), "📋 Все активные задачи")
    elif command == "/add":
        title, when = split_pipe(arg)
        if not title or not when:
            send(chat_id, "Формат: /add Название задачи | завтра 18:30")
        else:
            due = parse_datetime(when)
            task_id = add_task(chat_id, title, due)
            send(chat_id, f"✅ Добавил задачу #{task_id}\n{title}\n{human_dt(due)}")
    elif command in ("/delete", "/done", "/undo"):
        try:
            task_id = int(arg.split()[0])
        except (ValueError, IndexError):
            send(chat_id, f"Формат: {command} ID")
            return
        row = get_task(chat_id, task_id)
        if not row:
            send(chat_id, "Не нашёл задачу с таким ID.")
        elif command == "/delete":
            sql("DELETE FROM tasks WHERE id=? AND chat_id=?", (task_id, chat_id))
            send(chat_id, f"🗑 Задача #{task_id} удалена.")
        else:
            done = 1 if command == "/done" else 0
            sql("UPDATE tasks SET done=?, reminded=0 WHERE id=? AND chat_id=?", (done, task_id, chat_id))
            send(chat_id, "✅ Задача отмечена выполненной." if done else "Задача снова активна.")
    elif command in ("/edit", "/move", "/priority", "/category", "/note", "/repeat"):
        left, right = split_pipe(arg)
        try:
            task_id = int(left.split()[0])
        except (ValueError, IndexError):
            send(chat_id, f"Формат: {command} ID | значение")
            return
        row = get_task(chat_id, task_id)
        if not row:
            send(chat_id, "Не нашёл задачу с таким ID.")
            return
        if not right:
            send(chat_id, f"Добавь значение после вертикальной черты. Пример: {command} {task_id} | значение")
            return
        if command == "/edit":
            sql("UPDATE tasks SET title=? WHERE id=? AND chat_id=?", (right, task_id, chat_id))
            msg = "Название задачи изменено."
        elif command == "/move":
            due = parse_datetime(right)
            sql("UPDATE tasks SET due=?, reminded=0 WHERE id=? AND chat_id=?", (due.isoformat(), task_id, chat_id))
            msg = "Задача перенесена на " + human_dt(due)
        elif command == "/priority":
            val = right.capitalize()
            if val not in ("Низкий", "Средний", "Высокий"):
                send(chat_id, "Приоритет: Низкий, Средний или Высокий.")
                return
            sql("UPDATE tasks SET priority=? WHERE id=? AND chat_id=?", (val, task_id, chat_id))
            msg = "Приоритет обновлён."
        elif command == "/category":
            sql("UPDATE tasks SET category=? WHERE id=? AND chat_id=?", (right[:40], task_id, chat_id))
            msg = "Категория обновлена."
        elif command == "/note":
            sql("UPDATE tasks SET note=? WHERE id=? AND chat_id=?", (right, task_id, chat_id))
            msg = "Заметка сохранена."
        else:
            val = right.lower()
            if val not in ("daily", "weekly", "monthly", "off", "нет"):
                send(chat_id, "Повтор: daily, weekly, monthly или off.")
                return
            sql("UPDATE tasks SET repeat=? WHERE id=? AND chat_id=?", ("" if val in ("off", "нет") else val, task_id, chat_id))
            msg = "Повтор задачи обновлён."
        send(chat_id, "✅ " + msg)
    elif command == "/search":
        if not arg:
            send(chat_id, "Формат: /search часть названия")
        else:
            rows = sql("SELECT * FROM tasks WHERE chat_id=? AND title LIKE ? ORDER BY due LIMIT 50",
                       (chat_id, "%" + arg + "%"), all_rows=True)
            show_tasks(chat_id, rows, "🔎 Результаты поиска")
    elif command == "/remind":
        try:
            mins = int(arg)
            if not 0 <= mins <= 1440:
                raise ValueError()
            sql("INSERT INTO settings(chat_id,reminder_minutes) VALUES(?,?) ON CONFLICT(chat_id) DO UPDATE SET reminder_minutes=excluded.reminder_minutes",
                (chat_id, mins))
            send(chat_id, f"Напоминание будет приходить за {mins} минут.")
        except ValueError:
            send(chat_id, "Формат: /remind 15 (от 0 до 1440 минут).")
    elif command == "/shopping":
        rows = sql("SELECT * FROM shopping WHERE chat_id=? AND bought=0 ORDER BY id", (chat_id,), all_rows=True)
        send(chat_id, "🛒 Список покупок\n\n" + ("\n".join(f'▫️ #{r["id"]} {r["item"]}' for r in rows) if rows else "Список пуст."))
    elif command == "/buy":
        if not arg:
            send(chat_id, "Формат: /buy Молоко")
        else:
            sql("INSERT INTO shopping(chat_id,item,created) VALUES(?,?,?)", (chat_id, arg, now().isoformat()))
            send(chat_id, "Добавил в список покупок: " + arg)
    elif command == "/bought":
        try:
            item_id = int(arg)
            sql("UPDATE shopping SET bought=1 WHERE id=? AND chat_id=?", (item_id, chat_id))
            send(chat_id, "Покупка отмечена. Если ID был верным, она убрана из активного списка.")
        except ValueError:
            send(chat_id, "Формат: /bought ID")
    elif command == "/notes":
        rows = sql("SELECT * FROM notes WHERE chat_id=? ORDER BY id DESC LIMIT 30", (chat_id,), all_rows=True)
        send(chat_id, "📝 Заметки\n\n" + ("\n\n".join(f'#{r["id"]} {r["title"]}\n{r["body"]}' for r in rows) if rows else "Заметок пока нет."))
    elif command == "/newnote":
        title, body = split_pipe(arg)
        if not title or not body:
            send(chat_id, "Формат: /newnote Заголовок | текст заметки")
        else:
            sql("INSERT INTO notes(chat_id,title,body,created) VALUES(?,?,?,?)", (chat_id, title, body, now().isoformat()))
            send(chat_id, "Заметка сохранена.")
    elif command == "/goals":
        rows = sql("SELECT * FROM goals WHERE chat_id=? ORDER BY id DESC", (chat_id,), all_rows=True)
        send(chat_id, "🎯 Цели\n\n" + ("\n".join(f'#{r["id"]} {r["title"]}: {r["progress"]}/{r["target"]}' for r in rows) if rows else "Целей пока нет."))
    elif command == "/goal":
        title, target = split_pipe(arg)
        try:
            target_n = int(target)
            if not title or target_n < 1:
                raise ValueError()
            sql("INSERT INTO goals(chat_id,title,target,created) VALUES(?,?,?,?)", (chat_id, title, target_n, now().isoformat()))
            send(chat_id, "Цель добавлена.")
        except ValueError:
            send(chat_id, "Формат: /goal Прочитать книги | 12")
    elif command == "/progress":
        ident, value = split_pipe(arg)
        try:
            goal_id, progress = int(ident), int(value)
            sql("UPDATE goals SET progress=? WHERE id=? AND chat_id=?", (max(0, progress), goal_id, chat_id))
            send(chat_id, "Прогресс обновлён.")
        except ValueError:
            send(chat_id, "Формат: /progress ID | число")
    elif command == "/stats":
        total = sql("SELECT COUNT(*) n FROM tasks WHERE chat_id=?", (chat_id,), one=True)["n"]
        done = sql("SELECT COUNT(*) n FROM tasks WHERE chat_id=? AND done=1", (chat_id,), one=True)["n"]
        active = total - done
        shopping = sql("SELECT COUNT(*) n FROM shopping WHERE chat_id=? AND bought=0", (chat_id,), one=True)["n"]
        goals = sql("SELECT COUNT(*) n FROM goals WHERE chat_id=?", (chat_id,), one=True)["n"]
        send(chat_id, f"📊 Статистика\n\nВсего задач: {total}\nВыполнено: {done}\nАктивных: {active}\nПокупок в списке: {shopping}\nЦелей: {goals}")
    elif command == "/timer":
        parts = arg.split("|", 1)
        try:
            mins = int(parts[0].strip())
            if not 1 <= mins <= 10080:
                raise ValueError()
            title = parts[1].strip() if len(parts) > 1 and parts[1].strip() else "Таймер"
            due = now() + timedelta(minutes=mins)
            sql("INSERT INTO tasks(chat_id,title,due,category,created) VALUES(?,?,?,?,?)",
                (chat_id, "⏱ " + title, due.isoformat(), "Таймер", now().isoformat()))
            send(chat_id, f"Таймер запущен на {mins} мин. Напомню в {due.strftime('%H:%M')}.")
        except ValueError:
            send(chat_id, "Формат: /timer 10 | Название")
    elif command == "/stopwatch":
        sql("INSERT INTO settings(chat_id) VALUES(?) ON CONFLICT(chat_id) DO NOTHING", (chat_id,))
        sql("UPDATE settings SET last_evening=? WHERE chat_id=?", ("STOPWATCH:" + now().isoformat(), chat_id))
        send(chat_id, "Секундомер запущен. Для остановки отправь /stoptimer.")
    elif command == "/stoptimer":
        row = get_settings(chat_id)
        marker = row["last_evening"]
        if marker.startswith("STOPWATCH:"):
            try:
                started = datetime.fromisoformat(marker.replace("STOPWATCH:", ""))
                seconds = int((now() - started).total_seconds())
                sql("UPDATE settings SET last_evening='' WHERE chat_id=?", (chat_id,))
                send(chat_id, f"Секундомер остановлен: {seconds // 60} мин. {seconds % 60} сек.")
            except Exception:
                send(chat_id, "Не удалось прочитать время секундомера.")
        else:
            send(chat_id, "Секундомер сейчас не запущен. Таймеры-задачи можно удалить командой /delete ID.")
    elif command == "/summary":
        d = now().date()
        rows = list_tasks(chat_id, datetime.combine(d, dtime.min, TZ), datetime.combine(d + timedelta(days=1), dtime.min, TZ))
        done = sql("SELECT COUNT(*) n FROM tasks WHERE chat_id=? AND done=1 AND due>=? AND due<?",
                   (chat_id, datetime.combine(d, dtime.min, TZ).isoformat(), datetime.combine(d + timedelta(days=1), dtime.min, TZ).isoformat()), one=True)["n"]
        send(chat_id, f"🌅 Сводка на {d.strftime('%d.%m.%Y')}\nАктивных задач: {len(rows)}\nВыполнено: {done}\n\n" +
             ("\n\n".join(task_line(r) for r in rows) if rows else "Свободный день — задач нет."))
    elif command == "/export":
        rows = sql("SELECT id,title,due,done,priority,category,note,repeat FROM tasks WHERE chat_id=? ORDER BY due", (chat_id,), all_rows=True)
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["ID", "Задача", "Дата", "Выполнена", "Приоритет", "Категория", "Заметка", "Повтор"])
        for r in rows:
            writer.writerow([r["id"], r["title"], r["due"], r["done"], r["priority"], r["category"], r["note"], r["repeat"]])
        send_document(chat_id, "ai_calendar_tasks.csv", "\ufeff" + out.getvalue(), "Экспорт задач")
    elif command == "/backup":
        data = {}
        for table in ("tasks", "notes", "shopping", "goals", "settings"):
            data[table] = [dict(r) for r in sql(f"SELECT * FROM {table} WHERE chat_id=?", (chat_id,), all_rows=True)] if table != "settings" else ([dict(get_settings(chat_id))])
        send_document(chat_id, "ai_calendar_backup.json", json.dumps(data, ensure_ascii=False, indent=2), "Резервная копия AI Calendar")
    else:
        send(chat_id, "Неизвестная команда. Отправь /help, чтобы увидеть список.")


def reminder_loop():
    while True:
        try:
            current = now()
            rows = sql("SELECT * FROM tasks WHERE done=0 AND reminded=0", all_rows=True)
            for row in rows:
                due = datetime.fromisoformat(row["due"])
                settings = get_settings(row["chat_id"])
                minutes = settings["reminder_minutes"]
                delta = (due - current).total_seconds()
                if 0 <= delta <= minutes * 60:
                    send(row["chat_id"], f'⏰ Напоминание!\n{row["title"]}\nНачало: {human_dt(row["due"])}')
                    sql("UPDATE tasks SET reminded=1 WHERE id=?", (row["id"],))
                elif delta < 0:
                    # Просроченная задача не засыпает чат повторными сообщениями.
                    sql("UPDATE tasks SET reminded=1 WHERE id=?", (row["id"],))
            # Повторяющиеся задачи создаются после выполнения исходной.
            completed = sql("SELECT * FROM tasks WHERE done=1 AND repeat!=''", all_rows=True)
            for row in completed:
                marker = row["note"]
                if marker.startswith("[repeat-created]"):
                    continue
                old_due = datetime.fromisoformat(row["due"])
                if row["repeat"] == "daily":
                    new_due = old_due + timedelta(days=1)
                elif row["repeat"] == "weekly":
                    new_due = old_due + timedelta(days=7)
                else:
                    new_due = old_due + timedelta(days=30)
                sql("INSERT INTO tasks(chat_id,title,due,priority,category,note,repeat,created) VALUES(?,?,?,?,?,?,?,?)",
                    (row["chat_id"], row["title"], new_due.isoformat(), row["priority"], row["category"], row["note"], row["repeat"], now().isoformat()))
                sql("UPDATE tasks SET repeat='', note=? WHERE id=?", ("[repeat-created]" + row["note"], row["id"]))
        except Exception as exc:
            print("reminder loop error:", exc)
        time.sleep(20)


def main():
    init_db()
    threading.Thread(target=reminder_loop, daemon=True).start()
    print("AI Calendar запущен. Ожидаю сообщения...")
    offset = None
    while True:
        try:
            params = {"timeout": POLL_TIMEOUT, "allowed_updates": json.dumps(["message"])}
            if offset is not None:
                params["offset"] = offset
            updates = api("getUpdates", params, timeout=POLL_TIMEOUT + 10)
            for update in updates:
                offset = update["update_id"] + 1
                message = update.get("message") or {}
                chat = message.get("chat") or {}
                chat_id = chat.get("id")
                body = message.get("text", "")
                if chat_id and body:
                    try:
                        handle(chat_id, body)
                    except Exception as exc:
                        print("command error:", repr(exc))
                        send(chat_id, "Произошла ошибка при обработке команды. Проверь формат и попробуй ещё раз. Если повторяется — сообщи, какую команду отправил.")
        except Exception as exc:
            print("polling error:", repr(exc))
            time.sleep(5)


if __name__ == "__main__":
    main()
