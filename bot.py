"""Задачи по темам: личный рабочий бот (aiogram 3)."""
import asyncio
import html
import logging
import os
import re
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (BotCommand, CallbackQuery, InlineKeyboardButton, KeyboardButton, Message,
                           ReplyKeyboardMarkup, TelegramObject)
from aiogram.utils.keyboard import InlineKeyboardBuilder

import db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

TOKEN = os.environ["BOT_TOKEN"]
ALLOWED = {int(x) for x in os.getenv("ALLOWED_IDS", "").replace(" ", "").split(",") if x}
TZ = ZoneInfo(os.getenv("TZ_NAME", "Europe/Paris"))
MORNING_AT = dtime(*map(int, os.getenv("MORNING_AT", "08:00").split(":")))
MORNING_WEEKENDS = os.getenv("MORNING_WEEKENDS", "0") == "1"
MAX_SHOWN = 40

# Темы. Ключ (слева) хранится в базе — его не меняй; название (справа) можно править как угодно.
TOPICS = [
    ("asap", "🔥 ASAP"),
    ("boss", "👔 Шеф"),
    ("motiv", "💪 Мотивация"),
    ("dev", "🚀 Развитие & проекты"),
    ("strat", "🎯 Реализация стратегии"),
    ("org", "🏛 Орг развитие"),
    ("hire", "🔎 Подбор персонала"),
    ("train", "📚 Развитие персонала"),
    ("team", "👥 К команде"),
    ("hr", "🗂 Кадры"),
    ("hrbp", "🤝 HRBP"),
    ("cross", "🔀 Кросс-команда"),
]
LABEL = dict(TOPICS)
WD = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]

B_TOPICS, B_ADD, B_ASAP, B_DUE = "📋 Темы", "➕ Задача", "🔥 ASAP", "📅 Сроки"
MENU_TEXTS = {B_TOPICS, B_ADD, B_ASAP, B_DUE}
MENU = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=B_TOPICS), KeyboardButton(text=B_ADD)],
              [KeyboardButton(text=B_ASAP), KeyboardButton(text=B_DUE)]],
    resize_keyboard=True,
    is_persistent=True,
    input_field_placeholder="Напиши задачу",
)

router = Router()
e = html.escape


class Add(StatesGroup):
    text = State()


class DueInput(StatesGroup):
    date = State()


class Access(BaseMiddleware):
    async def __call__(self, handler, event: TelegramObject, data: dict):
        u = data.get("event_from_user")
        if u is None:
            return
        if u.id not in ALLOWED:
            if isinstance(event, Message):
                await event.answer(f"Это частный бот.\nТвой ID: <code>{u.id}</code>\n"
                                   "Перешли его хозяину, чтобы получить доступ.")
            elif isinstance(event, CallbackQuery):
                await event.answer("Нет доступа")
            return
        db.touch_user(u.id, u.first_name or str(u.id))
        return await handler(event, data)


# ---------- даты ----------

def today() -> date:
    return datetime.now(TZ).date()


def due_choices() -> list[tuple[str, str, date | None]]:
    t = today()
    fri = t + timedelta(days=(4 - t.weekday()) % 7)
    mon = t + timedelta(days=(0 - t.weekday()) % 7 or 7)
    return [("today", "Сегодня", t), ("tom", "Завтра", t + timedelta(days=1)),
            ("fri", f"Пятница {fri:%d.%m}", fri), ("mon", f"Понедельник {mon:%d.%m}", mon),
            ("week", f"Через неделю {t + timedelta(days=7):%d.%m}", t + timedelta(days=7)),
            ("custom", "✍️ Другая дата", None), ("none", "Без срока", None)]


def parse_date(s: str) -> date | None:
    s = s.strip().lower()
    t = today()
    if s in ("сегодня",):
        return t
    if s in ("завтра",):
        return t + timedelta(days=1)
    if s in ("послезавтра",):
        return t + timedelta(days=2)
    m = re.fullmatch(r"(\d{1,2})[./\-\s](\d{1,2})(?:[./\-\s](\d{2}|\d{4}))?", s)
    if not m:
        return None
    d, mo, y = int(m[1]), int(m[2]), m[3]
    try:
        if y:
            return date(int(y) + (2000 if len(y) == 2 else 0), mo, d)
        res = date(t.year, mo, d)
        return res if res >= t else date(t.year + 1, mo, d)
    except ValueError:
        return None


def due_label(due: str | None) -> str:
    if not due:
        return ""
    d, t = date.fromisoformat(due), today()
    nice = f"{WD[d.weekday()]} {d:%d.%m}" + (f".{d:%Y}" if d.year != t.year else "")
    if d < t:
        return f"⚠️ просрочено, {nice}"
    if d == t:
        return "‼️ сегодня"
    if d == t + timedelta(days=1):
        return "завтра"
    return f"до {nice}"


def short_due(due: str | None) -> str:
    if not due:
        return ""
    d, t = date.fromisoformat(due), today()
    if d < t:
        return " ⚠️"
    if d == t:
        return " ‼️"
    return f" · {d:%d.%m}"


# ---------- разбор текста ----------

def split_tasks(text: str) -> list[str]:
    """Каждая строка — отдельная задача. Маркеры списка и нумерацию в начале строки убираем."""
    return [re.sub(r"^\s*(?:[-•*–—]|\d+[.)])\s*", "", p).strip() for p in text.splitlines() if p.strip()]


# ---------- экраны ----------

def topics_text() -> str:
    cnt = db.counts()
    total = sum(cnt.values())
    t = today()
    late = [r for r in db.open_until(t) if r["due"] < t.isoformat()]
    now_ = [r for r in db.open_until(t) if r["due"] == t.isoformat()]
    s = f"📋 <b>Темы</b> · открытых задач: {total}"
    if late:
        s += f"\n⚠️ Просрочено: {len(late)}"
    if now_:
        s += f"\n‼️ На сегодня: {len(now_)}"
    return s + "\n\nВыбери тему."


def topics_kb(prefix: str = "v", suffix: str = ":n"):
    cnt = db.counts() if prefix == "v" else {}
    kb = InlineKeyboardBuilder()
    for key, label in TOPICS:
        n = cnt.get(key, 0)
        kb.button(text=f"{label} · {n}" if n else label, callback_data=f"{prefix}:{key}{suffix}")
    kb.adjust(1)
    if prefix == "v":
        kb.row(InlineKeyboardButton(text="📅 Все задачи со сроком", callback_data="v:due:n"))
    return kb.as_markup()


def rows_for(ctx: str):
    return db.with_due() if ctx == "due" else db.by_topic(ctx)


def view_text(ctx: str, mode: str) -> str:
    rows = rows_for(ctx)
    title = "📅 Задачи со сроком" if ctx == "due" else LABEL[ctx]
    left = sum(1 for r in rows if not r["done"])
    if not rows:
        empty = "Задач со сроком нет." if ctx == "due" else "Задач пока нет. Нажми «➕ Добавить»."
        return f"<b>{e(title)}</b>\n\n{empty}"
    s = f"<b>{e(title)}</b> · открыто {left}" + (f", сделано {len(rows) - left}" if len(rows) > left else "")
    lines = []
    for i, r in enumerate(rows[:MAX_SHOWN], 1):
        txt = f"<s>{e(r['text'])}</s>" if r["done"] else e(r["text"])
        extra = []
        if r["due"] and not r["done"]:
            extra.append(due_label(r["due"]))
        if ctx == "due":
            extra.append(LABEL.get(r["topic"], r["topic"]))
        lines.append(f"{i}. {'✅' if r['done'] else '⬜'} {txt}" + (f" — <i>{e(', '.join(extra))}</i>" if extra else ""))
    s += "\n\n" + "\n".join(lines)
    if len(rows) > MAX_SHOWN:
        s += f"\n\nПоказаны первые {MAX_SHOWN}. Убери выполненные, чтобы увидеть остальные."
    s += ("\n\n✏️ Нажми на задачу, чтобы поменять срок, тему или удалить." if mode == "e"
          else "\n\nНажми на задачу, чтобы отметить её выполненной.")
    return s


def view_kb(ctx: str, mode: str):
    rows = rows_for(ctx)[:MAX_SHOWN]
    kb = InlineKeyboardBuilder()
    for i, r in enumerate(rows, 1):
        mark = "✅" if r["done"] else ("✏️" if mode == "e" else "⬜")
        txt = r["text"] if len(r["text"]) <= 45 else r["text"][:44] + "…"
        cb = f"c:{r['id']}:{ctx}" if mode == "e" else f"t:{r['id']}:{ctx}"
        kb.button(text=f"{i}. {mark} {txt}" + ("" if r["done"] else short_due(r["due"])), callback_data=cb)
    kb.adjust(1)
    if mode == "e":
        kb.row(InlineKeyboardButton(text="↩️ Готово", callback_data=f"v:{ctx}:n"))
        return kb.as_markup()
    row1 = []
    if ctx != "due":
        row1.append(InlineKeyboardButton(text="➕ Добавить", callback_data=f"a:{ctx}"))
        if any(r["done"] for r in rows):
            row1.append(InlineKeyboardButton(text="🧹 Убрать выполненные", callback_data=f"cl:{ctx}"))
    if row1:
        kb.row(*row1)
    row2 = []
    if rows:
        row2.append(InlineKeyboardButton(text="✏️ Изменить", callback_data=f"v:{ctx}:e"))
    row2.append(InlineKeyboardButton(text="⬅️ Темы", callback_data="T"))
    kb.row(*row2)
    return kb.as_markup()


def card_text(r) -> str:
    s = f"<b>{e(r['text'])}</b>\n\nТема: {e(LABEL.get(r['topic'], r['topic']))}"
    s += f"\nСрок: {due_label(r['due']) if r['due'] else 'без срока'}"
    s += "\nСтатус: " + ("✅ выполнена" if r["done"] else "⬜ открыта")
    return s


def card_kb(r, ctx: str):
    kb = InlineKeyboardBuilder()
    i = r["id"]
    kb.row(InlineKeyboardButton(text="↩️ Вернуть в работу" if r["done"] else "✅ Выполнена",
                                callback_data=f"tc:{i}:{ctx}"))
    kb.row(InlineKeyboardButton(text="📅 Срок", callback_data=f"k:{i}:{ctx}"),
           InlineKeyboardButton(text="📂 Другая тема", callback_data=f"m:{i}:{ctx}"))
    kb.row(InlineKeyboardButton(text="🗑 Удалить", callback_data=f"x:{i}:{ctx}"),
           InlineKeyboardButton(text="⬅️ Назад", callback_data=f"v:{ctx}:e"))
    return kb.as_markup()


def due_kb():
    kb = InlineKeyboardBuilder()
    for key, label, _ in due_choices():
        kb.button(text=label, callback_data=f"s:{key}")
    kb.adjust(2, 1, 1, 1, 2)
    return kb.as_markup()


async def edit(cb: CallbackQuery, text: str, markup):
    try:
        await cb.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as ex:
        if "not modified" not in str(ex):
            raise


async def show_view(msg: Message, ctx: str):
    await msg.answer(view_text(ctx, "n"), reply_markup=view_kb(ctx, "n"))


# ---------- добавление ----------

async def do_add(msg: Message, state: FSMContext, topic: str, text: str):
    wanted = split_tasks(text)
    added = db.add(topic, wanted, msg.chat.id)
    if not added:
        await msg.answer("Такая задача уже есть в этой теме.", reply_markup=MENU)
        return
    await state.set_state(None)
    await state.update_data(due_ids=[i for i, _ in added], due_back=f"new:{topic}")
    word = "Задача добавлена" if len(added) == 1 else f"Добавлено задач: {len(added)}"
    s = f"{word} в «{e(LABEL[topic])}»:\n" + "\n".join(f"• {e(t)}" for _, t in added)
    if len(added) < len(wanted):
        s += "\n\nОстальное уже было в этой теме."
    s += "\n\n📅 Какой срок? Можно пропустить."
    await msg.answer(s, reply_markup=due_kb())


@router.message(CommandStart())
async def start(msg: Message, state: FSMContext):
    await state.clear()
    days = "каждый день" if MORNING_WEEKENDS else "по будням"
    await msg.answer(
        "Привет! Это список рабочих задач по темам.\n\n"
        "• <b>➕ Задача</b> — выбрать тему и написать задачу. Несколько задач — каждая с новой строки.\n"
        "• Или просто напиши текст — я спрошу, в какую тему.\n"
        "• <b>📋 Темы</b> — все темы с числом открытых задач.\n"
        "• <b>🔥 ASAP</b> — срочное. <b>📅 Сроки</b> — всё со сроком, ближайшее сверху.\n"
        "• В списке нажимаешь на задачу — она отмечается выполненной. "
        "Кнопка <b>✏️ Изменить</b> — поменять срок, тему или удалить.\n\n"
        f"{days.capitalize()} в {MORNING_AT:%H:%M} пришлю сводку: просроченное, задачи на сегодня и ASAP. "
        "Выключить: /morning",
        reply_markup=MENU)


@router.message(Command("morning"))
async def morning_cmd(msg: Message):
    on = db.toggle_morning(msg.chat.id)
    await msg.answer(f"☀️ Утренняя сводка включена — пришлю в {MORNING_AT:%H:%M}." if on
                     else "🌙 Утренняя сводка выключена. Включить снова: /morning", reply_markup=MENU)


@router.message(Command("today"))
async def today_cmd(msg: Message):
    text = morning_text(greet=False)
    await msg.answer(text or "На сегодня ничего срочного: нет ни просроченного, ни задач на сегодня, ни ASAP. 🎉",
                     reply_markup=summary_kb() if text else MENU)


@router.message(Command("id"))
async def my_id(msg: Message):
    await msg.answer(f"Твой ID: <code>{msg.chat.id}</code>")


@router.message(F.text == B_TOPICS)
async def open_topics(msg: Message, state: FSMContext):
    await state.set_state(None)
    await msg.answer(topics_text(), reply_markup=topics_kb())


@router.message(F.text == B_ASAP)
async def open_asap(msg: Message, state: FSMContext):
    await state.set_state(None)
    await show_view(msg, "asap")


@router.message(F.text == B_DUE)
async def open_due(msg: Message, state: FSMContext):
    await state.set_state(None)
    await show_view(msg, "due")


@router.message(F.text == B_ADD)
async def ask_topic(msg: Message, state: FSMContext):
    await state.set_state(None)
    await msg.answer("В какую тему добавить задачу?", reply_markup=topics_kb("a", ""))


@router.message(StateFilter(Add.text), F.text, ~F.text.in_(MENU_TEXTS), ~F.text.startswith("/"))
async def got_add(msg: Message, state: FSMContext):
    topic = (await state.get_data()).get("topic", "asap")
    await do_add(msg, state, topic, msg.text)


@router.message(StateFilter(DueInput.date), F.text, ~F.text.in_(MENU_TEXTS), ~F.text.startswith("/"))
async def got_date(msg: Message, state: FSMContext):
    d = parse_date(msg.text)
    if d is None:
        await msg.answer("Не понял дату. Напиши, например, <code>20.12</code> или <code>20.12.2027</code>.")
        return
    if d < today():
        await msg.answer("Эта дата уже прошла. Напиши дату не раньше сегодняшней.")
        return
    data = await state.get_data()
    await state.set_state(None)
    ids = data.get("due_ids") or []
    db.set_due(ids, d.isoformat())
    await state.update_data(due_ids=None)
    await after_due(msg, data.get("due_back", ""), d.isoformat(), None)


@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def free_text(msg: Message, state: FSMContext):
    await state.update_data(pending=msg.text)
    await msg.answer(f"В какую тему добавить?\n<i>{e(msg.text[:300])}</i>", reply_markup=topics_kb("p", ""))


@router.message()
async def other(msg: Message):
    await msg.answer("Я понимаю только текст. Нажми кнопку внизу или напиши задачу.", reply_markup=MENU)


# ---------- кнопки ----------

@router.callback_query(F.data == "T")
async def cb_topics(cb: CallbackQuery):
    await cb.answer()
    await edit(cb, topics_text(), topics_kb())


@router.callback_query(F.data.startswith("v:"))
async def cb_view(cb: CallbackQuery):
    _, ctx, mode = cb.data.split(":")
    await cb.answer()
    await edit(cb, view_text(ctx, mode), view_kb(ctx, mode))


@router.callback_query(F.data.startswith("a:"))
async def cb_add(cb: CallbackQuery, state: FSMContext):
    topic = cb.data[2:]
    await state.set_state(Add.text)
    await state.update_data(topic=topic)
    await cb.answer()
    await cb.message.answer(f"Тема: <b>{e(LABEL[topic])}</b>\nНапиши задачу. Несколько — каждая с новой строки.",
                            reply_markup=MENU)


@router.callback_query(F.data.startswith("p:"))
async def cb_pending(cb: CallbackQuery, state: FSMContext):
    topic = cb.data[2:]
    text = (await state.get_data()).get("pending")
    await state.update_data(pending=None)
    await cb.answer()
    if not text:
        await edit(cb, "Этот текст уже добавлен или устарел. Напиши ещё раз.", None)
        return
    await cb.message.delete()
    await do_add(cb.message, state, topic, text)


@router.callback_query(F.data.startswith("t:"))
async def cb_toggle(cb: CallbackQuery):
    _, i, ctx = cb.data.split(":")
    res = db.toggle(int(i))
    await cb.answer("Этой задачи уже нет" if res is None else ("✅ Выполнено" if res else "Снова в работе"))
    await edit(cb, view_text(ctx, "n"), view_kb(ctx, "n"))


@router.callback_query(F.data.startswith("cl:"))
async def cb_clear(cb: CallbackQuery):
    ctx = cb.data[3:]
    n = db.clear_done(ctx)
    await cb.answer(f"Убрано: {n}")
    await edit(cb, view_text(ctx, "n"), view_kb(ctx, "n"))


async def show_card(cb: CallbackQuery, task_id: int, ctx: str):
    r = db.get(task_id)
    if r is None:
        await cb.answer("Этой задачи уже нет")
        await edit(cb, view_text(ctx, "e"), view_kb(ctx, "e"))
        return
    await cb.answer()
    await edit(cb, card_text(r), card_kb(r, ctx))


@router.callback_query(F.data.startswith("c:"))
async def cb_card(cb: CallbackQuery):
    _, i, ctx = cb.data.split(":")
    await show_card(cb, int(i), ctx)


@router.callback_query(F.data.startswith("tc:"))
async def cb_toggle_card(cb: CallbackQuery):
    _, i, ctx = cb.data.split(":")
    db.toggle(int(i))
    await show_card(cb, int(i), ctx)


@router.callback_query(F.data.startswith("x:"))
async def cb_delete(cb: CallbackQuery):
    _, i, ctx = cb.data.split(":")
    db.delete(int(i))
    await cb.answer("Удалено")
    mode = "e" if rows_for(ctx) else "n"
    await edit(cb, view_text(ctx, mode), view_kb(ctx, mode))


@router.callback_query(F.data.startswith("m:"))
async def cb_move_ask(cb: CallbackQuery):
    _, i, ctx = cb.data.split(":")
    r = db.get(int(i))
    if r is None:
        await show_card(cb, int(i), ctx)
        return
    await cb.answer()
    await edit(cb, f"<b>{e(r['text'])}</b>\n\nВ какую тему перенести?", topics_kb("mv", f":{i}:{ctx}"))


@router.callback_query(F.data.startswith("mv:"))
async def cb_move(cb: CallbackQuery):
    _, topic, i, ctx = cb.data.split(":")
    db.move(int(i), topic)
    await show_card(cb, int(i), ctx)


@router.callback_query(F.data.startswith("k:"))
async def cb_due_ask(cb: CallbackQuery, state: FSMContext):
    _, i, ctx = cb.data.split(":")
    r = db.get(int(i))
    if r is None:
        await show_card(cb, int(i), ctx)
        return
    await state.update_data(due_ids=[int(i)], due_back=f"card:{i}:{ctx}")
    await cb.answer()
    await edit(cb, f"<b>{e(r['text'])}</b>\n\n📅 Какой срок?", due_kb())


@router.callback_query(F.data.startswith("s:"))
async def cb_due(cb: CallbackQuery, state: FSMContext):
    key = cb.data[2:]
    data = await state.get_data()
    ids = data.get("due_ids")
    if not ids:
        await cb.answer("Это меню устарело")
        await edit(cb, (cb.message.html_text or "").split("\n\n📅")[0], None)
        return
    if key == "custom":
        await state.set_state(DueInput.date)
        await cb.answer()
        await cb.message.answer("Напиши дату: например, <code>20.12</code> или <code>20.12.2027</code>.")
        return
    d = dict((k, v) for k, _, v in due_choices()).get(key)
    due = d.isoformat() if d else None
    db.set_due(ids, due)
    await state.update_data(due_ids=None)
    await cb.answer()
    await after_due(cb.message, data.get("due_back", ""), due, cb)


async def after_due(msg: Message, back: str, due: str | None, cb: CallbackQuery | None):
    """После выбора срока: для новой задачи — подтверждение и список темы, для старой — её карточка."""
    if back.startswith("card:"):
        _, i, ctx = back.split(":")
        r = db.get(int(i))
        if r is None:
            await msg.answer("Этой задачи уже нет.", reply_markup=MENU)
        elif cb:
            await edit(cb, card_text(r), card_kb(r, ctx))
        else:
            await msg.answer(card_text(r), reply_markup=card_kb(r, ctx))
        return
    topic = back.split(":", 1)[1] if back.startswith("new:") else "asap"
    note = f"📅 Срок: {due_label(due)}" if due else "Без срока."
    if cb:
        base = (cb.message.html_text or "").split("\n\n📅")[0]
        await edit(cb, f"{base}\n\n{note}", None)
    else:
        await msg.answer(note, reply_markup=MENU)
    await show_view(msg, topic)


# ---------- утренняя сводка ----------

def morning_text(greet: bool = True) -> str | None:
    t = today()
    due_rows = db.open_until(t)
    late = [r for r in due_rows if r["due"] < t.isoformat()]
    now_ = [r for r in due_rows if r["due"] == t.isoformat()]
    asap = [r for r in db.open_in("asap") if r["id"] not in {x["id"] for x in due_rows}]
    if not (late or now_ or asap):
        return None

    def block(title, rows, show_due):
        lines = []
        for r in rows[:15]:
            extra = [LABEL.get(r["topic"], r["topic"])] if r["topic"] != "asap" or show_due else []
            if show_due and r["due"]:
                extra.insert(0, f"{date.fromisoformat(r['due']):%d.%m}")
            lines.append(f"• {e(r['text'])}" + (f" — <i>{e(', '.join(extra))}</i>" if extra else ""))
        if len(rows) > 15:
            lines.append(f"…и ещё {len(rows) - 15}")
        return f"<b>{title}</b>\n" + "\n".join(lines)

    parts = []
    if late:
        parts.append(block("⚠️ Просрочено", late, True))
    if now_:
        parts.append(block("‼️ На сегодня", now_, False))
    if asap:
        parts.append(block("🔥 ASAP", asap, False))
    total = sum(db.counts().values())
    head = f"☀️ <b>Доброе утро!</b> {WD[t.weekday()].capitalize()}, {t:%d.%m}.\n\n" if greet else ""
    return head + "\n\n".join(parts) + f"\n\nВсего открытых задач: {total}."


def summary_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="🔥 ASAP", callback_data="v:asap:n")
    kb.button(text="📅 Сроки", callback_data="v:due:n")
    kb.button(text="📋 Темы", callback_data="T")
    return kb.as_markup()


async def send_morning(bot: Bot):
    text = morning_text()
    if not text:
        logging.info("Утро: срочного нет, ничего не шлю")
        return
    for uid in ALLOWED:
        if not db.morning_on(uid):
            continue
        try:
            await bot.send_message(uid, text, reply_markup=summary_kb())
        except Exception as ex:  # noqa: BLE001 — ещё не нажала Start или заблокировала бота
            logging.info("Не отправил сводку %s: %s", uid, ex)


async def morning_loop(bot: Bot):
    """Раз в день в MORNING_AT по Ницце. Дату отправки храним в базе, чтобы после перезапуска не слать дважды."""
    while True:
        now = datetime.now(TZ)
        day = now.date().isoformat()
        if now.time() >= MORNING_AT and db.meta_get("morning_sent") != day:
            workday = now.weekday() < 5 or MORNING_WEEKENDS
            if workday and now.time() < dtime(12, 0):  # бот лежал утром — пришлём позже, но не после полудня
                await send_morning(bot)
            db.meta_set("morning_sent", day)
        target = datetime.combine(now.date(), MORNING_AT, TZ)
        if now >= target:
            target = datetime.combine(now.date() + timedelta(days=1), MORNING_AT, TZ)
        await asyncio.sleep(min(max((target - datetime.now(TZ)).total_seconds(), 1), 600))


async def main():
    db.init()
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.message.outer_middleware(Access())
    dp.callback_query.outer_middleware(Access())
    dp.include_router(router)
    await bot.set_my_commands([BotCommand(command="start", description="Меню и подсказка"),
                               BotCommand(command="today", description="Что срочно сегодня"),
                               BotCommand(command="morning", description="Вкл/выкл утреннюю сводку"),
                               BotCommand(command="id", description="Мой ID")])
    asyncio.create_task(morning_loop(bot))
    logging.info("Задачи запущены, доступ: %s", sorted(ALLOWED))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
