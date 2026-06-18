import asyncio
import logging
from datetime import datetime

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

# ---------------------------------------------------------------------------
# Конфигурация  (поменяй ADMIN_IDS на свой Telegram ID)
# ---------------------------------------------------------------------------

BOT_TOKEN   = "8889281543:AAGQTzEeOL2YjR_HUQ8NFw2i__i9CJHQ1d4"
ADMIN_IDS   = {123456789}          # ← замени на свой ID (узнать: @userinfobot)
DB_PATH     = "bot.db"
REWARD      = 20                   # робуксов за 1 канал
WITHDRAW_MIN = 200                 # минимум для вывода

SEED_CHANNELS = [
    (-1003594114095, "https://t.me/+ivQsuvnsmh4xNDAy", "Канал 1"),
    (-1003693383185, "https://t.me/+e-xhMMTMondiZmNi",  "Канал 2"),
    (-1003983524031, "https://t.me/+0AfWmwBQTcU2NGEy",  "Канал 3"),
]

def is_admin(uid: int) -> bool:
    return uid in ADMIN_IDS

# ---------------------------------------------------------------------------
# База данных
# ---------------------------------------------------------------------------

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id        INTEGER PRIMARY KEY,
                username       TEXT,
                reg_date       TEXT NOT NULL,
                balance        INTEGER NOT NULL DEFAULT 0,
                completed_tasks INTEGER NOT NULL DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS channels (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id     INTEGER UNIQUE NOT NULL,
                invite_link TEXT,
                title       TEXT,
                reward      INTEGER NOT NULL DEFAULT 20,
                active      INTEGER NOT NULL DEFAULT 1
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS user_progress (
                user_id    INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                completed  INTEGER NOT NULL DEFAULT 0,
                completed_at TEXT,
                PRIMARY KEY (user_id, channel_id)
            )
        """)
        for chat_id, link, title in SEED_CHANNELS:
            await db.execute("""
                INSERT OR IGNORE INTO channels (chat_id, invite_link, title, reward, active)
                VALUES (?, ?, ?, ?, 1)
            """, (chat_id, link, title, REWARD))
        await db.commit()


async def get_or_create_user(uid: int, username):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (uid,))
        row = await cur.fetchone()
        if row:
            await db.execute("UPDATE users SET username = ? WHERE user_id = ?", (username, uid))
            await db.commit()
            return dict(row)
        reg = datetime.now().strftime("%d.%m.%Y %H:%M")
        await db.execute(
            "INSERT INTO users (user_id, username, reg_date, balance, completed_tasks) VALUES (?,?,?,0,0)",
            (uid, username, reg),
        )
        await db.commit()
        return {"user_id": uid, "username": username, "reg_date": reg, "balance": 0, "completed_tasks": 0}


async def get_user(uid: int):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (uid,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def add_balance(uid: int, amount: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, uid))
        await db.commit()


async def inc_tasks(uid: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET completed_tasks = completed_tasks + 1 WHERE user_id = ?", (uid,))
        await db.commit()


async def get_active_channels():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM channels WHERE active = 1 ORDER BY id")
        return [dict(r) for r in await cur.fetchall()]


async def add_channel(chat_id: int, link: str, title: str, reward: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO channels (chat_id, invite_link, title, reward, active) VALUES (?,?,?,?,1)
            ON CONFLICT(chat_id) DO UPDATE SET
                invite_link = excluded.invite_link,
                title       = excluded.title,
                reward      = excluded.reward,
                active      = 1
        """, (chat_id, link, title, reward))
        await db.commit()


async def deactivate_channel(ch_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE channels SET active = 0 WHERE id = ?", (ch_id,))
        await db.commit()


async def is_done(uid: int, ch_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT completed FROM user_progress WHERE user_id = ? AND channel_id = ?", (uid, ch_id)
        )
        row = await cur.fetchone()
        return bool(row and row[0])


async def mark_done(uid: int, ch_id: int):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO user_progress (user_id, channel_id, completed, completed_at) VALUES (?,?,1,?)
            ON CONFLICT(user_id, channel_id) DO UPDATE SET completed = 1, completed_at = excluded.completed_at
        """, (uid, ch_id, ts))
        await db.commit()

# ---------------------------------------------------------------------------
# Клавиатуры
# ---------------------------------------------------------------------------

def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="👤 Профиль"),  KeyboardButton(text="💰 Баланс")],
            [KeyboardButton(text="📋 Задание"),  KeyboardButton(text="💸 Вывод")],
        ],
        resize_keyboard=True,
    )

def admin_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить канал", callback_data="admin_add")],
        [InlineKeyboardButton(text="📋 Список / удалить", callback_data="admin_list")],
    ])

# ---------------------------------------------------------------------------
# Бот
# ---------------------------------------------------------------------------

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp  = Dispatcher(storage=MemoryStorage())


class AddChannel(StatesGroup):
    chat_id = State()
    link    = State()
    title   = State()
    reward  = State()

# ── /start ────────────────────────────────────────────────────────────────────

@dp.message(CommandStart())
async def cmd_start(msg: Message):
    await get_or_create_user(msg.from_user.id, msg.from_user.username)
    await msg.answer(
        "👋 Привет!\n\n"
        "🎮 Это бот для заработка <b>Robux</b>.\n"
        "Выполняй задания — получай робуксы на баланс!",
        reply_markup=main_menu(),
    )

# ── Профиль ───────────────────────────────────────────────────────────────────

@dp.message(F.text == "👤 Профиль")
async def profile(msg: Message):
    u = await get_user(msg.from_user.id) or await get_or_create_user(msg.from_user.id, msg.from_user.username)
    await msg.answer(
        "<b>👤 Профиль</b>\n\n"
        f"🗓 Дата регистрации: <b>{u['reg_date']}</b>\n"
        f"💰 Баланс: <b>{u['balance']} Robux</b>\n"
        f"✅ Выполнено заданий: <b>{u['completed_tasks']}</b>"
    )

# ── Баланс ────────────────────────────────────────────────────────────────────

@dp.message(F.text == "💰 Баланс")
async def balance(msg: Message):
    u = await get_user(msg.from_user.id)
    bal = u["balance"] if u else 0
    await msg.answer(f"💰 Ваш баланс: <b>{bal} Robux</b>")

# ── Задание ───────────────────────────────────────────────────────────────────

@dp.message(F.text == "📋 Задание")
async def task(msg: Message):
    channels = await get_active_channels()
    if not channels:
        await msg.answer("Сейчас нет доступных заданий. Загляни позже!")
        return

    remaining = [ch for ch in channels if not await is_done(msg.from_user.id, ch["id"])]
    if not remaining:
        await msg.answer("🎉 Ты уже выполнил все доступные задания!")
        return

    rows = [
        [InlineKeyboardButton(text=f"📢 {ch['title']} (+{ch['reward']} Robux)", url=ch["invite_link"])]
        for ch in remaining
    ]
    rows.append([InlineKeyboardButton(text="✅ Проверить подписки", callback_data="check_subs")])

    await msg.answer(
        "📋 <b>Задания</b>\n\n"
        "Подпишись на каналы ниже, затем нажми «Проверить подписки».\n"
        f"💰 За каждый канал начисляется <b>{REWARD} Robux</b>.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )

# ── Проверка подписок ─────────────────────────────────────────────────────────

@dp.callback_query(F.data == "check_subs")
async def check_subs(call: CallbackQuery):
    uid = call.from_user.id
    channels = await get_active_channels()
    ok, fail = [], []

    for ch in channels:
        if await is_done(uid, ch["id"]):
            continue
        try:
            member = await bot.get_chat_member(ch["chat_id"], uid)
            if member.status in ("member", "administrator", "creator"):
                await mark_done(uid, ch["id"])
                await add_balance(uid, ch["reward"])
                await inc_tasks(uid)
                ok.append(ch)
            else:
                fail.append(ch)
        except TelegramBadRequest:
            fail.append(ch)

    u = await get_user(uid)
    bal = u["balance"] if u else 0

    if ok and not fail:
        total = sum(c["reward"] for c in ok)
        text = (
            f"✅ Все подписки подтверждены!\n"
            f"💰 Начислено: <b>+{total} Robux</b>\n"
            f"💳 Баланс: <b>{bal} Robux</b>"
        )
    elif ok and fail:
        total = sum(c["reward"] for c in ok)
        names_ok   = ", ".join(c["title"] for c in ok)
        names_fail = ", ".join(c["title"] for c in fail)
        text = (
            f"⚠️ Частично выполнено:\n"
            f"✅ Засчитано: <b>{names_ok}</b> (+{total} Robux)\n"
            f"❌ Не подписан: <b>{names_fail}</b>\n"
            f"💳 Баланс: <b>{bal} Robux</b>"
        )
    else:
        names_fail = ", ".join(c["title"] for c in fail)
        text = (
            f"❌ Подписка не найдена: <b>{names_fail}</b>\n"
            "Подпишись на каналы и нажми проверку ещё раз."
        )

    await call.message.answer(text)
    await call.answer()

# ── Вывод ─────────────────────────────────────────────────────────────────────

@dp.message(F.text == "💸 Вывод")
async def withdraw(msg: Message):
    u = await get_user(msg.from_user.id)
    bal = u["balance"] if u else 0
    if bal < WITHDRAW_MIN:
        await msg.answer(
            f"💸 <b>Вывод средств</b>\n\n"
            f"Минимальная сумма для вывода: <b>{WITHDRAW_MIN} Robux</b>\n"
            f"Ваш баланс: <b>{bal} Robux</b>\n\n"
            f"❌ Недостаточно средств."
        )
    else:
        await msg.answer(
            f"💸 <b>Вывод средств</b>\n\n"
            f"Ваш баланс: <b>{bal} Robux</b>\n\n"
            f"⏳ Вывод временно недоступен. Попробуй позже."
        )

# ── Админ-панель ──────────────────────────────────────────────────────────────

@dp.message(Command("admin"))
async def admin_cmd(msg: Message):
    if not is_admin(msg.from_user.id):
        return
    await msg.answer("⚙️ <b>Админ-панель</b>", reply_markup=admin_kb())


@dp.callback_query(F.data == "admin_add")
async def admin_add_start(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer()
        return
    await call.message.answer(
        "Отправь <b>chat_id</b> канала (число, например <code>-1001234567890</code>).\n"
        "⚠️ Бот должен быть администратором в этом канале."
    )
    await state.set_state(AddChannel.chat_id)
    await call.answer()


@dp.message(AddChannel.chat_id)
async def admin_step_chatid(msg: Message, state: FSMContext):
    try:
        cid = int(msg.text.strip())
    except ValueError:
        await msg.answer("Нужно число, например <code>-1001234567890</code>. Попробуй ещё раз.")
        return
    await state.update_data(chat_id=cid)
    await msg.answer("Отправь ссылку-приглашение (<code>https://t.me/+...</code>)")
    await state.set_state(AddChannel.link)


@dp.message(AddChannel.link)
async def admin_step_link(msg: Message, state: FSMContext):
    await state.update_data(link=msg.text.strip())
    await msg.answer("Отправь название канала (будет видно пользователям)")
    await state.set_state(AddChannel.title)


@dp.message(AddChannel.title)
async def admin_step_title(msg: Message, state: FSMContext):
    await state.update_data(title=msg.text.strip())
    await msg.answer(f"Награда в Robux? Отправь число или «-» чтобы оставить {REWARD}")
    await state.set_state(AddChannel.reward)


@dp.message(AddChannel.reward)
async def admin_step_reward(msg: Message, state: FSMContext):
    text = msg.text.strip()
    reward = REWARD
    if text != "-":
        try:
            reward = int(text)
        except ValueError:
            await msg.answer("Нужно число или «-». Попробуй ещё раз.")
            return
    data = await state.get_data()
    await add_channel(data["chat_id"], data["link"], data["title"], reward)
    await msg.answer(f"✅ Канал «{data['title']}» добавлен! Награда: {reward} Robux")
    await state.clear()


@dp.callback_query(F.data == "admin_list")
async def admin_list(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer()
        return
    channels = await get_active_channels()
    if not channels:
        await call.message.answer("Список каналов пуст.")
        await call.answer()
        return
    lines = ["📋 <b>Активные каналы:</b>\n"]
    rows  = []
    for ch in channels:
        lines.append(f"#{ch['id']} {ch['title']} | <code>{ch['chat_id']}</code> | +{ch['reward']} Robux")
        rows.append([InlineKeyboardButton(text=f"🗑 Удалить #{ch['id']} {ch['title']}", callback_data=f"admin_del_{ch['id']}")])
    await call.message.answer("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await call.answer()


@dp.callback_query(F.data.startswith("admin_del_"))
async def admin_delete(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer()
        return
    ch_id = int(call.data.split("_")[-1])
    await deactivate_channel(ch_id)
    await call.message.answer("✅ Канал удалён из заданий.")
    await call.answer()

# ---------------------------------------------------------------------------
# Точка входа
# ---------------------------------------------------------------------------

async def main():
    logging.basicConfig(level=logging.INFO)
    await init_db()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
