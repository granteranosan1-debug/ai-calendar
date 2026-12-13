#!/usr/bin/env python3
# AI Calendar — расширенный Telegram-органайзер без ИИ и сторонних библиотек.
# Python 3.10+. Требуется переменная окружения AI_CALENDAR_BOT_TOKEN.
# Запуск: python main.py

import os, re, json, time, csv, io, sqlite3, urllib.request, urllib.parse
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo

TOKEN = os.getenv("AI_CALENDAR_BOT_TOKEN") or os.getenv("BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("Добавь секрет AI_CALENDAR_BOT_TOKEN в GitHub Actions.")
TZ = ZoneInfo("Europe/Moscow")
DB_FILE = os.getenv("AI_CALENDAR_DB", "ai_calendar.db")
API = f"https://api.telegram.org/bot{TOKEN}/"
db = sqlite3.connect(DB_FILE, check_same_thread=False)
db.row_factory = sqlite3.Row

def init_db():
    db.executescript("""
    CREATE TABLE IF NOT EXISTS tasks(
      id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER NOT NULL,
      calendar TEXT DEFAULT 'Основной', title TEXT NOT NULL, due TEXT NOT NULL,
      category TEXT DEFAULT 'Личное', priority TEXT DEFAULT 'Средний',
      note TEXT DEFAULT '', repeat_rule TEXT DEFAULT '', done INTEGER DEFAULT 0,
      reminder_minutes INTEGER DEFAULT 15, reminded INTEGER DEFAULT 0,
      created TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS notes(
      id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER NOT NULL,
      title TEXT NOT NULL, body TEXT DEFAULT '', created TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS lists(
      id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER NOT NULL,
      name TEXT NOT NULL, item TEXT NOT NULL, done INTEGER DEFAULT 0,
      created TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS goals(
      id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER NOT NULL,
      title TEXT NOT NULL, target INTEGER DEFAULT 1, progress INTEGER DEFAULT 0,
      deadline TEXT DEFAULT '', created TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS settings(
      chat INTEGER PRIMARY KEY, calendar TEXT DEFAULT 'Основной',
      morning TEXT DEFAULT '08:00', evening TEXT DEFAULT '21:00',
      last_morning TEXT DEFAULT '', last_evening TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS timers(
      chat INTEGER PRIMARY KEY, title TEXT NOT NULL, due TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS summary_log(
      chat INTEGER NOT NULL, day TEXT NOT NULL, kind TEXT NOT NULL,
      PRIMARY KEY(chat,day,kind)
    );
    """)
    db.commit()

def now(): return datetime.now(TZ)
def iso(dt): return dt.astimezone(TZ).isoformat()
def api(method, data=None, multipart=None):
    url = API + method
    if multipart is not None:
        boundary = "----AICalendarBoundary"
        chunks = []
        for key, value in multipart.items():
            chunks += [f"--{boundary}\r\n".encode(),
                       f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode(),
                       value if isinstance(value, bytes) else str(value).encode(), b"\r\n"]
        chunks.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(url, data=b"".join(chunks),
             headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    else:
        body = urllib.parse.urlencode(data or {}).encode()
        req = urllib.request.Request(url, data=body)
    with urllib.request.urlopen(req, timeout=50) as r:
        return json.loads(r.read().decode())

def send(chat, text, markup=None):
    data = {"chat_id": chat, "text": str(text)[:4000]}
    if markup: data["reply_markup"] = json.dumps(markup, ensure_ascii=False)
    api("sendMessage", data)

def send_file(chat, filename, content, caption):
    api("sendDocument", multipart={"chat_id": str(chat), "caption": caption,
         "document": (f'Content-Disposition: form-data; name="document"; filename="{filename}"\r\n'
                      f'Content-Type: application/octet-stream\r\n\r\n').encode() + content})

def settings(chat):
    db.execute("INSERT OR IGNORE INTO settings(chat) VALUES(?)", (chat,))
    db.commit()
    return db.execute("SELECT * FROM settings WHERE chat=?", (chat,)).fetchone()

MONTHS = {"января":1,"февраля":2,"марта":3,"апреля":4,"мая":5,"июня":6,
          "июля":7,"августа":8,"сентября":9,"октября":10,"ноября":11,"декабря":12}
WDS = {"понедельник":0,"вторник":1,"среду":2,"среда":2,"четверг":3,
       "пятницу":4,"пятница":4,"субботу":5,"суббота":5,"воскресенье":6}

def parse_dt(s):
    s=s.lower().replace("ё","е"); n=now(); d=None
    if "послезавтра" in s: d=n.date()+timedelta(days=2)
    elif "завтра" in s: d=n.date()+timedelta(days=1)
    elif "сегодня" in s: d=n.date()
    if d is None:
        for word, wd in WDS.items():
            if re.search(r"\b"+word+r"\b",s):
                delta=(wd-n.weekday())%7
                if delta==0: delta=7
                if "следующ" in s and delta<7: delta+=7
                d=n.date()+timedelta(days=delta); break
    if d is None:
        m=re.search(r"\b(\d{1,2})\s+("+ "|".join(MONTHS)+r")\b",s)
        if m:
            try:
                d=date(n.year,MONTHS[m.group(2)],int(m.group(1)))
                if d<n.date(): d=date(n.year+1,d.month,d.day)
            except ValueError: return None
    if d is None:
        m=re.search(r"\b(\d{1,2})[./-](\d{1,2})(?:[./-](\d{4}))?\b",s)
        if m:
            try:
                d=date(int(m.group(3) or n.year),int(m.group(2)),int(m.group(1)))
                if not m.group(3) and d<n.date(): d=date(n.year+1,d.month,d.day)
            except ValueError: return None
    if d is None: return None
    tm=re.search(r"\b(?:в\s*)?([01]?\d|2[0-3]):([0-5]\d)\b",s)
    h,mi=(int(tm.group(1)),int(tm.group(2))) if tm else (12,0)
    return datetime(d.year,d.month,d.day,h,mi,tzinfo=TZ)

def clean_title(s):
    s=re.sub(r"(?i)^(добавь|добавить|создай|запланируй|запиши|напомни(?: мне)?|поставь)\s*","",s.strip())
    s=re.sub(r"(?i)\b(сегодня|завтра|послезавтра|в\s+\w+|\d{1,2}\s+(?:"+"|".join(MONTHS)+r")|\d{1,2}[./-]\d{1,2}(?:[./-]\d{4})?)\b","",s)
    s=re.sub(r"\b(?:в\s*)?(?:[01]?\d|2[0-3]):[0-5]\d\b","",s)
    return re.sub(r"\s+"," ",s).strip(" ,.!—-") or "Задача"

def active_calendar(chat):
    return settings(chat)["calendar"]

def task_rows(chat, start=None, end=None, include_done=False):
    cal=active_calendar(chat)
    q="SELECT * FROM tasks WHERE chat=? AND calendar=?"
    args=[chat,cal]
    if start: q+=" AND due>=?"; args.append(iso(start))
    if end: q+=" AND due<?"; args.append(iso(end))
    if not include_done: q+=" AND done=0"
    return db.execute(q+" ORDER BY due",args).fetchall()

def task_line(r):
    dt=datetime.fromisoformat(r["due"]).astimezone(TZ)
    mark="✓" if r["done"] else "○"
    rep=f" 🔁{r['repeat_rule']}" if r["repeat_rule"] else ""
    return f"{mark} #{r['id']} · {dt:%d.%m %H:%M} · {r['title']} [{r['priority']}; {r['category']}]{rep}"

def add_task(chat,title,due,category="Личное",priority="Средний",note="",repeat="",reminder=15):
    cal=active_calendar(chat)
    cur=db.execute("""INSERT INTO tasks(chat,calendar,title,due,category,priority,note,repeat_rule,reminder_minutes,created)
      VALUES(?,?,?,?,?,?,?,?,?,?)""",(chat,cal,title,iso(due),category,priority,note,repeat,reminder,iso(now())))
    db.commit(); return cur.lastrowid

def period(chat,start,end,label,done=False):
    rows=task_rows(chat,start,end,include_done=done)
    if not rows: send(chat,label+"\nЗадач нет."); return
    send(chat,label+"\n\n"+"\n".join(task_line(r) for r in rows[:60]))

def help_msg():
    return """📅 AI Calendar — личный органайзер (МСК)

БЫСТРЫЕ КОМАНДЫ
/today — сегодня
/tomorrow — завтра
/week — 7 дней
/month — календарный месяц
/list — ближайшие 30 дней
/done 12 — отметить задачу выполненной
/delete 12 — удалить задачу
/move 12 завтра в 16:00 — перенести
/edit 12 Новый текст — переименовать
/search текст — найти задачи
/add текст завтра в 14:00 — добавить
/priority 12 высокий — приоритет
/category 12 Учёба — категория
/repeat 12 weekly — повторять weekly/daily/monthly
/note 12 текст — заметка к задаче

ДОПОЛНИТЕЛЬНО
/shopping — список покупок
/buy молоко — добавить покупку
/bought 3 — отметить покупку
/notes — заметки
/newnote Заголовок | текст — создать заметку
/goals — цели
/goal Название | цель — новая цель
/progress 2 1 — прибавить прогресс
/stats — статистика
/timer 25 — таймер на минуты
/stopwatch — секундомер (запускает отсчёт)
/export — выгрузить задачи CSV
/backup — резервная копия JSON
/calendar Название — переключить календарь
/calendars — показать календари
/summary 08:00 21:00 — время сводок
/help — помощь

Добавление обычной фразой:
«Добавь тренировку завтра в 18:30»
«Запиши оплату 15 декабря в 12:00»
Можно добавить повтор: /repeat ID daily, weekly или monthly.
Без ИИ бот понимает ограниченный набор команд и формулировок."""

def command(chat,text):
    s=text.strip(); low=s.lower().replace("ё","е"); st=settings(chat)
    if low in ("/start","/help","помощь","что ты умеешь"):
        send(chat,"Привет! Я AI Calendar. Управляй расписанием прямо здесь.\n\n"+help_msg()); return
    if low in ("/today","сегодня","расписание на сегодня"):
        n=now(); a=n.replace(hour=0,minute=0,second=0,microsecond=0); period(chat,a,a+timedelta(days=1),"Сегодня"); return
    if low in ("/tomorrow","завтра","расписание на завтра"):
        a=(now()+timedelta(days=1)).replace(hour=0,minute=0,second=0,microsecond=0); period(chat,a,a+timedelta(days=1),"Завтра"); return
    if low in ("/week","неделя","расписание на неделю"):
        a=now().replace(hour=0,minute=0,second=0,microsecond=0); period(chat,a,a+timedelta(days=7),"Ближайшие 7 дней"); return
    if low in ("/month","месяц"):
        n=now(); a=datetime(n.year,n.month,1,tzinfo=TZ); b=datetime(n.year+1,1,1,tzinfo=TZ) if n.month==12 else datetime(n.year,n.month+1,1,tzinfo=TZ)
        period(chat,a,b,"Этот месяц"); return
    if low=="/list":
        a=now().replace(hour=0,minute=0,second=0,microsecond=0); period(chat,a,a+timedelta(days=30),"Ближайшие 30 дней"); return

    m=re.match(r"/add\s+(.+)",s,re.I)
    if m:
        body=m.group(1); due=parse_dt(body)
        if not due: send(chat,"Укажи дату: /add Тренировка завтра в 18:00"); return
        title=clean_title(body); rid=add_task(chat,title,due)
        send(chat,f"Добавлено #{rid}: {title}\n{due:%d.%m.%Y %H:%M} МСК"); return
    if any(w in low for w in ("добавь ","добавить ","создай ","запланируй ","запиши ")):
        due=parse_dt(s)
        if due:
            title=clean_title(s); rid=add_task(chat,title,due)
            send(chat,f"Добавлено #{rid}: {title}\n{due:%d.%m.%Y %H:%M} МСК"); return

    m=re.match(r"/(delete|done|move|edit|priority|category|repeat|note)\s+(\d+)(?:\s+(.+))?$",s,re.I)
    if m:
        action,tid,rest=m.group(1).lower(),int(m.group(2)),(m.group(3) or "").strip()
        row=db.execute("SELECT * FROM tasks WHERE id=? AND chat=? AND calendar=?",(tid,chat,active_calendar(chat))).fetchone()
        if not row: send(chat,"Задача не найдена в активном календаре."); return
        if action=="delete":
            db.execute("DELETE FROM tasks WHERE id=?",(tid,)); db.commit(); send(chat,"Задача удалена."); return
        if action=="done":
            db.execute("UPDATE tasks SET done=1 WHERE id=?",(tid,)); db.commit()
            if row["repeat_rule"]:
                old=datetime.fromisoformat(row["due"])
                rule=row["repeat_rule"]
                nxt=old+ (timedelta(days=1) if rule=="daily" else timedelta(days=7) if rule=="weekly" else timedelta(days=30))
                add_task(chat,row["title"],nxt,row["category"],row["priority"],row["note"],rule,row["reminder_minutes"])
            send(chat,"Отмечено выполненным." + (" Следующее повторение добавлено." if row["repeat_rule"] else "")); return
        if action=="move":
            due=parse_dt(rest)
            if not due: send(chat,"Пример: /move 12 завтра в 16:00"); return
            db.execute("UPDATE tasks SET due=?,reminded=0 WHERE id=?",(iso(due),tid)); db.commit(); send(chat,"Задача перенесена."); return
        if action=="edit":
            db.execute("UPDATE tasks SET title=? WHERE id=?",(rest,tid)); db.commit(); send(chat,"Название изменено."); return
        if action=="priority":
            val=rest.capitalize()
            if val not in ("Низкий","Средний","Высокий"): send(chat,"Укажи: низкий, средний или высокий."); return
            db.execute("UPDATE tasks SET priority=? WHERE id=?",(val,tid)); db.commit(); send(chat,"Приоритет изменён."); return
        if action=="category":
            db.execute("UPDATE tasks SET category=? WHERE id=?",(rest,tid)); db.commit(); send(chat,"Категория изменена."); return
        if action=="repeat":
            val=rest.lower()
            if val not in ("daily","weekly","monthly","нет"): send(chat,"Варианты: daily, weekly, monthly, нет."); return
            db.execute("UPDATE tasks SET repeat_rule=? WHERE id=?",( "" if val=="нет" else val,tid)); db.commit(); send(chat,"Повторение обновлено."); return
        if action=="note":
            db.execute("UPDATE tasks SET note=? WHERE id=?",(rest,tid)); db.commit(); send(chat,"Заметка к задаче сохранена."); return

    m=re.match(r"/search\s+(.+)",s,re.I)
    if m:
        q="%"+m.group(1)+"%"
        rows=db.execute("SELECT * FROM tasks WHERE chat=? AND calendar=? AND (title LIKE ? OR note LIKE ?) ORDER BY due LIMIT 30",(chat,active_calendar(chat),q,q)).fetchall()
        send(chat,"\n".join(task_line(r) for r in rows) if rows else "Ничего не найдено."); return

    if low=="/shopping":
        rows=db.execute("SELECT * FROM lists WHERE chat=? AND done=0 ORDER BY id",(chat,)).fetchall()
        send(chat,"🛒 Покупки:\n"+"\n".join(f"{r['id']}. {r['item']}" for r in rows) if rows else "Список покупок пуст."); return
    m=re.match(r"/buy\s+(.+)",s,re.I)
    if m:
        db.execute("INSERT INTO lists(chat,name,item,created) VALUES(?,?,?,?)",(chat,"Покупки",m.group(1),iso(now()))); db.commit(); send(chat,"Добавлено в список покупок."); return
    m=re.match(r"/bought\s+(\d+)",low)
    if m:
        cur=db.execute("UPDATE lists SET done=1 WHERE id=? AND chat=?",(int(m.group(1)),chat)); db.commit()
        send(chat,"Отмечено." if cur.rowcount else "Пункт не найден."); return

    if low=="/notes":
        rows=db.execute("SELECT * FROM notes WHERE chat=? ORDER BY id DESC LIMIT 20",(chat,)).fetchall()
        send(chat,"\n".join(f"#{r['id']} {r['title']}: {r['body']}" for r in rows) if rows else "Заметок пока нет."); return
    m=re.match(r"/newnote\s+(.+)",s,re.I)
    if m:
        parts=m.group(1).split("|",1); title=parts[0].strip(); body=parts[1].strip() if len(parts)>1 else ""
        db.execute("INSERT INTO notes(chat,title,body,created) VALUES(?,?,?,?)",(chat,title,body,iso(now()))); db.commit(); send(chat,"Заметка сохранена."); return

    if low=="/goals":
        rows=db.execute("SELECT * FROM goals WHERE chat=? ORDER BY id",(chat,)).fetchall()
        send(chat,"\n".join(f"#{r['id']} {r['title']} — {r['progress']}/{r['target']}" for r in rows) if rows else "Целей пока нет."); return
    m=re.match(r"/goal\s+(.+)",s,re.I)
    if m:
        p=m.group(1).split("|",1); title=p[0].strip()
        try: target=int(p[1].strip()) if len(p)>1 else 1
        except ValueError: target=1
        db.execute("INSERT INTO goals(chat,title,target,created) VALUES(?,?,?,?)",(chat,title,max(1,target),iso(now()))); db.commit(); send(chat,"Цель создана."); return
    m=re.match(r"/progress\s+(\d+)\s+(\d+)",low)
    if m:
        cur=db.execute("UPDATE goals SET progress=MIN(target,progress+?) WHERE id=? AND chat=?",(int(m.group(2)),int(m.group(1)),chat)); db.commit()
        send(chat,"Прогресс обновлён." if cur.rowcount else "Цель не найдена."); return

    if low=="/stats":
        total=db.execute("SELECT COUNT(*) FROM tasks WHERE chat=? AND calendar=?",(chat,active_calendar(chat))).fetchone()[0]
        done=db.execute("SELECT COUNT(*) FROM tasks WHERE chat=? AND calendar=? AND done=1",(chat,active_calendar(chat))).fetchone()[0]
        today=now().date().isoformat()
        today_count=db.execute("SELECT COUNT(*) FROM tasks WHERE chat=? AND calendar=? AND substr(due,1,10)=?",(chat,active_calendar(chat),today)).fetchone()[0]
        send(chat,f"📊 Статистика календаря «{active_calendar(chat)}»\nВсего задач: {total}\nВыполнено: {done}\nОсталось: {total-done}\nЗадач сегодня: {today_count}\nВыполнение: {round(done*100/total) if total else 0}%"); return

    m=re.match(r"/timer\s+(\d+)(?:\s+(.+))?",s,re.I)
    if m:
        mins=max(1,min(1440,int(m.group(1)))); title=m.group(2) or "Таймер"
        db.execute("INSERT OR REPLACE INTO timers(chat,title,due) VALUES(?,?,?)",(chat,title,iso(now()+timedelta(minutes=mins)))); db.commit()
        send(chat,f"⏱ Таймер запущен на {mins} мин."); return
    if low=="/stopwatch":
        db.execute("INSERT OR REPLACE INTO timers(chat,title,due) VALUES(?,?,?)",(chat,"Секундомер",iso(now()+timedelta(hours=24)))); db.commit()
        send(chat,"Секундомер условно запущен. Для остановки напиши /stoptimer; результат — время до остановки."); return
    if low=="/stoptimer":
        row=db.execute("SELECT * FROM timers WHERE chat=?",(chat,)).fetchone()
        if not row: send(chat,"Таймер не запущен."); return
        start=datetime.fromisoformat(row["due"])-timedelta(hours=24) if row["title"]=="Секундомер" else None
        if start:
            elapsed=int((now()-start).total_seconds()); db.execute("DELETE FROM timers WHERE chat=?",(chat,)); db.commit()
            send(chat,f"Секундомер остановлен: {elapsed//60} мин {elapsed%60} сек.")
        else: db.execute("DELETE FROM timers WHERE chat=?",(chat,)); db.commit(); send(chat,"Таймер остановлен.")
        return

    m=re.match(r"/calendar\s+(.+)",s,re.I)
    if m:
        name=m.group(1).strip()
        db.execute("UPDATE settings SET calendar=? WHERE chat=?",(name,chat)); db.commit(); send(chat,f"Активный календарь: {name}"); return
    if low=="/calendars":
        rows=db.execute("SELECT DISTINCT calendar FROM tasks WHERE chat=?",(chat,)).fetchall()
        names=sorted(set([r[0] for r in rows]+[active_calendar(chat)]))
        send(chat,"Календари:\n"+"\n".join("• "+n for n in names)+"\nЧтобы переключить: /calendar Название"); return

    m=re.match(r"/summary\s+(\d{1,2}:\d{2})\s+(\d{1,2}:\d{2})",s,re.I)
    if m:
        db.execute("UPDATE settings SET morning=?,evening=? WHERE chat=?",(m.group(1),m.group(2),chat)); db.commit()
        send(chat,f"Сводки настроены: утренняя {m.group(1)}, вечерняя {m.group(2)} (МСК)."); return

    if low=="/export":
        rows=task_rows(chat,include_done=True)
        out=io.StringIO(); w=csv.writer(out); w.writerow(["ID","Календарь","Задача","Дата и время МСК","Категория","Приоритет","Статус","Повтор","Заметка"])
        for r in rows: w.writerow([r["id"],r["calendar"],r["title"],r["due"],r["category"],r["priority"],"Выполнено" if r["done"] else "Открыто",r["repeat_rule"],r["note"]])
        send_file(chat,"ai_calendar_tasks.csv",out.getvalue().encode("utf-8-sig"),"Экспорт задач в CSV."); return
    if low=="/backup":
        data={}
        for table in ("tasks","notes","lists","goals","settings"):
            data[table]=[dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE chat=?",(chat,)).fetchall()]
        send_file(chat,"ai_calendar_backup.json",json.dumps(data,ensure_ascii=False,indent=2).encode(),"Резервная копия. Храни её в надёжном месте."); return

    if low in ("расписание","мои задачи"): command(chat,"/list"); return
    send(chat,"Не понял запрос. Я работаю без ИИ, поэтому используй команды и примеры из /help.")

def reminders_and_reports():
    n=now()
    # Due reminders: remind_minutes before task time, once per task.
    rows=db.execute("SELECT * FROM tasks WHERE done=0 AND reminded=0").fetchall()
    for r in rows:
        due=datetime.fromisoformat(r["due"]).astimezone(TZ)
        trigger=due-timedelta(minutes=r["reminder_minutes"])
        if trigger<=n<due+timedelta(minutes=1):
            try:
                send(r["chat"],f"🔔 Скоро задача #{r['id']}: {r['title']}\nВремя: {due:%d.%m %H:%M} МСК")
                db.execute("UPDATE tasks SET reminded=1 WHERE id=?",(r["id"],)); db.commit()
            except Exception as e: print("Reminder error",e)
    # Timers
    for r in db.execute("SELECT * FROM timers").fetchall():
        due=datetime.fromisoformat(r["due"]).astimezone(TZ)
        if due<=n:
            send(r["chat"],f"⏰ Время вышло: {r['title']}")
            db.execute("DELETE FROM timers WHERE chat=?",(r["chat"],)); db.commit()
    # Daily morning/evening summaries, sent once per date.
    for st in db.execute("SELECT * FROM settings").fetchall():
        for kind,clock in (("morning",st["morning"]),("evening",st["evening"])):
            if n.strftime("%H:%M")!=clock: continue
            if db.execute("SELECT 1 FROM summary_log WHERE chat=? AND day=? AND kind=?",(st["chat"],n.date().isoformat(),kind)).fetchone(): continue
            a=n.replace(hour=0,minute=0,second=0,microsecond=0)
            if kind=="morning":
                rows=task_rows(st["chat"],a,a+timedelta(days=1))
                msg="☀️ План на сегодня:\n"+("\n".join(task_line(x) for x in rows) if rows else "На сегодня задач нет.")
            else:
                rows=task_rows(st["chat"],a,a+timedelta(days=1),include_done=True)
                done=sum(1 for x in rows if x["done"])
                msg=f"🌙 Итоги дня: выполнено {done} из {len(rows)} задач."
            send(st["chat"],msg)
            db.execute("INSERT INTO summary_log(chat,day,kind) VALUES(?,?,?)",(st["chat"],n.date().isoformat(),kind)); db.commit()

def main():
    init_db(); print("AI Calendar started (Europe/Moscow)")
    offset=None; last_check=0
    while True:
        try:
            result=api("getUpdates",{"timeout":20,"offset":offset or 0,"allowed_updates":json.dumps(["message","edited_message"])})
            for upd in result.get("result",[]):
                offset=upd["update_id"]+1
                msg=upd.get("message") or upd.get("edited_message")
                if msg and msg.get("text") and msg.get("chat"):
                    command(msg["chat"]["id"],msg["text"])
            if time.time()-last_check>=10:
                reminders_and_reports(); last_check=time.time()
        except Exception as e:
            print("Bot error:",repr(e)); time.sleep(5)

if __name__=="__main__":
    main()
