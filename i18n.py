"""User-facing texts in four interface languages: Uzbek, Russian, Kazakh, English.

Every string lives in `_T` as a tuple ordered like `LANGS`. Use `t(lang, key, **fmt)`.
"""

from __future__ import annotations

from styles import CAPTION_STYLES, EditOptions

LANGS: tuple[str, ...] = ("uz", "ru", "kk", "en")
DEFAULT_LANG = "uz"

LANG_NAMES: dict[str, str] = {
    "uz": "🇺🇿 O'zbekcha",
    "ru": "🇷🇺 Русский",
    "kk": "🇰🇿 Қазақша",
    "en": "🇬🇧 English",
}

#            uz, ru, kk, en
_T: dict[str, tuple[str, str, str, str]] = {
    # --- language -----------------------------------------------------------
    "lang.saved": (
        "✅ Bot tili: O'zbekcha",
        "✅ Язык бота: русский",
        "✅ Бот тілі: қазақша",
        "✅ Bot language: English",
    ),
    # --- required channel subscription --------------------------------------
    "sub.need": (
        "📢 Botdan foydalanish uchun avval {channel} kanaliga obuna bo'ling.\n\n"
        "Obuna bo'lgach, «✅ Tekshirish» tugmasini bosing.",
        "📢 Чтобы пользоваться ботом, сначала подпишитесь на канал {channel}.\n\n"
        "После подписки нажмите «✅ Проверить».",
        "📢 Ботты пайдалану үшін алдымен {channel} арнасына жазылыңыз.\n\n"
        "Жазылған соң «✅ Тексеру» батырмасын басыңыз.",
        "📢 To use the bot, first subscribe to the {channel} channel.\n\n"
        "Then tap “✅ Check”.",
    ),
    "sub.btn_join": ("📢 Kanalga o'tish", "📢 Перейти в канал", "📢 Арнаға өту", "📢 Open the channel"),
    "sub.btn_check": ("✅ Tekshirish", "✅ Проверить", "✅ Тексеру", "✅ Check"),
    "sub.not_yet": (
        "Siz hali kanalga obuna bo'lmagansiz.",
        "Вы ещё не подписались на канал.",
        "Сіз әлі арнаға жазылмадыңыз.",
        "You haven't subscribed to the channel yet.",
    ),
    "sub.ok": (
        "✅ Rahmat! Obuna tasdiqlandi. Endi video yuborishingiz mumkin.",
        "✅ Спасибо! Подписка подтверждена. Теперь можно отправлять видео.",
        "✅ Рахмет! Жазылым расталды. Енді бейне жібере аласыз.",
        "✅ Thanks! Subscription confirmed. You can send a video now.",
    ),
    # --- /start -------------------------------------------------------------
    "start": (
        "👋 <b>Reels va Stories uchun avto-montaj</b>\n\n"
        "Video yuboring — men uni o'zim montaj qilaman:\n"
        "✂️ ortiqcha pauza va «eee-mmm»larni kesaman\n"
        "💬 chiroyli subtitr qo'shaman\n"
        "📐 Reels / Stories formatiga keltiraman\n\n"
        "<b>Qanday ishlatiladi?</b>\n"
        "1️⃣ Video yuboring\n"
        "2️⃣ Uslubni tanlang\n"
        "3️⃣ «▶️ Boshlash»ni bosing\n\n"
        "{ai_line}\n\n"
        "📏 Video davomiyligi: {max_dur} gacha · soatiga {hourly} ta video.\n\n"
        "/settings — standart sozlamalar\n"
        "/language — bot tili\n"
        "/cancel — navbatdagi videoni bekor qilish",
        "👋 <b>Автомонтаж для Reels и Stories</b>\n\n"
        "Отправьте видео — я смонтирую его сам:\n"
        "✂️ вырежу лишние паузы и «эээ-ммм»\n"
        "💬 добавлю красивые субтитры\n"
        "📐 приведу к формату Reels / Stories\n\n"
        "<b>Как пользоваться?</b>\n"
        "1️⃣ Отправьте видео\n"
        "2️⃣ Выберите стиль\n"
        "3️⃣ Нажмите «▶️ Начать»\n\n"
        "{ai_line}\n\n"
        "📏 Длительность видео: до {max_dur} · {hourly} видео в час.\n\n"
        "/settings — настройки по умолчанию\n"
        "/language — язык бота\n"
        "/cancel — отменить видео в очереди",
        "👋 <b>Reels және Stories үшін автомонтаж</b>\n\n"
        "Бейне жіберіңіз — мен оны өзім монтаждаймын:\n"
        "✂️ артық үзілістер мен «эээ-ммм» дыбыстарын қиып тастаймын\n"
        "💬 әдемі субтитр қосамын\n"
        "📐 Reels / Stories форматына келтіремін\n\n"
        "<b>Қалай қолдану керек?</b>\n"
        "1️⃣ Бейне жіберіңіз\n"
        "2️⃣ Стильді таңдаңыз\n"
        "3️⃣ «▶️ Бастау» батырмасын басыңыз\n\n"
        "{ai_line}\n\n"
        "📏 Бейне ұзақтығы: {max_dur} дейін · сағатына {hourly} бейне.\n\n"
        "/settings — әдепкі баптаулар\n"
        "/language — бот тілі\n"
        "/cancel — кезектегі бейнені болдырмау",
        "👋 <b>Auto-editing for Reels &amp; Stories</b>\n\n"
        "Send me a video and I'll edit it for you:\n"
        "✂️ cut long pauses and “umm-uhh”\n"
        "💬 add stylish subtitles\n"
        "📐 fit it to the Reels / Stories format\n\n"
        "<b>How to use</b>\n"
        "1️⃣ Send a video\n"
        "2️⃣ Pick a style\n"
        "3️⃣ Tap “▶️ Start”\n\n"
        "{ai_line}\n\n"
        "📏 Video length: up to {max_dur} · {hourly} videos per hour.\n\n"
        "/settings — default settings\n"
        "/language — bot language\n"
        "/cancel — cancel a queued video",
    ),
    "ai.on": (
        "🧠 AI yoqilgan: nutq aniq taniladi, takror gaplar ma'nosiga qarab kesiladi.",
        "🧠 AI включён: точное распознавание речи, повторы вырезаются по смыслу.",
        "🧠 AI қосулы: сөз дәл танылады, қайталанған сөйлемдер мағынасына қарай қиылады.",
        "🧠 AI is on: accurate speech recognition, retakes are cut by meaning.",
    ),
    "ai.off": (
        "🧠 Lokal rejim (AI kalit sozlanmagan).",
        "🧠 Локальный режим (AI-ключ не настроен).",
        "🧠 Жергілікті режим (AI кілті бапталмаған).",
        "🧠 Local mode (no AI key configured).",
    ),
    # --- settings panel -----------------------------------------------------
    "panel.video": (
        "🎬 <b>Video qabul qilindi</b>{dur}\nUslubni tanlang va <b>▶️ Boshlash</b>ni bosing.",
        "🎬 <b>Видео получено</b>{dur}\nВыберите стиль и нажмите <b>▶️ Начать</b>.",
        "🎬 <b>Бейне қабылданды</b>{dur}\nСтильді таңдап, <b>▶️ Бастау</b> батырмасын басыңыз.",
        "🎬 <b>Video received</b>{dur}\nPick a style and tap <b>▶️ Start</b>.",
    ),
    "panel.settings": (
        "⚙️ <b>Standart sozlamalar</b>\nKeyingi videolaringiz shu sozlamalar bilan montaj qilinadi.",
        "⚙️ <b>Настройки по умолчанию</b>\nСледующие видео будут смонтированы с этими настройками.",
        "⚙️ <b>Әдепкі баптаулар</b>\nКелесі бейнелеріңіз осы баптаулармен монтаждалады.",
        "⚙️ <b>Default settings</b>\nYour next videos will be edited with these settings.",
    ),
    "panel.styles": ("<b>Uslublar:</b>", "<b>Стили:</b>", "<b>Стильдер:</b>", "<b>Styles:</b>"),
    "panel.current": (
        "<b>Hozirgi sozlamalar:</b>",
        "<b>Текущие настройки:</b>",
        "<b>Қазіргі баптаулар:</b>",
        "<b>Current settings:</b>",
    ),
    "more.head": (
        "⚙️ <b>Batafsil sozlash</b>\nO'zgartirmoqchi bo'lgan narsani tanlang:",
        "⚙️ <b>Подробная настройка</b>\nВыберите, что хотите изменить:",
        "⚙️ <b>Толық баптау</b>\nӨзгерткіңіз келетінін таңдаңыз:",
        "⚙️ <b>Detailed settings</b>\nChoose what you want to change:",
    ),
    "custom": ("Shaxsiy", "Своё", "Жеке", "Custom"),
    "none": ("yo'q", "нет", "жоқ", "none"),
    # field labels
    "f.captions": ("💬 Subtitr", "💬 Субтитры", "💬 Субтитр", "💬 Subtitles"),
    "f.highlight": ("🎨 So'z rangi", "🎨 Цвет слова", "🎨 Сөз түсі", "🎨 Word color"),
    "f.position": ("📍 Subtitr joyi", "📍 Место субтитров", "📍 Субтитр орны", "📍 Subtitle position"),
    "f.cut": ("✂️ Pauzalar", "✂️ Паузы", "✂️ Үзілістер", "✂️ Pauses"),
    "f.aspect": ("📐 Format", "📐 Формат", "📐 Формат", "📐 Format"),
    "f.language": ("🗣 Videodagi til", "🗣 Язык в видео", "🗣 Бейнедегі тіл", "🗣 Spoken language"),
    "f.extras": ("➕ Qo'shimcha", "➕ Дополнительно", "➕ Қосымша", "➕ Extras"),
    "f.ui_lang": ("🌍 Bot tili", "🌍 Язык бота", "🌍 Бот тілі", "🌍 Bot language"),
    # field hints
    "h.captions": (
        "Videoda matn qanday ko'rinsin?",
        "Как будет выглядеть текст на видео?",
        "Бейнедегі мәтін қалай көрінсін?",
        "How should the text look on the video?",
    ),
    "h.highlight": (
        "Hozir aytilayotgan so'z qaysi rangda yonsin?",
        "Каким цветом подсвечивать произносимое слово?",
        "Айтылып жатқан сөз қандай түспен жансын?",
        "Which color should the spoken word light up in?",
    ),
    "h.position": (
        "Subtitr ekranning qayerida tursin?",
        "Где на экране будут субтитры?",
        "Субтитр экранның қай жерінде тұрсын?",
        "Where on the screen should subtitles go?",
    ),
    "h.cut": (
        "Jimlik va pauzalar qancha qisqartirilsin?",
        "Насколько сильно сокращать паузы?",
        "Үнсіздік пен үзілістер қаншалықты қысқартылсын?",
        "How much should pauses be shortened?",
    ),
    "h.aspect": (
        "Video qayerga joylanadi?",
        "Куда будете публиковать видео?",
        "Бейне қайда жарияланады?",
        "Where will you post the video?",
    ),
    "h.language": (
        "Videoda qaysi tilda gapirilyapti? Aniq tanlansa, subtitr aniqroq chiqadi.",
        "На каком языке говорят в видео? Если указать точно, субтитры будут точнее.",
        "Бейнеде қай тілде сөйлейді? Нақты таңдасаңыз, субтитр дәлірек шығады.",
        "What language is spoken in the video? Picking it exactly makes subtitles more accurate.",
    ),
    "h.extras": (
        "Yoqish yoki o'chirish uchun bosing:",
        "Нажмите, чтобы включить или выключить:",
        "Қосу не өшіру үшін басыңыз:",
        "Tap to turn on or off:",
    ),
    "h.ui_lang": (
        "Bot qaysi tilda gaplashsin?",
        "На каком языке будет говорить бот?",
        "Бот қай тілде сөйлесін?",
        "Which language should the bot use?",
    ),
    # buttons
    "btn.start": ("▶️ Boshlash", "▶️ Начать", "▶️ Бастау", "▶️ Start"),
    "btn.save": ("💾 Saqlash", "💾 Сохранить", "💾 Сақтау", "💾 Save"),
    "btn.cancel": ("❌ Bekor qilish", "❌ Отмена", "❌ Болдырмау", "❌ Cancel"),
    "btn.more": ("⚙️ Batafsil sozlash", "⚙️ Подробные настройки", "⚙️ Толық баптау", "⚙️ More settings"),
    "btn.back": ("⬅️ Orqaga", "⬅️ Назад", "⬅️ Артқа", "⬅️ Back"),
    # --- option values ------------------------------------------------------
    "cap.karaoke": ("Karaoke", "Караоке", "Караоке", "Karaoke"),
    "cap.word": ("Bitta katta so'z", "Одно крупное слово", "Бір үлкен сөз", "One big word"),
    "cap.clean": ("Oddiy ibora", "Простые фразы", "Қарапайым фразалар", "Simple phrases"),
    "cap.box": ("Fonli quti", "Текст на плашке", "Фондағы мәтін", "Text on a box"),
    "cap.none": ("Subtitrsiz", "Без субтитров", "Субтитрсіз", "No subtitles"),
    "capd.karaoke": (
        "aytilayotgan so'z rangli yonadi",
        "произносимое слово подсвечивается",
        "айтылып жатқан сөз түсті болып жанады",
        "the spoken word lights up",
    ),
    "capd.word": (
        "ekranda bittadan katta so'z",
        "по одному крупному слову на экране",
        "экранда бір-бірден үлкен сөз",
        "one large word at a time",
    ),
    "capd.clean": (
        "tinch, o'qishga qulay matn",
        "спокойный, легко читаемый текст",
        "оқуға ыңғайлы, сабырлы мәтін",
        "calm, easy-to-read text",
    ),
    "capd.box": (
        "qora fon ustida, Stories uslubida",
        "на тёмной плашке, как в Stories",
        "қараңғы фонда, Stories стилінде",
        "on a dark box, Stories-style",
    ),
    "capd.none": ("matn qo'shilmaydi", "текст не добавляется", "мәтін қосылмайды", "no text is added"),
    "cut.off": ("Kesmaslik", "Не резать", "Қимау", "Don't cut"),
    "cut.soft": ("Yumshoq", "Мягко", "Жұмсақ", "Soft"),
    "cut.normal": ("O'rtacha", "Средне", "Орташа", "Medium"),
    "cut.tight": ("Tez (jump-cut)", "Быстро (jump-cut)", "Жылдам (jump-cut)", "Fast (jump-cut)"),
    "cutd.off": (
        "pauzalar o'zgarishsiz qoladi",
        "паузы остаются как есть",
        "үзілістер өзгеріссіз қалады",
        "pauses stay as they are",
    ),
    "cutd.soft": (
        "faqat uzun pauzalar, tabiiy ritm",
        "только длинные паузы, естественный ритм",
        "тек ұзақ үзілістер, табиғи ырғақ",
        "only long pauses, natural pace",
    ),
    "cutd.normal": (
        "muvozanatli, ko'p videolar uchun mos",
        "сбалансированно, подходит большинству видео",
        "теңгерімді, көп бейнеге лайық",
        "balanced, fits most videos",
    ),
    "cutd.tight": (
        "deyarli pauzasiz, dinamik",
        "почти без пауз, динамично",
        "үзіліссіз дерлік, серпінді",
        "almost no pauses, dynamic",
    ),
    "col.yellow": ("🟡 Sariq", "🟡 Жёлтый", "🟡 Сары", "🟡 Yellow"),
    "col.green": ("🟢 Yashil", "🟢 Зелёный", "🟢 Жасыл", "🟢 Green"),
    "col.cyan": ("🔵 Moviy", "🔵 Голубой", "🔵 Көгілдір", "🔵 Cyan"),
    "col.pink": ("🩷 Pushti", "🩷 Розовый", "🩷 Қызғылт", "🩷 Pink"),
    "pos.bottom": ("⬇️ Pastda", "⬇️ Внизу", "⬇️ Төменде", "⬇️ Bottom"),
    "pos.middle": ("⏺ O'rtada", "⏺ По центру", "⏺ Ортада", "⏺ Middle"),
    "pos.top": ("⬆️ Tepada", "⬆️ Вверху", "⬆️ Жоғарыда", "⬆️ Top"),
    "fmt.9:16": (
        "9:16 · Reels / Stories / TikTok",
        "9:16 · Reels / Stories / TikTok",
        "9:16 · Reels / Stories / TikTok",
        "9:16 · Reels / Stories / TikTok",
    ),
    "fmt.4:5": ("4:5 · Instagram post", "4:5 · Пост в Instagram", "4:5 · Instagram посты", "4:5 · Instagram post"),
    "fmt.1:1": ("1:1 · Kvadrat", "1:1 · Квадрат", "1:1 · Шаршы", "1:1 · Square"),
    "sp.auto": ("Avtomatik aniqlash", "Определить автоматически", "Автоматты анықтау", "Detect automatically"),
    "sp.uz": ("O'zbek", "Узбекский", "Өзбек", "Uzbek"),
    "sp.ru": ("Rus", "Русский", "Орыс", "Russian"),
    "sp.kk": ("Qozoq", "Казахский", "Қазақ", "Kazakh"),
    "sp.en": ("Ingliz", "Английский", "Ағылшын", "English"),
    # toggles
    "tg.smart_cut": ("🧠 Aqlli kesish", "🧠 Умная нарезка", "🧠 Ақылды қию", "🧠 Smart cut"),
    "tg.fillers": ("🗣 «Eee-mmm»siz", "🗣 Без «эээ-ммм»", "🗣 «Эээ-ммм»-сіз", "🗣 No “umm-uhh”"),
    "tg.zoom": ("🔍 Zoom", "🔍 Зум", "🔍 Зум", "🔍 Zoom"),
    "tg.audio_fix": ("🎧 Toza ovoz", "🎧 Чистый звук", "🎧 Таза дыбыс", "🎧 Clean audio"),
    "tg.color": ("🌈 Yorqin ranglar", "🌈 Яркие цвета", "🌈 Жарқын түстер", "🌈 Vivid colors"),
    "tg.srt": ("📄 SRT fayl", "📄 Файл SRT", "📄 SRT файлы", "📄 SRT file"),
    "tg.hook": ("🪝 Sarlavha + post matni", "🪝 Заголовок + текст поста", "🪝 Тақырып + пост мәтіні", "🪝 Hook + post text"),
    "tgd.smart_cut": (
        "qayta aytilgan va xato gaplarni olib tashlaydi",
        "убирает повторы и неудачные дубли",
        "қайталанған және қате сөйлемдерді алып тастайды",
        "removes retakes and false starts",
    ),
    "tgd.fillers": (
        "«eee», «mmm» kabi tovushlarni kesadi",
        "вырезает «эээ», «ммм» и похожие звуки",
        "«эээ», «ммм» сияқты дыбыстарды қияды",
        "cuts “umm”, “uh” and similar sounds",
    ),
    "tgd.zoom": (
        "kesishlarda yaqinlashtiradi — video jonliroq",
        "приближение на склейках — видео живее",
        "қиылған жерлерде жақындатады — бейне серпіндірек",
        "punch-in zoom on cuts for a livelier video",
    ),
    "tgd.audio_fix": (
        "shovqinni kamaytiradi, ovozni tekislaydi",
        "убирает шум, выравнивает громкость",
        "шуды азайтып, дыбысты теңестіреді",
        "reduces noise, evens out the volume",
    ),
    "tgd.color": (
        "rang va kontrastni biroz oshiradi",
        "немного усиливает цвет и контраст",
        "түс пен контрастты сәл күшейтеді",
        "slightly boosts color and contrast",
    ),
    "tgd.srt": (
        "subtitrlarni alohida fayl qilib yuboradi",
        "пришлёт субтитры отдельным файлом",
        "субтитрлерді бөлек файлмен жібереді",
        "sends subtitles as a separate file",
    ),
    "tgd.hook": (
        "boshida jalb qiluvchi sarlavha va tayyor post matni (AI)",
        "цепляющий заголовок в начале и готовый текст поста (AI)",
        "басында назар аударатын тақырып және дайын пост мәтіні (AI)",
        "catchy title at the start and a ready post caption (AI)",
    ),
    # presets
    "pr.reels_dynamic": ("🔥 Dinamik", "🔥 Динамичный", "🔥 Серпінді", "🔥 Dynamic"),
    "pr.reels_clean": ("✨ Toza", "✨ Чистый", "✨ Таза", "✨ Clean"),
    "pr.stories_natural": ("💬 Tabiiy", "💬 Естественный", "💬 Табиғи", "💬 Natural"),
    "pr.talking_head": ("🎤 Katta so'z", "🎤 Крупное слово", "🎤 Үлкен сөз", "🎤 Big word"),
    "prd.reels_dynamic": (
        "tez ritm, zoom, karaoke subtitr",
        "быстрый ритм, зум, караоке-субтитры",
        "жылдам ырғақ, зум, караоке субтитр",
        "fast pace, zoom, karaoke subtitles",
    ),
    "prd.reels_clean": (
        "muvozanatli kesish, oddiy subtitr",
        "сбалансированная нарезка, простые субтитры",
        "теңгерімді қию, қарапайым субтитр",
        "balanced cuts, simple subtitles",
    ),
    "prd.stories_natural": (
        "yumshoq kesish, fonli subtitr — Stories uchun",
        "мягкая нарезка, текст на плашке — для Stories",
        "жұмсақ қию, фондағы субтитр — Stories үшін",
        "soft cuts, boxed subtitles — for Stories",
    ),
    "prd.talking_head": (
        "har bir so'z ekran o'rtasida katta chiqadi",
        "каждое слово крупно по центру экрана",
        "әр сөз экран ортасында үлкен шығады",
        "each word appears big in the center",
    ),
    # --- messages -----------------------------------------------------------
    "err.expired": (
        "Bu menyu eskirgan. Videoni qayta yuboring.",
        "Это меню устарело. Отправьте видео ещё раз.",
        "Бұл мәзір ескірген. Бейнені қайта жіберіңіз.",
        "This menu has expired. Please send the video again.",
    ),
    "err.not_yours": (
        "Bu tugmalar boshqa foydalanuvchiniki.",
        "Эти кнопки принадлежат другому пользователю.",
        "Бұл батырмалар басқа пайдаланушыға тиесілі.",
        "These buttons belong to another user.",
    ),
    "cancelled": ("❌ Bekor qilindi.", "❌ Отменено.", "❌ Болдырылмады.", "❌ Cancelled."),
    "saved": ("💾 Saqlandi.", "💾 Сохранено.", "💾 Сақталды.", "💾 Saved."),
    "queuing": (
        "⏳ Navbatga qo'shilmoqda...",
        "⏳ Добавляю в очередь...",
        "⏳ Кезекке қосылуда...",
        "⏳ Adding to the queue...",
    ),
    "queued.toast": ("Navbatga qo'shildi", "Добавлено в очередь", "Кезекке қосылды", "Added to the queue"),
    "queued": (
        "📥 <b>#{job_id}</b> navbatda · o'rni: {position}\n<i>{summary}</i>\n\n"
        "Tayyor bo'lishi bilan shu yerga yuboraman.",
        "📥 <b>#{job_id}</b> в очереди · место: {position}\n<i>{summary}</i>\n\n"
        "Пришлю сюда, как только будет готово.",
        "📥 <b>#{job_id}</b> кезекте · орны: {position}\n<i>{summary}</i>\n\n"
        "Дайын болған соң осында жіберемін.",
        "📥 <b>#{job_id}</b> queued · position: {position}\n<i>{summary}</i>\n\n"
        "I'll send it here as soon as it's ready.",
    ),
    "rej.active": (
        "⏳ Navbatda videongiz bor. U tayyor bo'lgach keyingisini yuboring.",
        "⏳ У вас уже есть видео в очереди. Отправьте следующее, когда оно будет готово.",
        "⏳ Кезекте бейнеңіз бар. Ол дайын болғанда келесісін жіберіңіз.",
        "⏳ You already have a video in the queue. Send the next one when it's done.",
    ),
    "rej.hourly": (
        "🚫 Soatiga {limit} ta video yaratish mumkin. Keyingisini {wait} daqiqadan so'ng yuboring.",
        "🚫 Можно создавать {limit} видео в час. Следующее можно отправить через {wait} мин.",
        "🚫 Сағатына {limit} бейне жасауға болады. Келесісін {wait} минуттан соң жіберіңіз.",
        "🚫 You can create {limit} video(s) per hour. You can send the next one in {wait} min.",
    ),
    "rej.queue_full": (
        "🚦 Server navbati to'la. Bir necha daqiqadan so'ng urinib ko'ring.",
        "🚦 Очередь сервера заполнена. Попробуйте через несколько минут.",
        "🚦 Сервер кезегі толы. Бірнеше минуттан соң көріңіз.",
        "🚦 The server queue is full. Try again in a few minutes.",
    ),
    "rej.other": (
        "❌ Hozir videoni qabul qila olmayman. Keyinroq urinib ko'ring.",
        "❌ Сейчас не могу принять видео. Попробуйте позже.",
        "❌ Қазір бейнені қабылдай алмаймын. Кейінірек көріңіз.",
        "❌ I can't accept the video right now. Please try again later.",
    ),
    "too_big": (
        "❌ Telegram botlarga {max_mb} MB dan katta faylni yuklab olishga ruxsat bermaydi "
        "(bu fayl {size:.0f} MB).\n💡 Videoni «Siqish» yoqilgan holda yuboring.",
        "❌ Telegram не даёт ботам скачивать файлы больше {max_mb} МБ "
        "(этот файл — {size:.0f} МБ).\n💡 Отправьте видео со включённым «Сжатием».",
        "❌ Telegram боттарға {max_mb} МБ-тан үлкен файлды жүктеуге рұқсат бермейді "
        "(бұл файл — {size:.0f} МБ).\n💡 Бейнені «Сығу» қосулы күйде жіберіңіз.",
        "❌ Telegram doesn't let bots download files over {max_mb} MB "
        "(this one is {size:.0f} MB).\n💡 Send the video with “Compress” turned on.",
    ),
    "too_long": (
        "❌ Video juda uzun ({dur}). Maksimal davomiylik: {max_dur}.",
        "❌ Видео слишком длинное ({dur}). Максимальная длительность: {max_dur}.",
        "❌ Бейне тым ұзын ({dur}). Ең ұзақ уақыт: {max_dur}.",
        "❌ The video is too long ({dur}). Maximum length: {max_dur}.",
    ),
    "cancel.none": (
        "Navbatda kutayotgan videongiz yo'q (ishlanayotgan video to'xtatilmaydi).",
        "В очереди нет ваших видео (видео в обработке не останавливается).",
        "Кезекте күтіп тұрған бейнеңіз жоқ (өңделіп жатқан бейне тоқтатылмайды).",
        "You have no queued videos (a video already processing can't be stopped).",
    ),
    "cancel.job": ("🚫 #{job_id} bekor qilindi.", "🚫 #{job_id} отменено.", "🚫 #{job_id} болдырылмады.", "🚫 #{job_id} cancelled."),
    "cancel.done": (
        "🚫 {n} ta video navbatdan olib tashlandi.",
        "🚫 Удалено из очереди: {n}.",
        "🚫 Кезектен алынып тасталды: {n}.",
        "🚫 Removed from the queue: {n}.",
    ),
    "admin_only": (
        "⛔ Bu buyruq faqat adminlar uchun.",
        "⛔ Команда только для администраторов.",
        "⛔ Бұл команда тек әкімшілерге арналған.",
        "⛔ This command is for admins only.",
    ),
    # --- worker -------------------------------------------------------------
    "st.download": ("📥 Video yuklab olinmoqda", "📥 Загружаю видео", "📥 Бейне жүктелуде", "📥 Downloading the video"),
    "st.audio": ("🎧 Ovoz ajratilmoqda", "🎧 Извлекаю звук", "🎧 Дыбыс бөлінуде", "🎧 Extracting audio"),
    "st.transcribe": ("🧠 Nutq tanilmoqda", "🧠 Распознаю речь", "🧠 Сөз танылуда", "🧠 Recognizing speech"),
    "st.analyze": (
        "✂️ Montaj rejasi tuzilmoqda",
        "✂️ Составляю план монтажа",
        "✂️ Монтаж жоспары құрылуда",
        "✂️ Planning the edit",
    ),
    "st.render": ("🎬 Video yig'ilmoqda", "🎬 Собираю видео", "🎬 Бейне жиналуда", "🎬 Rendering the video"),
    "st.other": ("⚙️ Ishlanmoqda", "⚙️ Обработка", "⚙️ Өңделуде", "⚙️ Processing"),
    "done.title": ("✅ <b>Tayyor!</b>", "✅ <b>Готово!</b>", "✅ <b>Дайын!</b>", "✅ <b>Done!</b>"),
    "done.cuts": ("✂️ Kesishlar: {n}", "✂️ Склеек: {n}", "✂️ Қиюлар: {n}", "✂️ Cuts: {n}"),
    "done.retakes": (
        "🔁 Olib tashlangan takror/xato gaplar: {n}",
        "🔁 Удалено повторов и дублей: {n}",
        "🔁 Алынған қайталау/қате сөйлемдер: {n}",
        "🔁 Retakes removed: {n}",
    ),
    "done.subs": ("💬 Subtitrlar: {n}", "💬 Субтитров: {n}", "💬 Субтитрлер: {n}", "💬 Subtitles: {n}"),
    "done.srt": ("📄 Subtitr fayli (.srt)", "📄 Файл субтитров (.srt)", "📄 Субтитр файлы (.srt)", "📄 Subtitle file (.srt)"),
    "done.post": (
        "📝 <b>Post uchun tayyor matn:</b>",
        "📝 <b>Готовый текст для поста:</b>",
        "📝 <b>Постқа дайын мәтін:</b>",
        "📝 <b>Ready post caption:</b>",
    ),
    "done.status": (
        "✅ <b>#{job_id}</b> tayyor · {summary}",
        "✅ <b>#{job_id}</b> готово · {summary}",
        "✅ <b>#{job_id}</b> дайын · {summary}",
        "✅ <b>#{job_id}</b> done · {summary}",
    ),
    "timeout": (
        "⏱ <b>#{job_id}</b>: vaqt limiti ({limit} s) tugadi. Qisqaroq video yuboring.",
        "⏱ <b>#{job_id}</b>: превышен лимит времени ({limit} сек). Отправьте видео покороче.",
        "⏱ <b>#{job_id}</b>: уақыт шегі ({limit} сек) бітті. Қысқарақ бейне жіберіңіз.",
        "⏱ <b>#{job_id}</b>: time limit ({limit} s) exceeded. Please send a shorter video.",
    ),
    "e.crashed": (
        "❌ <b>#{job_id}</b>: bu video ikki marta botni to'xtatib qo'ydi (kompyuter xotirasi yetmadi). "
        "Qisqaroq yoki kichikroq sifatdagi video yuboring.",
        "❌ <b>#{job_id}</b>: это видео дважды остановило бота (не хватило памяти компьютера). "
        "Отправьте видео покороче или в меньшем качестве.",
        "❌ <b>#{job_id}</b>: бұл бейне ботты екі рет тоқтатып тастады (компьютер жадысы жетпеді). "
        "Қысқарақ не сапасы төменірек бейне жіберіңіз.",
        "❌ <b>#{job_id}</b>: this video stopped the bot twice (the computer ran out of memory). "
        "Please send a shorter or lower-resolution video.",
    ),
    "e.too_long": (
        "Video juda uzun. Maksimal davomiylik: {max_dur}.",
        "Видео слишком длинное. Максимальная длительность: {max_dur}.",
        "Бейне тым ұзын. Ең ұзақ уақыт: {max_dur}.",
        "The video is too long. Maximum length: {max_dur}.",
    ),
    "e.no_video": ("Faylda video topilmadi.", "В файле нет видео.", "Файлда бейне табылмады.", "No video found in the file."),
    "e.too_big": (
        "Fayl Telegram limitidan katta ({max_mb} MB).",
        "Файл больше лимита Telegram ({max_mb} МБ).",
        "Файл Telegram шегінен үлкен ({max_mb} МБ).",
        "The file exceeds Telegram's limit ({max_mb} MB).",
    ),
    "e.generic": (
        "Montajda xatolik yuz berdi. Boshqa video bilan urinib ko'ring.",
        "Ошибка при монтаже. Попробуйте другое видео.",
        "Монтаж кезінде қате шықты. Басқа бейнемен көріңіз.",
        "Something went wrong while editing. Try another video.",
    ),
    "note.no_speech": (
        "Videoda gap topilmadi, shuning uchun kesish va subtitr qilinmadi.",
        "В видео не найдена речь, поэтому без нарезки и субтитров.",
        "Бейнеде сөз табылмады, сондықтан кесу мен субтитр жасалмады.",
        "No speech was found, so nothing was cut or captioned.",
    ),
    "note.no_burned_captions": (
        "Subtitrlarni videoga yozib bo'lmadi, video subtitrsiz yuborildi.",
        "Не удалось наложить субтитры на видео, оно отправлено без них.",
        "Субтитрлерді бейнеге жазу мүмкін болмады, бейне субтитрсіз жіберілді.",
        "Captions could not be burned into the video, so it was sent without them.",
    ),
    "note.hook_no_keys": (
        "Sarlavha uchun AI kalit sozlanmagan (API_KEYS).",
        "Для заголовка не настроен AI-ключ (API_KEYS).",
        "Тақырып үшін AI кілті бапталмаған (API_KEYS).",
        "No AI key is configured for the hook (API_KEYS).",
    ),
    # --- bot menu commands --------------------------------------------------
    "cmd.start": ("Bot haqida", "О боте", "Бот туралы", "About the bot"),
    "cmd.settings": ("Standart sozlamalar", "Настройки по умолчанию", "Әдепкі баптаулар", "Default settings"),
    "cmd.language": ("Bot tili", "Язык бота", "Бот тілі", "Bot language"),
    "cmd.cancel": (
        "Navbatdagi videoni bekor qilish",
        "Отменить видео в очереди",
        "Кезектегі бейнені болдырмау",
        "Cancel a queued video",
    ),
}

# Prefix of the translation keys for each option field's values.
_FIELD_PREFIX = {
    "captions": "cap",
    "highlight": "col",
    "position": "pos",
    "cut": "cut",
    "aspect": "fmt",
    "language": "sp",
}

TOGGLES: tuple[str, ...] = ("smart_cut", "fillers", "zoom", "audio_fix", "color", "srt", "hook")


def fmt_dur(sec: float) -> str:
    """Seconds as m:ss, e.g. 118.4 -> '1:58'."""
    total = max(0, int(round(sec)))
    return f"{total // 60}:{total % 60:02d}"


def norm_lang(lang: str | None) -> str:
    return lang if lang in LANGS else DEFAULT_LANG


def guess_lang(telegram_code: str | None) -> str:
    """Map a Telegram `language_code` (e.g. 'ru', 'en-US') to an interface language."""
    code = (telegram_code or "").lower().split("-")[0]
    return {"uz": "uz", "ru": "ru", "uk": "ru", "be": "ru", "kk": "kk", "en": "en"}.get(code, DEFAULT_LANG)


def has(key: str) -> bool:
    return key in _T


def t(lang: str | None, key: str, **fmt: object) -> str:
    text = _T[key][LANGS.index(norm_lang(lang))]
    return text.format(**fmt) if fmt else text


def option_title(lang: str | None, field: str, value: str) -> str:
    key = f"{_FIELD_PREFIX[field]}.{value}"
    return t(lang, key) if key in _T else value


def enabled_extras(opts: EditOptions, lang: str | None) -> list[str]:
    return [t(lang, f"tg.{f}") for f in TOGGLES if getattr(opts, f)]


def summary(opts: EditOptions, lang: str | None) -> str:
    """One-line description of the options, e.g. 'Karaoke · Medium · 9:16'."""
    parts = [option_title(lang, "captions", opts.captions), option_title(lang, "cut", opts.cut), opts.aspect]
    return " · ".join(parts)


def settings_block(opts: EditOptions, lang: str | None) -> str:
    """Multi-line, human-readable list of the current options."""
    lines = [t(lang, "panel.current")]
    cap = option_title(lang, "captions", opts.captions)
    if CAPTION_STYLES[opts.captions].mode in ("karaoke", "word"):
        cap += f" ({option_title(lang, 'highlight', opts.highlight)})"
    lines.append(f"{t(lang, 'f.captions')}: {cap}")
    lines.append(f"{t(lang, 'f.cut')}: {option_title(lang, 'cut', opts.cut)}")
    lines.append(f"{t(lang, 'f.aspect')}: {option_title(lang, 'aspect', opts.aspect)}")
    lines.append(f"{t(lang, 'f.language')}: {option_title(lang, 'language', opts.language)}")
    extras = enabled_extras(opts, lang)
    lines.append(f"{t(lang, 'f.extras')}: {', '.join(extras) if extras else t(lang, 'none')}")
    return "\n".join(lines)
