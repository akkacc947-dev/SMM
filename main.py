import os
import sqlite3
import logging
import asyncio
from datetime import datetime, timedelta
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, Router, F
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import Command
from aiogram.enums import ParseMode
# from aiogram.utils.markdown import quote_html

from google import genai

# ==========================================
# ⚙️ SOZLAMALAR
# ==========================================
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_IDS = [int(x.strip()) for x in os.getenv("ADMIN_ID", "0").split(",") if x.strip()]
API_KEYS = [key.strip() for key in os.getenv("GEMINI_API_KEYS", "").split(",") if key.strip()]

logging.basicConfig(level=logging.INFO)
logging.info(f"Tizimga jami {len(API_KEYS)} ta Gemini API kalit muvaffaqiyatli yuklandi.")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()

CARD_NUMBER = "5614 6814 2661 0816"
PREMIUM_PRICE = "27 000"

DB_NAME = "smm_bot.db"

# ==========================================
# 🗄 MA'LUMOTLAR BAZASI TIZIMI
# ==========================================
def init_db():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    # Foydalanuvchilar jadvali
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            is_premium INTEGER DEFAULT 0,
            premium_until TEXT,
            daily_requests INTEGER DEFAULT 0,
            last_request_date TEXT
        )
    ''')
    # Majburiy kanallar jadvali
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT,
            url TEXT
        )
    ''')
    conn.commit()
    conn.close()

def get_or_create_user(user_id):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("SELECT is_premium, premium_until, daily_requests, last_request_date FROM users WHERE user_id = ?", (user_id,))
    user = cursor.fetchone()
    today = datetime.now().strftime("%Y-%m-%d")
    
    if not user:
        cursor.execute("INSERT INTO users (user_id, last_request_date) VALUES (?, ?)", (user_id, today))
        conn.commit()
        user = (0, None, 0, today)
        
    conn.close()
    return user

def check_and_update_limit(user_id):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("SELECT is_premium, premium_until, daily_requests, last_request_date FROM users WHERE user_id = ?", (user_id,))
    is_premium, premium_until, daily_requests, last_request_date = cursor.fetchone()
    today = datetime.now().strftime("%Y-%m-%d")
    
    # Premium tekshiruvi
    if is_premium == 1 and premium_until:
        if datetime.strptime(premium_until, "%Y-%m-%d") < datetime.now():
            cursor.execute("UPDATE users SET is_premium = 0, premium_until = NULL WHERE user_id = ?", (user_id,))
            conn.commit()
            is_premium = 0
        else:
            conn.close()
            return True, "premium"

    # Bepul limit tekshiruvi
    if last_request_date != today:
        cursor.execute("UPDATE users SET daily_requests = 3, last_request_date = ? WHERE user_id = ?", (today, user_id))
        conn.commit()
        conn.close()
        return True, "free"
    else:
        if daily_requests >= 3:
            conn.close()
            return False, "free"
        else:
            cursor.execute("UPDATE users SET daily_requests = daily_requests + 1 WHERE user_id = ?", (user_id,))
            conn.commit()
            conn.close()
            return True, "free"

def set_premium_status(user_id, days=30):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    until_date = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")
    cursor.execute("UPDATE users SET is_premium = 1, premium_until = ? WHERE user_id = ?", (until_date, user_id))
    conn.commit()
    conn.close()
    return until_date

# --- Kanallar bilan ishlash (Admin uchun) ---
def get_all_channels():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("SELECT id, username, url FROM channels")
    channels = cursor.fetchall()
    conn.close()
    return channels

def add_required_channel(username, url):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO channels (username, url) VALUES (?, ?)", (username, url))
    conn.commit()
    conn.close()

def remove_required_channel(channel_id):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM channels WHERE id = ?", (channel_id,))
    conn.commit()
    conn.close()

# ==========================================
# 📢 MAJBURIY OBUNA LOGIKASI
# ==========================================
async def check_subscription(bot: Bot, user_id: int) -> bool:
    if user_id in ADMIN_IDS:
        return True
        
    channels = get_all_channels()
    if not channels:
        return True # Kanal yo'q bo'lsa erkin kiriladi
        
    for ch_id, ch_username, ch_url in channels:
        try:
            member = await bot.get_chat_member(chat_id=ch_username, user_id=user_id)
            if member.status in ['left', 'kicked']:
                return False
        except Exception as e:
            logging.error(f"{ch_username} kanalini tekshirib bo'lmadi: {e}")
    return True

async def send_subscription_warning(message_or_call):
    channels = get_all_channels()
    keyboard = []
    
    for ch_id, ch_username, ch_url in channels:
        keyboard.append([InlineKeyboardButton(text=f"📢 {ch_username}", url=ch_url)])
        
    keyboard.append([InlineKeyboardButton(text="✅ Obunani tasdiqlash", callback_data="check_done")])
    markup = InlineKeyboardMarkup(inline_keyboard=keyboard)
    
    text = "🛑 **Botdan foydalanish uchun quyidagi kanallarga obuna bo'lishingiz shart!**\n\nIltimos, obuna bo'lib **Tasdiqlash** tugmasini bosing."
    
    if isinstance(message_or_call, Message):
        await message_or_call.answer(text, reply_markup=markup, parse_mode="Markdown")
    elif isinstance(message_or_call, CallbackQuery):
        await message_or_call.message.answer(text, reply_markup=markup, parse_mode="Markdown")

@router.callback_query(F.data == "check_done")
async def verify_sub_callback(callback: CallbackQuery):
    is_subscribed = await check_subscription(bot, callback.from_user.id)
    if is_subscribed:
        await callback.message.delete()
        await callback.message.answer("✅ **Obuna tasdiqlandi!** Botdan foydalanishingiz mumkin.", parse_mode="Markdown")
    else:
        await callback.answer("❌ Hali barcha kanallarga obuna bo'lmadingiz!", show_alert=True)

# ==========================================
# 🧠 AI VA FSM HOLATLARI
# ==========================================
class SMMBotStates(StatesGroup):
    waiting_for_post = State()
    waiting_for_ideas = State()
    waiting_for_rewrite = State()
    waiting_for_receipt = State()

class AdminStates(StatesGroup):
    waiting_for_channel_username = State()
    waiting_for_channel_url = State()

def get_main_menu(user_id):
    is_premium, _, _, _ = get_or_create_user(user_id)
    buttons = [
        [KeyboardButton(text="📝 Post Yaratish"), KeyboardButton(text="💡 Gʻoyalar Generator")],
        [KeyboardButton(text="✍️ Matnni Re-write qilish")]
    ]
    if is_premium == 1:
        buttons.append([KeyboardButton(text="💎 Premium: FAOL ✅")])
    else:
        buttons.append([KeyboardButton(text="💎 Premium sotib olish")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)

async def generate_ai_content(prompt: str) -> str:
    if not API_KEYS:
        return "⚠️ Tizim xatoligi: API kalitlar sozlanmagan."
    for index, api_key in enumerate(API_KEYS):
        try:
            temp_client = genai.Client(api_key=api_key)
            response = await temp_client.aio.models.generate_content(
                model='gemini-2.5-flash',
                contents=prompt
            )
            return response.text
        except Exception as e:
            logging.warning(f"API #{index + 1} xatosi: {e}. 2 soniya kutib keyingisiga o'tilmoqda...")
            await asyncio.sleep(2)
            continue
    return "⚠️ AI yo'laklari band. 1 daqiqadan so'ng urinib ko'ring."

# ==========================================
# 👮‍♂️ ADMIN PANEL (Kanallarni boshqarish)
# ==========================================
@router.message(Command("admin"))
async def admin_panel(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        return
        
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📊 Statistika", callback_data="admin_stats")],
        [InlineKeyboardButton(text="➕ Kanal qo'shish", callback_data="admin_add_ch")],
        [InlineKeyboardButton(text="📋 Kanallar ro'yxati / O'chirish", callback_data="admin_list_ch")]
    ])
    await message.answer("👑 **Admin Panelga xush kelibsiz!**\n\nMajburiy kanallarni boshqarish:", reply_markup=kb, parse_mode="Markdown")
    
def get_users_count():
    try:
        # DB_NAME o'zgaruvchisidan (ya'ni smm_bot.db dan) foydalanamiz
        conn = sqlite3.connect(DB_NAME) 
        cursor = conn.cursor()
        
        cursor.execute("SELECT COUNT(user_id) FROM users") 
        count = cursor.fetchone()[0]
        
        conn.close()
        return count
    except Exception as e:
        logging.error(f"Statistikani olishda xatolik: {e}")
        return 0

@router.callback_query(F.data == "admin_stats")
async def admin_statistics(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS: return
    
    # Baza bilan ishlaydigan funksiyangizni chaqiramiz (Buni pastroqda tushuntiraman)
    users_count = get_users_count()
    
    text = f"📊 **Bot statistikasi:**\n\n👥 Jami botdan foydalanuvchilar: **{users_count} ta**"
    
    await callback.message.answer(text, parse_mode="Markdown")
    await callback.answer()

@router.callback_query(F.data == "admin_add_ch")
async def ask_channel_username(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS: return
    await callback.message.answer("📝 Kanalning username'ini yozing (Masalan: `@smm_kanal`):")
    await state.set_state(AdminStates.waiting_for_channel_username)
    await callback.answer()

@router.message(AdminStates.waiting_for_channel_username)
async def ask_channel_url(message: Message, state: FSMContext):
    await state.update_data(username=message.text)
    await message.answer("🔗 Endi ushbu kanalning taklif havolasini (linkini) yuboring (Masalan: `https://t.me/smm_kanal`):")
    await state.set_state(AdminStates.waiting_for_channel_url)

@router.message(AdminStates.waiting_for_channel_username)
async def ask_channel_url(message: Message, state: FSMContext):
    # Kanal username'ini tekshiramiz
    username = message.text.strip()
    if not username.startswith("@"):
        await message.answer("⚠️ Iltimos, username'ni `@` belgisi bilan yozing (Masalan: `@smm_kanal`):")
        return
        
    await state.update_data(username=username)
    await message.answer("🔗 Endi ushbu kanalning taklif havolasini (linkini) yuboring:")
    await state.set_state(AdminStates.waiting_for_channel_url)

@router.message(AdminStates.waiting_for_channel_url)
async def save_new_channel(message: Message, state: FSMContext):
    data = await state.get_data()
    username = data['username']
    url = message.text
    
    # Bazaga original username'ni saqlaymiz (tekshirish uchun kerak)
    add_required_channel(username, url)
    
    # Foydalanuvchiga ko'rsatish uchun esa "_" ni "\_" ga aylantiramiz
    safe_username = username.replace("_", "\\_")
    
    await message.answer(
        f"✅ Kanal muvaffaqiyatli qo'shildi: {safe_username}\n\n"
        f"❗️ *Eslatma: Bot o'sha kanalda albatta admin bo'lishi kerak!*", 
        parse_mode="Markdown"
    )
    await state.clear()

@router.callback_query(F.data == "admin_list_ch")
async def list_channels(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS: return
    channels = get_all_channels()
    
    if not channels:
        await callback.message.answer("🤷‍♂️ Hozircha majburiy kanallar yo'q.")
        return
        
    kb = []
    for ch_id, ch_username, ch_url in channels:
        # Ro'yxatda ham "_" ni "\_" ga aylantiramiz
        safe_username = ch_username.replace("_", "\\_")
        kb.append([InlineKeyboardButton(text=f"🗑 O'chirish: {safe_username}", callback_data=f"del_ch_{ch_id}")])
        
    markup = InlineKeyboardMarkup(inline_keyboard=kb)
    await callback.message.answer("📋 **Kanallar ro'yxati:**\n\nO'chirish uchun tugmani bosing:", reply_markup=markup, parse_mode="Markdown")
    await callback.answer()


@router.callback_query(F.data.startswith("del_ch_"))
async def delete_channel(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS: return
    ch_id = int(callback.data.split("_")[2])
    remove_required_channel(ch_id)
    await callback.message.delete()
    await callback.message.answer("🗑 Kanal o'chirildi.")
    await callback.answer()

# ==========================================
# 🤖 BOT ASOSIY HANDLERLARI
# ==========================================
@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    
    # 1. Majburiy obunani tekshirish
    if not await check_subscription(bot, message.from_user.id):
        await send_subscription_warning(message)
        return
        
    get_or_create_user(message.from_user.id)
    welcome = (
        f"Salom, {message.from_user.first_name}! 👋\n\n"
        "SMM MasterAI botiga xush kelibsiz.\n"
        "✨ **Tariflar:**\n"
        "• Bepul: Kuniga faqat 5 ta so'rov imkoniyati.\n"
        f"• Premium: Mutloq cheksiz so'rovlar (Narxi: {PREMIUM_PRICE} so'm / 30 kun)."
    )
    await message.answer(welcome, reply_markup=get_main_menu(message.from_user.id), parse_mode="Markdown")

# --- PREMIUM SOTIB OLISH ---
@router.message(F.text == "💎 Premium sotib olish")
async def premium_info(message: Message, state: FSMContext):
    if not await check_subscription(bot, message.from_user.id):
        await send_subscription_warning(message)
        return

    info_text = (
        f"💎 **Premium Tarif imkoniyatlari:**\n"
        f"1. Kunlik limitlar butunlay olib tashlanadi.\n"
        f"2. Bot ancha tezroq javob qaytaradi.\n\n"
        f"💳 **To'lov qilish tartibi:**\n"
        f"Ushbu kartaga to'lovni amalga oshiring:\n"
        f"`{CARD_NUMBER}`\n"
        f"Narxi: **{PREMIUM_PRICE} so'm**\n\n"
        f"To'lovni amalga oshirgach, **chek (screenshot) rasmini** shu yerga yuboring."
    )
    await message.answer(info_text, parse_mode="Markdown")
    await state.set_state(SMMBotStates.waiting_for_receipt)

@router.message(SMMBotStates.waiting_for_receipt, F.photo)
async def handle_receipt(message: Message, state: FSMContext):
    photo_id = message.photo[-1].file_id
    user_id = message.from_user.id
    username = f"@{message.from_user.username}" if message.from_user.username else "Mavjud emas"
    
    admin_kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Tasdiqlash ✅", callback_data=f"approve_{user_id}"),
            InlineKeyboardButton(text="Rad etish ❌", callback_data=f"reject_{user_id}")
        ]
    ])
    
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_photo(
                chat_id=admin_id,
                photo=photo_id,
                caption=f"🔔 **Yangi Premium So'rov!**\n\n👤 {message.from_user.full_name}\n🆔 `{user_id}`\n🌐 {username}",
                reply_markup=admin_kb, parse_mode="Markdown"
            )
        except Exception:
            pass
            
    await message.answer("✅ Chek qabul qilindi. Admin tasdiqlashi kutilmoqda!", reply_markup=get_main_menu(user_id))
    await state.clear()

@router.callback_query(F.data.startswith("approve_"))
async def admin_approve(callback: CallbackQuery):
    user_id = int(callback.data.split("_")[1])
    until_date = set_premium_status(user_id)
    try:
        await bot.send_message(user_id, f"🎉 **Tabriklaymiz!** Premium {until_date} gacha faollashdi!", reply_markup=get_main_menu(user_id))
    except Exception: pass
    await callback.message.edit_caption(caption=callback.message.caption + "\n\n🟢 **Tasdiqlandi!**")

@router.callback_query(F.data.startswith("reject_"))
async def admin_reject(callback: CallbackQuery):
    user_id = int(callback.data.split("_")[1])
    try:
        await bot.send_message(user_id, "❌ **To'lov rad etildi.** Chek xato yoki mablag' tushmagan.", reply_markup=get_main_menu(user_id))
    except Exception: pass
    await callback.message.edit_caption(caption=callback.message.caption + "\n\n🔴 **Rad etildi!**")

# --- AI XIZMATLARI (Post, Idea, Rewrite) ---
async def process_service(message: Message, state: FSMContext, service_name: str, state_type: State, prompt_text: str):
    if not await check_subscription(bot, message.from_user.id):
        await send_subscription_warning(message)
        return

    allowed, status = check_and_update_limit(message.from_user.id)
    if not allowed:
        await message.answer("⚠️ Kunlik limitingiz tugadi. Cheksiz foydalanish uchun 💎 Premium sotib oling.")
        return
        
    await message.answer(prompt_text)
    await state.set_state(state_type)

@router.message(F.text == "📝 Post Yaratish")
async def req_post(message: Message, state: FSMContext):
    await process_service(message, state, "Post", SMMBotStates.waiting_for_post, "📝 Post mavzusi yoki mahsulot haqida yozing:")

@router.message(F.text == "💡 Gʻoyalar Generator")
async def req_ideas(message: Message, state: FSMContext):
    await process_service(message, state, "Ideas", SMMBotStates.waiting_for_ideas, "💡 Qaysi soha uchun 5 ta kreativ g'oya kerak?")

@router.message(F.text == "✍️ Matnni Re-write qilish")
async def req_rewrite(message: Message, state: FSMContext):
    await process_service(message, state, "Rewrite", SMMBotStates.waiting_for_rewrite, "✍️ Chiroyli holatga keltirish kerak bo'lgan matnni yuboring:")

async def handle_ai_generation(message: Message, state: FSMContext, prompt_template: str):
    if not message.text:
        await message.answer("Iltimos, faqat matn yuboring.")
        return
        
    status_message = await message.answer("🔄 AI javob tayyorlamoqda...")
    
    # AI ga qisqa va aniq javob berishini buyuramiz
    prompt = prompt_template.format(user_input=message.text) + "\n\nIltimos, javobingni qisqa va lo'nda qilib, 2000 belgidan oshirmasdan yoz."
    
    ai_response = await generate_ai_content(prompt)
    await status_message.delete()
    
    # Agar javob juda uzun bo'lsa, uni bo'laklarga bo'lib yuboramiz
    if len(ai_response) > 4000:
        for i in range(0, len(ai_response), 4000):
            await message.answer(ai_response[i:i+4000], parse_mode=None) # Markdownsiz yuborish xavfsizroq
    else:
        try:
            await message.answer(ai_response, reply_markup=get_main_menu(message.from_user.id), parse_mode=ParseMode.MARKDOWN)
        except:
            # Agar Markdown xato bersa, oddiy matn sifatida yuboramiz
            await message.answer(ai_response, reply_markup=get_main_menu(message.from_user.id))
        
    await state.clear()
@router.message(SMMBotStates.waiting_for_post)
async def gen_post(message: Message, state: FSMContext):
    await handle_ai_generation(message, state, "SMM mutaxassisi sifatida ijtimoiy tarmoqlar uchun ajoyib post yozib ber. Emojilar va 5 ta hashtag bo'lsin. Mavzu: {user_input}")

@router.message(SMMBotStates.waiting_for_ideas)
async def gen_ideas(message: Message, state: FSMContext):
    await handle_ai_generation(message, state, "Berilgan soha uchun ijtimoiy tarmoqlarga mo'ljallangan 5 ta kreativ post g'oyasini yozib ber: {user_input}")

@router.message(SMMBotStates.waiting_for_rewrite)
async def gen_rewrite(message: Message, state: FSMContext):
    await handle_ai_generation(message, state, "Ushbu xom matnni ma'nosini saqlab, jozibador va professional SMM ko'rinishiga keltirib ber: {user_input}")

# ==========================================
# 🚀 ISHGA TUSHIRISH
# ==========================================
async def main():
    init_db()
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logging.info("Bot to'xtatildi!")