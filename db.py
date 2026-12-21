"""Хранилище задач: SQLite, один файл."""
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime

DB_PATH = os.getenv("DB_PATH", "zadachi.db")


@contextmanager
def connect():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init():
    with connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS tasks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            topic TEXT NOT NULL,
            text TEXT NOT NULL,
            due TEXT,                      -- YYYY-MM-DD или NULL
            done INTEGER NOT NULL DEFAULT 0,
            added_by INTEGER,
            added_at TEXT,
            done_at TEXT
        );
        CREATE INDEX IF NOT EXISTS tasks_topic ON tasks(topic, done);
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY,
            name TEXT,
            morning INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS meta(
            key TEXT PRIMARY KEY,
            value TEXT
        );
        """)


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def add(topic: str, texts: list[str], uid: int) -> list[tuple[int, str]]:
    """Добавляет задачи, пропуская повторы среди невыполненных в этой теме. Возвращает [(id, текст)]."""
    added = []
    with connect() as c:
        existing = {r["text"].lower() for r in c.execute(
            "SELECT text FROM tasks WHERE topic=? AND done=0", (topic,))}
        for t in texts:
            t = " ".join(t.split())[:300]
            if not t or t.lower() in existing:
                continue
            cur = c.execute("INSERT INTO tasks(topic,text,added_by,added_at) VALUES(?,?,?,?)",
                            (topic, t, uid, now()))
            existing.add(t.lower())
            added.append((cur.lastrowid, t))
    return added


ORDER = "done, due IS NULL, due, id"  # сначала открытые, среди них — с ближайшим сроком


def by_topic(topic: str) -> list[sqlite3.Row]:
    with connect() as c:
        return list(c.execute(f"SELECT * FROM tasks WHERE topic=? ORDER BY {ORDER}", (topic,)))


def with_due(since: str) -> list[sqlite3.Row]:
    """Открытые задачи со сроком и те, что отмечены сегодня (since — начало дня), чтобы галочку можно было снять."""
    with connect() as c:
        return list(c.execute("SELECT * FROM tasks WHERE due IS NOT NULL AND (done=0 OR done_at>=?) "
                              "ORDER BY done, due, id", (since,)))


def all_today(since: str) -> list[sqlite3.Row]:
    """Все открытые задачи и выполненные сегодня."""
    with connect() as c:
        return list(c.execute(f"SELECT * FROM tasks WHERE done=0 OR done_at>=? ORDER BY {ORDER}", (since,)))


def open_until(day: date) -> list[sqlite3.Row]:
    """Открытые задачи со сроком не позже day (просроченные + на сегодня)."""
    with connect() as c:
        return list(c.execute("SELECT * FROM tasks WHERE done=0 AND due IS NOT NULL AND due<=? ORDER BY due, id",
                              (day.isoformat(),)))


def open_in(topic: str) -> list[sqlite3.Row]:
    with connect() as c:
        return list(c.execute(f"SELECT * FROM tasks WHERE topic=? AND done=0 ORDER BY {ORDER}", (topic,)))


def get(task_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()


def toggle(task_id: int):
    """Переключает «сделано». Возвращает новое состояние или None, если задачи уже нет."""
    with connect() as c:
        r = c.execute("SELECT done FROM tasks WHERE id=?", (task_id,)).fetchone()
        if r is None:
            return None
        new = 0 if r["done"] else 1
        c.execute("UPDATE tasks SET done=?, done_at=? WHERE id=?", (new, now() if new else None, task_id))
        return new


def set_due(ids: list[int], due: str | None):
    with connect() as c:
        c.executemany("UPDATE tasks SET due=? WHERE id=?", [(due, i) for i in ids])


def move(task_id: int, topic: str):
    with connect() as c:
        c.execute("UPDATE tasks SET topic=? WHERE id=?", (topic, task_id))


def delete(task_id: int):
    with connect() as c:
        c.execute("DELETE FROM tasks WHERE id=?", (task_id,))


def clear_done(topic: str) -> int:
    with connect() as c:
        return c.execute("DELETE FROM tasks WHERE topic=? AND done=1", (topic,)).rowcount


def counts() -> dict[str, int]:
    """Число открытых задач по темам."""
    with connect() as c:
        return {r["topic"]: r["n"] for r in c.execute(
            "SELECT topic, COUNT(*) n FROM tasks WHERE done=0 GROUP BY topic")}


def touch_user(uid: int, name: str):
    with connect() as c:
        c.execute("INSERT INTO users(id,name) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name",
                  (uid, name))


def morning_on(uid: int) -> bool:
    with connect() as c:
        r = c.execute("SELECT morning FROM users WHERE id=?", (uid,)).fetchone()
        return bool(r["morning"]) if r else True


def toggle_morning(uid: int) -> bool:
    with connect() as c:
        c.execute("UPDATE users SET morning = 1 - morning WHERE id=?", (uid,))
        return bool(c.execute("SELECT morning FROM users WHERE id=?", (uid,)).fetchone()["morning"])


def meta_get(key: str):
    with connect() as c:
        r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else None


def meta_set(key: str, value: str):
    with connect() as c:
        c.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, value))
