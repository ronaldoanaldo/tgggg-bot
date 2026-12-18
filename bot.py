import asyncio
import logging
import os
import sqlite3
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv

# Загрузка переменных окружения и настройка логов
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
logging.basicConfig(level=logging.INFO)

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
router = Router()
dp.include_router(router)

scheduler = AsyncIOScheduler()
DB_NAME = "labs.db"


# --- Работа с базой данных SQLite ---
def init_db():
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS labs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                subject TEXT NOT NULL,
                title TEXT NOT NULL,
                deadline TEXT NOT NULL
            )
        """)


def add_lab_to_db(user_id: int, subject: str, title: str, deadline: str) -> int:
    with sqlite3.connect(DB_NAME) as conn:
        cursor = conn.execute(
            "INSERT INTO labs (user_id, subject, title, deadline) VALUES (?, ?, ?, ?)",
            (user_id, subject, title, deadline),
        )
        return cursor.lastrowid


def get_user_labs(user_id: int):
    with sqlite3.connect(DB_NAME) as conn:
        cursor = conn.execute(
            "SELECT id, subject, title, deadline FROM labs WHERE user_id = ? ORDER BY deadline ASC",
            (user_id,),
        )
        return cursor.fetchall()


def delete_lab(lab_id: int):
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("DELETE FROM labs WHERE id = ?", (lab_id,))


def get_all_labs():
    with sqlite3.connect(DB_NAME) as conn:
        cursor = conn.execute("SELECT id, user_id, subject, title, deadline FROM labs")
        return cursor.fetchall()


# --- Машина состояний (FSM) для добавления лабы ---
class AddLabState(StatesGroup):
    waiting_for_subject = State()
    waiting_for_title = State()
    waiting_for_deadline = State()


# --- Логика напоминаний ---
async def send_reminder(user_id: int, subject: str, title: str, time_left: str):
    try:
        await bot.send_message(
            user_id,
            f"⏰ <b>Напоминание о дедлайне!</b>\n\n"
            f"📚 Предмет: <b>{subject}</b>\n"
            f"📝 Работа: {title}\n"
            f"⏳ Осталось: <b>{time_left}</b>",
        )
    except Exception as e:
        logging.error(f"Ошибка отправки напоминания пользователю {user_id}: {e}")


def schedule_lab_reminders(lab_id: int, user_id: int, subject: str, title: str, deadline_dt: datetime):
    now = datetime.now()
    
    # Напоминание за 24 часа
    remind_24h = deadline_dt - timedelta(hours=24)
    if remind_24h > now:
        scheduler.add_job(
            send_reminder,
            "date",
            run_date=remind_24h,
            args=[user_id, subject, title, "24 часа"],
            id=f"lab_{lab_id}_24h",
            replace_existing=True,
        )

    # Напоминание за 2 часа
    remind_2h = deadline_dt - timedelta(hours=2)
    if remind_2h > now:
        scheduler.add_job(
            send_reminder,
            "date",
            run_date=remind_2h,
            args=[user_id, subject, title, "2 часа"],
            id=f"lab_{lab_id}_2h",
            replace_existing=True,
        )


def remove_lab_reminders(lab_id: int):
    for suffix in ("24h", "2h"):
        job_id = f"lab_{lab_id}_{suffix}"
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)


# --- Команды бота ---
@router.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "👋 Привет! Я помогу тебе не завалить сессию и вовремя сдавать лабораторные.\n\n"
        "<b>Доступные команды:</b>\n"
        "➕ /add — добавить лабораторную\n"
        "📋 /list — список активных работ\n"
        "✅ /done — отметить работу как сданную\n"
        "❌ /cancel — отменить текущее действие"
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    current_state = await state.get_state()
    if current_state is None:
        await message.answer("Сейчас нет активных действий для отмены.")
        return
    await state.clear()
    await message.answer("❌ Действие отменено.")


# --- Добавление лабораторной ---
@router.message(Command("add"))
async def cmd_add(message: Message, state: FSMContext):
    await state.set_state(AddLabState.waiting_for_subject)
    await message.answer("📚 Введите <b>название предмета</b> (например: <i>Программирование</i>):")


@router.message(AddLabState.waiting_for_subject)
async def process_subject(message: Message, state: FSMContext):
    await state.update_data(subject=message.text.strip())
    await state.set_state(AddLabState.waiting_for_title)
    await message.answer("📝 Введите <b>номер или тему лабораторной</b> (например: <i>Лаба №3, Словари</i>):")


@router.message(AddLabState.waiting_for_title)
async def process_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await state.set_state(AddLabState.waiting_for_deadline)
    await message.answer(
        "📅 Введите <b>дату и время дедлайна</b> в формате <code>ДД.ММ.ГГГГ ЧЧ:ММ</code>\n"
        "Например: <code>25.12.2026 18:00</code>"
    )


@router.message(AddLabState.waiting_for_deadline)
async def process_deadline(message: Message, state: FSMContext):
    try:
        deadline_dt = datetime.strptime(message.text.strip(), "%d.%m.%Y %H:%M")
        if deadline_dt <= datetime.now():
            await message.answer("⚠️ Эта дата уже прошла. Введите будущую дату и время:")
            return
    except ValueError:
        await message.answer(
            "⚠️ Неверный формат. Попробуйте еще раз: <code>ДД.ММ.ГГГГ ЧЧ:ММ</code>\n"
            "Например: <code>25.12.2026 18:00</code>"
        )
        return

    data = await state.get_data()
    subject = data["subject"]
    title = data["title"]
    # Сохраняем в ISO формате для корректной сортировки в SQLite
    deadline_iso = deadline_dt.strftime("%Y-%m-%d %H:%M")

    lab_id = add_lab_to_db(message.from_user.id, subject, title, deadline_iso)
    schedule_lab_reminders(lab_id, message.from_user.id, subject, title, deadline_dt)

    await state.clear()
    await message.answer(
        f"✅ <b>Лабораторная добавлена!</b>\n\n"
        f"📚 Предмет: <b>{subject}</b>\n"
        f"📝 Работа: {title}\n"
        f"⏰ Дедлайн: <code>{deadline_dt.strftime('%d.%m.%Y %H:%M')}</code>\n\n"
        f"<i>Я напомню о ней за 24 часа и за 2 часа до сдачи.</i>"
    )


# --- Просмотр списка ---
@router.message(Command("list"))
async def cmd_list(message: Message):
    labs = get_user_labs(message.from_user.id)
    if not labs:
        await message.answer("🎉 У тебя нет активных лабораторных! Можно отдыхать.")
        return

    now = datetime.now()
    lines = ["📋 <b>Твои лабораторные (от срочных к дальним):</b>\n"]
    
    for _, subject, title, deadline_iso in labs:
        dt = datetime.strptime(deadline_iso, "%Y-%m-%d %H:%M")
        diff = dt - now
        
        if diff.total_seconds() < 0:
            status = "🔴 <b>ПРОСРОЧЕНО!</b>"
        elif diff.days == 0:
            hours = diff.seconds // 3600
            status = f"🔥 <b>Сегодня!</b> (осталось ~{hours} ч.)"
        elif diff.days <= 2:
            status = f"🟡 Осталось {diff.days} дн."
        else:
            status = f"🟢 Осталось {diff.days} дн."

        lines.append(
            f"▪️ <b>{subject}</b> — {title}\n"
            f"   ⏰ <code>{dt.strftime('%d.%m.%Y %H:%M')}</code> | {status}\n"
        )

    await message.answer("\n".join(lines))


# --- Отметка о сдаче ---
@router.message(Command("done"))
async def cmd_done(message: Message):
    labs = get_user_labs(message.from_user.id)
    if not labs:
        await message.answer("Список пуст — отмечать пока нечего.")
        return

    buttons = []
    for lab_id, subject, title, _ in labs:
        buttons.append([
            InlineKeyboardButton(
                text=f"✅ {subject}: {title}",
                callback_data=f"done_{lab_id}"
            )
        ])

    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    await message.answer("Выбери лабораторную, которую ты уже сдал:", reply_markup=keyboard)


@router.callback_query(F.data.startswith("done_"))
async def process_done_callback(callback: CallbackQuery):
    lab_id = int(callback.data.split("_")[1])
    delete_lab(lab_id)
    remove_lab_reminders(lab_id)
    
    await callback.message.edit_text("🎉 Отлично! Лабораторная отмечена как сданная и убрана из списка.")
    await callback.answer()


# --- Запуск бота и восстановление задач после перезапуска ---
async def main():
    init_db()
    
    # Восстанавливаем напоминания из БД при перезапуске скрипта
    for lab_id, user_id, subject, title, deadline_iso in get_all_labs():
        dt = datetime.strptime(deadline_iso, "%Y-%m-%d %H:%M")
        if dt > datetime.now():
            schedule_lab_reminders(lab_id, user_id, subject, title, dt)

    scheduler.start()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
