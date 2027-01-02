"""User-facing texts in four interface languages: Uzbek, Russian, Kazakh, English.

Every string lives in `_T` as a tuple ordered like `LANGS`. Use `t(lang, key, **fmt)`.
"""

from __future__ import annotations

from styles import FONT_CHOICES, EditOptions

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
    "sub.free_need": (
        "📢 Bepul videolar faqat {channel} kanaliga obuna bo'lganlarga beriladi. Obuna bo'lsangiz, "
        "har kuni {daily} ta video bepul.",
        "📢 Бесплатные видео только для подписчиков канала {channel}. Подпишитесь, и каждый день "
        "у вас будет бесплатных видео: {daily}.",
        "📢 Тегін бейнелер тек {channel} арнасына жазылғандарға беріледі. Жазылсаңыз, күн сайын "
        "{daily} бейне тегін.",
        "📢 Free videos are only for subscribers of the {channel} channel. Subscribe and you get "
        "{daily} free videos every day.",
    ),
    "sub.bonus_wait": (
        "🎁 Sizdagi {left} ta bonus video ham obuna bo'lgach ishlatiladi.",
        "🎁 Ваши бонусные видео ({left}) тоже заработают после подписки.",
        "🎁 Сіздегі {left} бонус бейне де жазылғаннан кейін жұмсалады.",
        "🎁 Your {left} bonus videos also work once you subscribe.",
    ),
    "sub.or_buy": (
        "⭐ Yoki obunasiz: {videos} ta video {stars} Stars (eng arzon paket, boshqalari: /buy).",
        "⭐ Или без подписки: {videos} видео за {stars} Stars (самый дешёвый пакет, остальные: /buy).",
        "⭐ Немесе жазылымсыз: {videos} бейне {stars} Stars (ең арзан пакет, басқалары: /buy).",
        "⭐ Or without subscribing: {videos} videos for {stars} Stars (cheapest pack, others: /buy).",
    ),
    "sub.after_join": (
        "Obuna bo'lgach, «✅ Tekshirish» tugmasini bosing.",
        "После подписки нажмите «✅ Проверить».",
        "Жазылған соң «✅ Тексеру» батырмасын басыңыз.",
        "After subscribing, tap “✅ Check”.",
    ),
    "sub.start_note": (
        "📢 Bepul videolar {channel} kanaliga obuna bo'lganlarga beriladi. Sotib olingan videolar "
        "obunasiz ham ishlaydi: /buy",
        "📢 Бесплатные видео для подписчиков канала {channel}. Купленные видео работают и без "
        "подписки: /buy",
        "📢 Тегін бейнелер {channel} арнасына жазылғандарға беріледі. Сатып алынған бейнелер "
        "жазылымсыз да жұмыс істейді: /buy",
        "📢 Free videos are for subscribers of the {channel} channel. Bought videos work without "
        "subscribing too: /buy",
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
        "✅ Rahmat! Obuna tasdiqlandi. Endi bepul video olasiz: videoni yuboring yoki montajni qayta "
        "boshlang.",
        "✅ Спасибо! Подписка подтверждена. Теперь бесплатные видео ваши: отправьте видео или "
        "запустите монтаж ещё раз.",
        "✅ Рахмет! Жазылым расталды. Енді тегін бейне аласыз: бейнені жіберіңіз немесе монтажды "
        "қайта бастаңыз.",
        "✅ Thanks! Subscription confirmed. Free videos are yours now: send the video or start the "
        "edit again.",
    ),
    # --- /start -------------------------------------------------------------
    "edits.free_day": (
        "kuniga {daily} ta bepul video, kun davomida istalgan soatda (har kuni 00:00 da yangilanadi, "
        "{zone}; ishlatilmasa yig'ilmaydi)",
        "бесплатных видео в день: {daily}, в любое время суток (обновляются в 00:00, {zone}; "
        "не накапливаются)",
        "күніне {daily} тегін бейне, тәуліктің кез келген уақытында (күн сайын 00:00-де жаңарады, "
        "{zone}; жиналмайды)",
        "free videos a day: {daily}, at any hour (renewed every day at 00:00, {zone}; unused ones "
        "don't add up)",
    ),
    "edits.limits": (
        "1 soatda {hourly} ta, 24 soatda ko‘pi bilan {daily} ta video",
        "{hourly} видео в час, до {daily} за 24 часа",
        "сағатына {hourly} бейне, 24 сағатта ең көбі {daily} бейне",
        "{hourly} video per hour, up to {daily} in 24 hours",
    ),
    "edits.unlimited": (
        "montajlar soni cheksiz",
        "количество монтажей не ограничено",
        "монтаж саны шектеусіз",
        "unlimited edits",
    ),
    "start": (
        "👋 <b>Reels va Stories uchun avto-montaj</b>\n\n"
        "Video yuboring — men uni o'zim montaj qilaman:\n"
        "✂️ ortiqcha pauza va «eee-mmm»larni kesaman\n"
        "💬 chiroyli subtitr qo'shaman\n"
        "📐 Reels / Stories formatiga keltiraman\n"
        "📥 Instagram, TikTok yoki YouTube linkini yuborsangiz, videoni yuklab beraman\n\n"
        "<b>Qanday ishlatiladi?</b>\n"
        "1️⃣ Video yuboring\n"
        "2️⃣ Uslub tanlang yoki «Avto tanlash»ni qoldiring. «Videomda sinash»ni bosing\n"
        "3️⃣ «▶️ Boshlash»ni bosing\n\n"
        "{ai_line}\n\n"
        "📏 Video davomiyligi: {max_dur} gacha · {limits}.\n\n"
        "/settings — standart sozlamalar\n"
        "/language — bot tili\n"
        "/cancel — navbatdagi videoni bekor qilish",
        "👋 <b>Автомонтаж для Reels и Stories</b>\n\n"
        "Отправьте видео — я смонтирую его сам:\n"
        "✂️ вырежу лишние паузы и «эээ-ммм»\n"
        "💬 добавлю красивые субтитры\n"
        "📐 приведу к формату Reels / Stories\n"
        "📥 Пришлите ссылку из Instagram, TikTok или YouTube — скачаю видео\n\n"
        "<b>Как пользоваться?</b>\n"
        "1️⃣ Отправьте видео\n"
        "2️⃣ Выберите стиль или оставьте автовыбор. Нажмите «На моём видео»\n"
        "3️⃣ Нажмите «▶️ Начать»\n\n"
        "{ai_line}\n\n"
        "📏 Длительность видео: до {max_dur} · {limits}.\n\n"
        "/settings — настройки по умолчанию\n"
        "/language — язык бота\n"
        "/cancel — отменить видео в очереди",
        "👋 <b>Reels және Stories үшін автомонтаж</b>\n\n"
        "Бейне жіберіңіз — мен оны өзім монтаждаймын:\n"
        "✂️ артық үзілістер мен «эээ-ммм» дыбыстарын қиып тастаймын\n"
        "💬 әдемі субтитр қосамын\n"
        "📐 Reels / Stories форматына келтіремін\n"
        "📥 Instagram, TikTok не YouTube сілтемесін жіберсеңіз, бейнені жүктеп беремін\n\n"
        "<b>Қалай қолдану керек?</b>\n"
        "1️⃣ Бейне жіберіңіз\n"
        "2️⃣ Стиль таңдаңыз немесе автоматты режимді қалдырыңыз. «Өз бейнемде көру» түймесін басыңыз\n"
        "3️⃣ «▶️ Бастау» батырмасын басыңыз\n\n"
        "{ai_line}\n\n"
        "📏 Бейне ұзақтығы: {max_dur} дейін · {limits}.\n\n"
        "/settings — әдепкі баптаулар\n"
        "/language — бот тілі\n"
        "/cancel — кезектегі бейнені болдырмау",
        "👋 <b>Auto-editing for Reels &amp; Stories</b>\n\n"
        "Send me a video and I'll edit it for you:\n"
        "✂️ cut long pauses and “umm-uhh”\n"
        "💬 add stylish subtitles\n"
        "📐 fit it to the Reels / Stories format\n"
        "📥 send an Instagram, TikTok or YouTube link and I'll download the video\n\n"
        "<b>How to use</b>\n"
        "1️⃣ Send a video\n"
        "2️⃣ Pick a style or keep Auto. Tap “Try on my video”\n"
        "3️⃣ Tap “▶️ Start”\n\n"
        "{ai_line}\n\n"
        "📏 Video length: up to {max_dur} · {limits}.\n\n"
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
        "Ajratilgan so‘z qaysi rangda bo‘lsin?",
        "Каким цветом подсвечивать произносимое слово?",
        "Айтылып жатқан сөз қандай түспен жансын?",
        "Which color should the spoken word light up in?",
    ),
    "h.position": (
        "Matn uchun afzal joyni tanlang. Yuz bo‘lsa, bot joyini moslaydi.",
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
    "cap.pill": ("Rangli quti", "Цветная плашка", "Түсті тақта", "Color pill"),
    "cap.word": ("Bitta katta so'z", "Одно крупное слово", "Бір үлкен сөз", "One big word"),
    "cap.clean": ("Oddiy ibora", "Простые фразы", "Қарапайым фразалар", "Simple phrases"),
    "cap.box": ("Fonli quti", "Текст на плашке", "Фондағы мәтін", "Text on a box"),
    "cap.minimal": ("Minimal", "Минимал", "Минимал", "Minimal"),
    "cap.none": ("Subtitrsiz", "Без субтитров", "Субтитрсіз", "No subtitles"),
    "capd.karaoke": (
        "aytilayotgan so'z rangli yonadi",
        "произносимое слово подсвечивается",
        "айтылып жатқан сөз түсті болып жанады",
        "the spoken word lights up",
    ),
    "capd.pill": (
        "aytilayotgan so'z rangli quti ichida chiqadi (Pro uslub)",
        "произносимое слово на цветной плашке (Pro-стиль)",
        "айтылып жатқан сөз түсті тақтада шығады (Pro стиль)",
        "the spoken word sits on a color pill (Pro look)",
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
    "capd.minimal": (
        "nafis kichik matn, yumshoq soya",
        "аккуратный небольшой текст, мягкая тень",
        "нәзік шағын мәтін, жұмсақ көлеңке",
        "neat small text with a soft shadow",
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
    "col.orange": ("🟠 To'q sariq", "🟠 Оранжевый", "🟠 Қызғылт сары", "🟠 Orange"),
    "col.cyan": ("🔵 Moviy", "🔵 Голубой", "🔵 Көгілдір", "🔵 Cyan"),
    "col.pink": ("🩷 Pushti", "🩷 Розовый", "🩷 Қызғылт", "🩷 Pink"),
    "col.lime": ("🍏 Laym", "🍏 Лайм", "🍏 Лайм", "🍏 Lime"),
    "col.white": ("⚪️ Oq", "⚪️ Белый", "⚪️ Ақ", "⚪️ White"),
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
    "f.audio_mode": ("🎧 Ovoz", "🎧 Звук", "🎧 Дыбыс", "🎧 Audio"),
    "h.audio_mode": (
        "Ovozga qanday ishlov berilsin?", "Как обработать звук?",
        "Дыбысты қалай өңдейік?", "How should the audio sound?",
    ),
    "audio.natural": ("Tabiiy", "Естественный", "Табиғи", "Natural"),
    "audio.original": ("Asl ovoz", "Оригинал", "Түпнұсқа", "Original"),
    "audio.studio": ("Studiya", "Студия", "Студия", "Studio"),
    "audiod.natural": (
        "Fon shovqinini yengil kamaytiradi, ovoz balandligini saqlaydi.",
        "Слегка уменьшает фоновый шум и сохраняет громкость.",
        "Фондық шуды сәл азайтып, дыбыс деңгейін сақтайды.",
        "Lightly reduces background noise and keeps the recording level.",
    ),
    "audiod.original": (
        "Ovozga ishlov bermaydi. Faqat video bilan birga kesadi. To‘liq saqlash uchun kesishni o‘chiring.",
        "Звук без обработки. Вырезаются только те же фрагменты, что и в видео. Для полной дорожки отключите нарезку.",
        "Дыбыс өңделмейді, тек бейнемен бірге кесіледі. Толық сақтау үшін кесуді өшіріңіз.",
        "No audio effects. Cuts follow the video. Turn off cuts to keep the whole track.",
    ),
    "audiod.studio": (
        "Shovqinni kuchliroq kamaytiradi, nutqni tiniqlashtiradi va ovoz balandligini tekislaydi.",
        "Сильнее подавляет шум, подчёркивает речь и выравнивает громкость.",
        "Шуды күштірек азайтып, сөзді айқындайды және дыбыс деңгейін теңестіреді.",
        "Stronger noise removal, voice EQ and loudness levelling.",
    ),
    "tg.sfx": ("🔔 Ovoz effektlari", "🔔 Звуковые эффекты", "🔔 Дыбыс эффектілері", "🔔 Sound effects"),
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
        "kamera sekin yaqinlashadi, jonli uslublarda kadr almashadi",
        "камера медленно приближается, в живых стилях меняется план",
        "камера баяу жақындайды, серпінді стильдерде кадр ауысады",
        "the camera moves in slowly, lively styles also switch shots",
    ),
    "tgd.sfx": (
        "ayrim uslublarda ovoz ostida past effektlar",
        "тихие эффекты под голосом в некоторых стилях",
        "кейбір стильдерде дауыс астындағы жай эффектілер",
        "quiet effects under the voice in some styles",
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
    "btn.text": ("💬 Matn va subtitr", "💬 Текст и субтитры", "💬 Мәтін және субтитр", "💬 Text and subtitles"),
    "f.font": ("Shrift", "Шрифт", "Қаріп", "Font"),
    "h.font": ("Harf shaklini tanlang. Avto uslubga moslaydi.", "Авто подберёт шрифт под стиль.", "Авто қаріпті стильге сай таңдайды.", "Auto matches the font to your style."),
    "f.size": ("Matn o‘lchami", "Размер текста", "Мәтін өлшемі", "Text size"),
    "h.size": ("Uzun so‘zlar kadrga moslashadi.", "Длинные слова впишутся в кадр.", "Ұзын сөздер кадрға сыяды.", "Long words shrink to fit."),
    "f.motion": ("Matn harakati", "Анимация текста", "Мәтін қозғалысы", "Text motion"),
    "h.motion": ("Matn qanday paydo bo‘lsin?", "Как появляется текст?", "Мәтін қалай шықсын?", "How should the text appear?"),
    "size.normal": ("O‘rtacha", "Средний", "Орташа", "Medium"),
    "size.small": ("Kichik", "Мелкий", "Кіші", "Small"),
    "size.large": ("Katta", "Крупный", "Үлкен", "Large"),
    "motion.auto": ("Avto", "Авто", "Авто", "Auto"),
    "motion.off": ("Harakatsiz", "Без анимации", "Қозғалыссыз", "Still"),
    "motion.pop": ("Kattalashib", "Увеличение", "Үлкейіп", "Pop"),
    "motion.fade": ("Asta-sekin", "Проявление", "Баяу", "Fade"),
    "motion.rise": ("Pastdan", "Снизу", "Төменнен", "Rise"),
    "col.gold": ("🟨 Oltin", "🟨 Золотой", "🟨 Алтын", "🟨 Gold"),
    "btn.classic": ("Avvalgi 6 uslub", "6 прежних стилей", "Бұрынғы 6 стиль", "6 classic styles"),
    "btn.try_clip": ("🎞 Videomda sinash · 10 soniya", "🎞 На моём видео · 10 секунд", "🎞 Өз бейнемде көру · 10 секунд", "🎞 Try on my video · 10 sec"),
    "clip.queue": ("Qisqa namuna tayyorlanmoqda…", "Готовим фрагмент…", "Үзінді дайындалып жатыр…", "Preparing a short preview…"),
    "clip.wait": ("🎞 Namuna · Navbatda {position}", "🎞 Превью · В очереди {position}", "🎞 Үзінді · Кезекте {position}", "🎞 Preview · Queue position {position}"),
    "clip.title": ("🎞 Videongizdan namuna", "🎞 Фрагмент вашего видео", "🎞 Бейнеңізден үзінді", "🎞 Your video preview"),
    "clip.limit": ("Yana {wait} daqiqadan keyin namuna olish mumkin.", "Новый фрагмент можно сделать через {wait} мин.", "Жаңа үзіндіні {wait} минуттан кейін көруге болады.", "Try another preview in {wait} min."),
    "clip.again": (
        "To‘liq video uchun yuqoridagi «Boshlash»ni bosing. Avto rejim to‘liq videoga boshqa uslub tanlashi mumkin.",
        "Для полного видео нажмите «Начать» выше. Автовыбор может подобрать другой стиль для полного видео.",
        "Толық бейне үшін жоғарыдағы «Бастау» түймесін басыңыз. Автоматты режим басқа стиль таңдауы мүмкін.",
        "Tap Start above for the full video. Auto may choose a different style for the full recording.",
    ),
    "note.audited": ("AI nutqni ikki marta tekshirdi.", "ИИ дважды проверил речь.", "ЖИ сөйлеуді екі рет тексерді.", "AI checked the speech twice."),
    "note.partial_review": ("AI nutqni to‘liq tekshira olmadi. Subtitrlarni ko‘rib chiqing.", "ИИ проверил речь не полностью. Посмотрите субтитры.", "ЖИ сөйлеуді толық тексере алмады. Субтитрлерді қарап шығыңыз.", "AI review was incomplete. Check the subtitles."),
    "note.no_review": ("Audio qayta tekshiruvi ulanmagan. Subtitrlarni ko‘rib chiqing.", "Повторная проверка аудио не подключена. Посмотрите субтитры.", "Дыбысты қайта тексеру қосылмаған. Субтитрлерді қарап шығыңыз.", "Audio review is not connected. Check the subtitles."),
    "btn.preview": ("👁 Namuna", "👁 Пример", "👁 Үлгі", "👁 Preview"),
    "btn.adjust": ("⚙️ Sozlash", "⚙️ Настроить", "⚙️ Баптау", "⚙️ Adjust"),
    "btn.studio": ("8 yangi uslub", "8 новых стилей", "8 жаңа стиль", "8 new styles"),
    "panel.safe": (
        "Matn aniqlangan yuzlarni chetlab o‘tadi. Joy yetmasa, pastda alohida joy ochiladi.",
        "Текст обходит найденные лица. Если места мало, снизу появится полоса для текста.",
        "Мәтін анықталған беттерді жаппайды. Орын жетпесе, төменде арнайы жолақ ашылады.",
        "Text avoids detected faces. A separate strip opens below the picture if space is tight.",
    ),
    "panel.manual": (
        "Matn yoki montajni o‘zgartirsangiz, Avto o‘chadi. Asos sifatida Premium olinadi.",
        "Изменение текста или монтажа отключает авторежим. За основу берётся Premium.",
        "Мәтінді не монтажды өзгертсеңіз, авто режим өшеді. Негізгі стиль Premium болады.",
        "Changing text or editing effects switches Auto to a custom style based on Premium.",
    ),
    "pr.auto": ("✨ Avto tanlash", "✨ Автовыбор", "✨ Авто таңдау", "✨ Auto"),
    "prd.auto": (
        "Bot mavzu va gapirish tezligiga qarab 8 uslubdan birini tanlaydi.",
        "Бот подберёт один из 8 стилей по теме и темпу речи.",
        "Бот тақырып пен сөйлеу қарқынына сай 8 стильдің бірін таңдайды.",
        "The bot picks one of 8 styles based on topic and speaking pace.",
    ),
    "prd.premium": ("Ekspert videosi uchun. Sekin zoom, muhim so‘z katta va nafis shriftda.", "Для экспертов. Медленный зум, главное слово крупно и изящно.", "Сарапшыға. Баяу жақындау, негізгі сөз ірі әрі әсем қаріппен.", "Expert tips with a slow zoom and the key word large in an elegant face."),
    "prd.viral": ("Tezkor maslahatlar uchun. Bitta juda katta so‘z, tez kadrlar, yengil ovoz effektlari.", "Для быстрых советов. Одно огромное слово, быстрые планы, лёгкие звуки.", "Жылдам кеңестерге. Бір өте үлкен сөз, жылдам кадрлар, жеңіл дыбыстар.", "Quick tips with one huge word, fast shots and light sounds."),
    "prd.podcast": ("Suhbat uchun. Tabiiy pauzalar, sokin oq matn, sekin kamera.", "Для бесед. Естественные паузы, белые фразы, медленная камера.", "Сұхбатқа. Табиғи үзілістер, ақ мәтін, баяу камера.", "Conversations with natural pauses, steady white captions and a slow camera."),
    "prd.cinematic": ("Hikoya uchun. Yumshoq ranglar, sekin kamera, so‘zma-so‘z chiqadigan matn.", "Для историй. Мягкие цвета, медленная камера, текст слово за словом.", "Әңгімеге. Жұмсақ реңктер, баяу камера, сөзбе-сөз шығатын мәтін.", "Storytelling with muted colors, a slow camera and words that appear as you speak."),
    "prd.business": ("Taqdimot uchun. Raqamlar va muhim so‘zlar ikki barobar katta.", "Для презентаций. Цифры и ключевые слова вдвое крупнее.", "Таныстырылымға. Сандар мен негізгі сөздер екі есе үлкен.", "Presentations with numbers and key words twice the size."),
    "prd.vlog": ("Kundalik video uchun. Aytilgan so‘z ortida rangli fon.", "Для влога. Цветная подложка под текущим словом.", "Влогқа. Айтылған сөздің астында түсті фон.", "Daily videos with a colored highlight behind each spoken word."),
    "prd.stories": ("Stories uchun. Yarim shaffof fonda oson o‘qiladigan matn.", "Для сторис. Чёткий текст на полупрозрачном фоне.", "Сториске. Мөлдірлеу фонда анық мәтін.", "Stories with easy-to-read text on a translucent background."),
    "prd.luxury": ("Mahsulot namoyishi uchun. Nafis shrift, katta oltin so‘z, sekin kamera.", "Для показа товаров. Изящный шрифт, крупное золотое слово, медленная камера.", "Өнімді көрсетуге. Әсем қаріп, ірі алтын сөз, баяу камера.", "Product showcases with elegant lettering, one large gold word and a slow camera."),
    # presets
    "pr.reels_dynamic": ("🔥 Dinamik", "🔥 Динамичный", "🔥 Серпінді", "🔥 Dynamic"),
    "pr.pro": ("💎 Pro", "💎 Pro", "💎 Pro", "💎 Pro"),
    "pr.minimal": ("🤍 Minimal", "🤍 Минимал", "🤍 Минимал", "🤍 Minimal"),
    "pr.reels_clean": ("✨ Toza", "✨ Чистый", "✨ Таза", "✨ Clean"),
    "pr.stories_natural": ("💬 Tabiiy", "💬 Естественный", "💬 Табиғи", "💬 Natural"),
    "pr.talking_head": ("🎤 Katta so'z", "🎤 Крупное слово", "🎤 Үлкен сөз", "🎤 Big word"),
    "prd.reels_dynamic": (
        "tez ritm, zoom, karaoke subtitr",
        "быстрый ритм, зум, караоке-субтитры",
        "жылдам ырғақ, зум, караоке субтитр",
        "fast pace, zoom, karaoke subtitles",
    ),
    "prd.pro": (
        "aytilayotgan so'z rangli qutida, zoom, yorqin rang",
        "слово на цветной плашке, зум, яркий цвет",
        "сөз түсті тақтада, зум, жарқын түс",
        "word on a color pill, zoom, vivid color",
    ),
    "prd.minimal": (
        "nafis matn, yumshoq soya, tinch montaj",
        "аккуратный текст, мягкая тень, спокойный монтаж",
        "нәзік мәтін, жұмсақ көлеңке, сабырлы монтаж",
        "neat text, soft shadow, calm edit",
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
        "📥 <b>Navbatda</b> · o'rni: {position}\n<i>{summary}</i>\n\n"
        "Tayyor bo'lishi bilan shu yerga yuboraman.",
        "📥 <b>В очереди</b> · место: {position}\n<i>{summary}</i>\n\n"
        "Пришлю сюда, как только будет готово.",
        "📥 <b>Кезекте</b> · орны: {position}\n<i>{summary}</i>\n\n"
        "Дайын болған соң осында жіберемін.",
        "📥 <b>Queued</b> · position: {position}\n<i>{summary}</i>\n\n"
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
        "🚫 You can create {limit} video per hour. You can send the next one in {wait} min.",
    ),
    "rej.free_day": (
        "🚫 Bugungi bepul videolar ({limit} ta) ishlatildi. Yangilari {hours} soat {minutes} daqiqadan "
        "keyin beriladi (00:00, {zone}).",
        "🚫 Бесплатные видео на сегодня (всего {limit}) уже использованы. Новые будут через {hours} ч "
        "{minutes} мин (в 00:00, {zone}).",
        "🚫 Бүгінгі тегін бейнелер ({limit}) пайдаланылды. Жаңалары {hours} сағ {minutes} минуттан кейін "
        "беріледі (00:00, {zone}).",
        "🚫 Today's free videos ({limit} in total) are used. New ones come in {hours} h {minutes} min "
        "(at 00:00, {zone}).",
    ),
    "rej.daily": (
        "🚫 24 soatda ko‘pi bilan {limit} ta video ishlash mumkin. {hours} soat {minutes} daqiqadan keyin qayta urinib ko‘ring.",
        "🚫 Лимит за 24 часа — {limit} видео. Попробуйте через {hours} ч {minutes} мин.",
        "🚫 24 сағатта ең көбі {limit} бейне жасауға болады. {hours} сағ {minutes} минуттан кейін қайталап көріңіз.",
        "🚫 You can edit up to {limit} videos in 24 hours. Try again in {hours} h {minutes} min.",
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
        "❌ Bu fayl {size:.0f} MB. Hozir bot Telegram orqali {max_mb} MB gacha faylni qabul qila oladi.\n"
        "💡 Videoni «Siqish» (Сжатие) yoqilgan holda yuboring yoki uning Instagram, TikTok yoki "
        "YouTube linkini tashlang.",
        "❌ Этот файл весит {size:.0f} МБ. Сейчас бот может принять через Telegram файл до {max_mb} МБ.\n"
        "💡 Отправьте видео со включённым «Сжатием» или пришлите ссылку на него в Instagram, TikTok "
        "или YouTube.",
        "❌ Бұл файл {size:.0f} МБ. Қазір бот Telegram арқылы {max_mb} МБ-қа дейінгі файлды қабылдай алады.\n"
        "💡 Бейнені «Сығу» қосулы күйде жіберіңіз немесе оның Instagram, TikTok не YouTube "
        "сілтемесін жіберіңіз.",
        "❌ This file is {size:.0f} MB. Right now the bot can take files up to {max_mb} MB through Telegram.\n"
        "💡 Send the video with “Compress” turned on, or send its Instagram, TikTok or YouTube link.",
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
    "cancel.job": ("🚫 Video bekor qilindi.", "🚫 Видео отменено.", "🚫 Бейне болдырылмады.", "🚫 Video cancelled."),
    "cancel.done": (
        "🚫 {n} ta video navbatdan olib tashlandi.",
        "🚫 Удалено из очереди: {n}.",
        "🚫 Кезектен алынып тасталды: {n}.",
        "🚫 Removed from the queue: {n}.",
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
    "st.check": (
        "🔍 Tayyor video tekshirilmoqda", "🔍 Проверяю готовое видео",
        "🔍 Дайын бейне тексерілуде", "🔍 Checking the finished video",
    ),
    "st.repair": (
        "🛠 Muammo topildi, video qayta montaj qilinmoqda", "🛠 Исправляю видео и собираю заново",
        "🛠 Ақау табылды, бейне қайта өңделуде", "🛠 Fixing the video and rendering again",
    ),
    "e.check": (
        "Video qayta montajdan keyin ham tekshiruvdan o‘tmadi. Asl faylni boshqa uslubda sinab ko‘ring.",
        "Видео не прошло проверку после повторного монтажа. Попробуйте другой стиль для исходного файла.",
        "Бейне қайта өңделгеннен кейін де тексеруден өтпеді. Бастапқы файлға басқа стиль қолданып көріңіз.",
        "The video failed verification after a second render. Try a different style with the original file.",
    ),
    "st.send": ("📤 Video yuborilmoqda", "📤 Отправляю видео", "📤 Бейне жіберілуде", "📤 Sending the video"),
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
        "📝 <b>Post uchun tayyor matn</b> — pastdagi matnni bir bosishda nusxalang:",
        "📝 <b>Готовый текст для поста</b> — скопируйте текст ниже одним нажатием:",
        "📝 <b>Постқа дайын мәтін</b> — көшіру үшін төмендегі мәтінді басыңыз:",
        "📝 <b>Ready post caption</b> — tap the block below to copy it:",
    ),
    "done.status": (
        "✅ <b>#{n}</b> tayyor · {summary}",
        "✅ <b>#{n}</b> готово · {summary}",
        "✅ <b>#{n}</b> дайын · {summary}",
        "✅ <b>#{n}</b> done · {summary}",
    ),
    "done.status_plain": (
        "✅ <b>Tayyor</b> · {summary}",
        "✅ <b>Готово</b> · {summary}",
        "✅ <b>Дайын</b> · {summary}",
        "✅ <b>Done</b> · {summary}",
    ),
    "timeout": (
        "⏱ Vaqt limiti ({limit} s) tugadi. Qisqaroq video yuboring.",
        "⏱ Превышен лимит времени ({limit} сек). Отправьте видео покороче.",
        "⏱ Уақыт шегі ({limit} сек) бітті. Қысқарақ бейне жіберіңіз.",
        "⏱ Time limit ({limit} s) exceeded. Please send a shorter video.",
    ),
    "e.crashed": (
        "❌ Bu video ikki marta botni to'xtatib qo'ydi (kompyuter xotirasi yetmadi). "
        "Qisqaroq yoki kichikroq sifatdagi video yuboring.",
        "❌ Это видео дважды остановило бота (не хватило памяти компьютера). "
        "Отправьте видео покороче или в меньшем качестве.",
        "❌ Бұл бейне ботты екі рет тоқтатып тастады (компьютер жадысы жетпеді). "
        "Қысқарақ не сапасы төменірек бейне жіберіңіз.",
        "❌ This video stopped the bot twice (the computer ran out of memory). "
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
        "Telegram bu faylni botga bermadi: {max_mb} MB dan katta. Videoni «Siqish» yoqilgan holda "
        "yuboring yoki linkini tashlang.",
        "Telegram не отдал боту этот файл: он больше {max_mb} МБ. Отправьте видео со «Сжатием» "
        "или пришлите ссылку.",
        "Telegram бұл файлды ботқа бермеді: {max_mb} МБ-тан үлкен. Бейнені «Сығу» қосулы күйде "
        "жіберіңіз немесе сілтемесін жіберіңіз.",
        "Telegram didn't give the bot this file: it's over {max_mb} MB. Send the video with “Compress” "
        "on, or send its link.",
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
    # Admin menu: shown only in admins' own chats (menu.py).
    "cmd.stats": ("Statistika", "Статистика", "Статистика", "Statistics"),
    "cmd.users": ("Foydalanuvchilar", "Пользователи", "Пайдаланушылар", "Users"),
    "cmd.invites": ("Takliflar reytingi", "Рейтинг приглашений", "Шақырулар рейтингі", "Invite leaderboard"),
    "cmd.bonus": ("Bonus video berish", "Подарить бонусные видео", "Бонус бейне беру", "Give bonus videos"),
    "cmd.fails": ("Xato bo'lgan videolar", "Видео с ошибками", "Қатесі бар бейнелер", "Failed videos"),
    "cmd.broadcast": ("Hammaga xabar yuborish", "Рассылка всем", "Барлығына хабарлама", "Message everyone"),
    "cmd.ai": ("AI holati", "Состояние AI", "AI күйі", "AI status"),
    "cmd.ytdlp": ("Link yuklovchi holati", "Загрузчик по ссылкам", "Сілтеме жүктегіш күйі", "Link downloader status"),
    "cmd.cookies": ("Instagram/TikTok cookie", "Cookie для Instagram/TikTok", "Instagram/TikTok cookie", "Instagram/TikTok cookies"),
    "cmd.version": ("Bot versiyasi", "Версия бота", "Бот нұсқасы", "Bot version"),
    "cmd.update": ("Botni yangilash", "Обновить бота", "Ботты жаңарту", "Update the bot"),
    "cmd.restart": ("Botni qayta ishga tushirish", "Перезапустить бота", "Ботты қайта іске қосу", "Restart the bot"),
    "cmd.camera": ("Ilovadan video qabul qilish", "Приём видео из приложения", "Қосымшадан бейне қабылдау", "Videos from the app"),
    "cmd.server": ("Botni doim yoniq serverga ko'chirish", "Перенести бота на сервер", "Ботты серверге көшіру", "Move the bot to a server"),
    "cmd.setkey": ("Kalitlarni .env ga yozish", "Записать ключи в .env", "Кілттерді .env-ке жазу", "Set keys in .env"),
    # --- downloads from a link (downloader.py, link_bot.py) ---------------------
    "dl.working": (
        "⏳ Videoni yuklab olyapman...",
        "⏳ Скачиваю видео...",
        "⏳ Бейнені жүктеп жатырмын...",
        "⏳ Downloading the video...",
    ),
    "dl.queued": (
        "⏳ Navbatdasiz: oldingizda {n} ta link. Tez orada yuklayman.",
        "⏳ Вы в очереди: перед вами {n} ссылок. Скоро скачаю.",
        "⏳ Кезектесіз: алдыңызда {n} сілтеме. Жақында жүктеймін.",
        "⏳ You're in line: {n} link(s) ahead of you. Starting soon.",
    ),
    "dl.compress": (
        "🗜 Video katta, Telegramga sig'ishi uchun siqyapman...",
        "🗜 Видео большое, сжимаю, чтобы поместилось в Telegram...",
        "🗜 Бейне үлкен, Telegram-ға сыюы үшін сығып жатырмын...",
        "🗜 The video is large, compressing it to fit Telegram...",
    ),
    "dl.convert": (
        "🔄 Telegram'da ochilishi uchun formatini o'zgartiryapman...",
        "🔄 Перевожу в формат, который открывается в Telegram...",
        "🔄 Telegram-да ашылуы үшін форматын өзгертіп жатырмын...",
        "🔄 Converting it to a format Telegram can play...",
    ),
    "dl.progress": (
        "⏳ Yuklab olyapman: {pct}%",
        "⏳ Скачиваю: {pct}%",
        "⏳ Жүктеп жатырмын: {pct}%",
        "⏳ Downloading: {pct}%",
    ),
    # In the app's list (app_links.py): next to a percent, no "..." and no emoji.
    "dl.app_queued": ("Yuklash navbatida", "В очереди на скачивание", "Жүктеу кезегінде", "Waiting to download"),
    "dl.app_download": ("Yuklab olyapman", "Скачиваю", "Жүктеп жатырмын", "Downloading"),
    "dl.app_convert": ("Formatini o'zgartiryapman", "Меняю формат", "Форматын өзгертіп жатырмын", "Converting"),
    "dl.app_compress": ("Hajmini kichraytiryapman", "Уменьшаю размер", "Көлемін кішірейтіп жатырмын", "Making it smaller"),
    "dl.no_link": (
        "Bu yerda link yo'q. Videoning linkini nusxalab, shu yerga qo'ying.",
        "Здесь нет ссылки. Скопируйте ссылку на видео и вставьте её сюда.",
        "Мұнда сілтеме жоқ. Бейненің сілтемесін көшіріп, осында қойыңыз.",
        "There is no link here. Copy the video's link and paste it here.",
    ),
    "dl.caption": ("📥 {platform}", "📥 {platform}", "📥 {platform}", "📥 {platform}"),
    "dl.btn_edit": ("✂️ Montaj qilish", "✂️ Смонтировать", "✂️ Монтаждау", "✂️ Edit this video"),
    "dl.unsupported": (
        "🔗 Bu saytdan video yuklay olmayman.\nIshlaydi: {sites}.",
        "🔗 С этого сайта скачать не могу.\nРаботает: {sites}.",
        "🔗 Бұл сайттан бейне жүктей алмаймын.\nЖұмыс істейді: {sites}.",
        "🔗 I can't download from this site.\nSupported: {sites}.",
    ),
    "dl.busy": (
        "⏳ Oldingi linkingiz hali yuklanyapti. Tugagach, keyingisini yuboring.",
        "⏳ Ваша прошлая ссылка ещё скачивается. Пришлите следующую после неё.",
        "⏳ Алдыңғы сілтемеңіз әлі жүктеліп жатыр. Ол біткен соң келесісін жіберіңіз.",
        "⏳ Your previous link is still downloading. Send the next one after it.",
    ),
    "dl.hourly": (
        "🚫 Soatiga {limit} ta link yuklash mumkin. Keyingisini {wait} daqiqadan so'ng yuboring.",
        "🚫 Можно скачать {limit} ссылок в час. Следующую можно через {wait} мин.",
        "🚫 Сағатына {limit} сілтеме жүктеуге болады. Келесісін {wait} минуттан соң жіберіңіз.",
        "🚫 You can download {limit} links per hour. Send the next one in {wait} min.",
    ),
    "dl.queue_full": (
        "😔 Hozir yuklash navbati to'la. Bir necha daqiqadan keyin qayta yuboring.",
        "😔 Очередь загрузок сейчас заполнена. Пришлите ссылку через пару минут.",
        "😔 Жүктеу кезегі қазір толы. Бірнеше минуттан соң қайта жіберіңіз.",
        "😔 The download queue is full right now. Please resend the link in a few minutes.",
    ),
    "dl.off": (
        "🔧 Link orqali yuklash hozir vaqtincha ishlamayapti. Keyinroq urinib ko'ring.",
        "🔧 Скачивание по ссылке временно не работает. Попробуйте позже.",
        "🔧 Сілтеме арқылы жүктеу уақытша істемейді. Кейінірек көріңіз.",
        "🔧 Downloading from links is temporarily unavailable. Please try later.",
    ),
    "dl.e.private": (
        "🔒 Bu video yopiq (private) akkauntda. Faqat ochiq videolarni yuklay olaman.",
        "🔒 Это видео в закрытом аккаунте. Скачиваю только открытые видео.",
        "🔒 Бұл бейне жабық аккаунтта. Тек ашық бейнелерді жүктей аламын.",
        "🔒 This video is on a private account. I can only download public videos.",
    ),
    "dl.e.login": (
        "😔 {platform} hozir bu videoni bermayapti (vaqtincha cheklov). "
        "Bir necha daqiqadan keyin qayta urinib ko'ring yoki videoni fayl qilib yuboring.",
        "😔 {platform} сейчас не отдаёт это видео (временное ограничение). "
        "Попробуйте через пару минут или пришлите видео файлом.",
        "😔 {platform} қазір бұл бейнені бермей тұр (уақытша шектеу). "
        "Бірнеше минуттан соң қайталаңыз немесе бейнені файл етіп жіберіңіз.",
        "😔 {platform} is not giving out this video right now (a temporary limit). "
        "Try again in a few minutes or send the video as a file.",
    ),
    "dl.e.rate_limited": (
        "😔 {platform} juda ko'p so'rov deyapti. Bir necha daqiqadan keyin qayta yuboring.",
        "😔 {platform} ограничивает число запросов. Пришлите ссылку через пару минут.",
        "😔 {platform} сұраныс тым көп дейді. Бірнеше минуттан соң қайта жіберіңіз.",
        "😔 {platform} says there are too many requests. Resend the link in a few minutes.",
    ),
    "dl.e.unavailable": (
        "❌ Video topilmadi: o'chirilgan yoki link noto'g'ri.",
        "❌ Видео не найдено: удалено или ссылка неверная.",
        "❌ Бейне табылмады: өшірілген немесе сілтеме қате.",
        "❌ Video not found: it was deleted or the link is wrong.",
    ),
    "dl.e.no_video": (
        "🖼 Bu linkda video yo'q (faqat rasm yoki matn).",
        "🖼 По этой ссылке нет видео (только фото или текст).",
        "🖼 Бұл сілтемеде бейне жоқ (тек сурет не мәтін).",
        "🖼 There's no video at this link (only photos or text).",
    ),
    "dl.e.too_long": (
        "⏱ Video juda uzun yoki jonli efir. {max_dur} gacha bo'lgan videolarni yuklayman.",
        "⏱ Видео слишком длинное или это прямой эфир. Скачиваю видео до {max_dur}.",
        "⏱ Бейне тым ұзақ немесе тікелей эфир. {max_dur} дейінгі бейнелерді жүктеймін.",
        "⏱ The video is too long or it's a live stream. I download videos up to {max_dur}.",
    ),
    "dl.e.live": (
        "📡 Bu jonli efir. Efir tugagach, yozuvini yuboring.",
        "📡 Это прямой эфир. Пришлите запись после окончания.",
        "📡 Бұл тікелей эфир. Эфир біткен соң жазбасын жіберіңіз.",
        "📡 This is a live stream. Send the recording once it ends.",
    ),
    "dl.e.too_big": (
        "📦 Video Telegramga sig'maydigan darajada katta, siqsam ham bo'lmadi.",
        "📦 Видео слишком большое для Telegram, даже после сжатия.",
        "📦 Бейне Telegram үшін тым үлкен, сыққанда да болмады.",
        "📦 The video is too big for Telegram, even after compressing.",
    ),
    "dl.e.unsupported": (
        "🔗 Bu linkni ocholmadim. Videoning to'liq linkini yuboring.\nIshlaydi: {sites}.",
        "🔗 Не удалось открыть ссылку. Пришлите полную ссылку на видео.\nРаботает: {sites}.",
        "🔗 Сілтемені аша алмадым. Бейненің толық сілтемесін жіберіңіз.\nЖұмыс істейді: {sites}.",
        "🔗 I couldn't open this link. Send the full link to the video.\nSupported: {sites}.",
    ),
    "dl.e.network": (
        "📶 {platform} bilan aloqa uzildi. Bir ozdan keyin qayta yuboring.",
        "📶 Не удалось связаться с {platform}. Пришлите ссылку чуть позже.",
        "📶 {platform} байланысы үзілді. Сәл кейінірек қайта жіберіңіз.",
        "📶 Couldn't reach {platform}. Please resend the link a bit later.",
    ),
    "dl.e.timeout": (
        "⌛ Yuklash juda uzoq cho'zildi. Keyinroq qayta urinib ko'ring.",
        "⌛ Загрузка заняла слишком много времени. Попробуйте позже.",
        "⌛ Жүктеу тым ұзаққа созылды. Кейінірек қайталаңыз.",
        "⌛ The download took too long. Please try again later.",
    ),
    "dl.e.other": (
        "😔 Videoni yuklab bo'lmadi. Birozdan keyin qayta urinib ko'ring.",
        "😔 Не удалось скачать видео. Попробуйте ещё раз чуть позже.",
        "😔 Бейнені жүктеу мүмкін болмады. Сәл кейін қайталаңыз.",
        "😔 Couldn't download the video. Please try again a bit later.",
    ),
    # --- Bringing people back (retention.py) -------------------------------------
    "broadcast.update": (
        "🚀 Bot yangilandi!\n\n8 ta yangi montaj uslubi qo‘shildi. Subtitrlar endi yanada aniqroq. "
        "Video yuborib, sinab ko‘ring!",
        "🚀 Бот обновился!\n\nДобавили 8 новых стилей монтажа, а субтитры стали точнее. "
        "Отправьте видео и попробуйте!",
        "🚀 Бот жаңарды!\n\nМонтаждың 8 жаңа стилі қосылды. Субтитрлер де дәлірек бола түсті. "
        "Видео жіберіп, байқап көріңіз!",
        "🚀 We’ve updated the bot!\n\nTry 8 new editing styles and more accurate subtitles. "
        "Send a video to see what’s new!",
    ),
    "rm.first": (
        "👋 Salom! Botni ochgan edingiz, lekin hali birorta video montaj qilinmadi.\n\n"
        "Gapirib turgan istalgan videoni yuboring — pauza va «eee»larni kesaman, subtitr qo'shaman "
        "va Reels formatiga keltiraman. Bir daqiqalik video ham kifoya.",
        "👋 Привет! Вы открыли бота, но ещё не смонтировали ни одного видео.\n\n"
        "Пришлите любое видео, где вы говорите, — вырежу паузы и «эээ», добавлю субтитры "
        "и приведу к формату Reels. Хватит и минутного ролика.",
        "👋 Сәлем! Ботты ашқансыз, бірақ әлі бір де бір бейне монтаждалмады.\n\n"
        "Сөйлеп тұрған кез келген бейнені жіберіңіз — үзілістер мен «эээ»-ні қиямын, субтитр қосамын "
        "және Reels форматына келтіремін. Бір минуттық бейне де жеткілікті.",
        "👋 Hi! You opened the bot but haven't edited a video yet.\n\n"
        "Send any video of you talking — I'll cut the pauses and “umm”s, add subtitles "
        "and fit it to the Reels format. A one-minute clip is enough.",
    ),
    "rm.idle": (
        "🎬 Yangi video tayyormi?\n\nYuboring — pauza va «eee»larni kesib, subtitr qo'shib beraman.",
        "🎬 Есть новое видео?\n\nПрисылайте — вырежу паузы и «эээ», добавлю субтитры.",
        "🎬 Жаңа бейне дайын ба?\n\nЖіберіңіз — үзілістер мен «эээ»-ні қиып, субтитр қосып беремін.",
        "🎬 Got a new video?\n\nSend it — I'll cut the pauses and “umm”s and add subtitles.",
    ),
    "rm.tip": ("💡 {tip}", "💡 {tip}", "💡 {tip}", "💡 {tip}"),
    "tip.link": (
        "Instagram, TikTok yoki YouTube linkini yuborsangiz, videoni yuklab beraman.",
        "Пришлите ссылку из Instagram, TikTok или YouTube — скачаю видео.",
        "Instagram, TikTok не YouTube сілтемесін жіберсеңіз, бейнені жүктеп беремін.",
        "Send an Instagram, TikTok or YouTube link and I'll download the video.",
    ),
    "tip.settings": (
        "/settings orqali yoqqan uslubingizni bir marta saqlang — keyin har videoda shu ishlatiladi.",
        "Сохраните любимый стиль в /settings — он будет применяться к каждому видео.",
        "Ұнаған стильді /settings арқылы бір рет сақтаңыз — содан кейін әр бейнеде қолданылады.",
        "Save your favourite style once in /settings and every video will use it.",
    ),
    "tip.round": (
        "Dumaloq video (krug) yuborsangiz ham montaj qilaman.",
        "Круглые видеосообщения (кружки) тоже монтирую.",
        "Дөңгелек бейнехабарды (кружок) да монтаждаймын.",
        "Round video messages work too.",
    ),
    "tip.reedit": (
        "Tayyor video ostidagi «🔁 Boshqa uslubda» tugmasi o'sha videoni qayta yubormasdan boshqa uslubda qiladi.",
        "Кнопка «🔁 В другом стиле» под готовым видео переделает его, не загружая заново.",
        "Дайын бейне астындағы «🔁 Басқа стильде» батырмасы оны қайта жүктемей басқа стильде жасайды.",
        "The “🔁 Another style” button under a finished video redoes it without uploading again.",
    ),
    "tip.invite": (
        "Do'stingizni taklif qiling: ikkalangizga +{bonus} tadan bonus video. /invite",
        "Пригласите друга: вам обоим по +{bonus} бонусных видео. /invite",
        "Досыңызды шақырыңыз: екеуіңізге де +{bonus} бонус бейнеден. /invite",
        "Invite a friend: you both get +{bonus} bonus videos. /invite",
    ),
    "rm.btn_off": (
        "🔕 Eslatmalarni o'chirish", "🔕 Отключить напоминания", "🔕 Еске салуды өшіру", "🔕 Turn off reminders",
    ),
    "rm.off": (
        "🔕 Eslatmalar o'chirildi. Qayta yoqish: /notify",
        "🔕 Напоминания отключены. Включить снова: /notify",
        "🔕 Еске салу өшірілді. Қайта қосу: /notify",
        "🔕 Reminders are off. Turn them back on: /notify",
    ),
    "rm.on": (
        "🔔 Eslatmalar yoqildi: uzoq vaqt video yubormasangiz, kamdan-kam eslatib turaman. O'chirish: /notify",
        "🔔 Напоминания включены: если долго не будет видео, изредка напомню. Отключить: /notify",
        "🔔 Еске салу қосылды: ұзақ уақыт бейне жібермесеңіз, анда-санда еске саламын. Өшіру: /notify",
        "🔔 Reminders are on: if you don't send a video for a long time, I'll remind you now and then. "
        "Turn off: /notify",
    ),
    "inv.text": (
        "👥 <b>Do'stlarni taklif qiling</b>\n\n"
        "Shu havolani do'stingizga yuboring. U botda hali birorta video qilmagan bo'lsa, shu havola orqali kirganda unga darhol "
        "<b>+{bonus} bonus video</b> beriladi. U birinchi videosini montaj qilgach, sizga ham "
        "<b>+{bonus} bonus video</b> qo'shiladi.\n"
        "Bonus videolar kunlik bepul videolar tugaganda ishlatiladi, muddati yo'q.\n\n"
        "🔗 {link}\n\n"
        "Taklif qilganlaringiz: {joined} · video qilganlar: {done}\n🎁 Bonus videolaringiz: {left}",
        "👥 <b>Приглашайте друзей</b>\n\n"
        "Отправьте эту ссылку другу. Если он ещё не делал в боте ни одного видео, по этой ссылке он сразу получит "
        "<b>+{bonus} бонусных видео</b>. Когда он смонтирует первое видео, вы тоже получите "
        "<b>+{bonus} бонусных видео</b>.\n"
        "Бонусные видео тратятся после бесплатных видео на день и не сгорают.\n\n"
        "🔗 {link}\n\n"
        "Вы пригласили: {joined} · смонтировали видео: {done}\n🎁 Ваши бонусные видео: {left}",
        "👥 <b>Достарыңызды шақырыңыз</b>\n\n"
        "Осы сілтемені досыңызға жіберіңіз. Ол ботта әлі бірде-бір бейне жасамаған болса, осы сілтеме арқылы кіргенде оған бірден "
        "<b>+{bonus} бонус бейне</b> беріледі. Ол алғашқы бейнесін монтаждаған соң, сізге де "
        "<b>+{bonus} бонус бейне</b> қосылады.\n"
        "Бонус бейнелер күндік тегін бейнелер біткенде жұмсалады, мерзімі жоқ.\n\n"
        "🔗 {link}\n\n"
        "Шақырғандарыңыз: {joined} · бейне жасағандар: {done}\n🎁 Бонус бейнелеріңіз: {left}",
        "👥 <b>Invite friends</b>\n\n"
        "Send this link to a friend. If they haven't edited a video in the bot yet, they get "
        "<b>+{bonus} bonus videos</b> right away. When they edit their first video, you get "
        "<b>+{bonus} bonus videos</b> too.\n"
        "Bonus videos are used after your free videos of the day and don't expire.\n\n"
        "🔗 {link}\n\n"
        "You invited: {joined} · edited a video: {done}\n🎁 Your bonus videos: {left}",
    ),
    "inv.hint": (
        "🎁 Do'stingizni taklif qiling, ikkalangizga +{bonus} tadan bonus video: /invite",
        "🎁 Пригласите друга, вам обоим по +{bonus} бонусных видео: /invite",
        "🎁 Досыңызды шақырыңыз, екеуіңізге де +{bonus} бонус бейнеден: /invite",
        "🎁 Invite a friend and you both get +{bonus} bonus videos: /invite",
    ),
    "bonus.used": (
        "🎁 1 ta bonus video ishlatildi, qoldi: {left}.",
        "🎁 Использовано 1 бонусное видео, осталось: {left}.",
        "🎁 1 бонус бейне жұмсалды, қалды: {left}.",
        "🎁 1 bonus video used, {left} left.",
    ),
    # Sent when an admin gives bonus videos with /bonus (bonus_bot.py).
    "bonus.gift": (
        "🎁 Sizga <b>{videos} ta bonus video</b> berildi!\n\n<b>Nima uchun:</b> {reason}\n\n"
        "Endi bonus videolaringiz: {total}. Kunlik bepul videolar tugaganda o'zi ishlatiladi.",
        "🎁 Вам начислены бонусные видео: <b>+{videos}</b>!\n\n<b>За что:</b> {reason}\n\n"
        "Теперь у вас бонусных видео: {total}. Они тратятся сами после бесплатных видео на день.",
        "🎁 Сізге <b>{videos} бонус бейне</b> берілді!\n\n<b>Не үшін:</b> {reason}\n\n"
        "Енді бонус бейнелеріңіз: {total}. Күндік тегін бейнелер біткенде өзі жұмсалады.",
        "🎁 Bonus videos for you: <b>+{videos}</b>!\n\n<b>Why:</b> {reason}\n\n"
        "Your bonus videos now: {total}. They are used automatically after your free videos of the day.",
    ),
    "bonus.start_left": (
        "🎁 Sizda {left} ta bonus video bor (kunlik bepul videolar tugaganda ishlatiladi). Ko'proq: /invite",
        "🎁 У вас {left} бонусных видео (тратятся после бесплатных видео на день). Ещё: /invite",
        "🎁 Сізде {left} бонус бейне бар (күндік тегін бейнелер біткенде жұмсалады). Тағы: /invite",
        "🎁 You have {left} bonus videos (used after your free videos of the day). More: /invite",
    ),
    "inv.plain": (
        "👥 Botni do'stlaringizga ulashing:\n\n🔗 {link}",
        "👥 Поделитесь ботом с друзьями:\n\n🔗 {link}",
        "👥 Ботты достарыңызбен бөлісіңіз:\n\n🔗 {link}",
        "👥 Share the bot with your friends:\n\n🔗 {link}",
    ),
    "inv.share": (
        "🎁 Senga {bonus} ta BEPUL video montaj sovg'a! Bot Reels va Stories videolaringni o'zi montaj "
        "qiladi: pauzalarni kesadi, chiroyli subtitr qo'shadi. Ulgur: havolani bos va birinchi videongni "
        "hoziroq montaj qil!",
        "🎁 Тебе {bonus} БЕСПЛАТНЫХ монтажа видео в подарок! Бот сам смонтирует твои Reels и Stories: "
        "вырежет паузы, добавит красивые субтитры. Успей: жми на ссылку и смонтируй первое видео прямо "
        "сейчас!",
        "🎁 Саған {bonus} ТЕГІН бейне монтажы сыйлыққа! Бот Reels пен Stories бейнелеріңді өзі монтаждайды: "
        "үзілістерді қияды, әдемі субтитр қосады. Үлгер: сілтемені бас та, алғашқы бейнеңді дәл қазір "
        "монтаждат!",
        "🎁 {bonus} FREE video edits for you! This bot edits your Reels and Stories by itself: cuts the "
        "pauses, adds great-looking subtitles. Hurry: tap the link and get your first video edited right "
        "now!",
    ),
    "inv.share_plain": (
        "Reels va Stories videolarni o'zi montaj qiladigan bot: pauzalarni kesadi, subtitr qo'shadi.",
        "Бот, который сам монтирует Reels и Stories: режет паузы, добавляет субтитры.",
        "Reels пен Stories бейнелерін өзі монтаждайтын бот: үзілістерді қияды, субтитр қосады.",
        "A bot that edits Reels and Stories for you: cuts pauses, adds subtitles.",
    ),
    "inv.gift": (
        "🎁 Do'stingiz sizga <b>{bonus} ta bepul video</b> sovg'a qildi! Ulguring: videongizni hoziroq "
        "yuboring, montaj qilib beraman.",
        "🎁 Друг подарил вам <b>{bonus} бесплатных видео</b>! Успейте: пришлите видео прямо сейчас, "
        "я смонтирую.",
        "🎁 Досыңыз сізге <b>{bonus} тегін бейне</b> сыйлады! Үлгеріңіз: бейнеңізді дәл қазір жіберіңіз, "
        "монтаждап беремін.",
        "🎁 Your friend gave you <b>{bonus} free videos</b>! Don't wait: send your video now and I'll "
        "edit it.",
    ),
    "inv.btn_share": ("📤 Do'stga yuborish", "📤 Отправить другу", "📤 Досқа жіберу", "📤 Send to a friend"),
    "inv.reward": (
        "🎉 Siz taklif qilgan do'stingiz birinchi videosini tayyorladi! Sizga <b>+{bonus} bonus video</b> "
        "qo'shildi (jami {total}). Kunlik bepul videolar tugaganda o'zi ishlatiladi.",
        "🎉 Приглашённый вами друг смонтировал первое видео! Вам добавлено <b>+{bonus} бонусных видео</b> "
        "(всего {total}). Они тратятся сами после бесплатных видео на день.",
        "🎉 Сіз шақырған досыңыз алғашқы бейнесін жасады! Сізге <b>+{bonus} бонус бейне</b> қосылды "
        "(барлығы {total}). Күндік тегін бейнелер біткенде өзі жұмсалады.",
        "🎉 The friend you invited edited their first video! You got <b>+{bonus} bonus videos</b> "
        "(total {total}). They are used automatically after your free videos of the day.",
    ),
    "subedit.open": (
        "✏️ Subtitrni tuzatish", "✏️ Исправить субтитры", "✏️ Субтитрді түзету", "✏️ Edit subtitles",
    ),
    "subedit.pick": (
        "Parcha raqamini tanlang. Bir nechta joyni tuzatib, videoni bir marta yangilashingiz mumkin.",
        "Выберите номер фразы. Можно исправить несколько фраз и обновить видео один раз.",
        "Үзінді нөмірін таңдаңыз. Бірнеше үзіндіні түзетіп, бейнені бір рет жаңарта аласыз.",
        "Choose a passage by number. You can fix several passages before updating the video.",
    ),
    "subedit.prompt": (
        "Matnni bosib nusxalang. Tuzatilgan parchani to‘liq shu xabarga javob qilib yuboring.",
        "Нажмите на текст, чтобы скопировать. Отправьте всю исправленную фразу в ответ на это сообщение.",
        "Мәтінді басып көшіріңіз. Түзетілген үзіндіні осы хабарға жауап ретінде толық жіберіңіз.",
        "Tap the text to copy it. Reply to this message with the full corrected passage.",
    ),
    "subedit.invalid": (
        "Parchani qayta yuboring. Ko‘pi bilan {words} ta so‘z va {chars} ta belgi kiriting.",
        "Пришлите фразу ещё раз. Не больше {words} слов и {chars} символов.",
        "Үзіндіні қайта жіберіңіз. Ең көбі {words} сөз және {chars} таңба енгізіңіз.",
        "Send the passage again, using up to {words} words and {chars} characters.",
    ),
    "subedit.undo": ("↩️ Asliga qaytarish", "↩️ Вернуть исходный текст", "↩️ Бастапқы мәтінге қайтару", "↩️ Restore original"),
    "subedit.render": (
        "🎬 Videoni yangilash · {n} ta tuzatish", "🎬 Обновить видео · правок {n}",
        "🎬 Бейнені жаңарту · {n} түзету", "🎬 Update video · {n} edits",
    ),
    "subedit.expired": (
        "Tahrir oynasi yopilgan. Video ostidagi «Subtitrni tuzatish» tugmasini qayta bosing.",
        "Редактор закрыт. Снова нажмите «Исправить субтитры» под видео.",
        "Редактор жабылды. Бейне астындағы «Субтитрді түзету» батырмасын қайта басыңыз.",
        "The editor has closed. Tap Edit subtitles under the video again.",
    ),
    # For the app: the page marks the line, this says what is wrong with it.
    "subedit.bad_line": (
        "Bu parchada ko‘pi bilan {words} ta so‘z va {chars} ta belgi bo‘lishi mumkin, bo‘sh ham qolmasin.",
        "В этой фразе может быть не больше {words} слов и {chars} символов, и она не должна быть пустой.",
        "Бұл үзіндіде ең көбі {words} сөз бен {chars} таңба болуы мүмкін, бос та қалмасын.",
        "This passage can have up to {words} words and {chars} characters, and it can't be empty.",
    ),
    "subedit.unavailable": (
        "Subtitrni tahrirlash muddati tugagan. Asl videoni qayta yuboring.",
        "Срок редактирования истёк. Пришлите исходное видео ещё раз.",
        "Түзету мерзімі аяқталды. Бастапқы бейнені қайта жіберіңіз.",
        "The editing window has expired. Send the original video again.",
    ),
    "btn.reedit": ("🔁 Boshqa uslubda", "🔁 В другом стиле", "🔁 Басқа стильде", "🔁 Another style"),
    "btn.invite": ("👥 Do'stga ulashish", "👥 Поделиться", "👥 Бөлісу", "👥 Share with a friend"),
    "cmd.invite": (
        "Do'st taklif qilish: ikkalangizga bonus video",
        "Пригласить друга: бонусные видео вам обоим",
        "Досты шақыру: екеуіңізге бонус бейне",
        "Invite a friend: bonus videos for you both",
    ),
    # --- Telegram Stars video packs (payments.py) ----------------------------
    "cmd.buy": ("Video paket sotib olish (⭐ Stars)", "Купить пакет видео (⭐ Stars)",
                "Бейне пакетін сатып алу (⭐ Stars)", "Buy a video pack (⭐ Stars)"),
    "cmd.payments": ("Stars to'lovlari", "Платежи Stars", "Stars төлемдері", "Stars payments"),
    "pay.btn": ("{videos} ta video — {stars} ⭐", "{videos} видео — {stars} ⭐",
                "{videos} бейне — {stars} ⭐", "{videos} videos — {stars} ⭐"),
    "pay.menu": (
        "⭐ <b>Video paketlar</b>\nBepul limit tugaganda paketdagi videolar ishlatiladi.\n"
        "Sizda hozir: <b>{left}</b> ta video.\n",
        "⭐ <b>Пакеты видео</b>\nКогда бесплатный лимит закончился, тратятся видео из пакета.\n"
        "У вас сейчас: <b>{left}</b> видео.\n",
        "⭐ <b>Бейне пакеттері</b>\nТегін шек біткенде пакеттегі бейнелер жұмсалады.\n"
        "Сізде қазір: <b>{left}</b> бейне.\n",
        "⭐ <b>Video packs</b>\nPack videos are used when your free limit is reached.\n"
        "You have: <b>{left}</b> videos.\n",
    ),
    "pay.menu_note": (
        "To'lov Telegram Stars bilan, bot ichida. Video xato bilan tugasa yoki bekor qilinsa, u qaytariladi. "
        "Shartlar: /terms · Yordam: /paysupport",
        "Оплата в Telegram Stars, прямо в боте. Если видео завершилось ошибкой или отменено, оно "
        "возвращается. Условия: /terms · Помощь: /paysupport",
        "Төлем Telegram Stars арқылы, бот ішінде. Бейне қатемен аяқталса не тоқтатылса, ол қайтарылады. "
        "Шарттар: /terms · Көмек: /paysupport",
        "You pay with Telegram Stars, right in the bot. A video that fails or is cancelled is given back. "
        "Terms: /terms · Help: /paysupport",
    ),
    "pay.hint": (
        "⭐ Kutmasdan davom etish uchun: /buy ({videos} ta video {stars} Stars)",
        "⭐ Чтобы не ждать: /buy ({videos} видео за {stars} Stars)",
        "⭐ Күтпей жалғастыру үшін: /buy ({videos} бейне {stars} Stars)",
        "⭐ To go on without waiting: /buy ({videos} videos for {stars} Stars)",
    ),
    "pay.start": (
        "⭐ Ko'proq video kerakmi? /buy — Telegram Stars bilan video paketlar.",
        "⭐ Нужно больше видео? /buy — пакеты видео за Telegram Stars.",
        "⭐ Көбірек бейне керек пе? /buy — Telegram Stars арқылы бейне пакеттері.",
        "⭐ Need more videos? /buy — video packs for Telegram Stars.",
    ),
    "pay.start_left": (
        "⭐ Paketingizda {left} ta video bor (bepul limit tugaganda ishlatiladi). /buy",
        "⭐ В вашем пакете {left} видео (тратятся после бесплатного лимита). /buy",
        "⭐ Пакетіңізде {left} бейне бар (тегін шек біткен соң жұмсалады). /buy",
        "⭐ You have {left} pack videos (used after the free limit). /buy",
    ),
    "pay.off": (
        "Hozircha sotib olish o'chirilgan.",
        "Покупка сейчас отключена.",
        "Қазір сатып алу өшірулі.",
        "Buying is turned off for now.",
    ),
    "pay.gone": (
        "Bu paket endi sotilmaydi. /buy dan qaytadan tanlang.",
        "Этот пакет больше не продаётся. Выберите заново в /buy.",
        "Бұл пакет енді сатылмайды. /buy ішінен қайта таңдаңыз.",
        "This pack is no longer on sale. Pick again in /buy.",
    ),
    "pay.title": ("{videos} ta video montaj", "{videos} видео монтажа", "{videos} бейне монтаж", "{videos} video edits"),
    "pay.desc": (
        "{videos} ta video montaj. Bepul limit tugaganda ishlatiladi, muddati yo'q.",
        "{videos} монтажей видео. Тратятся, когда закончился бесплатный лимит, без срока действия.",
        "{videos} бейне монтажы. Тегін шек біткенде жұмсалады, мерзімі жоқ.",
        "{videos} video edits. Used when your free limit is reached; they don't expire.",
    ),
    "pay.done": (
        "✅ To'lov qabul qilindi! <b>+{videos}</b> ta video qo'shildi. Sizda hozir: <b>{left}</b> ta.\n"
        "Video yuboravering.",
        "✅ Оплата получена! Добавлено <b>+{videos}</b> видео. У вас сейчас: <b>{left}</b>.\n"
        "Присылайте видео.",
        "✅ Төлем қабылданды! <b>+{videos}</b> бейне қосылды. Сізде қазір: <b>{left}</b>.\n"
        "Бейне жібере беріңіз.",
        "✅ Payment received! <b>+{videos}</b> videos added. You have: <b>{left}</b>.\n"
        "Send your video.",
    ),
    "pay.used": (
        "⭐ Paketdan 1 ta video ishlatildi, qoldi: {left}.",
        "⭐ Из пакета использовано 1 видео, осталось: {left}.",
        "⭐ Пакеттен 1 бейне жұмсалды, қалды: {left}.",
        "⭐ 1 pack video used, {left} left.",
    ),
    "pay.terms": (
        "📄 <b>Shartlar</b>\n"
        "• Video paketlar Telegram Stars bilan sotiladi. Paketdagi videolar bepul limit tugaganda ishlatiladi "
        "va muddati yo'q.\n"
        "• Montaj xato bilan tugasa yoki uni bekor qilsangiz, video paketga qaytariladi.\n"
        "• Ishlatilmagan videolar uchun pulni qaytarishni so'rash mumkin: {support} (/paysupport).\n"
        "• Bot videoni avtomatik montaj qiladi; natija videoning sifatiga bog'liq.",
        "📄 <b>Условия</b>\n"
        "• Пакеты видео продаются за Telegram Stars. Видео из пакета тратятся, когда закончился "
        "бесплатный лимит, и не сгорают.\n"
        "• Если монтаж завершился ошибкой или вы его отменили, видео возвращается в пакет.\n"
        "• За неиспользованные видео можно попросить возврат: {support} (/paysupport).\n"
        "• Бот монтирует видео автоматически; результат зависит от качества видео.",
        "📄 <b>Шарттар</b>\n"
        "• Бейне пакеттері Telegram Stars арқылы сатылады. Пакеттегі бейнелер тегін шек біткенде "
        "жұмсалады, мерзімі жоқ.\n"
        "• Монтаж қатемен аяқталса не оны тоқтатсаңыз, бейне пакетке қайтарылады.\n"
        "• Жұмсалмаған бейнелер үшін ақшаны қайтаруды сұрауға болады: {support} (/paysupport).\n"
        "• Бот бейнені автоматты түрде монтаждайды; нәтиже бейне сапасына байланысты.",
        "📄 <b>Terms</b>\n"
        "• Video packs are sold for Telegram Stars. Pack videos are used when your free limit is reached "
        "and don't expire.\n"
        "• If an edit fails or you cancel it, the video goes back to your pack.\n"
        "• You can ask for a refund for unused videos: {support} (/paysupport).\n"
        "• The bot edits videos automatically; the result depends on the video's quality.",
    ),
    "pay.support": (
        "💬 To'lov bo'yicha savol yoki pulni qaytarish uchun yozing: {support}\n"
        "To'lov vaqtini va qaysi paket ekanini ayting.",
        "💬 По вопросам оплаты или возврата пишите: {support}\n"
        "Укажите время оплаты и пакет.",
        "💬 Төлем немесе ақшаны қайтару бойынша жазыңыз: {support}\n"
        "Төлем уақытын және пакетті айтыңыз.",
        "💬 For payment questions or a refund, write to: {support}\n"
        "Say when you paid and which pack.",
    ),
    "pay.refunded": (
        "↩️ {stars} Stars sizga qaytarildi. Paketdagi videolar: {left}.",
        "↩️ Вам возвращено {stars} Stars. Видео в пакете: {left}.",
        "↩️ Сізге {stars} Stars қайтарылды. Пакеттегі бейнелер: {left}.",
        "↩️ {stars} Stars were refunded to you. Pack videos: {left}.",
    ),
    # --- /script: Reels script and hooks from a topic (script_bot.py) --------
    "cmd.script": (
        "Video uchun ssenariy va hook yozish",
        "Сценарий и хук для видео",
        "Бейнеге сценарий және хук жазу",
        "Write a video script and hooks",
    ),
    "scr.start_note": (
        "📝 /script — mavzuni yozing, men 30-60 soniyalik ssenariy va 3 ta hook yozib beraman "
        "(kuniga {n} ta bepul).",
        "📝 /script — напишите тему, я напишу сценарий на 30-60 секунд и 3 хука "
        "(бесплатно {n} в день).",
        "📝 /script — тақырыпты жазыңыз, мен 30-60 секундтық сценарий мен 3 хук жазамын "
        "(күніне {n} тегін).",
        "📝 /script — send a topic and I'll write a 30-60 second script and 3 hooks "
        "({n} free a day).",
    ),
    "scr.ask": (
        "📝 <b>Video mavzusini yozing</b> yoki ovozli xabar yuboring.\n\n"
        "Masalan: <i>«Kafe ochmoqchi bo'lganlar qiladigan 3 xato»</i> yoki "
        "<i>«Mening do'konimdagi yangi qishki kurtkalar»</i>.\n"
        "Kimga mo'ljallanganini ham yozsangiz, ssenariy yanada aniq chiqadi.\n\n"
        "🌐 Ssenariy tilini pastdan tanlang. «Avto» bo'lsa, mavzu qaysi tilda bo'lsa, o'sha tilda yozaman. "
        "Mavzuning o'zida ham aytsangiz bo'ladi: <i>«…, ruscha yozing»</i>.",
        "📝 <b>Напишите тему видео</b> или отправьте голосовое.\n\n"
        "Например: <i>«3 ошибки тех, кто хочет открыть кафе»</i> или "
        "<i>«Новые зимние куртки в моём магазине»</i>.\n"
        "Если укажете, для кого видео, сценарий будет точнее.\n\n"
        "🌐 Язык сценария выберите ниже. «Авто» — пишу на языке темы. "
        "Можно сказать и в самой теме: <i>«…, напиши на казахском»</i>.",
        "📝 <b>Бейне тақырыбын жазыңыз</b> немесе дауыстық хабар жіберіңіз.\n\n"
        "Мысалы: <i>«Кафе ашқысы келетіндердің 3 қатесі»</i> немесе "
        "<i>«Дүкенімдегі жаңа қысқы күртелер»</i>.\n"
        "Кімге арналғанын жазсаңыз, сценарий нақтырақ шығады.\n\n"
        "🌐 Сценарий тілін төменнен таңдаңыз. «Авто» болса, тақырып қай тілде болса, сол тілде жазамын. "
        "Тақырыптың өзінде де айтуға болады: <i>«…, орысша жаз»</i>.",
        "📝 <b>Send the video topic</b> as text or a voice message.\n\n"
        "For example: <i>“3 mistakes people make when opening a cafe”</i> or "
        "<i>“New winter jackets in my shop”</i>.\n"
        "Say who it's for and the script gets sharper.\n\n"
        "🌐 Pick the script language below. “Auto” writes in the topic's language. "
        "You can also say it in the topic: <i>“…, in Russian”</i>.",
    ),
    "scr.lang.auto": ("🌐 Avto (mavzu tilida)", "🌐 Авто (язык темы)", "🌐 Авто (тақырып тілінде)",
                      "🌐 Auto (topic's language)"),
    "scr.lang.uz": ("O'zbekcha", "Узбекский", "Өзбекше", "Uzbek"),
    "scr.lang.ru": ("Ruscha", "Русский", "Орысша", "Russian"),
    "scr.lang.kk": ("Qozoqcha", "Казахский", "Қазақша", "Kazakh"),
    "scr.lang.en": ("Inglizcha", "Английский", "Ағылшынша", "English"),
    "scr.lang_set": (
        "Ssenariy tili: {language}",
        "Язык сценария: {language}",
        "Сценарий тілі: {language}",
        "Script language: {language}",
    ),
    "scr.heard_fix": (
        "🎙 Tushunganim: «{topic}»\nNoto'g'ri bo'lsa, «✍️ Yangi mavzu»ni bosib, matn bilan yozing.",
        "🎙 Я понял так: «{topic}»\nЕсли неверно, нажмите «✍️ Новая тема» и напишите текстом.",
        "🎙 Түсінгенім: «{topic}»\nДұрыс болмаса, «✍️ Жаңа тақырып» басып, мәтінмен жазыңыз.",
        "🎙 What I heard: “{topic}”\nIf that's wrong, tap “✍️ New topic” and type it.",
    ),
    "scr.writing": (
        "✍️ Ssenariy yozilmoqda...",
        "✍️ Пишу сценарий...",
        "✍️ Сценарий жазылып жатыр...",
        "✍️ Writing your script...",
    ),
    "scr.heard": (
        "🎙 Mavzu: «{topic}»",
        "🎙 Тема: «{topic}»",
        "🎙 Тақырып: «{topic}»",
        "🎙 Topic: “{topic}”",
    ),
    "scr.title": (
        "📝 <b>Ssenariy</b> · {language} · taxminan {sec} soniya",
        "📝 <b>Сценарий</b> · {language} · примерно {sec} сек",
        "📝 <b>Сценарий</b> · {language} · шамамен {sec} секунд",
        "📝 <b>Script</b> · {language} · about {sec} seconds",
    ),
    "scr.hooks": (
        "🎣 <b>Birinchi 3 soniya</b> — bittasini tanlab, shu bilan boshlang:",
        "🎣 <b>Первые 3 секунды</b> — выберите один хук и начните с него:",
        "🎣 <b>Алғашқы 3 секунд</b> — біреуін таңдап, сонымен бастаңыз:",
        "🎣 <b>First 3 seconds</b> — pick one hook and open with it:",
    ),
    "scr.body": (
        "🎬 <b>Keyin shuni gapiring</b> (bosib nusxalang):",
        "🎬 <b>Дальше скажите это</b> (нажмите, чтобы скопировать):",
        "🎬 <b>Содан кейін осыны айтыңыз</b> (көшіру үшін басыңыз):",
        "🎬 <b>Then say this</b> (tap to copy):",
    ),
    "scr.post": (
        "📲 <b>Post matni:</b>",
        "📲 <b>Текст поста:</b>",
        "📲 <b>Пост мәтіні:</b>",
        "📲 <b>Post caption:</b>",
    ),
    "scr.film": (
        "🎥 <b>Suratga olish:</b> telefonni tik ushlang, yuzingiz kadrda bo'lsin, hookdan boshlab bir dublda "
        "gapiring. Adashsangiz to'xtamang: gapni boshidan qayta ayting, men takror va pauzalarni kesaman, "
        "subtitr va sarlavha qo'yaman.\n👉 Tayyor videoni shu yerga yuboring.",
        "🎥 <b>Съёмка:</b> держите телефон вертикально, лицо в кадре, начните с хука и говорите одним дублем. "
        "Ошиблись — не останавливайтесь: скажите фразу заново, я вырежу повторы и паузы, добавлю субтитры "
        "и заголовок.\n👉 Готовое видео отправьте сюда.",
        "🎥 <b>Түсіру:</b> телефонды тік ұстаңыз, бетіңіз кадрда болсын, хуктан бастап бір дубльмен "
        "сөйлеңіз. Қателессеңіз тоқтамаңыз: сөйлемді қайта айтыңыз, мен қайталау мен үзілістерді кесемін, "
        "субтитр мен тақырып қоямын.\n👉 Дайын бейнені осында жіберіңіз.",
        "🎥 <b>Filming:</b> hold the phone upright, keep your face in frame, start with the hook and talk in "
        "one take. Slipped up? Don't stop: just say the line again. I cut the repeats and pauses and add "
        "subtitles and a title.\n👉 Send the finished video here.",
    ),
    "scr.left": (
        "Bugun yana {left} ta ssenariy bepul.",
        "Сегодня бесплатно ещё сценариев: {left}.",
        "Бүгін тағы {left} сценарий тегін.",
        "{left} more free scripts today.",
    ),
    "scr.btn_again": ("🔄 Boshqa variant", "🔄 Другой вариант", "🔄 Басқа нұсқа", "🔄 Another version"),
    "scr.btn_new": ("✍️ Yangi mavzu", "✍️ Новая тема", "✍️ Жаңа тақырып", "✍️ New topic"),
    "scr.btn_retry": ("🔄 Qayta urinish", "🔄 Попробовать снова", "🔄 Қайта көру", "🔄 Try again"),
    "scr.btn_subscribed": (
        "✅ Obuna bo'ldim, yozing",
        "✅ Я подписался, пишите",
        "✅ Жазылдым, жазыңыз",
        "✅ I've subscribed, write it",
    ),
    "scr.sub_need": (
        "📢 Ssenariy yozish {channel} kanaliga obuna bo'lganlarga bepul: kuniga {limit} ta.\n"
        "Obuna bo'lgach, pastdagi «✅ Obuna bo'ldim, yozing» tugmasini bosing.",
        "📢 Сценарии бесплатны для подписчиков канала {channel}: {limit} в день.\n"
        "После подписки нажмите «✅ Я подписался, пишите».",
        "📢 Сценарий жазу {channel} арнасына жазылғандарға тегін: күніне {limit}.\n"
        "Жазылған соң төмендегі «✅ Жазылдым, жазыңыз» батырмасын басыңыз.",
        "📢 Scripts are free for subscribers of the {channel} channel: {limit} a day.\n"
        "After subscribing, tap “✅ I've subscribed, write it”.",
    ),
    "scr.sub_not_yet": (
        "Siz hali kanalga obuna bo'lmagansiz.",
        "Вы ещё не подписались на канал.",
        "Сіз әлі арнаға жазылмадыңыз.",
        "You haven't subscribed to the channel yet.",
    ),
    "scr.limit": (
        "📝 Bugungi {limit} ta bepul ssenariy ishlatildi. Yangilari {hours} soat {minutes} daqiqadan keyin "
        "({zone} bo'yicha 00:00 da).\nShu orada yozilgan ssenariy bilan videoni suratga olib, menga yuboring.",
        "📝 Сегодняшние бесплатные сценарии ({limit}) закончились. Новые через {hours} ч {minutes} мин "
        "(в 00:00 по {zone}).\nА пока снимите видео по готовому сценарию и пришлите мне.",
        "📝 Бүгінгі {limit} тегін сценарий жұмсалды. Жаңалары {hours} сағат {minutes} минуттан кейін "
        "({zone} бойынша 00:00-де).\nӘзірге дайын сценариймен бейне түсіріп, маған жіберіңіз.",
        "📝 Today's {limit} free scripts are used. New ones in {hours} h {minutes} min "
        "(00:00 {zone}).\nMeanwhile, film a video from a script you have and send it to me.",
    ),
    "scr.fail": (
        "⚠️ Hozir ssenariy yoza olmadim: AI xizmatlari band. Bir daqiqadan keyin «🔄 Qayta urinish»ni "
        "bosing. Bu urinish limitdan ketmadi.",
        "⚠️ Сейчас не получилось написать сценарий: AI-сервисы заняты. Нажмите «🔄 Попробовать снова» "
        "через минуту. Эта попытка не считается.",
        "⚠️ Қазір сценарий жаза алмадым: AI қызметтері бос емес. Бір минуттан кейін «🔄 Қайта көру» "
        "батырмасын басыңыз. Бұл әрекет есептелмейді.",
        "⚠️ I couldn't write the script right now: the AI services are busy. Tap “🔄 Try again” in a "
        "minute. This try doesn't count.",
    ),
    "scr.no_ai": (
        "⚠️ Ssenariy yozish hozircha ishlamayapti (AI ulanmagan). Admin allaqachon xabardor.",
        "⚠️ Сценарии сейчас недоступны (AI не подключён). Админ уже в курсе.",
        "⚠️ Сценарий жазу әзірге жұмыс істемейді (AI қосылмаған). Әкімші біледі.",
        "⚠️ Scripts aren't available right now (no AI connected). The admin knows.",
    ),
    "scr.off": (
        "Ssenariy yozish hozircha o'chirilgan.",
        "Сценарии сейчас отключены.",
        "Сценарий жазу әзірге өшірулі.",
        "Script writing is turned off for now.",
    ),
    "scr.short": (
        "Mavzu juda qisqa. Videoda nima haqida gapirmoqchisiz, bir-ikki gap bilan yozing.",
        "Тема слишком короткая. Напишите в паре предложений, о чём хотите рассказать.",
        "Тақырып тым қысқа. Бейнеде не туралы айтқыңыз келетінін бір-екі сөйлеммен жазыңыз.",
        "That topic is too short. Write a sentence or two about what you want to say.",
    ),
    "scr.voice_fail": (
        "🎙 Ovozli xabarni tushuna olmadim. Mavzuni matn bilan yozing.",
        "🎙 Не удалось разобрать голосовое. Напишите тему текстом.",
        "🎙 Дауыстық хабарды түсіне алмадым. Тақырыпты мәтінмен жазыңыз.",
        "🎙 I couldn't make out the voice message. Please type the topic.",
    ),
    "scr.voice_long": (
        "🎙 Ovozli xabar {max} soniyagacha bo'lsin. Mavzuni qisqaroq ayting yoki yozing.",
        "🎙 Голосовое должно быть до {max} секунд. Скажите тему короче или напишите.",
        "🎙 Дауыстық хабар {max} секундқа дейін болсын. Тақырыпты қысқаша айтыңыз не жазыңыз.",
        "🎙 Keep the voice message under {max} seconds, or type the topic.",
    ),
    "scr.busy": (
        "⏳ Oldingi ssenariy hali yozilyapti, biroz kuting.",
        "⏳ Предыдущий сценарий ещё пишется, подождите немного.",
        "⏳ Алдыңғы сценарий әлі жазылып жатыр, сәл күтіңіз.",
        "⏳ Still writing the previous script, one moment.",
    ),
    "scr.expired": (
        "Bu tugma eskirgan. /script ni bosib, mavzuni qayta yuboring.",
        "Эта кнопка устарела. Нажмите /script и отправьте тему ещё раз.",
        "Бұл батырма ескірген. /script басып, тақырыпты қайта жіберіңіз.",
        "This button has expired. Tap /script and send the topic again.",
    ),
    # --- Teleprompter (teleprompter.py, script_bot.py) ------------------------
    "cmd.teleprompter": (
        "Matnni ekranda aylantirib o'qish",
        "Телесуфлёр: текст на экране",
        "Телесуфлёр: мәтін экранда",
        "Teleprompter: scroll your text",
    ),
    # --- Mini App (miniapp.py); the page's own texts are in docs/app/index.html ---
    "cmd.app": ("Ilovani ochish", "Открыть приложение", "Қосымшаны ашу", "Open the app"),
    "app.btn": ("📱 Ilova", "📱 Приложение", "📱 Қосымша", "📱 App"),
    "app.open_btn": ("📱 Ilovani ochish", "📱 Открыть приложение", "📱 Қосымшаны ашу", "📱 Open the app"),
    "app.kb_gone": (
        "Ilova endi xabar ostidagi tugmadan ochiladi.", "Приложение теперь открывается кнопкой под сообщением.",
        "Қосымша енді хабар астындағы батырмадан ашылады.", "The app now opens with the button under a message.",
    ),
    "app.field": ("Video yoki link yuboring", "Отправьте видео или ссылку", "Бейне не сілтеме жіберіңіз",
                  "Send a video or a link"),
    "app.open": (
        "📱 Uslub, sozlama, ssenariy, videolar va balans ilovada. Pastdagi tugmadan oching.",
        "📱 Стиль, настройки, сценарий, видео и баланс в приложении. Откройте кнопкой ниже.",
        "📱 Стиль, баптау, сценарий, бейнелер және баланс қосымшада. Төмендегі батырмадан ашыңыз.",
        "📱 Styles, settings, scripts, videos and balance are in the app. Open it with the button below.",
    ),
    "app.state": (
        "🔄 Yangilandi. Bonus: {bonus} ta video, sotib olingan: {paid} ta video.\nIlovani pastdagi tugmadan qayta oching.",
        "🔄 Обновлено. Бонусных видео: {bonus}, купленных: {paid}.\nОткройте приложение снова кнопкой внизу.",
        "🔄 Жаңартылды. Бонус бейне: {bonus}, сатып алынған бейне: {paid}.\nҚосымшаны төмендегі батырмадан қайта ашыңыз.",
        "🔄 Updated. Bonus videos: {bonus}, bought videos: {paid}.\nOpen the app again with the button below.",
    ),
    "app.next": (
        "Endi videoni shu chatga yuboring.",
        "Теперь отправьте видео в этот чат.",
        "Енді бейнені осы чатқа жіберіңіз.",
        "Now send your video to this chat.",
    ),
    "app.bad": (
        "Ilovadan kelgan so'rovni tushunmadim. Ilovani qayta ochib, yana urinib ko'ring.",
        "Не удалось прочитать запрос из приложения. Откройте его снова и повторите.",
        "Қосымшадан келген сұрауды түсінбедім. Қосымшаны қайта ашып, тағы көріңіз.",
        "I couldn't read that request from the app. Open the app again and retry.",
    ),
    "app.intro": (
        "📱 Endi ilova ham bor: uslub, sozlama, ssenariy va suflyorli kamera bitta joyda. Pastdagi tugmadan oching.",
        "📱 Теперь есть приложение: стиль, настройки, сценарий и камера с суфлёром в одном месте. Откройте кнопкой внизу.",
        "📱 Енді қосымша да бар: стиль, баптау, сценарий және суфлёрлі камера бір жерде. Төмендегі батырмадан ашыңыз.",
        "📱 There is an app now: styles, settings, scripts and a camera with a teleprompter in one place. Open it with the button below.",
    ),
    # --- the chat while the app is connected (app_chat.py): short, and always with a button ---
    "chat.start": (  # the clip above it says "you talk, the bot does the rest", so this doesn't
        "<b>Videongizni tanlang.</b>\nPauzalarsiz, toza ovoz va subtitr bilan qaytadi.",
        "<b>Выберите видео.</b>\nВернётся без пауз, с чистым звуком и субтитрами.",
        "<b>Бейнені таңдаңыз.</b>\nҮзіліссіз, таза дыбыспен және субтитрмен қайтады.",
        "<b>Choose a video.</b>\nIt comes back without pauses, with clean sound and subtitles.",
    ),
    "chat.first_btn": ("✨ Bepul sinab ko'rish", "✨ Попробовать бесплатно", "✨ Тегін байқап көру", "✨ Try it free"),
    "chat.start_btn": ("🎬 Videoni montaj qilish", "🎬 Смонтировать видео", "🎬 Бейнені монтаждау", "🎬 Edit my video"),
    "chat.invite_btn": ("🎁 {n} ta video olish", "🎁 Получить видео: {n}", "🎁 {n} бейне алу", "🎁 Get {n} videos"),
    "chat.gift": (
        "🎁 Do'stingiz sizga <b>{bonus} ta bepul video</b> sovg'a qildi!", "🎁 Друг подарил вам бесплатные видео: <b>{bonus}</b>!",
        "🎁 Досыңыз сізге <b>{bonus} тегін бейне</b> сыйлады!", "🎁 Your friend gave you <b>{bonus} free videos</b>!",
    ),
    "chat.free": (
        "Har kuni {daily} ta video bepul.", "Каждый день {daily} видео бесплатно.",
        "Күн сайын {daily} бейне тегін.", "{daily} free videos every day.",
    ),
    "chat.left": ("Sizda {left} ta video bor.", "У вас осталось видео: {left}.", "Сізде {left} бейне бар.", "You have {left} videos left."),
    "chat.none": (
        "Bugungi videolar tugadi, ertaga yana {daily} ta ochiladi.", "Видео на сегодня закончились, завтра откроются ещё {daily}.",
        "Бүгінгі бейнелер бітті, ертең тағы {daily} ашылады.", "No videos left for today, {daily} more tomorrow.",
    ),
    "chat.none_invite": (
        "Do'st chaqirsangiz, ikkovingizga {n} tadan video.", "Позовите друга, и каждый из вас получит видео: {n}.",
        "Дос шақырсаңыз, екеуіңізге {n} бейнеден.", "Invite a friend and you both get {n} videos.",
    ),
    # what a person reads before pressing Start (start_view.describe)
    "about.long": (
        "Videongizni tanlang, montajini bot qiladi.\n\n✂️ Pauzalarni kesadi\n💬 Subtitr qo'yadi\n🎬 Reels, TikTok va Shorts uchun tayyorlaydi\n\nHar kuni bepul.",
        "Выберите видео, а смонтирует его бот.\n\n✂️ Вырежет паузы\n💬 Добавит субтитры\n🎬 Подготовит для Reels, TikTok и Shorts\n\nКаждый день бесплатно.",
        "Бейнені таңдаңыз, монтажын бот жасайды.\n\n✂️ Үзілістерді қияды\n💬 Субтитр қосады\n🎬 Reels, TikTok және Shorts үшін дайындайды\n\nКүн сайын тегін.",
        "Choose a video, the bot edits it.\n\n✂️ Cuts the pauses\n💬 Adds subtitles\n🎬 Gets it ready for Reels, TikTok and Shorts\n\nFree every day.",
    ),
    "about.short": (
        "Videongizni tanlang, bot pauzalarni kesadi va subtitr qo'yadi. Har kuni bepul.",
        "Выберите видео, бот вырежет паузы и добавит субтитры. Каждый день бесплатно.",
        "Бейнені таңдаңыз, бот үзілістерді қиып, субтитр қосады. Күн сайын тегін.",
        "Choose a video, the bot cuts the pauses and adds subtitles. Free every day.",
    ),
    "chat.settings": (
        "⚙️ Sozlamalar ilovada: tanlaganingiz o'zi saqlanadi.", "⚙️ Настройки в приложении: выбор сохраняется сам.",
        "⚙️ Баптаулар қосымшада: таңдағаныңыз өзі сақталады.", "⚙️ Settings are in the app: your choice is saved by itself.",
    ),
    "chat.buy": (
        "⭐ Balans va video paketlar ilovada.", "⭐ Баланс и пакеты видео в приложении.",
        "⭐ Баланс пен бейне пакеттері қосымшада.", "⭐ Your balance and the video packs are in the app.",
    ),
    "chat.invite": (
        "👥 Do'stingizga taklifni ilovadan yuborasiz.", "👥 Приглашение другу отправляется из приложения.",
        "👥 Досыңызға шақыруды қосымшадан жібересіз.", "👥 You can send your invitation from the app.",
    ),
    "chat.language": (
        "🌐 Bot tili ilovada, «Profil» bo'limining tepasida.", "🌐 Язык бота в приложении, вверху раздела «Профиль».",
        "🌐 Бот тілі қосымшада, «Профиль» бөлімінің жоғарғы жағында.", "🌐 The bot's language is in the app, at the top of Profile.",
    ),
    "chat.camera": (
        "🎥 Suflyorli kamera ilovada.", "🎥 Камера с суфлёром в приложении.",
        "🎥 Суфлёрлі камера қосымшада.", "🎥 The camera with the teleprompter is in the app.",
    ),
    "chat.script": (
        "📝 Ssenariy ilovada yoziladi.", "📝 Сценарий пишется в приложении.",
        "📝 Сценарий қосымшада жазылады.", "📝 Scripts are written in the app.",
    ),
    "chat.script_voice": (
        "📝 Ssenariy ilovada yoziladi.\n\nMavzuni ovozda aytmoqchi bo'lsangiz, shu yerga ovozli xabar yuboring.",
        "📝 Сценарий пишется в приложении.\n\nЕсли хотите назвать тему голосом, пришлите сюда голосовое сообщение.",
        "📝 Сценарий қосымшада жазылады.\n\nТақырыпты дауыспен айтқыңыз келсе, осында дауыстық хабар жіберіңіз.",
        "📝 Scripts are written in the app.\n\nTo say the topic out loud, send a voice message here.",
    ),
    "chat.link": (
        "📥 Yuklab olyapman. Video ilovada, «Videolar» bo'limida chiqadi.",
        "📥 Скачиваю. Видео появится в приложении, в разделе «Видео».",
        "📥 Жүктеп жатырмын. Бейне қосымшада, «Бейнелер» бөлімінде шығады.",
        "📥 Downloading. The video will appear in the app, under Videos.",
    ),
    "chat.text": (
        "Hammasi ilovada. Videoni esa shu chatga yuborsangiz ham bo'ladi.",
        "Всё в приложении. А видео можно прислать и в этот чат.",
        "Бәрі қосымшада. Ал бейнені осы чатқа жіберсеңіз де болады.",
        "Everything is in the app. You can also send a video right here.",
    ),
    "chat.video": (
        "🎬 <b>Video keldi</b>{dur}\nIlovada tanlangan uslubingizda montaj qilaman.",
        "🎬 <b>Видео получено</b>{dur}\nСмонтирую в стиле, который выбран в приложении.",
        "🎬 <b>Бейне келді</b>{dur}\nҚосымшада таңдалған стильде монтаждаймын.",
        "🎬 <b>Video received</b>{dur}\nI'll edit it in the style chosen in the app.",
    ),
    "chat.style_btn": ("🎨 Uslubni almashtirish", "🎨 Сменить стиль", "🎨 Стильді ауыстыру", "🎨 Change the style"),
    "chat.video_btn": (
        "✏️ Subtitr yoki uslubni o'zgartirish", "✏️ Изменить субтитры или стиль",
        "✏️ Субтитр не стильді өзгерту", "✏️ Change the subtitles or style",
    ),
    "chat.packs_btn": ("⭐ Balans va paketlar", "⭐ Баланс и пакеты", "⭐ Баланс пен пакеттер", "⭐ Balance and packs"),
    "app.start_note": (
        "📱 Hammasi ilovada ham bor: pastdagi tugma",
        "📱 Всё это есть и в приложении: кнопка внизу",
        "📱 Мұның бәрі қосымшада да бар: төмендегі батырма",
        "📱 All of this is in the app too: the button below",
    ),
    "app.cam_fresh": (
        "🔄 Tayyor. Ilovani pastdagi tugmadan oching, saqlangan video o'sha yerda, qayta yuboring.",
        "🔄 Готово. Откройте приложение кнопкой внизу: сохранённое видео там, отправьте его снова.",
        "🔄 Дайын. Қосымшаны төмендегі батырмадан ашыңыз: сақталған бейне сонда, қайта жіберіңіз.",
        "🔄 Ready. Open the app with the button below: your saved video is there, send it again.",
    ),
    "app.cam_off": (
        "Bot hozir ilovadan video qabul qila olmayapti. Video ilovada saqlangan, birozdan keyin qayta urinib ko'ring.",
        "Бот сейчас не может принять видео из приложения. Оно сохранено там, попробуйте чуть позже.",
        "Бот қазір қосымшадан бейне қабылдай алмай тұр. Ол сонда сақталған, сәл кейін қайта көріңіз.",
        "The bot can't take videos from the app right now. Yours is saved there, try again a little later.",
    ),
    "app.cam_wait": (
        "📹 Ilovada olgan videongiz shu yerda, 24 soat turadi. Tayyor bo'lsangiz, tugmani bosing.",
        "📹 Видео из приложения у меня, храню его 24 часа. Когда будете готовы, нажмите кнопку.",
        "📹 Қосымшада түсірген бейнеңіз менде, 24 сағат тұрады. Дайын болсаңыз, батырманы басыңыз.",
        "📹 I have the video you filmed in the app and keep it for 24 hours. Press the button when you're ready.",
    ),
    "app.cam_go": ("▶️ Montajni boshlash", "▶️ Начать монтаж", "▶️ Монтажды бастау", "▶️ Start editing"),
    "app.cam_gone": (
        "Bu videoning saqlash muddati tugagan. Ilovada qayta oling yoki videoni chatga yuboring.",
        "Срок хранения этого видео истёк. Снимите заново в приложении или пришлите видео в чат.",
        "Бұл бейненің сақтау мерзімі бітті. Қосымшада қайта түсіріңіз немесе бейнені чатқа жіберіңіз.",
        "This video was kept for 24 hours and is gone. Record again in the app or send the video to the chat.",
    ),
    "app.private": (
        "Ilova faqat bot bilan shaxsiy chatda ochiladi.",
        "Приложение открывается только в личном чате с ботом.",
        "Қосымша тек ботпен жеке чатта ашылады.",
        "The app opens only in a private chat with the bot.",
    ),
    "app.off": (
        "Ilova hozir ochilmayapti. Hammasi buyruqlar bilan ham ishlaydi: /settings, /script, /buy, /invite.",
        "Приложение сейчас недоступно. Всё работает и командами: /settings, /script, /buy, /invite.",
        "Қосымша қазір ашылмай тұр. Бәрі командалармен де жұмыс істейді: /settings, /script, /buy, /invite.",
        "The app isn't available right now. Everything also works with commands: /settings, /script, /buy, /invite.",
    ),
    "app.admin_pages": (
        "Admin uchun: {url} ochilmayapti. GitHub'da repo → Settings → Pages → «Deploy from a branch», main, /docs → Save.",
        "Для админа: {url} не открывается. GitHub: repo → Settings → Pages → «Deploy from a branch», main, /docs → Save.",
        "Админ үшін: {url} ашылмайды. GitHub: repo → Settings → Pages → «Deploy from a branch», main, /docs → Save.",
        "For the admin: {url} doesn't open. GitHub: repo → Settings → Pages → “Deploy from a branch”, main, /docs → Save.",
    ),
    "tp.start_note": (
        "📜 /teleprompter — matningiz ekranda aylanib turadi, kameraga qarab o'qiysiz.",
        "📜 /teleprompter — ваш текст прокручивается на экране, вы читаете, глядя в камеру.",
        "📜 /teleprompter — мәтініңіз экранда жылжиды, камераға қарап оқисыз.",
        "📜 /teleprompter — your text scrolls on the screen while you read to the camera.",
    ),
    "tp.btn": ("📜 Teleprompter", "📜 Суфлёр", "📜 Суфлёр", "📜 Teleprompter"),
    "tp.hint": (
        "📜 <b>Teleprompter</b> tugmasini bosing: matn ekranda o'zi aylanib turadi, siz kameraga qarab "
        "o'qiysiz. Tezlik va harf o'lchamini o'zingiz tanlaysiz.",
        "📜 Нажмите <b>Суфлёр</b>: текст сам прокручивается на экране, а вы читаете, глядя в камеру. "
        "Скорость и размер шрифта настраиваются.",
        "📜 <b>Суфлёр</b> батырмасын басыңыз: мәтін экранда өзі жылжиды, сіз камераға қарап оқисыз. "
        "Жылдамдық пен әріп өлшемін өзіңіз таңдайсыз.",
        "📜 Tap <b>Teleprompter</b>: the words scroll on the screen while you look at the camera and read. "
        "You set the speed and the text size.",
    ),
    "tp.file": (
        "📜 Teleprompter fayli. Android'da faylni Chrome'da oching: matn aylanadi, kamerani yoqib video "
        "ham yozsa bo'ladi. iPhone'da Telegram bu faylni faqat oddiy matn qilib ko'rsatadi, matn aylanmaydi. "
        "Tayyor videoni menga yuboring.",
        "📜 Файл суфлёра. На Android откройте его в Chrome: текст прокручивается, можно включить камеру и "
        "записать видео. На iPhone Telegram показывает этот файл только как обычный текст, без прокрутки. "
        "Готовое видео пришлите мне.",
        "📜 Суфлёр файлы. Android-та файлды Chrome-да ашыңыз: мәтін жылжиды, камераны қосып бейне де жазуға "
        "болады. iPhone-да Telegram бұл файлды тек қарапайым мәтін етіп көрсетеді, мәтін жылжымайды. "
        "Дайын бейнені маған жіберіңіз.",
        "📜 Teleprompter file. On Android, open it in Chrome: the text scrolls, and you can turn on the camera "
        "and record. On iPhone, Telegram shows this file only as plain text, without scrolling. "
        "Send me the finished video.",
    ),
    "tp.ask": (
        "📜 <b>Teleprompterda o'qiladigan matnni yuboring.</b>\n\n"
        "Matn ekranda o'zi aylanib turadi, siz kameraga qarab o'qiysiz. Matn yo'qmi? /script mavzudan "
        "yozib beradi.",
        "📜 <b>Пришлите текст для суфлёра.</b>\n\n"
        "Он будет сам прокручиваться на экране, а вы читаете, глядя в камеру. Нет текста? /script напишет "
        "его по теме.",
        "📜 <b>Суфлёрде оқылатын мәтінді жіберіңіз.</b>\n\n"
        "Мәтін экранда өзі жылжиды, сіз камераға қарап оқисыз. Мәтін жоқ па? /script тақырыптан жазып "
        "береді.",
        "📜 <b>Send the text for the teleprompter.</b>\n\n"
        "It scrolls on the screen by itself while you read to the camera. No text yet? /script writes "
        "one from a topic.",
    ),
    "tp.ready": (
        "📜 <b>Teleprompter tayyor.</b> Tugmani bosing: matn ekranda aylanadi, tezlik va harf o'lchamini "
        "o'zgartirsa bo'ladi. Videoni yozib, menga yuboring: pauza va takrorlarni kesib, subtitr qo'yaman.",
        "📜 <b>Суфлёр готов.</b> Нажмите кнопку: текст прокручивается, скорость и размер шрифта можно "
        "менять. Запишите видео и пришлите мне: вырежу паузы и повторы, добавлю субтитры.",
        "📜 <b>Суфлёр дайын.</b> Батырманы басыңыз: мәтін жылжиды, жылдамдық пен әріп өлшемін өзгертуге "
        "болады. Бейнені жазып, маған жіберіңіз: үзіліс пен қайталауды кесіп, субтитр қоямын.",
        "📜 <b>Your teleprompter is ready.</b> Tap the button: the text scrolls, and you can change the "
        "speed and text size. Record the video and send it to me: I'll cut pauses and repeats and add "
        "subtitles.",
    ),
    "tp.file_nojs": (
        "Bu oynada matn aylanmaydi. Android'da faylni Chrome'da oching. iPhone'da matnni shu yerdan o'qing.",
        "В этом окне текст не прокручивается. На Android откройте файл в Chrome. На iPhone читайте текст здесь.",
        "Бұл терезеде мәтін жылжымайды. Android-та файлды Chrome-да ашыңыз. iPhone-да мәтінді осы жерден оқыңыз.",
        "The text doesn't scroll in this window. On Android, open the file in Chrome. On iPhone, read the text here.",
    ),
    "tp.off": (
        "Teleprompter hozircha o'chirilgan.",
        "Суфлёр сейчас отключён.",
        "Суфлёр әзірге өшірулі.",
        "The teleprompter is turned off for now.",
    ),
    "tp.no_page": (
        "⚠️ Teleprompter sahifasi topilmadi. Admin /update qilsin.",
        "⚠️ Страница суфлёра не найдена. Админу нужно сделать /update.",
        "⚠️ Суфлёр беті табылмады. Әкімші /update жасасын.",
        "⚠️ The teleprompter page is missing. The admin needs to run /update.",
    ),
}

for _key, _font in FONT_CHOICES.items():
    _T["font." + _key] = (_font,) * 4 if _font else _T["motion.auto"]

for _key, _icon in (("premium", "💎"), ("viral", "🔥"), ("podcast", "🎙"), ("cinematic", "🎞"),
                    ("business", "💼"), ("vlog", "📹"), ("stories", "💬"), ("luxury", "✨")):
    _T["pr." + _key] = (f"{_icon} {_key.title()}",) * 4
    _T["cap." + _key] = (_key.title(),) * 4
    _T["capd." + _key] = _T["prd." + _key]

# Prefix of the translation keys for each option field's values.
_FIELD_PREFIX = {
    "captions": "cap",
    "motion": "motion",
    "font": "font",
    "size": "size",
    "highlight": "col",
    "position": "pos",
    "cut": "cut",
    "audio_mode": "audio",
    "aspect": "fmt",
    "language": "sp",
}

TOGGLES: tuple[str, ...] = ("smart_cut", "fillers", "zoom", "sfx", "color", "srt", "hook")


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
    parts = ([t(lang, "pr.auto"), opts.aspect] if opts.auto_style else
             [option_title(lang, "captions", opts.captions), option_title(lang, "cut", opts.cut), opts.aspect])
    parts.append("🎧 " + option_title(lang, "audio_mode", opts.audio_mode))
    return " · ".join(parts)


def settings_block(opts: EditOptions, lang: str | None, *, has_ai: bool = True) -> str:
    """Multi-line, human-readable list of the current options."""
    lines = [t(lang, "panel.current")]
    cap = option_title(lang, "captions", opts.captions)
    if opts.captions != "none" and opts.caption_style.active != "none":
        cap += f" ({option_title(lang, 'highlight', opts.highlight)})"
    if opts.captions != "none":
        cap += " · " + option_title(lang, "position", opts.position)
    if opts.auto_style:
        lines.append(t(lang, "prd.auto"))
    else:
        lines.append(f"{t(lang, 'f.captions')}: {cap}")
        if opts.captions != "none":
            lines.append(f"{t(lang, 'f.font')} · {opts.caption_style.font_name}")
            lines.append(f"{t(lang, 'f.size')} · {option_title(lang, 'size', opts.size)}")
            lines.append(f"{t(lang, 'f.motion')} · {option_title(lang, 'motion', opts.motion)}")
        lines.append(f"{t(lang, 'f.cut')}: {option_title(lang, 'cut', opts.cut)}")
    lines.append(f"{t(lang, 'f.audio_mode')}: {option_title(lang, 'audio_mode', opts.audio_mode)}")
    lines.append(f"{t(lang, 'f.aspect')}: {option_title(lang, 'aspect', opts.aspect)}")
    lines.append(f"{t(lang, 'f.language')}: {option_title(lang, 'language', opts.language)}")
    fields = ("sfx", "srt", "hook") if opts.auto_style else TOGGLES
    extras = [t(lang, f"tg.{f}") for f in fields if getattr(opts, f) and (has_ai or f != "hook")]
    lines.append(f"{t(lang, 'f.extras')}: {', '.join(extras) if extras else t(lang, 'none')}")
    return "\n".join(lines)
