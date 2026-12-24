import os
import re
import time
import sqlite3
import json
import traceback
import requests
from datetime import date, datetime, timezone, timedelta
from vk_api import VkApi
from vk_api.utils import get_random_id
from vk_api.bot_longpoll import VkBotLongPoll, VkBotEventType
from vk_api.keyboard import VkKeyboard, VkKeyboardColor

TOKEN = os.environ.get('VK_TOKEN')
GROUP_ID = int(os.environ.get('GROUP_ID', 241472407))
ADMIN_ID = int(os.environ.get('ADMIN_ID', 572959468))

vk_session = VkApi(token=TOKEN)
vk = vk_session.get_api()

CITIES_KB = ["Сибай", "Магнитогорск", "Челябинск", "Екатеринбург"]
EXTRA_CITIES = ["Баймак", "Кизильское", "Агаповка", "Пласт", "Южноуральск", "Верхняя Пышма"]
ALL_CITIES = CITIES_KB + EXTRA_CITIES
CITIES_STR = ", ".join(ALL_CITIES)
EXTRA_CITIES_STR = ", ".join(EXTRA_CITIES)

CITY_ALIASES = {
    "кизил": "Кизильское",
    "магнитка": "Магнитогорск",
    "челяба": "Челябинск",
    "южно-уральск": "Южноуральск",
    "екб": "Екатеринбург",
    "екат": "Екатеринбург",
    "пышма": "Верхняя Пышма"
}

SEATS = [
    "1 человек", "2 человека", "3 человека", "4 человека",
    "5 человек", "6 человек", "7-8 человек",
    "Легковая", "Минивэн"
]

PHONE_RE = re.compile(r'^(\+7|7|8)\d{10}$')

# Основной часовой пояс маршрута (UTC+5 — Сибай, Магнитогорск, Челябинск, Екатеринбург)
TZ_LOCAL = timezone(timedelta(hours=5))


def now_local():
    return datetime.now(TZ_LOCAL)


def init_db():
    conn = sqlite3.connect("database.db")
    cursor = conn.cursor()
    cursor.execute("CREATE TABLE IF NOT EXISTS drivers (user_id INTEGER PRIMARY KEY, phone TEXT)")
    cursor.execute("CREATE TABLE IF NOT EXISTS blacklist (user_id INTEGER PRIMARY KEY)")
    cursor.execute("CREATE TABLE IF NOT EXISTS passengers (user_id INTEGER PRIMARY KEY, step TEXT, point_from TEXT, point_to TEXT, seats TEXT, day TEXT, time TEXT, phone TEXT)")
    cursor.execute("CREATE TABLE IF NOT EXISTS orders (order_id INTEGER PRIMARY KEY AUTOINCREMENT, passenger_id INTEGER, order_type TEXT, point_from TEXT, point_to TEXT, seats TEXT, day TEXT, time TEXT, phone TEXT, status TEXT, driver_id INTEGER)")
    conn.commit()
    conn.close()


init_db()


def main_kb():
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("🚕 Заказать", color=VkKeyboardColor.PRIMARY)
    kb.add_line()
    kb.add_button("📦 Отправить посылку", color=VkKeyboardColor.SECONDARY)
    kb.add_line()
    kb.add_button("🚗 Я водитель", color=VkKeyboardColor.POSITIVE)
    return kb.get_keyboard()


def cancel_kb():
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("❌ Отмена", color=VkKeyboardColor.NEGATIVE)
    return kb.get_keyboard()


def cities_kb():
    kb = VkKeyboard(one_time=False, inline=True)
    for i, city in enumerate(CITIES_KB):
        kb.add_button(city, color=VkKeyboardColor.SECONDARY)
        if (i + 1) % 2 == 0 and i != len(CITIES_KB) - 1:
            kb.add_line()
    kb.add_line()
    kb.add_button("✍️ Другой город", color=VkKeyboardColor.PRIMARY)
    kb.add_button("❌ Отмена", color=VkKeyboardColor.NEGATIVE)
    return kb.get_keyboard()


def seats_kb():
    # Ровно 10 кнопок (лимит ВК для inline-клавиатуры)
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("1 человек", color=VkKeyboardColor.SECONDARY)
    kb.add_button("2 человека", color=VkKeyboardColor.SECONDARY)
    kb.add_button("3 человека", color=VkKeyboardColor.SECONDARY)
    kb.add_line()
    kb.add_button("4 человека", color=VkKeyboardColor.SECONDARY)
    kb.add_button("5 человек", color=VkKeyboardColor.SECONDARY)
    kb.add_button("6 человек", color=VkKeyboardColor.SECONDARY)
    kb.add_line()
    kb.add_button("7-8 человек", color=VkKeyboardColor.SECONDARY)
    kb.add_button("Легковая", color=VkKeyboardColor.PRIMARY)
    kb.add_button("Минивэн", color=VkKeyboardColor.PRIMARY)
    kb.add_line()
    kb.add_button("❌ Отмена", color=VkKeyboardColor.NEGATIVE)
    return kb.get_keyboard()


def date_kb():
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("Сегодня", color=VkKeyboardColor.PRIMARY)
    kb.add_button("Завтра", color=VkKeyboardColor.PRIMARY)
    kb.add_line()
    kb.add_button("❌ Отмена", color=VkKeyboardColor.NEGATIVE)
    return kb.get_keyboard()


def confirm_kb():
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("✅ НОМЕР ВЕРНЫЙ", color=VkKeyboardColor.POSITIVE)
    kb.add_line()
    kb.add_button("❌ Отмена", color=VkKeyboardColor.NEGATIVE)
    return kb.get_keyboard()


def passenger_actions_kb(order_id):
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("❌ Отказаться от поездки", color=VkKeyboardColor.NEGATIVE, payload={"type": "cancel_trip", "order_id": order_id})
    kb.add_line()
    kb.add_button("⚠️ Водитель не позвонил", color=VkKeyboardColor.SECONDARY, payload={"type": "driver_no_call", "order_id": order_id})
    kb.add_line()
    kb.add_button("📩 Пожаловаться", color=VkKeyboardColor.PRIMARY, payload={"type": "complaint", "order_id": order_id})
    return kb.get_keyboard()


def driver_actions_kb(order_id):
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("❌ Отказаться от заказа", color=VkKeyboardColor.NEGATIVE, payload={"type": "driver_cancel", "order_id": order_id})
    kb.add_line()
    kb.add_button("📩 Пожаловаться", color=VkKeyboardColor.PRIMARY, payload={"type": "complaint", "order_id": order_id})
    return kb.get_keyboard()


def take_order_kb(order_id):
    kb = VkKeyboard(one_time=False, inline=True)
    kb.add_button("🎯 ВЗЯТЬ ЗАКАЗ", color=VkKeyboardColor.POSITIVE, payload={"type": "take_order", "order_id": order_id})
    return kb.get_keyboard()


def send_msg(user_id, text, keyboard=None):
    vk.messages.send(user_id=user_id, message=text, random_id=get_random_id(), keyboard=keyboard)


def normalize_city(text):
    t = text.strip().lower()
    if t in CITY_ALIASES:
        target = CITY_ALIASES[t]
        for city in ALL_CITIES:
            if city.lower() == target.lower():
                return city
    for city in ALL_CITIES:
        if city.lower() == t:
            return city
    return None


def parse_order_date(day_str):
    t = day_str.strip().lower()
    today = now_local().date()
    if t == "сегодня":
        return today
    if t == "завтра":
        return today + timedelta(days=1)
    clean = t.replace(" ", ".").replace("-", ".").replace("/", ".")
    match = re.match(r'^(\d{1,2})\.(\d{1,2})\.(\d{2,4})$', clean)
    if not match:
        return None
    day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if year < 100:
        year += 2000
    try:
        return date(year, month, day)
    except ValueError:
        return None


def is_valid_date(text):
    d = parse_order_date(text)
    if d is None:
        return False
    return d >= now_local().date()


def parse_order_time(time_str):
    clean = time_str.strip().replace(".", ":").replace(" ", ":").replace("-", ":")
    match = re.match(r'^(\d{1,2}):(\d{2})$', clean)
    if not match:
        return None
    hours, minutes = int(match.group(1)), int(match.group(2))
    if 0 <= hours <= 23 and 0 <= minutes <= 59:
        return hours, minutes
    return None


def is_valid_time(text, day_str=None):
    parsed = parse_order_time(text)
    if parsed is None:
        return False
    if day_str:
        d = parse_order_date(day_str)
        now = now_local()
        if d == now.date():
            h, m = parsed
            if (h, m) < (now.hour, now.minute):
                return False
    return True


def is_order_expired(day_str, time_str):
    d = parse_order_date(day_str)
    if d is None:
        return True
    now = now_local()
    if d < now.date():
        return True
    if d == now.date() and time_str:
        parsed_t = parse_order_time(time_str)
        if parsed_t:
            h, m = parsed_t
            order_dt = datetime(d.year, d.month, d.day, h, m, tzinfo=TZ_LOCAL)
            if now > order_dt + timedelta(minutes=30):
                return True
    return False


def clean_phone(text):
    return re.sub(r'[\s\-\(\)]', '', text)


def valid_phone(text):
    return bool(PHONE_RE.match(clean_phone(text)))


def broadcast_order(cursor, order_id):
    cursor.execute("SELECT passenger_id, order_type, point_from, point_to, seats, day, time FROM orders WHERE order_id = ?", (order_id,))
    o = cursor.fetchone()
    if not o:
        return
    p_id, o_type, p_from, p_to, p_seats, p_day, p_time = o

    if is_order_expired(p_day, p_time):
        print("Заказ №{} на {} {} просрочен, не рассылаю.".format(order_id, p_day, p_time), flush=True)
        cursor.execute("UPDATE orders SET status='expired' WHERE order_id=?", (order_id,))
        return

    if o_type == 'package':
        order_text = "📦 НОВАЯ ПОСЫЛКА №{}!\n\n📍 Откуда: {}\n🎯 Куда: {}\n📦 Что везём: {}\n📅 Дата: {}\n🕐 Время: {}\n\n⚠️ Номер телефона будет доступен после нажатия кнопки!".format(order_id, p_from, p_to, p_seats, p_day, p_time)
    else:
        order_text = "📢 НОВЫЙ ЗАКАЗ №{}!\n\n📍 Откуда: {}\n🎯 Куда: {}\n👥 Детали: {}\n📅 Дата: {}\n🕐 Время: {}\n\n⚠️ Номер телефона будет доступен после нажатия кнопки!".format(order_id, p_from, p_to, p_seats, p_day, p_time)

    cursor.execute("SELECT user_id FROM drivers WHERE user_id NOT IN (SELECT user_id FROM blacklist)")
    for (driver_id,) in cursor.fetchall():
        if driver_id == p_id:
            continue
        try:
            send_msg(driver_id, order_text, take_order_kb(order_id))
        except Exception as e:
            print("Не удалось отправить заказ водителю {}: {}".format(driver_id, e), flush=True)


def handle_message(user_id, text, payload):
    conn = sqlite3.connect("database.db")
    cursor = conn.cursor()
    try:
        if user_id == ADMIN_ID and text.lower().startswith("бан "):
            try:
                _, ban_id_str = text.lower().split(maxsplit=1)
                ban_id = int(ban_id_str.strip())
                cursor.execute("INSERT OR IGNORE INTO blacklist (user_id) VALUES (?)", (ban_id,))
                conn.commit()
                send_msg(user_id, "✅ Водитель {} добавлен в чёрный список.".format(ban_id))
            except Exception:
                send_msg(user_id, "❌ Неверный формат. Напишите: бан 123456789")
            return

        if user_id == ADMIN_ID and text.lower().startswith("разбан "):
            try:
                _, unban_id_str = text.lower().split(maxsplit=1)
                unban_id = int(unban_id_str.strip())
                cursor.execute("DELETE FROM blacklist WHERE user_id = ?", (unban_id,))
                conn.commit()
                if cursor.rowcount > 0:
                    send_msg(user_id, "✅ Пользователь {} удалён из чёрного списка.".format(unban_id))
                    try:
                        send_msg(unban_id, "✅ Ваш доступ к сервису восстановлен.")
                    except Exception:
                        pass
                else:
                    send_msg(user_id, "ℹ️ Пользователь {} не найден в чёрном списке.".format(unban_id))
            except Exception:
                send_msg(user_id, "❌ Неверный формат. Напишите: разбан 123456789")
            return

        if user_id == ADMIN_ID and text.lower().strip() == "банлист":
            cursor.execute("SELECT user_id FROM blacklist")
            rows = cursor.fetchall()
            if not rows:
                send_msg(user_id, "📋 Чёрный список пуст.")
            else:
                ids_str = "\n".join(["• {}".format(r[0]) for r in rows])
                send_msg(user_id, "🚫 В чёрном списке:\n{}".format(ids_str))
            return

        if payload:
            ptype = payload.get("type")
            oid = payload.get("order_id")

            if ptype == "take_order":
                cursor.execute("SELECT passenger_id, order_type, point_from, point_to, phone, status, driver_id, day, time FROM orders WHERE order_id = ?", (oid,))
                o = cursor.fetchone()
                if o:
                    p_id, o_type, p_from, p_to, p_phone, status, cur_drv, p_day, p_time = o

                    if p_id == user_id:
                        send_msg(user_id, "❌ Нельзя взять собственный заказ.")
                        return

                    if is_order_expired(p_day, p_time):
                        cursor.execute("UPDATE orders SET status='expired' WHERE order_id=?", (oid,))
                        conn.commit()
                        send_msg(user_id, "❌ Заказ №{} уже устарел ({} {}). Он больше не актуален.".format(oid, p_day, p_time), main_kb())
                        return

                    if status == "active":
                        cursor.execute("UPDATE orders SET status='taken', driver_id=? WHERE order_id=?", (user_id, oid))
                        conn.commit()
                        if o_type == 'package':
                            txt_drv = "✅ Вы взяли посылку №{}!\n\n📍 {} -> {}\n📱 ТЕЛЕФОН: {}\n\n⚠️ Свяжитесь с отправителем в течение 10 минут!".format(oid, p_from, p_to, p_phone)
                            txt_pass = "🚕 Водитель принял вашу посылку! Ожидайте звонка в течение 10 минут."
                        else:
                            txt_drv = "✅ Вы взяли заказ №{}!\n\n📍 {} -> {}\n📱 ТЕЛЕФОН: {}\n\n⚠️ Позвоните пассажиру в течение 10 минут!".format(oid, p_from, p_to, p_phone)
                            txt_pass = "🚕 Водитель принял заказ! Ожидайте звонка в течение 10 минут."
                        send_msg(user_id, txt_drv, driver_actions_kb(oid))
                        send_msg(p_id, txt_pass, passenger_actions_kb(oid))
                        send_msg(user_id, "Выберите действие:", main_kb())
                    elif cur_drv == user_id:
                        send_msg(user_id, "Вы уже взяли этот заказ.")
                    else:
                        send_msg(user_id, "❌ Заказ №{} уже забрал другой водитель!".format(oid))
                return

            if ptype == "cancel_trip":
                cursor.execute("SELECT passenger_id, driver_id FROM orders WHERE order_id=?", (oid,))
                o = cursor.fetchone()
                if o:
                    p_id, d_id = o
                    if p_id == user_id:
                        cursor.execute("UPDATE orders SET status='cancelled' WHERE order_id=?", (oid,))
                        conn.commit()
                        send_msg(user_id, "❌ Вы отменили заказ.", main_kb())
                        if d_id:
                            send_msg(d_id, "❌ Пассажир отменил заказ №{}.".format(oid))
                return

            if ptype == "driver_no_call":
                cursor.execute("SELECT passenger_id, driver_id FROM orders WHERE order_id=?", (oid,))
                o = cursor.fetchone()
                if o:
                    p_id, d_id = o
                    if p_id == user_id:
                        cursor.execute("UPDATE orders SET status='active', driver_id=NULL WHERE order_id=?", (oid,))
                        conn.commit()
                        send_msg(user_id, "Заказ возвращён в поиск. Ждите другого водителя.")
                        if d_id:
                            send_msg(d_id, "⚠️ Пассажир сообщил, что вы не позвонили. Заказ №{} возвращён в поиск.".format(oid))
                        broadcast_order(cursor, oid)
                return

            if ptype == "driver_cancel":
                cursor.execute("SELECT passenger_id, driver_id FROM orders WHERE order_id=?", (oid,))
                o = cursor.fetchone()
                if o:
                    p_id, d_id = o
                    if d_id == user_id:
                        cursor.execute("UPDATE orders SET status='active', driver_id=NULL WHERE order_id=?", (oid,))
                        conn.commit()
                        send_msg(user_id, "❌ Вы отказались от заказа.", main_kb())
                        send_msg(p_id, "⚠️ Водитель отказался от заказа. Ищем другого.")
                        broadcast_order(cursor, oid)
                return

            if ptype == "complaint":
                cursor.execute("INSERT OR REPLACE INTO passengers (user_id, step) VALUES (?, 'complaint')", (user_id,))
                conn.commit()
                send_msg(user_id, "📩 Опишите проблему одним сообщением. Мы разберёмся.", keyboard=cancel_kb())
                return

        cursor.execute("SELECT step FROM passengers WHERE user_id = ?", (user_id,))
        res = cursor.fetchone()
        (step,) = res if res else ('main_menu',)
        text_lower = text.lower().strip()

        if text == "❌ Отмена" or text_lower in ["отмена", "меню", "главное меню", "привет", "старт", "начать"]:
            cursor.execute("INSERT OR REPLACE INTO passengers (user_id, step) VALUES (?, 'main_menu')", (user_id,))
            conn.commit()
            send_msg(user_id, "Здравствуйте! Это ТИЗ. Выберите действие:", main_kb())
            return

        if text == "🚗 Я водитель" or text_lower in ["водитель", "я водитель"]:
            cursor.execute("INSERT OR IGNORE INTO drivers (user_id) VALUES (?)", (user_id,))
            conn.commit()
            send_msg(user_id, "✅ Вы зарегистрированы как водитель. Ожидайте заказы.", main_kb())
            return

        if text == "🚕 Заказать" or text_lower in ["такси", "заказать"]:
            cursor.execute("INSERT OR REPLACE INTO passengers (user_id, step) VALUES (?, 'get_from')", (user_id,))
            conn.commit()
            send_msg(user_id, "Откуда вы едете?\nВыберите из кнопок или напишите попутный город: {}.".format(EXTRA_CITIES_STR), cities_kb())
            return

        if text == "📦 Отправить посылку" or text_lower in ["посылка", "отправить посылку"]:
            cursor.execute("INSERT OR REPLACE INTO passengers (user_id, step) VALUES (?, 'pkg_from')", (user_id,))
            conn.commit()
            send_msg(user_id, "Откуда отправить посылку?\nВыберите из кнопок или напишите попутный город: {}.".format(EXTRA_CITIES_STR), cities_kb())
            return

        if step == 'get_from':
            if text == "✍️ Другой город":
                cursor.execute("UPDATE passengers SET step='get_from_manual' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, "Напишите название попутного города без кнопки:\n{}.".format(EXTRA_CITIES_STR), keyboard=cancel_kb())
                return
            city = normalize_city(text)
            if not city:
                send_msg(user_id, "❌ Выберите город из кнопок или напишите один из: {}.".format(CITIES_STR), cities_kb())
                return
            cursor.execute("UPDATE passengers SET point_from=?, step='get_to' WHERE user_id=?", (city, user_id))
            conn.commit()
            send_msg(user_id, "Куда вы едете?\nВыберите из кнопок или напишите попутный город: {}.".format(EXTRA_CITIES_STR), cities_kb())
            return

        if step == 'get_from_manual':
            city = normalize_city(text)
            if not city:
                send_msg(user_id, "❌ Такого города нет. Доступные города для ввода:\n{}.".format(EXTRA_CITIES_STR), keyboard=cancel_kb())
                return
            cursor.execute("UPDATE passengers SET point_from=?, step='get_to' WHERE user_id=?", (city, user_id))
            conn.commit()
            send_msg(user_id, "Куда вы едете?\nВыберите из кнопок или напишите попутный город: {}.".format(EXTRA_CITIES_STR), cities_kb())
            return

        if step == 'get_to':
            if text == "✍️ Другой город":
                cursor.execute("UPDATE passengers SET step='get_to_manual' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, "Напишите название попутного города без кнопки:\n{}.".format(EXTRA_CITIES_STR), keyboard=cancel_kb())
                return
            city = normalize_city(text)
            if not city:
                send_msg(user_id, "❌ Выберите город из кнопок или напишите один из: {}.".format(CITIES_STR), cities_kb())
                return
            cursor.execute("SELECT point_from FROM passengers WHERE user_id=?", (user_id,))
            row = cursor.fetchone()
            from_city = row[0] if row else None
            if city == from_city:
                send_msg(user_id, "❌ Откуда и куда не могут совпадать. Вы уже едете из «{}». Выберите другой город:".format(from_city), cities_kb())
                return
            cursor.execute("UPDATE passengers SET point_to=?, step='get_seats' WHERE user_id=?", (city, user_id))
            conn.commit()
            send_msg(user_id, "Сколько вас поедет?\nЕсли хотите заказать машину целиком — нажмите «Легковая» или «Минивэн».", seats_kb())
            return

        if step == 'get_to_manual':
            city = normalize_city(text)
            if not city:
                send_msg(user_id, "❌ Такого города нет. Доступные города для ввода:\n{}.".format(EXTRA_CITIES_STR), keyboard=cancel_kb())
                return
            cursor.execute("SELECT point_from FROM passengers WHERE user_id=?", (user_id,))
            row = cursor.fetchone()
            from_city = row[0] if row else None
            if city == from_city:
                send_msg(user_id, "❌ Откуда и куда не могут совпадать. Вы уже едете из «{}».".format(from_city), keyboard=cancel_kb())
                return
            cursor.execute("UPDATE passengers SET point_to=?, step='get_seats' WHERE user_id=?", (city, user_id))
            conn.commit()
            send_msg(user_id, "Сколько вас поедет?\nЕсли хотите заказать машину целиком — нажмите «Легковая» или «Минивэн».", seats_kb())
            return

        if step == 'get_seats':
            if text not in SEATS:
                send_msg(user_id, "Пожалуйста, выберите из кнопок:", seats_kb())
                return
            cursor.execute("UPDATE passengers SET seats=?, step='get_day' WHERE user_id=?", (text, user_id))
            conn.commit()
            send_msg(user_id, "📅 КОГДА ВЫ ХОТИТЕ ПОЕХАТЬ?\nНажмите кнопку или напишите дату (например: 25.12.2026):", keyboard=date_kb())
            return

        if step == 'get_day':
            if not is_valid_date(text):
                send_msg(user_id, "❌ Неверная дата. Нажмите кнопку или введите существующую дату не раньше сегодняшней в формате ДД.ММ.ГГГГ:", keyboard=date_kb())
                return
            formatted_day = parse_order_date(text).strftime("%d.%m.%Y")
            cursor.execute("UPDATE passengers SET day=?, step='get_time' WHERE user_id=?", (formatted_day, user_id))
            conn.commit()
            send_msg(user_id, "🕐 ВО СКОЛЬКО?\nНапишите местное время (например: 09:00, 9.00 или 9 00):", keyboard=cancel_kb())
            return

        if step == 'get_time':
            cursor.execute("SELECT day FROM passengers WHERE user_id=?", (user_id,))
            row = cursor.fetchone()
            saved_day = row[0] if row else None
            if not is_valid_time(text, saved_day):
                now = now_local()
                send_msg(user_id, "❌ Неверное или уже прошедшее время (сейчас {:02d}:{:02d}). Введите как ЧЧ:ММ (например: 09:00):".format(now.hour, now.minute), keyboard=cancel_kb())
                return
            h, m = parse_order_time(text)
            formatted_time = "{:02d}:{:02d}".format(h, m)
            cursor.execute("UPDATE passengers SET time=?, step='get_phone' WHERE user_id=?", (formatted_time, user_id))
            conn.commit()
            send_msg(user_id, "📱 ВВЕДИТЕ НОМЕР ТЕЛЕФОНА в формате +7XXXXXXXXXX или 8XXXXXXXXXX:", keyboard=cancel_kb())
            return

        if step == 'get_phone':
            if not valid_phone(text):
                send_msg(user_id, "❌ Неверный формат. Введите номер: +7XXXXXXXXXX или 8XXXXXXXXXX", keyboard=cancel_kb())
                return
            cleaned = clean_phone(text)
            cursor.execute("UPDATE passengers SET phone=?, step='confirm_order' WHERE user_id=?", (cleaned, user_id))
            conn.commit()
            send_msg(user_id, "Ваш номер: {}\nВсё верно?".format(cleaned), confirm_kb())
            return

        if step == 'confirm_order' and text == "✅ НОМЕР ВЕРНЫЙ":
            cursor.execute("SELECT point_from, point_to, seats, day, time, phone FROM passengers WHERE user_id=?", (user_id,))
            p = cursor.fetchone()
            if p:
                p_from, p_to, p_seats, p_day, p_time, p_phone = p
                if is_order_expired(p_day, p_time):
                    cursor.execute("UPDATE passengers SET step='main_menu' WHERE user_id=?", (user_id,))
                    conn.commit()
                    send_msg(user_id, "❌ Время этой поездки уже прошло. Пожалуйста, оформите заказ заново.", main_kb())
                    return
                cursor.execute("INSERT INTO orders (passenger_id, order_type, point_from, point_to, seats, day, time, phone, status) VALUES (?,?,?,?,?,?,?,?,'active')", (user_id, 'taxi', p_from, p_to, p_seats, p_day, p_time, p_phone))
                oid = cursor.lastrowid
                conn.commit()
                cursor.execute("UPDATE passengers SET step='main_menu' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, "🎉 Заказ отправлен водителям! Ждите звонка.", main_kb())
                broadcast_order(cursor, oid)
            return

        if step == 'pkg_from':
            if text == "✍️ Другой город":
                cursor.execute("UPDATE passengers SET step='pkg_from_manual' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, "Напишите название попутного города без кнопки:\n{}.".format(EXTRA_CITIES_STR), keyboard=cancel_kb())
                return
            city = normalize_city(text)
            if not city:
                send_msg(user_id, "❌ Выберите город из кнопок или напишите один из: {}.".format(CITIES_STR), cities_kb())
                return
            cursor.execute("UPDATE passengers SET point_from=?, step='pkg_to' WHERE user_id=?", (city, user_id))
            conn.commit()
            send_msg(user_id, "Куда отправить посылку?\nВыберите из кнопок или напишите попутный город: {}.".format(EXTRA_CITIES_STR), cities_kb())
            return

        if step == 'pkg_from_manual':
            city = normalize_city(text)
            if not city:
                send_msg(user_id, "❌ Такого города нет. Доступные города для ввода:\n{}.".format(EXTRA_CITIES_STR), keyboard=cancel_kb())
                return
            cursor.execute("UPDATE passengers SET point_from=?, step='pkg_to' WHERE user_id=?", (city, user_id))
            conn.commit()
            send_msg(user_id, "Куда отправить посылку?\nВыберите из кнопок или напишите попутный город: {}.".format(EXTRA_CITIES_STR), cities_kb())
            return

        if step == 'pkg_to':
            if text == "✍️ Другой город":
                cursor.execute("UPDATE passengers SET step='pkg_to_manual' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, "Напишите название попутного города без кнопки:\n{}.".format(EXTRA_CITIES_STR), keyboard=cancel_kb())
                return
            city = normalize_city(text)
            if not city:
                send_msg(user_id, "❌ Выберите город из кнопок или напишите один из: {}.".format(CITIES_STR), cities_kb())
                return
            cursor.execute("SELECT point_from FROM passengers WHERE user_id=?", (user_id,))
            row = cursor.fetchone()
            from_city = row[0] if row else None
            if city == from_city:
                send_msg(user_id, "❌ Откуда и куда не могут совпадать. Вы уже отправляете из «{}». Выберите другой город:".format(from_city), cities_kb())
                return
            cursor.execute("UPDATE passengers SET point_to=?, step='pkg_desc' WHERE user_id=?", (city, user_id))
            conn.commit()
            send_msg(user_id, "Что везём? (Напишите кратко: документы, запчасти, гостинцы и т.д.):", keyboard=cancel_kb())
            return

        if step == 'pkg_to_manual':
            city = normalize_city(text)
            if not city:
                send_msg(user_id, "❌ Такого города нет. Доступные города для ввода:\n{}.".format(EXTRA_CITIES_STR), keyboard=cancel_kb())
                return
            cursor.execute("SELECT point_from FROM passengers WHERE user_id=?", (user_id,))
            row = cursor.fetchone()
            from_city = row[0] if row else None
            if city == from_city:
                send_msg(user_id, "❌ Откуда и куда не могут совпадать. Вы уже отправляете из «{}».".format(from_city), keyboard=cancel_kb())
                return
            cursor.execute("UPDATE passengers SET point_to=?, step='pkg_desc' WHERE user_id=?", (city, user_id))
            conn.commit()
            send_msg(user_id, "Что везём? (Напишите кратко: документы, запчасти, гостинцы и т.д.):", keyboard=cancel_kb())
            return

        if step == 'pkg_desc':
            if len(text.strip()) < 2:
                send_msg(user_id, "❌ Напишите хотя бы 2 символа, что везём:", keyboard=cancel_kb())
                return
            cursor.execute("UPDATE passengers SET seats=?, step='pkg_date' WHERE user_id=?", (text.strip(), user_id))
            conn.commit()
            send_msg(user_id, "📅 КОГДА ОТПРАВИТЬ?\nНажмите кнопку или напишите дату (например: 25.12.2026):", keyboard=date_kb())
            return

        if step == 'pkg_date':
            if not is_valid_date(text):
                send_msg(user_id, "❌ Неверная дата. Нажмите кнопку или введите существующую дату не раньше сегодняшней в формате ДД.ММ.ГГГГ:", keyboard=date_kb())
                return
            formatted_day = parse_order_date(text).strftime("%d.%m.%Y")
            cursor.execute("UPDATE passengers SET day=?, step='pkg_time' WHERE user_id=?", (formatted_day, user_id))
            conn.commit()
            send_msg(user_id, "🕐 ВО СКОЛЬКО?\nНапишите местное время (например: 09:00):", keyboard=cancel_kb())
            return

        if step == 'pkg_time':
            cursor.execute("SELECT day FROM passengers WHERE user_id=?", (user_id,))
            row = cursor.fetchone()
            saved_day = row[0] if row else None
            if not is_valid_time(text, saved_day):
                now = now_local()
                send_msg(user_id, "❌ Неверное или уже прошедшее время (сейчас {:02d}:{:02d}). Введите как ЧЧ:ММ (например: 09:00):".format(now.hour, now.minute), keyboard=cancel_kb())
                return
            h, m = parse_order_time(text)
            formatted_time = "{:02d}:{:02d}".format(h, m)
            cursor.execute("UPDATE passengers SET time=?, step='pkg_phone' WHERE user_id=?", (formatted_time, user_id))
            conn.commit()
            send_msg(user_id, "📱 ВВЕДИТЕ НОМЕР ТЕЛЕФОНА для связи в формате +7XXXXXXXXXX или 8XXXXXXXXXX:", keyboard=cancel_kb())
            return

        if step == 'pkg_phone':
            if not valid_phone(text):
                send_msg(user_id, "❌ Неверный формат. Введите номер: +7XXXXXXXXXX или 8XXXXXXXXXX", keyboard=cancel_kb())
                return
            cleaned = clean_phone(text)
            cursor.execute("UPDATE passengers SET phone=?, step='pkg_confirm' WHERE user_id=?", (cleaned, user_id))
            conn.commit()
            send_msg(user_id, "Ваш номер: {}\nВсё верно?".format(cleaned), confirm_kb())
            return

        if step == 'pkg_confirm' and text == "✅ НОМЕР ВЕРНЫЙ":
            cursor.execute("SELECT point_from, point_to, seats, day, time, phone FROM passengers WHERE user_id=?", (user_id,))
            p = cursor.fetchone()
            if p:
                p_from, p_to, p_desc, p_day, p_time, p_phone = p
                if is_order_expired(p_day, p_time):
                    cursor.execute("UPDATE passengers SET step='main_menu' WHERE user_id=?", (user_id,))
                    conn.commit()
                    send_msg(user_id, "❌ Время отправки этой посылки уже прошло. Пожалуйста, оформите заявку заново.", main_kb())
                    return
                cursor.execute("INSERT INTO orders (passenger_id, order_type, point_from, point_to, seats, day, time, phone, status) VALUES (?,?,?,?,?,?,?,?,'active')", (user_id, 'package', p_from, p_to, p_desc, p_day, p_time, p_phone))
                oid = cursor.lastrowid
                conn.commit()
                cursor.execute("UPDATE passengers SET step='main_menu' WHERE user_id=?", (user_id,))
                conn.commit()
                send_msg(user_id, "🎉 Заявка на посылку отправлена водителям!", main_kb())
                broadcast_order(cursor, oid)
            return

        if step == 'complaint':
            send_msg(ADMIN_ID, "📩 ЖАЛОБА от {}:\n\n{}".format(user_id, text))
            send_msg(user_id, "✅ Спасибо! Жалоба отправлена администратору.", main_kb())
            cursor.execute("UPDATE passengers SET step='main_menu' WHERE user_id=?", (user_id,))
            conn.commit()
            return

        send_msg(user_id, "Выберите действие:", main_kb())
    except Exception as e:
        print("Ошибка в handle_message для {}: {}".format(user_id, e), flush=True)
        traceback.print_exc()
    finally:
        conn.close()


if __name__ == "__main__":
    print("Бот запущен...", flush=True)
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
                    handle_message(u_id, txt, p_load)
        except requests.exceptions.ReadTimeout:
            continue
        except requests.exceptions.ConnectionError as e:
            print("Потеряно соединение с ВК: {}. Переподключение через 5 секунд...".format(e), flush=True)
            time.sleep(5)
        except Exception as e:
            print("Критическая ошибка LongPoll: {}. Переподключение через 5 секунд...".format(e), flush=True)
            time.sleep(5)
