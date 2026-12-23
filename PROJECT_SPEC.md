# Reels & Stories Auto-Editor Telegram Bot — Loyiha Spetsifikatsiyasi

## 1. Maqsad va mahsulot ko'rinishi
Ommaviy foydalanuvchilar uchun **Telegram bot** yaratish. Foydalanuvchi video yuboradi, uslubni tanlaydi (Reels yoki Stories), bot esa videoni tabiiy usulda montaj qiladi: ortiqcha/sun'iy kesishlarsiz, tabiiy pauzalarni saqlagan holda, avtomatik subtitr qo'shib, tayyor videoni qaytaradi.

Bot **24/7** ishlaydigan lokal kompyuterda (`8 GB RAM`, `7-avlod CPU`, `512 GB SSD`, doimiy internet) ishlashga mo'ljallanadi.

## 2. Texnik stek (Tavsiya etilgan)
- **Til:** Python 3.11+
- **Telegram Bot:** `aiogram` (v3)
- **Video/Audio ishlov:** `FFmpeg` (subproses / `ffmpeg-python`), `faster-whisper` (lokal transkripsiya), ovoz faolligini aniqlash (`webrtcvad` yoki `silero-vad` / energiya tahlili)
- **Navbat va holat bazasi:** `SQLite` (`aiosqlite` yoki standart `sqlite3` + alohida `worker` jarayoni)
- **Konfiguratsiya:** `.env` va `styles.py`

## 3. Resurs cheklovlari va himoya qoidalari (8 GB RAM + 7-avlod CPU)
1. **Davomiylik limiti:** Maksimal video uzunligi **60 yoki 120 soniya** (konfiguratsiyada sozlanadigan `MAX_DURATION_SEC`). Undan uzun videolarni darhol rad etish va resurs sarflamaslik.
2. **Fayl hajmi limiti:** Masalan, maksimal `100–200 MB` (konfiguratsiyada sozlanadi).
3. **Bitta ketma-ket Worker:** Parallel ravishda bir nechta og'ir montaj jarayonini yurgizmaslik. Barcha vazifalar **SQLite navbatiga** (`pending`, `processing`, `done`, `failed`) tushadi va bitta `worker` ketma-ket bajaradi.
4. **Montaj limiti:** @khissab uchun montajlar soni cheksiz. Kanalga obuna bo'lgan har bir foydalanuvchiga kuniga 2 ta bepul video, kun davomida istalgan soatda (`FREE_VIDEOS_PER_DAY`, standart 2; 00:00 da yangilanadi, `FREE_DAY_UTC_OFFSET`, standart UTC+5); ishlatilmasa yig'ilmaydi. Undan ko'pi Telegram Stars bilan sotib olinadigan video paketlardan (`/buy`). Bekor qilingan va xato bilan tugagan vazifalar hisoblanmaydi.
5. **Navbat uzunligi cheklovi:** Navbatda, masalan, 25–30 ta vazifa bo'lsa, foydalanuvchiga vaqtincha kutish haqida xabar berish.
6. **Timeout va tozalash:** Har bir vazifaga vaqt chegarasi (`JOB_TIMEOUT_SEC`). Har bir vazifa uchun `tmp/job_<id>/` papka ochiladi va ish tugashi bilan (`finally` blokida) o'chiriladi. Bot ishga tushganda eski `tmp/` qoldiqlari tozalanadi.

## 4. Tabiiy montaj va subtitr qoidalari
- **Ortichqa kesish qilmaslik ("tabiiy chiqsin"):** Har bir sukutni tag-tubi bilan kesib, robotdek gapirtirib qo'ymaslik. Qisqa tabiiy pauzalarni (masalan, `0.25–0.45s` atrofida) saqlab qolish, faqat cho'zilib ketgan bo'sh vaqtlarni qisqartirish/kesish.
- **Whisper modeli:** `8 GB RAM` va `7-avlod CPU` uchun avval `base` yoki `small` model bilan ishlash (`compute_type="int8"`), tezlik va xotira muvozanatini ushlash.
- **Subtitrlar:** Nutq vaqt belgilariga mos aniq, o'qilishi oson subtitr qatlamini qo'shish (shrift o'lchami, kontrast, 9:16 vertikal kadrga mos joylashuv).

## 5. Tayyor uslublar (Presets / Styles)
Kodda kamida 3 ta aniq uslub profili bo'lsin:
- `reels_dynamic`: Qisqa ritm, tezroq o'qiladigan/ko'zga tashlanadigan subtitr, 9:16 format.
- `reels_clean`: Minimal, ortiqcha bezaklarsiz, ravon va toza ko'rinish.
- `stories_natural`: Suhbat/hikoya uslubiga mos, yumshoq pauzalar va ixcham subtitr.

## 6. Bepul / Limitli API kalitlarni navbatlash (Key Rotator)
Matnni tozalash, sarlavha/hook yozish yoki subtitrni tartiblash kabi LLM/API chaqiruvlarida:
- Bir nechta API kalitlar ro'yxati (`API_KEYS`) saqlanadi.
- Birinchi kalit `429` (rate limit), quota tugashi yoki xato qaytarsa, u vaqtincha `cooldown` ga o'tadi va so'rov avtomatik keyingi kalitga yuboriladi.
- Agar barcha tashqi API kalitlar limitga tushsa, jarayon qulamasdan lokal zaxira (`fallback`) rejimiga o'tadi.
- Og'ir video/audio montaj lokal (`FFmpeg` + `faster-whisper`) da bajariladi, API faqat yengil matn vazifalarida ishlatiladi.

## 7. 24/7 ishlash tayyorligi
- Loyiha tuzilmasi modulli bo'lsin (`bot.py`, `worker.py`, `db.py`, `key_manager.py`, `styles.py`, `editor.py`, `config.py`).
- Loglar (`logs/bot.log`) yozib borilsin (navbat holati, qaysi API kalit ishlagani, xatolar).
- Windows / Linux / macOS da servis/avto-qayta-ishga-tushirish bilan 24/7 ishlashga mos bo'lsin.