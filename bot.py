import os
import re
import time
import sqlite3
import json
import requests
from vk_api import VkApi
from vk_api.utils import get_random_id
from vk_api.bot_longpoll import VkBotLongPoll, VkBotEventType
from vk_api.keyboard import VkKeyboard, VkKeyboardColor

TOKEN = os.environ.get('VK_TOKEN')
GROUP_ID = 241472407          # ID группы Сибай-Екатеринбург
ADMIN_ID = 572959468

vk_session = VkApi(token=TOKEN)
vk = vk_session.get_api()

CITIES_KB = ["Сибай", "Магнитогорск", "Челябинск", "Екатеринбург"]
EXTRA_CITIES = ["Баймак", "Кизильское", "Кизил", "Агаповка", "Пласт",
                "Южноуральск", "Верхняя Пышма", "Пышма"]
ALL_CITIES = CITIES_KB + EXTRA_CITIES
CITIES_STR = ", ".join(ALL_CITIES)
SEATS = ["1 человек", "2 человека", "3 человека", "4 человека",
         "5 человек", "6 человек", "7 человек", "8 человек",
         "Легковое такси", "Минивэн"]

PHONE_RE = re.compile(r'^(\+7|7|8)\d{10}$')

# ---------- БД ----------

def init_db():
    conn = sqlite3.connect("database.db")
    cursor = conn.cursor()
    cursor.execute("CREATE TABLE IF NOT EXISTS drivers (user_id INTEGER PRIMARY KEY, phone TEXT)")
    cursor.execute("CREATE TABLE IF NOT EXISTS blacklist (user_id INTEGER PRIMARY KEY)")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS passengers (
            user_id INTEGER PRIMARY KEY,
            step TEXT,
            point_from TEXT,
            point_to TEXT,
            seats TEXT,
            day TEXT,
            time TEXT,
            phone TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            order_id INTEGER PRIMARY KEY AUTOINCREMENT,
            passenger_id INTEGER,
            order_type TEXT,
            point_from TEXT,
            point_to TEXT,
            seats TEXT,
            day TEXT,
            time TEXT,
            phone TEXT,
            status TEXT,
            driver_id INTEGER
        )
    """)
    conn.commit()
    conn.close()

init_db()

# ---------- Клавиатуры ----------

def main_kb():
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("🚕 Заказать такси", color=VkKeyboardColor.PRIMARY)
    kb.add_line()
    kb.add_button("📦 Отправить посылку", color=VkKeyboardColor.SECONDARY)
    kb.add_line()
    kb.add_button("🚗 Я водитель", color=VkKeyboardColor.POSITIVE)
    return kb.get_keyboard()

def cities_kb():
    kb = VkKeyboard(one_time=False, inline=True)
    for i, city in enumerate(CITIES_KB):
        kb.add_button(city, color=VkKeyboardColor.SECONDARY)
        if (i + 1) % 2 == 0 and i != len(CITIES_KB) - 1:
            kb.add_line()
    kb.add_line()
    kb.add_button("✍️ Другой город", color=VkKeyboardColor.PRIMARY)
    return kb.get_keyboard()

def seats_kb():
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("1 человек", color=VkKeyboardColor.SECONDARY)
    kb.add_button("2 человека", color=VkKeyboardColor.SECONDARY)
    kb.add_button("3 человека", color=VkKeyboardColor.SECONDARY)
    kb.add_button("4 человека", color=VkKeyboardColor.SECONDARY)
    kb.add_line()
    kb.add_button("5 человек", color=VkKeyboardColor.SECONDARY)
    kb.add_button("6 человек", color=VkKeyboardColor.SECONDARY)
    kb.add_button("7 человек", color=VkKeyboardColor.SECONDARY)
    kb.add_button("8 человек", color=VkKeyboardColor.SECONDARY)
    kb.add_line()
    kb.add_button("Легковое такси", color=VkKeyboardColor.PRIMARY)
    kb.add_button("Минивэн", color=VkKeyboardColor.PRIMARY)
    return kb.get_keyboard()

def confirm_kb():
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("✅ НОМЕР ВЕРНЫЙ", color=VkKeyboardColor.POSITIVE)
    return kb.get_keyboard()

def passenger_actions_kb(order_id):
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("❌ Отказаться от поездки", color=VkKeyboardColor.NEGATIVE,
                  payload={"type": "cancel_trip", "order_id": order_id})
    kb.add_line()
    kb.add_button("⚠️ Водитель не позвонил", color=VkKeyboardColor.SECONDARY,
                  payload={"type": "driver_no_call", "order_id": order_id})
    kb.add_line()
    kb.add_button("📩 Пожаловаться", color=VkKeyboardColor.PRIMARY,
                  payload={"type": "complaint", "order_id": order_id})
    return kb.get_keyboard()

def driver_actions_kb(order_id):
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("❌ Отказаться от заказа", color=VkKeyboardColor.NEGATIVE,
                  payload={"type": "driver_cancel", "order_id": order_id})
    kb.add_line()
    kb.add_button("📩 Пожаловаться", color=VkKeyboardColor.PRIMARY,
                  payload={"type": "complaint", "order_id": order_id})
    return kb.get_keyboard()

def take_order_kb(order_id):
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("🎯 ВЗЯТЬ ЗАКАЗ", color=VkKeyboardColor.POSITIVE,
                  payload={"type": "take_order", "order_id": order_id})
    return kb.get_keyboard()

# ---------- Утилиты ----------

def send_msg(user_id, text, keyboard=None):
    vk.messages.send(user_id=user_id, message=text, random_id=get_random_id(), keyboard=keyboard)

def normalize_city(text):
    t = text.strip().lower()
    for city in ALL_CITIES:
        if city.lower() == t:
            return city
    return None

def is_valid_date(text):
    clean_text = text.replace(" ", ".")
    match = re.match(r'^(\d{2})\.(\d{2})\.(\d{2,4})$', clean_text)
    if not match:
        return False
    day, month = int(match.group(1)), int(match.group(2))
    return 1 <= day <= 31 and 1 <= month <= 12

def is_valid_time(text):
    clean_text = text.replace(".", ":").replace(" ", ":")
    match = re.match(r'^(\d{1,2}):(\d{2})$', clean_text)
    if not match:
        return False
    hours, minutes = int(match.group(1)), int(match.group(2))
    return 0 <= hours <= 23 and 0 <= minutes <= 59

def clean_phone(text):
    return text.replace(" ", "").replace("-", "")

def valid_phone(text):
    return bool(PHONE_RE.match(clean_phone(text)))

def broadcast_order(cursor, order_id):
    cursor.execute(
        "SELECT order_type, point_from, point_to, seats, day, time FROM orders WHERE order_id = ?",
        (order_id,)
    )
    o = cursor.fetchone()
    if not o:
        return
    o_type, p_from, p_to, p_seats, p_day, p_time = o

    if o_type == 'package':
        order_text = (
            f"📦 НОВАЯ ПОСЫЛКА №{order_id}!\n\n"
            f"📍 Откуда: {p_from}\n🎯 Куда: {p_to}\n"
            f"📦 Что везём: {p_seats}\n"
            f"📅 Дата: {p_day}\n"
            f"🕐 Время: {p_time}\n\n"
            f"⚠️ Номер телефона будет доступен после нажатия кнопки!"
        )
    else:
        order_text = (
            f"📢 НОВЫЙ ЗАКАЗ №{order_id}!\n\n"
            f"📍 Откуда: {p_from}\n🎯 Куда: {p_to}\n"
            f"👥 Детали: {p_seats}\n"
            f"📅 Дата: {p_day}\n"
            f"🕐 Время: {p_time}\n\n"
            f"⚠️ Номер телефона будет доступен после нажатия кнопки!"
        )

    cursor.execute(
        "SELECT user_id FROM drivers WHERE user_id NOT IN (SELECT user_id FROM blacklist)"
    )
    for (driver_id,) in cursor.fetchall():
        try:
            send_msg(driver_id, order_text, take_order_kb(order_id))
        except Exception as e:
            print(f"Не удалось отправить заказ водителю {driver_id}: {e}")

# ---------- Основная обработка ----------

def handle_message(user_id, text, payload):
    conn = sqlite3.connect("database.db")
    cursor = conn.cursor()

    try:
        # ----- Админ: бан -----
        if user_id == ADMIN_ID and text.lower().startswith("бан "):
            try:
                _, ban_id_str = text.lower().split(maxsplit=1)
                ban_id = int(ban_id_str.strip())
                cursor.execute("INSERT OR IGNORE INTO blacklist (user_id) VALUES (?)", (ban_id,))
                conn.commit()
                send_msg(user_id, f"✅ Водитель {ban_id} добавлен в чёрный список.")
            except Exception:
                send_msg(user_id, "❌ Неверный формат. Напишите: бан 123456789")
            return

        # ----- Payload (inline-кнопки) -----
        if payload:
            ptype = payload.get("type")
            oid = payload.get("order_id")

            if ptype == "take_order":
                cursor.execute(
                    "SELECT passenger_id, order_type, point_from, point_to, phone, status, driver_id "
                    "FROM orders WHERE order_id = ?",
                    (oid,)
                )
                o = cursor.fetchone()
                if o:
                    p_id, o_type, p_from, p_to, p_phone, status, cur_drv = o
                    if status == "active":
                        cursor.execute(
                            "UPDATE orders SET status='taken', driver_id=? WHERE order_id=?",
                            (user_id, oid)
                        )
                        conn.commit()
                        if o_type == 'package':
                            send_msg(user_id,
                                     f"✅ Вы взяли посылку №{oid}!\n\n"
                                     f"📍 {p_from} -> {p_to}\n"
                                     f"📱 ТЕЛЕФОН: {p_phone}\n\n"
                                     f"⚠️ Свяжитесь с отправителем в течение 10 минут!",
                                     driver_actions_kb(oid))
                            send_msg(p_id,
                                     "🚕 Водитель принял вашу посылку! Ожидайте звонка в течение 10 минут.",
                                     passenger_actions_kb(oid))
                        else:
                            send_msg(user_id,
                                     f"✅ Вы взяли заказ №{oid}!\n\n"
                                     f"📍 {p_from} -> {p_to}\n"
                                     f"📱 ТЕЛЕФОН: {p_phone}\n\n"
                                     f"⚠️ Позвоните пассажиру в течение 10 минут!",
                                     driver_actions_kb(oid))
                            send_msg(p_id,
                                     "🚕 Водитель принял заказ! Ожидайте звонка в течение 10 минут.",
                                     passenger_actions_kb(oid))
                        send_msg(user_id, "Выберите действие:", main_kb())
                    elif cur_drv == user_id:
                        send_msg(user_id, "Вы уже взяли этот заказ.")
                    else:
                        send_msg(user_id, f"❌ Заказ №{oid} уже забрал другой водитель!")
                return

            if ptype == "cancel_trip":
                cursor.execute(
                    "SELECT passenger_id, driver_id FROM orders WHERE order_id=?", (oid,)
                )
                o = cursor.fetchone()
                if o:
                    p_id, d_id = o
                    if p_id == user_id:
                        cursor.execute("UPDATE orders SET status='cancelled' WHERE order_id=?", (oid,))
                        conn.commit()
                        send_msg(user_id, "❌ Вы отменили заказ.", main_kb())
                        if d_id:
                            send_msg(d_id, f"❌ Пассажир отменил заказ №{oid}.")
                return

            if ptype == "driver_no_call":
                cursor.execute(
                    "SELECT passenger_id, driver_id FROM orders WHERE order_id=?", (oid,)
                )
                o = cursor.fetchone()
                if o:
                    p_id, d_id = o
                    if p_id == user_id:
                        cursor.execute(
                            "UPDATE orders SET status='active', driver_id=NULL WHERE order_id=?",
                            (oid,)
                        )
                        conn.commit()
                        send_msg(user_id, "Заказ возвращён в поиск. Ждите другого водителя.")
                        if d_id:
                            send_msg(d_id,
                                     f"⚠️ Пассажир сообщил, что вы не позвонили. Заказ №{oid} возвращён в поиск.")
                        broadcast_order(cursor, oid)
                return

            if ptype == "driver_cancel":
                cursor.execute(
                    "SELECT passenger_id, driver_id FROM orders WHERE order_id=?", (oid,)
                )
                o = cursor.fetchone()
                if o:
                    p_id, d_id = o
                    if d_id == user_id:
                        cursor.execute(
                            "UPDATE orders SET status='active', driver_id=NULL WHERE order_id=?",
                            (oid,)
                        )
                        conn.commit()
                        send_msg(user_id, "❌ Вы отказались от заказа.", main_kb())
                        send_msg(p_id, "⚠️ Водитель отказался от заказа. Ищем другого.")
                        broadcast_order(cursor, oid)
                return

            if ptype == "complaint":
                cursor.execute(
                    "INSERT OR REPLACE INTO passengers (user_id, step) VALUES (?, 'complaint')",
                    (user_id,)
                )
                conn.commit()
                send_msg(user_id, "📩 Опишите проблему одним сообщением. Мы разберёмся.", keyboard=None)
                return

        # ----- Получаем шаг -----
        cursor.execute("SELECT step FROM passengers WHERE user_id = ?", (user_id,))
        res = cursor.fetchone()
        (step,) = res if res else ('main_menu',)

        text_lower = text.lower().strip()

        # ----- Системные команды -----
        if text_lower in ["привет", "старт", "начать"]:
            cursor.execute(
                "INSERT OR REPLACE INTO passengers (user_id, step) VALUES (?, 'main_menu')",
                (user_id,)
            )
            conn.commit()
            send_msg(user_id, "Здравствуйте! Это Такси ТИЗ. Выберите:", main_kb())
            return

        if text == "🚗 Я водитель" or text_lower in ["водитель", "я водитель"]:
            cursor.execute("INSERT OR IGNORE INTO drivers (user_id) VALUES (?)", (user_id,))
            conn.commit()
            send_msg(user_id, "✅ Вы зарегистрированы как водитель. Ожидайте заказы.", keyboard=None)
            return

        if text == "🚕 Заказать такси" or text_lower in ["такси", "заказать"]:
            cursor.execute(
                "INSERT OR REPLACE INTO passengers (user_id, step) VALUES (?, 'get_from')",
                (user_id,)
            )
            conn.commit()
            send_msg(user_id,
                     f"Откуда вы едете?\nВыберите из кнопок или напишите: {CITIES_STR}.",
                     cities_kb())
            return

        if text == "📦 Отправить посылку" or text_lower in ["посылка", "отправить посылку"]:
            cursor.execute(
                "INSERT OR REPLACE INTO passengers (user_id, step) VALUES (?, 'pkg_from')",
                (user_id,)
            )
            conn.commit()
            send_msg(user_id,
                     f"Откуда отправить посылку?\nВыберите из кнопок или напишите: {CITIES_STR}.",
                     cities_kb())
            return

        # ========== ШАГИ ЗАКАЗА ТАКСИ ==========

        if step == 'get_from':
            if text == "✍️ Другой город":
                cursor.execute("UPDATE passengers SET step='get_from_manual' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, f"Напишите название города из списка: {CITIES_STR}.", keyboard=None)
                return
            city = normalize_city(text)
            if not city:
                send_msg(user_id,
                         f"❌ Выберите город из кнопок или напишите один из: {CITIES_STR}.",
                         cities_kb())
                return
            cursor.execute(
                "UPDATE passengers SET point_from=?, step='get_to' WHERE user_id=?",
                (city, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     f"Куда вы едете?\nВыберите из кнопок или напишите: {CITIES_STR}.",
                     cities_kb())
            return

        if step == 'get_from_manual':
            city = normalize_city(text)
            if not city:
                send_msg(user_id,
                         f"❌ Такого города нет. Выберите из кнопок или напишите один из: {CITIES_STR}.",
                         keyboard=None)
                return
            cursor.execute(
                "UPDATE passengers SET point_from=?, step='get_to' WHERE user_id=?",
                (city, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     f"Куда вы едете?\nВыберите из кнопок или напишите: {CITIES_STR}.",
                     cities_kb())
            return

        if step == 'get_to':
            if text == "✍️ Другой город":
                cursor.execute("UPDATE passengers SET step='get_to_manual' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, f"Напишите название города из списка: {CITIES_STR}.", keyboard=None)
                return
            city = normalize_city(text)
            if not city:
                send_msg(user_id,
                         f"❌ Выберите город из кнопок или напишите один из: {CITIES_STR}.",
                         cities_kb())
                return
            cursor.execute("SELECT point_from FROM passengers WHERE user_id=?", (user_id,))
            (from_city,) = cursor.fetchone()
            if city == from_city:
                send_msg(user_id,
                         f"❌ Откуда и куда не могут совпадать. Вы уже едете из «{from_city}». Выберите другой город:",
                         cities_kb())
                return
            cursor.execute(
                "UPDATE passengers SET point_to=?, step='get_seats' WHERE user_id=?",
                (city, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     "Сколько вас поедет?\nЕсли хотите заказать машину целиком — нажмите «Легковое такси» или «Минивэн».",
                     seats_kb())
            return

        if step == 'get_to_manual':
            city = normalize_city(text)
            if not city:
                send_msg(user_id,
                         f"❌ Такого города нет. Выберите из кнопок или напишите один из: {CITIES_STR}.",
                         keyboard=None)
                return
            cursor.execute("SELECT point_from FROM passengers WHERE user_id=?", (user_id,))
            (from_city,) = cursor.fetchone()
            if city == from_city:
                send_msg(user_id,
                         f"❌ Откуда и куда не могут совпадать. Вы уже едете из «{from_city}».",
                         keyboard=None)
                return
            cursor.execute(
                "UPDATE passengers SET point_to=?, step='get_seats' WHERE user_id=?",
                (city, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     "Сколько вас поедет?\nЕсли хотите заказать машину целиком — нажмите «Легковое такси» или «Минивэн».",
                     seats_kb())
            return

        if step == 'get_seats':
            if text not in SEATS:
                send_msg(user_id, "Пожалуйста, выберите из кнопок:", seats_kb())
                return
            cursor.execute(
                "UPDATE passengers SET seats=?, step='get_day' WHERE user_id=?",
                (text, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     "КОГДА ВЫ ХОТИТЕ ПОЕХАТЬ?\nНапишите дату (например: 12.11.2026 или 12 11 2026):",
                     keyboard=None)
            return

        if step == 'get_day':
            if not is_valid_date(text):
                send_msg(user_id,
                         "❌ Неверный формат или несуществующая дата. Введите как ДД.ММ.ГГГГ (например: 12.11.2026):",
                         keyboard=None)
                return
            cursor.execute(
                "UPDATE passengers SET day=?, step='get_time' WHERE user_id=?",
                (text, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     "ВО СКОЛЬКО?\nНапишите время (например: 09:00, 9.00 или 9 00):",
                     keyboard=None)
            return

        if step == 'get_time':
            if not is_valid_time(text):
                send_msg(user_id,
                         "❌ Неверный формат или несуществующее время. Введите как ЧЧ:ММ (например: 09:00):",
                         keyboard=None)
                return
            cursor.execute(
                "UPDATE passengers SET time=?, step='get_phone' WHERE user_id=?",
                (text, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     "ВВЕДИТЕ НОМЕР ТЕЛЕФОНА в формате +7XXXXXXXXXX или 8XXXXXXXXXX:",
                     keyboard=None)
            return

        if step == 'get_phone':
            if not valid_phone(text):
                send_msg(user_id,
                         "❌ Неверный формат. Введите номер: +7XXXXXXXXXX или 8XXXXXXXXXX",
                         keyboard=None)
                return
            cursor.execute(
                "UPDATE passengers SET phone=?, step='confirm_order' WHERE user_id=?",
                (clean_phone(text), user_id)
            )
            conn.commit()
            send_msg(user_id, f"Ваш номер: {text}\nВсё верно?", confirm_kb())
            return

        if step == 'confirm_order' and text == "✅ НОМЕР ВЕРНЫЙ":
            cursor.execute(
                "SELECT point_from, point_to, seats, day, time, phone FROM passengers WHERE user_id=?",
                (user_id,)
            )
            p = cursor.fetchone()
            if p:
                p_from, p_to, p_seats, p_day, p_time, p_phone = p
                cursor.execute(
                    "INSERT INTO orders (passenger_id, order_type, point_from, point_to, seats, day, time, phone, status) "
                    "VALUES (?,?,?,?,?,?,?,?,'active')",
                    (user_id, 'taxi', p_from, p_to, p_seats, p_day, p_time, p_phone)
                )
                oid = cursor.lastrowid
                conn.commit()
                cursor.execute("UPDATE passengers SET step='main_menu' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, "🎉 Заказ отправлен водителям! Ждите звонка.", main_kb())
                broadcast_order(cursor, oid)
            return

        # ========== ШАГИ ОТПРАВКИ ПОСЫЛКИ ==========

        if step == 'pkg_from':
            if text == "✍️ Другой город":
                cursor.execute("UPDATE passengers SET step='pkg_from_manual' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, f"Напишите название города из списка: {CITIES_STR}.", keyboard=None)
                return
            city = normalize_city(text)
            if not city:
                send_msg(user_id,
                         f"❌ Выберите город из кнопок или напишите один из: {CITIES_STR}.",
                         cities_kb())
                return
            cursor.execute(
                "UPDATE passengers SET point_from=?, step='pkg_to' WHERE user_id=?",
                (city, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     f"Куда отправить посылку?\nВыберите из кнопок или напишите: {CITIES_STR}.",
                     cities_kb())
            return

        if step == 'pkg_from_manual':
            city = normalize_city(text)
            if not city:
                send_msg(user_id,
                         f"❌ Такого города нет. Выберите из кнопок или напишите один из: {CITIES_STR}.",
                         keyboard=None)
                return
            cursor.execute(
                "UPDATE passengers SET point_from=?, step='pkg_to' WHERE user_id=?",
                (city, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     f"Куда отправить посылку?\nВыберите из кнопок или напишите: {CITIES_STR}.",
                     cities_kb())
            return

        if step == 'pkg_to':
            if text == "✍️ Другой город":
                cursor.execute("UPDATE passengers SET step='pkg_to_manual' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, f"Напишите название города из списка: {CITIES_STR}.", keyboard=None)
                return
            city = normalize_city(text)
            if not city:
                send_msg(user_id,
                         f"❌ Выберите город из кнопок или напишите один из: {CITIES_STR}.",
                         cities_kb())
                return
            cursor.execute("SELECT point_from FROM passengers WHERE user_id=?", (user_id,))
            (from_city,) = cursor.fetchone()
            if city == from_city:
                send_msg(user_id,
                         f"❌ Откуда и куда не могут совпадать. Вы уже отправляете из «{from_city}». Выберите другой город:",
                         cities_kb())
                return
            cursor.execute(
                "UPDATE passengers SET point_to=?, step='pkg_desc' WHERE user_id=?",
                (city, user_id)
            )
            conn.commit()
            send_msg(user_id, "Что везём? (Напишите кратко: документы, запчасти, гостинцы и т.д.):", keyboard=None)
            return

        if step == 'pkg_to_manual':
            city = normalize_city(text)
            if not city:
                send_msg(user_id,
                         f"❌ Такого города нет. Выберите из кнопок или напишите один из: {CITIES_STR}.",
                         keyboard=None)
                return
            cursor.execute("SELECT point_from FROM passengers WHERE user_id=?", (user_id,))
            (from_city,) = cursor.fetchone()
            if city == from_city:
                send_msg(user_id,
                         f"❌ Откуда и куда не могут совпадать. Вы уже отправляете из «{from_city}».",
                         keyboard=None)
                return
            cursor.execute(
                "UPDATE passengers SET point_to=?, step='pkg_desc' WHERE user_id=?",
                (city, user_id)
            )
            conn.commit()
            send_msg(user_id, "Что везём? (Напишите кратко: документы, запчасти, гостинцы и т.д.):", keyboard=None)
            return

        if step == 'pkg_desc':
            cursor.execute(
                "UPDATE passengers SET seats=?, step='pkg_date' WHERE user_id=?",
                (text, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     "КОГДА ОТПРАВИТЬ?\nНапишите дату (например: 12.11.2026):",
                     keyboard=None)
            return

        if step == 'pkg_date':
            if not is_valid_date(text):
                send_msg(user_id,
                         "❌ Неверный формат или несуществующая дата. Введите как ДД.ММ.ГГГГ (например: 12.11.2026):",
                         keyboard=None)
                return
            cursor.execute(
                "UPDATE passengers SET day=?, step='pkg_time' WHERE user_id=?",
                (text, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     "ВО СКОЛЬКО?\nНапишите время (например: 09:00):",
                     keyboard=None)
            return

        if step == 'pkg_time':
            if not is_valid_time(text):
                send_msg(user_id,
                         "❌ Неверный формат или несуществующее время. Введите как ЧЧ:ММ (например: 09:00):",
                         keyboard=None)
                return
            cursor.execute(
                "UPDATE passengers SET time=?, step='pkg_phone' WHERE user_id=?",
                (text, user_id)
            )
            conn.commit()
            send_msg(user_id,
                     "ВВЕДИТЕ НОМЕР ТЕЛЕФОНА для связи в формате +7XXXXXXXXXX или 8XXXXXXXXXX:",
                     keyboard=None)
            return

        if step == 'pkg_phone':
            if not valid_phone(text):
                send_msg(user_id,
                         "❌ Неверный формат. Введите номер: +7XXXXXXXXXX или 8XXXXXXXXXX",
                         keyboard=None)
                return
            cursor.execute(
                "UPDATE passengers SET phone=?, step='pkg_confirm' WHERE user_id=?",
                (clean_phone(text), user_id)
            )
            conn.commit()
            send_msg(user_id, f"Ваш номер: {text}\nВсё верно?", confirm_kb())
            return

        if step == 'pkg_confirm' and text == "✅ НОМЕР ВЕРНЫЙ":
            cursor.execute(
                "SELECT point_from, point_to, seats, day, time, phone FROM passengers WHERE user_id=?",
                (user_id,)
            )
            p = cursor.fetchone()
            if p:
                p_from, p_to, p_desc, p_day, p_time, p_phone = p
                cursor.execute(
                    "INSERT INTO orders (passenger_id, order_type, point_from, point_to, seats, day, time, phone, status) "
                    "VALUES (?,?,?,?,?,?,?,?,'active')",
                    (user_id, 'package', p_from, p_to, p_desc, p_day, p_time, p_phone)
                )
                oid = cursor.lastrowid
                conn.commit()
                cursor.execute("UPDATE passengers SET step='main_menu' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, "🎉 Заявка на посылку отправлена водителям!", main_kb())
                broadcast_order(cursor, oid)
            return

        # ========== ЖАЛОБА ==========

        if step == 'complaint':
            send_msg(ADMIN_ID, f"📩 ЖАЛОБА от {user_id}:\n\n{text}")
            send_msg(user_id, "✅ Спасибо! Жалоба отправлена администратору.", main_kb())
            cursor.execute("UPDATE passengers SET step='main_menu' WHERE user_id=?", (user_id,))
            conn.commit()
            return

        # Если шаг не распознан — показываем главное меню
        send_msg(user_id, "Выберите действие:", main_kb())

    finally:
        conn.close()


# ---------- Запуск ----------

if __name__ == "__main__":
    print("Бот запущен...")
    while True:
        try:
            vk_session = VkApi(token=TOKEN)
            vk = vk_session.get_api()
            longpoll = VkBotLongPoll(vk_session, GROUP_ID, wait=15)

            for event in longpoll.listen():
                if event.type == VkBotEventType.MESSAGE_NEW:
                    u_id = event.obj.message.get('from_id')
                    txt = event.obj.message.get('text', '')
                    p_load = event.obj.message.get('payload')
                    if p_load and isinstance(p_load, str):
                        try:
                            p_load = json.loads(p_load)
                        except Exception:
                            p_load = None

                    try:
                        handle_message(u_id, txt, p_load)
                    except Exception as e:
                        print(f"Ошибка при обработке сообщения от {u_id}: {e}")

        except requests.exceptions.ReadTimeout:
            # Штатный таймаут LongPoll — переподключаемся
            continue
        except requests.exceptions.ConnectionError as e:
            print(f"Потеряно соединение с ВК: {e}. Переподключение через 5 секунд...")
            time.sleep(5)
        except Exception as e:
            print(f"Критическая ошибка LongPoll: {e}. Переподключение через 5 секунд...")
            time.sleep(5)
