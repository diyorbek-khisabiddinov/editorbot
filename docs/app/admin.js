// The admins' section of the Mini App. index.html loads this file only when an admin opens it
// (Profil -> Admin). It holds no data: everything comes from the bot (app_admin.py), which checks at
// every call that Telegram itself signed who is asking and that this person is an admin.
"use strict";
window.EditorAdmin = function (h) {
const { $, esc, ic, sheet, shut, toast, haptic, LANGS } = h;

const A = {
uz: {
  title: "Admin", back: "Profil", backA: "Admin", refresh: "Yangilash", d1: "Bugun", d7: "7 kun", d30: "30 kun",
  doneT: "Tayyor videolar", was1: "Kecha shu paytgacha: {n}", was7: "Oldingi 7 kunda: {n}", was30: "Oldingi 30 kunda: {n}", ok: "Tayyor", fail: "Xato", rate: "Muvaffaqiyat {p}%", wait: "navbatda {n}", noneYet: "Bu davrda video bo'lmagan", chartTip: "Kunini ko'rish uchun ustunni bosing", chartTip1: "Vaqtini ko'rish uchun ustunni bosing",
  newP: "Yangi odamlar", allP: "jami {n}", actP: "Faol odamlar", actS: "botga kirgan", inv: "Takliflar", invS: "{n} tasi video qildi", pays: "Stars", paysS: "to'lovlar: {n}",
  fails: "Xatolar", noFails: "Xato yo'q", manage: "Boshqarish", find: "Odamni topish", findS: "Balansi, videolari, bonus berish", cast: "Hammaga xabar", castS: "To'rt tilda, avval ko'rib chiqasiz", giftAll: "Hammaga bonus", giftAllS: "Hammaning balansiga video qo'shish",
  people: "Odamlar", search: "Ism, username yoki ID", recent: "Oxirgi faol", newest: "Yangi", top: "Ko'p video", nobody: "Hech kim topilmadi", more: "Yana ko'rsatish", vids: "tayyor video: {n}", lastSeen: "oxirgi {t}", came: "kelgan {t}",
  bonusN: "Bonus", paidN: "Sotib olingan", doneN: "Tayyor", failN: "Xato", friendsN: "Chaqirgan do'sti", starsN: "To'lagan Stars", first: "Kelgan kuni", last: "Oxirgi faolligi", lang: "Bot tili", id: "ID", blocked: "Botni bloklagan, unga xabar bormaydi", quiet: "Eslatmalarni o'chirgan",
  gift: "Bonus berish", giftTo: "{n} uchun", howMany: "Har biriga nechta video", howManyOne: "Nechta video", why: "Nima uchun", whyPh: "Masalan: Botni sinab ko'rganingiz uchun", whyS: "Odam xabarda shuni o'qiydi. Boshqa tildagilarga tarjima qilinadi.", less: "Kamaytirish", plus: "Ko'paytirish", look: "Ko'rib chiqish", checkG: "Tekshirib ko'ring", bal: "Balansi: {a} → {b}", willGet: "Shunday xabar boradi", raw: "Tarjima qilib bo'lmadi, sabab hammaga siz yozgandek boradi.",
  giveOne: "{v} ta video berish", giveAll: "{n} kishiga {v} tadan berish", given: "Bonus berildi", givenS: "Videolar balansga qo'shildi. Odamlar: {n}", cancel: "Bekor qilish", sent: "Yetib bordi", blockedN: "Bloklagan", errorN: "Xato", left: "Navbatda", close: "Yopish", giftAllP: "Botni bloklaganlardan tashqari hammaga.",
  text: "Xabar matni", textPh: "Istalgan tilda yozing", tr: "To'rt tilga tarjima qilish", trS: "Tarjimani yuborishdan oldin o'zgartirsangiz bo'ladi.", own: "Tarjimani o'zim yozaman", trNo: "Hozir tarjima qilib bo'lmadi. Har bir tilga matnni o'zingiz yozing.", trWait: "Tarjima qilinyapti", edit4: "Har kim o'z tilida oladi. Matnlarni tekshiring.", again: "Boshidan yozish", empty4: "Hamma tildagi matnni to'ldiring", next: "Davom etish",
  castQ: "{n} kishiga yuborilsinmi?", castW: "Yuborilgan xabarni qaytarib bo'lmaydi.", castYes: "Ha, yuborish", offP: "Eslatmalarni o'chirgan yoki botni bloklaganlarga bormaydi.", run: "Xabar yuborilyapti", doneC: "Xabar yuborildi", stop: "Xabar yuborish to'xtab qoldi", cut: "Oxirgi xabar oxirigacha yetmagan bo'lishi mumkin", cutS: "Yuborish paytida bot qayta yongan. Boshlangan: {t}", busyC: "Oldingi xabar hali yuborilyapti. U tugagach yuborasiz.",
  failsNo: "Bu davrda xato bo'lgan video yo'q", pagesT: "Ilova sahifasidagi xatolar, 7 kun", times: "{n} marta", sec: "{n} s", invNo: "Bu davrda do'st chaqirgan odam yo'q", invSum: "Taklif bilan keldi: {n}. Video qildi: {m}. Berilgan bonus: {b}", invRow: "keldi {n}, video qildi {m}, bonus {b}", paysNo: "Bu davrda to'lov bo'lmagan", paysSum: "Shu davrda {n} ta to'lov, {s} Stars. Boshidan beri {m} ta, {e} Stars", packRow: "{n} ta video", returned: "qaytarilgan",
  offline: "Bot bilan aloqa yo'q. Bot ishlayotgan kompyuter o'chiq bo'lsa, bu bo'lim ham ochilmaydi.", retry: "Qayta urinish", notAdmin: "Bu bo'lim faqat adminlar uchun.", sign: "Ilovani yopib, botdagi «Editor» tugmasidan qayta oching.", oldBot: "Bot eski versiyada. Botga /update yuboring, keyin shu yerga qayting.", tooOld: "Bu oyna eskirgan, hech narsa yuborilmadi. Qaytadan ko'rib chiqing.", wrong: "Bot buni bajara olmadi. Yana bir urinib ko'ring.", gone: "Bunday odam topilmadi."
},
ru: {
  title: "Админ", back: "Профиль", backA: "Админ", refresh: "Обновить", d1: "Сегодня", d7: "7 дней", d30: "30 дней",
  doneT: "Готовые видео", was1: "Вчера к этому часу: {n}", was7: "За прошлые 7 дней: {n}", was30: "За прошлые 30 дней: {n}", ok: "Готово", fail: "Ошибка", rate: "Успешно {p}%", wait: "в очереди {n}", noneYet: "За это время видео не было", chartTip: "Нажмите на столбик, чтобы увидеть день", chartTip1: "Нажмите на столбик, чтобы увидеть часы",
  newP: "Новые люди", allP: "всего {n}", actP: "Активные", actS: "заходили в бот", inv: "Приглашения", invS: "сделали видео: {n}", pays: "Stars", paysS: "оплат: {n}",
  fails: "Ошибки", noFails: "Ошибок нет", manage: "Управление", find: "Найти человека", findS: "Баланс, видео, выдача бонуса", cast: "Сообщение всем", castS: "На четырёх языках, сначала проверите", giftAll: "Бонус всем", giftAllS: "Добавить видео на баланс каждому",
  people: "Люди", search: "Имя, username или ID", recent: "Недавно заходили", newest: "Новые", top: "Много видео", nobody: "Никого не нашлось", more: "Показать ещё", vids: "готовых видео: {n}", lastSeen: "был(а) {t}", came: "с {t}",
  bonusN: "Бонус", paidN: "Куплено", doneN: "Готово", failN: "Ошибки", friendsN: "Пригласил(а) друзей", starsN: "Оплачено Stars", first: "В боте с", last: "Последний визит", lang: "Язык бота", id: "ID", blocked: "Заблокировал(а) бота, сообщение не дойдёт", quiet: "Напоминания выключены",
  gift: "Выдать бонус", giftTo: "Кому: {n}", howMany: "Сколько видео каждому", howManyOne: "Сколько видео", why: "За что", whyPh: "Например: за то, что попробовали бота", whyS: "Человек прочитает это в сообщении. Для других языков текст переводится.", less: "Меньше", plus: "Больше", look: "Проверить", checkG: "Проверьте", bal: "Баланс: {a} → {b}", willGet: "Придёт такое сообщение", raw: "Перевести не удалось, причина уйдёт всем так, как вы написали.",
  giveOne: "Выдать видео: {v}", giveAll: "Выдать по {v}, людей: {n}", given: "Бонус выдан", givenS: "Видео уже на балансе. Людей: {n}", cancel: "Отменить", sent: "Доставлено", blockedN: "Блокировали", errorN: "Ошибка", left: "В очереди", close: "Закрыть", giftAllP: "Всем, кроме тех, кто заблокировал бота.",
  text: "Текст сообщения", textPh: "Пишите на любом языке", tr: "Перевести на четыре языка", trS: "Перед отправкой перевод можно поправить.", own: "Напишу перевод сам", trNo: "Сейчас перевести не удалось. Напишите текст на каждом языке сами.", trWait: "Перевожу", edit4: "Каждый получит текст на своём языке. Проверьте тексты.", again: "Написать заново", empty4: "Заполните текст на всех языках", next: "Продолжить",
  castQ: "Отправить? Получат: {n}", castW: "Отправленное сообщение вернуть нельзя.", castYes: "Да, отправить", offP: "Не получат те, кто выключил напоминания или заблокировал бота.", run: "Сообщение отправляется", doneC: "Сообщение отправлено", stop: "Отправка остановилась", cut: "Последнее сообщение могло дойти не до всех", cutS: "Во время отправки бот перезапустился. Начало: {t}", busyC: "Прошлое сообщение ещё отправляется. Дождитесь конца.",
  failsNo: "За это время ошибок с видео не было", pagesT: "Ошибки на страницах приложения, 7 дней", times: "раз: {n}", sec: "{n} с", invNo: "За это время никто не приглашал друзей", invSum: "Пришли по приглашению: {n}. Сделали видео: {m}. Выдано бонусов: {b}", invRow: "пришли {n}, сделали видео {m}, бонус {b}", paysNo: "За это время оплат не было", paysSum: "За это время оплат: {n}, {s} Stars. За всё время: {m}, {e} Stars", packRow: "видео: {n}", returned: "возвращено",
  offline: "Нет связи с ботом. Если компьютер с ботом выключен, этот раздел тоже не откроется.", retry: "Попробовать снова", notAdmin: "Этот раздел только для админов.", sign: "Закройте приложение и откройте его кнопкой «Editor» в боте.", oldBot: "У бота старая версия. Отправьте боту /update и вернитесь сюда.", tooOld: "Это окно устарело, ничего не отправлено. Проверьте заново.", wrong: "Бот не смог это сделать. Попробуйте ещё раз.", gone: "Такой человек не найден."
},
kk: {
  title: "Админ", back: "Профиль", backA: "Админ", refresh: "Жаңарту", d1: "Бүгін", d7: "7 күн", d30: "30 күн",
  doneT: "Дайын бейнелер", was1: "Кеше осы уақытқа дейін: {n}", was7: "Алдыңғы 7 күнде: {n}", was30: "Алдыңғы 30 күнде: {n}", ok: "Дайын", fail: "Қате", rate: "Сәтті {p}%", wait: "кезекте {n}", noneYet: "Бұл уақытта бейне болмаған", chartTip: "Күнін көру үшін бағанды басыңыз", chartTip1: "Уақытын көру үшін бағанды басыңыз",
  newP: "Жаңа адамдар", allP: "барлығы {n}", actP: "Белсенділер", actS: "ботқа кірген", inv: "Шақырулар", invS: "бейне жасаған: {n}", pays: "Stars", paysS: "төлемдер: {n}",
  fails: "Қателер", noFails: "Қате жоқ", manage: "Басқару", find: "Адамды табу", findS: "Балансы, бейнелері, бонус беру", cast: "Бәріне хабар", castS: "Төрт тілде, алдымен тексересіз", giftAll: "Бәріне бонус", giftAllS: "Әркімнің балансына бейне қосу",
  people: "Адамдар", search: "Аты, username немесе ID", recent: "Соңғы кірген", newest: "Жаңа", top: "Көп бейне", nobody: "Ешкім табылмады", more: "Тағы көрсету", vids: "дайын бейне: {n}", lastSeen: "соңғы рет {t}", came: "келген күні {t}",
  bonusN: "Бонус", paidN: "Сатып алынған", doneN: "Дайын", failN: "Қате", friendsN: "Шақырған досы", starsN: "Төлеген Stars", first: "Келген күні", last: "Соңғы кіруі", lang: "Бот тілі", id: "ID", blocked: "Ботты бұғаттаған, хабар бармайды", quiet: "Еске салуды өшірген",
  gift: "Бонус беру", giftTo: "Кімге: {n}", howMany: "Әрқайсысына неше бейне", howManyOne: "Неше бейне", why: "Не үшін", whyPh: "Мысалы: ботты байқап көргеніңіз үшін", whyS: "Адам хабардан осыны оқиды. Басқа тілдегілерге аударылады.", less: "Азайту", plus: "Көбейту", look: "Тексеру", checkG: "Тексеріңіз", bal: "Балансы: {a} → {b}", willGet: "Мынадай хабар барады", raw: "Аудару мүмкін болмады, себебі бәріне сіз жазғандай барады.",
  giveOne: "{v} бейне беру", giveAll: "{n} адамға {v} бейнеден беру", given: "Бонус берілді", givenS: "Бейнелер балансқа қосылды. Адамдар: {n}", cancel: "Бас тарту", sent: "Жетті", blockedN: "Бұғаттаған", errorN: "Қате", left: "Кезекте", close: "Жабу", giftAllP: "Ботты бұғаттағандардан басқа бәріне.",
  text: "Хабар мәтіні", textPh: "Кез келген тілде жазыңыз", tr: "Төрт тілге аудару", trS: "Жібермес бұрын аударманы өзгертуге болады.", own: "Аударманы өзім жазамын", trNo: "Қазір аудару мүмкін болмады. Әр тілдегі мәтінді өзіңіз жазыңыз.", trWait: "Аударылып жатыр", edit4: "Әркім өз тілінде алады. Мәтіндерді тексеріңіз.", again: "Басынан жазу", empty4: "Барлық тілдегі мәтінді толтырыңыз", next: "Жалғастыру",
  castQ: "{n} адамға жіберілсін бе?", castW: "Жіберілген хабарды қайтару мүмкін емес.", castYes: "Иә, жіберу", offP: "Еске салуды өшіргендерге және ботты бұғаттағандарға бармайды.", run: "Хабар жіберіліп жатыр", doneC: "Хабар жіберілді", stop: "Хабар жіберу тоқтап қалды", cut: "Соңғы хабар бәріне жетпеген болуы мүмкін", cutS: "Жіберу кезінде бот қайта қосылған. Басталғаны: {t}", busyC: "Алдыңғы хабар әлі жіберіліп жатыр. Ол біткен соң жібересіз.",
  failsNo: "Бұл уақытта қате болған бейне жоқ", pagesT: "Қосымша бетіндегі қателер, 7 күн", times: "{n} рет", sec: "{n} с", invNo: "Бұл уақытта дос шақырған адам жоқ", invSum: "Шақырумен келген: {n}. Бейне жасаған: {m}. Берілген бонус: {b}", invRow: "келген {n}, бейне жасаған {m}, бонус {b}", paysNo: "Бұл уақытта төлем болмаған", paysSum: "Осы уақытта {n} төлем, {s} Stars. Басынан бері {m}, {e} Stars", packRow: "{n} бейне", returned: "қайтарылған",
  offline: "Ботпен байланыс жоқ. Бот істеп тұрған компьютер өшірулі болса, бұл бөлім де ашылмайды.", retry: "Қайталап көру", notAdmin: "Бұл бөлім тек админдерге арналған.", sign: "Қосымшаны жауып, боттағы «Editor» батырмасымен қайта ашыңыз.", oldBot: "Боттың нұсқасы ескі. Ботқа /update жіберіп, осында қайта оралыңыз.", tooOld: "Бұл терезе ескірген, ештеңе жіберілмеді. Қайтадан тексеріңіз.", wrong: "Бот мұны орындай алмады. Тағы бір рет көріңіз.", gone: "Мұндай адам табылмады."
},
en: {
  title: "Admin", back: "Profile", backA: "Admin", refresh: "Update", d1: "Today", d7: "7 days", d30: "30 days",
  doneT: "Finished videos", was1: "Yesterday by this hour: {n}", was7: "Previous 7 days: {n}", was30: "Previous 30 days: {n}", ok: "Finished", fail: "Failed", rate: "{p}% successful", wait: "{n} in line", noneYet: "No videos in this time", chartTip: "Tap a bar to see its day", chartTip1: "Tap a bar to see its hours",
  newP: "New people", allP: "{n} in total", actP: "Active people", actS: "used the bot", inv: "Invites", invS: "made a video: {n}", pays: "Stars", paysS: "payments: {n}",
  fails: "Failures", noFails: "No failures", manage: "Manage", find: "Find a person", findS: "Balance, videos, give a bonus", cast: "Message everyone", castS: "In four languages, you check it first", giftAll: "Bonus for everyone", giftAllS: "Add videos to everyone's balance",
  people: "People", search: "Name, username or ID", recent: "Last active", newest: "New", top: "Most videos", nobody: "Nobody found", more: "Show more", vids: "finished videos: {n}", lastSeen: "last seen {t}", came: "since {t}",
  bonusN: "Bonus", paidN: "Bought", doneN: "Finished", failN: "Failed", friendsN: "Friends invited", starsN: "Stars paid", first: "Joined", last: "Last active", lang: "Bot language", id: "ID", blocked: "Blocked the bot, no message will arrive", quiet: "Reminders are off",
  gift: "Give a bonus", giftTo: "For {n}", howMany: "Videos for each person", howManyOne: "How many videos", why: "What for", whyPh: "For example: for trying out the bot", whyS: "The person reads this in the message. It is translated for other languages.", less: "Less", plus: "More", look: "Check it", checkG: "Check it", bal: "Balance: {a} → {b}", willGet: "This message will arrive", raw: "It couldn't be translated, so everyone gets the reason as you wrote it.",
  giveOne: "Give videos: {v}", giveAll: "Give {v} each to {n} people", given: "Bonus given", givenS: "The videos are on the balance. People: {n}", cancel: "Cancel", sent: "Arrived", blockedN: "Blocked", errorN: "Error", left: "Waiting", close: "Close", giftAllP: "Everyone except those who blocked the bot.",
  text: "Message", textPh: "Write in any language", tr: "Translate into four languages", trS: "You can change the translation before sending.", own: "I'll write the translations", trNo: "It couldn't be translated right now. Write the text in each language yourself.", trWait: "Translating", edit4: "Everyone gets it in their own language. Check the texts.", again: "Start over", empty4: "Fill in the text in every language", next: "Continue",
  castQ: "Send it to {n} people?", castW: "A sent message can't be taken back.", castYes: "Yes, send it", offP: "People who turned reminders off or blocked the bot don't get it.", run: "Sending the message", doneC: "Message sent", stop: "Sending stopped", cut: "The last message may not have reached everyone", cutS: "The bot restarted while it was being sent. Started: {t}", busyC: "The previous message is still being sent. Wait until it ends.",
  failsNo: "No failed videos in this time", pagesT: "Errors on the app's pages, 7 days", times: "{n} times", sec: "{n} s", invNo: "Nobody invited friends in this time", invSum: "Came by an invite: {n}. Made a video: {m}. Bonus given: {b}", invRow: "came {n}, made a video {m}, bonus {b}", paysNo: "No payments in this time", paysSum: "In this time {n} payments, {s} Stars. Since the start {m}, {e} Stars", packRow: "{n} videos", returned: "refunded",
  offline: "No connection to the bot. If the computer it runs on is off, this section doesn't open either.", retry: "Try again", notAdmin: "This section is only for admins.", sign: "Close the app and open it again with the «Editor» button in the bot.", oldBot: "The bot is an older version. Send it /update, then come back here.", tooOld: "This window is out of date, nothing was sent. Check it again.", wrong: "The bot couldn't do this. Try once more.", gone: "This person wasn't found."
}
};
// Why a video failed: the groups of stats.classify_failure. [uz, ru, kk, en]
const WHY = {
  timeout: ["Juda uzoq ishladi", "Слишком долго", "Тым ұзақ істеді", "Took too long"],
  crash: ["Xotira yetmadi, bot qotib qoldi", "Не хватило памяти, бот завис", "Жад жетпеді, бот қатып қалды", "Out of memory, the bot froze"],
  too_long: ["Video juda uzun", "Видео слишком длинное", "Бейне тым ұзын", "The video is too long"],
  no_video: ["Faylda video yo'q", "В файле нет видео", "Файлда бейне жоқ", "No video in the file"],
  too_big: ["Fayl juda katta", "Файл слишком большой", "Файл тым үлкен", "The file is too big"],
  send: ["Tayyor video yuborilmadi", "Готовое видео не отправилось", "Дайын бейне жіберілмеді", "The finished video wasn't sent"],
  render: ["Montaj paytida", "Во время монтажа", "Монтаж кезінде", "While editing"],
  audio: ["Ovozni ajratishda", "При извлечении звука", "Дыбысты бөлгенде", "While extracting the sound"],
  bad_file: ["Buzuq yoki notanish fayl", "Повреждённый или незнакомый файл", "Бүлінген немесе бейтаныс файл", "A damaged or unknown file"],
  download: ["Yuklab olishda", "При скачивании", "Жүктеп алғанда", "While downloading"],
  transcribe: ["Nutqni tanishda", "При распознавании речи", "Сөзді тану кезінде", "While recognizing speech"],
  ai: ["AI tahlilida", "При анализе AI", "AI талдауында", "In the AI analysis"],
  other: ["Boshqa sabab", "Другая причина", "Басқа себеп", "Another reason"]
};
const NAMES = { uz: "O'zbek", ru: "Русский", kk: "Қазақ", en: "English" };
const MONTHS = { uz: "yan fev mar apr may iyn iyl avg sen okt noy dek", ru: "янв фев мар апр мая июн июл авг сен окт ноя дек", kk: "қаң ақп нау сәу мам мау шіл там қыр қаз қар жел", en: "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec" };
const MAX_WHY = 300, MAX_CAST = 4000, MAX_N = 100;

let T = A.uz, li = 0;
const say = (key, v) => T[key].replace(/\{(\w+)\}/g, (_, k) => v[k]);
const num = n => String(Math.round(Number(n) || 0)).replace(/\B(?=(\d{3})+$)/g, " ");
const two = x => String(x).padStart(2, "0");
const day = d => `${d.getDate()} ${MONTHS[h.ui()].split(" ")[d.getMonth()]}`;
// The admin's own clock for moments, the bot's clock (UTC + z) for the chart's days.
const at = t => { const d = new Date(t * 1000), now = new Date(); return (d.toDateString() === now.toDateString() ? "" : day(d) + (now - d < 300 * 864e5 ? "" : " " + d.getFullYear()) + ", ") + two(d.getHours()) + ":" + two(d.getMinutes()); };
const botDay = (t, z) => { const d = new Date((t + z * 3600) * 1000); return { d: `${d.getUTCDate()} ${MONTHS[h.ui()].split(" ")[d.getUTCMonth()]}`, h: two(d.getUTCHours()) + ":00" }; };
const who = p => p.name || (p.u ? "@" + p.u : "ID " + p.id);
const whoSub = p => p.name && p.u ? "@" + p.u : "";

// --- State: which screen, and what the bot said for it. Nothing of it is kept on the phone, but
// the text of a message that is being written.
let stack = [{ s: "home" }], days = 7, seen = {}, shown = null, turn = 0, bar = -1;
let order = "recent", query = "", many = 40, typing = 0;
let gift = { n: 3, why: "" }, cast = { t: "", texts: null }, castNow = null, watch = 0, busy = false;
const top = () => stack[stack.length - 1];
const kept = v => { try { return v === undefined ? JSON.parse(localStorage.getItem("adm.cast")) : v ? localStorage.setItem("adm.cast", JSON.stringify(v)) : localStorage.removeItem("adm.cast"); } catch (e) { return null; } };
{ const was = kept(); if (was && typeof was.t === "string") cast = { t: was.t, texts: was.texts && LANGS.every(l => typeof was.texts[l] === "string") ? was.texts : null }; }

const call = (name, body, wait) => h.api("POST", "/app/admin/" + name, body || {}, wait);
// What a refusal means, in words.
const reason = e => e.status === 403 ? T.notAdmin : e.status === 401 || e.message === "no sign" ? T.sign : e.message === "path" ? T.oldBot : e.message === "old" ? T.tooOld
  : e.message === "busy" ? T.busyC : e.message === "nobody" ? T.gone : e.status ? T.wrong : T.offline;

// The screen's data: what was here last time shows at once, the bot's answer replaces it.
async function load(quiet) {
  const me = ++turn, { s, id } = top(), key = s + (id || "") + (["home", "fails", "inv", "pays"].includes(s) ? days : s === "people" ? order + query + many : "");
  const ask = { home: () => call("stats", { d: days }), fails: () => call("fails", { d: days }), inv: () => call("invites", { d: days }), pays: () => call("pays", { d: days }),
    people: () => call("users", { q: query, o: order, n: many }), user: () => call("user", { id }) }[s];
  shown = seen[key] || (s === "people" && quiet ? shown : null);
  if (!quiet || shown) draw();
  if (!ask) return;
  try {
    if (!(await h.ready())) throw new Error("offline");
    if (me !== turn) return;
    const d = await ask();
    if (me !== turn) return;
    seen[key] = shown = d; draw();
  } catch (e) {
    if (me !== turn) return;
    if (shown && !e.status) return toast(T.offline);
    shown = { bad: reason(e) }; draw();
  }
}
function open(s, id) { stack.push({ s, id }); bar = -1; load(); scrollTo(0, 0); }
// One step back; false: this was the first screen, so the app goes back itself.
function back() {
  clearTimeout(typing);
  if (stack.length < 2) return false;
  stack.pop(); bar = -1; load(); scrollTo(0, 0);
  return true;
}

// --- Pieces ---------------------------------------------------------------------------------
// Where "back" leads, in words.
const named = x => x.s === "user" || (x.s === "gift" && x.id) ? (seen["user" + x.id] ? who(seen["user" + x.id]) : T.people) : { home: T.backA, fails: T.fails, inv: T.inv, pays: T.pays, people: T.people }[x.s];
const head = (title, side) => `<button class="bk" data-a="back">${ic("go")}${esc(stack.length > 1 ? named(stack[stack.length - 2]) : T.back)}</button>` + (title ? `<div class="hrow"><h1>${esc(title)}</h1>${side || ""}</div>` : "");
// Short facts in one line; a fact is never broken in the middle.
const facts = list => list.filter(Boolean).map(x => `<span>${esc(x)}</span>`).join(" ");
const period = () => `<div class="sgm adseg" role="group">${[1, 7, 30].map(d => `<button data-a="days" data-n="${d}" aria-pressed="${d === days}" class="${d === days ? "on" : ""}">${esc(T["d" + d])}</button>`).join("")}</div>`;
const row = (a, icon, title, sub, more) => `<button class="row adr" data-a="${a}"${more || ""}>${icon ? ic(icon) : ""}<span class="g"><strong>${esc(title)}</strong>${sub ? `<small class="mute">${esc(sub)}</small>` : ""}</span>${ic("go")}</button>`;
const tile = (a, label, value, sub) => `<button class="adt" data-a="${a}"><small>${esc(label)}</small><b>${esc(value)}</b><small class="mute">${esc(sub)}</small></button>`;
const bones = n => Array.from({ length: n }, () => '<div class="bone" style="height:72px;border-radius:22px"></div>').join("");
const sorry = text => `<div class="box" role="alert"><p>${esc(text)}</p><button class="cta ghost gapv" data-a="retry">${esc(T.retry)}</button></div>`;
const none = text => `<p class="adnone">${esc(text)}</p>`;

// --- Home -------------------------------------------------------------------------------------
function chart(d) {
  const most = Math.max(1, ...d.bars.map(b => b[1] + b[2])), label = i => { const x = botDay(d.bars[i][0], d.z), y = d.d === 1 ? botDay(d.bars[i][0] + 10800, d.z) : null; return y ? `${x.h}-${y.h}` : x.d; };
  const ticks = d.d === 1 ? [0, 2, 4, 6] : d.d === 7 ? [0, 1, 2, 3, 4, 5, 6] : [0, 10, 20, 29];
  const words = i => `${label(i)}: ${T.ok} ${d.bars[i][1]}, ${T.fail} ${d.bars[i][2]}`;
  return `<div class="adch" style="--n:${d.bars.length}">` + d.bars.map((b, i) => `<button data-a="bar" data-n="${i}" class="${i === bar ? "on" : ""}" aria-label="${esc(words(i))}"><i class="f" style="height:${b[2] / most * 100}%"${b[2] ? "" : " hidden"}></i><i class="d" style="height:${b[1] / most * 100}%"${b[1] ? "" : " hidden"}></i></button>`).join("") + "</div>" +
    `<div class="adax" style="--n:${d.bars.length}">${ticks.map(i => `<span style="grid-column:${d.d === 30 ? (i === 29 ? "26 / 31" : `${i + 1} / span 6`) : i + 1}"${d.d === 30 && i === 29 ? ' class="e"' : ""}>${esc(d.d === 1 ? botDay(d.bars[i][0], d.z).h.slice(0, 2) : d.d === 7 ? botDay(d.bars[i][0], d.z).d.split(" ")[0] : botDay(d.bars[i][0], d.z).d)}</span>`).join("")}</div>` +
    `<div class="adlg"><span><i class="d"></i>${esc(T.ok)}</span><span><i class="f"></i>${esc(T.fail)}</span></div>` +
    `<p class="mute adtip" aria-live="polite">${bar >= 0 && d.bars[bar] ? `<b>${esc(words(bar))}</b>` : esc(d.d === 1 ? T.chartTip1 : T.chartTip)}</p>`;
}
function castCard() {
  const c = castNow;
  if (!c || !c.st || (c.st !== "run" && Date.now() / 1000 - c.t > 86400 * 2)) return "";
  const gone = (c.sent || 0) + (c.blocked || 0) + (c.error || 0), sums = `${T.sent}: ${num(c.sent)}. ${T.blockedN}: ${num(c.blocked)}. ${T.errorN}: ${num(c.error)}`;
  if (c.st === "cut") return `<div class="box adcast warn"><h3>${esc(T.cut)}</h3><p class="mute">${esc(say("cutS", { t: at(c.t) }))}</p></div>`;
  return `<div class="box adcast${c.st === "failed" ? " warn" : ""}"><h3>${esc(c.st === "run" ? T.run : c.st === "done" ? T.doneC : T.stop)}<span>${c.st === "run" && c.n ? `${num(gone)} / ${num(c.n)}` : esc(at(c.t))}</span></h3>` +
    (c.st === "run" ? `<span class="bar2" style="display:block"><i style="width:${c.n ? gone / c.n * 100 : 0}%"></i></span>` : "") + `<p class="mute">${esc(sums)}</p></div>`;
}
function homeHtml(d) {
  const ref = `<button class="lng adref" data-a="ref" aria-label="${esc(T.refresh)}">${ic("re")}</button>`;
  if (!d) return head(T.title, ref) + period() + '<div class="bone" style="height:300px"></div>' + bones(2);
  if (d.bad) return head(T.title) + sorry(d.bad);
  const all = d.done + d.fail, why = (d.why || []).map(w => (WHY[w[0]] || WHY.other)[li]);
  return head(T.title, ref) + period() +
    `<div class="hero"><small class="mute">${esc(T.doneT)}</small><div class="adbig">${num(d.done)}</div><small class="mute">${esc(say("was" + d.d, { n: num(d.was) }))}</small>` +
    (all ? chart(d) + `<p class="adsum">${esc(say("rate", { p: Math.floor(d.done / all * 100) }))}${d.wait ? ", " + esc(say("wait", { n: d.wait })) : ""}</p>` : `<p class="adnone">${esc(T.noneYet)}</p>`) + "</div>" +
    `<div class="adg">${tile("new", T.newP, num(d.new), say("allP", { n: num(d.all) }))}${tile("act", T.actP, num(d.act), T.actS)}${tile("inv", T.inv, num(d.inv[0]), say("invS", { n: num(d.inv[1]) }))}${tile("pays", T.pays, num(d.pay[1]), say("paysS", { n: num(d.pay[0]) }))}</div>` +
    row("fails", "warn", d.fail ? `${T.fails}: ${num(d.fail)}` : T.noFails, why.slice(0, 2).map((x, i) => i ? x.charAt(0).toLowerCase() + x.slice(1) : x).join(", ")) +
    `<h2 class="sec">${esc(T.manage)}</h2><div id="adCast">${castCard()}</div>` + row("people", "find", T.find, T.findS) + row("cast", "say", T.cast, T.castS) + row("giftAll", "gift", T.giftAll, T.giftAllS);
}

// --- Lists ------------------------------------------------------------------------------------
function failsHtml(d) {
  return head(T.fails) + period() + (!d ? bones(4) : d.bad ? sorry(d.bad) : (d.rows.length ? d.rows.map(j => `<details class="box adf"><summary><span class="g"><strong>${esc((WHY[j.why] || WHY.other)[li])}</strong><small class="mute">${facts([at(j.t), who(j), say("sec", { n: j.s })])}</small></span>${ic("go")}</summary><p class="adcode">#${j.job} ${esc(j.err)}</p><button class="cta ghost" data-a="user" data-id="${j.id}">${esc(who(j))}</button></details>`).join("") : none(T.failsNo)) +
    (d.pages.length ? `<h2 class="sec">${esc(T.pagesT)}</h2>` + d.pages.map(p => `<div class="box"><small class="mute">${facts([at(p.t), say("times", { n: p.n })])}</small><p class="adcode">${esc(p.err)}</p></div>`).join("") : ""));
}
const personRow = (p, sub, side) => `<button class="row adr" data-a="user" data-id="${p.id}"><span class="g"><strong>${esc(who(p))}</strong><small class="mute">${facts([whoSub(p), ...sub])}</small></span>${side ? `<b class="adside">${side}</b>` : ic("go")}</button>`;
function invHtml(d) {
  return head(T.inv) + period() + (!d ? bones(4) : d.bad ? sorry(d.bad) : d.rows.length ? `<p class="mute adsum">${esc(say("invSum", { n: num(d.n), m: num(d.made), b: num(d.bonus) }))}</p>` + d.rows.map(p => personRow(p, say("invRow", { n: p.n, m: p.made, b: p.bonus }).split(", "))).join("") : none(T.invNo));
}
function paysHtml(d) {
  return head(T.pays) + period() + (!d ? bones(4) : d.bad ? sorry(d.bad) : `<p class="mute adsum">${esc(say("paysSum", { n: num(d.n), s: num(d.stars), m: num(d.everN), e: num(d.ever) }))}</p>` + (d.rows.length ? d.rows.map(p => personRow(p, [at(p.t), say("packRow", { n: p.v }), p.back ? T.returned : ""], `${h.STAR}${num(p.stars)}`)).join("") : none(T.paysNo)));
}
const peopleRows = d => !d ? bones(5) : d.bad ? sorry(d.bad) : d.rows.length ? d.rows.map(p => personRow(p, [say("vids", { n: p.v }), order === "new" ? say("came", { t: at(p.first) }) : say("lastSeen", { t: at(p.last) })])).join("") + (d.more ? `<button class="cta ghost gapv" data-a="more">${esc(T.more)}</button>` : "") : none(T.nobody);
const peopleHtml = d => head(T.people) + `<div class="field adq">${ic("find")}<input id="adQ" type="search" enterkeyhint="search" autocomplete="off" autocapitalize="words" spellcheck="false" maxlength="64" placeholder="${esc(T.search)}" aria-label="${esc(T.search)}"></div>` +
  `<div class="sgm adseg" role="group">${[["recent", T.recent], ["new", T.newest], ["top", T.top]].map(([o, x]) => `<button data-a="order" data-n="${o}" aria-pressed="${o === order}" class="${o === order ? "on" : ""}">${esc(x)}</button>`).join("")}</div><div id="adL">${peopleRows(d)}</div>`;

// --- One person ---------------------------------------------------------------------------------
function userHtml(d) {
  if (!d || d.bad) return head("") + (d ? sorry(d.bad) : bones(3));
  const cell = (label, v) => `<div><b>${num(v)}</b><small class="mute">${esc(label)}</small></div>`, line = (k, v) => `<div class="adkv"><span class="mute">${esc(k)}</span><span>${esc(v)}</span></div>`;
  return head("") + `<h1 class="adname">${esc(who(d))}</h1>${whoSub(d) ? `<p class="mute">${esc(whoSub(d))}</p>` : ""}` +
    (d.blocked || d.quiet ? `<p class="note2 gapv">${esc(d.blocked ? T.blocked : T.quiet)}</p>` : "") +
    `<div class="box ad3">${cell(T.bonusN, d.bonus)}${cell(T.paidN, d.paid)}${cell(T.doneN, d.done)}${cell(T.failN, d.fail)}</div>` +
    `<button class="cta gapv" data-a="gift" data-id="${d.id}">${ic("gift")}${esc(T.gift)}</button>` +
    `<div class="box">${line(T.last, at(d.last))}${line(T.first, at(d.first))}${line(T.friendsN, num(d.friends))}${line(T.starsN, num(d.stars))}${line(T.lang, NAMES[d.l] || d.l)}${line(T.id, d.id)}</div>`;
}

// --- Bonus ----------------------------------------------------------------------------------------
function giftHtml() {
  const id = top().id, p = id && seen["user" + id];
  return head("") + `<h1 class="adname">${esc(id ? T.gift : T.giftAll)}</h1><p class="mute">${esc(id ? say("giftTo", { n: p ? who(p) : "ID " + id }) : T.giftAllP)}</p>` +
    `<div class="box"><h3>${esc(id ? T.howManyOne : T.howMany)}</h3><div class="adstep"><button data-a="step" data-n="-1" aria-label="${esc(T.less)}">−</button><input id="adN" type="text" inputmode="numeric" maxlength="3" value="${gift.n}" aria-label="${esc(id ? T.howManyOne : T.howMany)}"><button data-a="step" data-n="1" aria-label="${esc(T.plus)}">+</button></div></div>` +
    `<label class="adlab" for="adW">${esc(T.why)}</label><textarea id="adW" class="adta" maxlength="${MAX_WHY}" placeholder="${esc(T.whyPh)}"></textarea><small class="mute adnote">${esc(T.whyS)}</small>` +
    `<button class="cta gapv" data-a="look" id="adGo">${esc(T.look)}</button>`;
}
const bubbles = list => list.map(([l, n, text]) => `<div class="adbub"><small class="mute">${esc(NAMES[l] || l)}${n ? `, ${num(n)}` : ""}</small><p class="bub">${esc(text)}</p></div>`).join("");
const sheetHead = t => `<div class="sh"><h2>${esc(t)}</h2><button class="x" data-x aria-label="${esc(T.close)}">${ic("x")}</button></div>`;
async function look() {
  const id = top().id, body = { n: gift.n, why: gift.why.trim(), ...(id ? { id } : { all: 1 }) };
  await work(async () => {
    const d = await call("bonus", body, 95000);
    const one = d.who;
    sheet(sheetHead(one ? who(one) : T.checkG) + (one ? `<p class="adline">${esc(say("bal", { a: d.have, b: d.have + d.v }))}</p>${d.blocked ? `<p class="err">${esc(T.blocked)}</p>` : ""}` : "") +
      (d.raw ? `<p class="err" style="margin-top:12px">${esc(T.raw)}</p>` : "") + `<p class="mute" style="margin-top:12px">${esc(T.willGet)}</p>` + bubbles(d.msg.map(m => one ? [m[0], 0, m[2]] : m)) +
      `<div class="fixb"><button class="cta" data-a="give" data-k="${esc(d.k)}">${esc(one ? say("giveOne", { v: d.v }) : say("giveAll", { n: num(d.n), v: d.v }))}</button><button class="cta ghost gapv" data-x>${esc(T.cancel)}</button></div>`);
  });
}
async function give(k) {
  await work(async () => {
    const d = await call("bonusgo", { k }, 30000);
    haptic("success"); gift = { n: 3, why: "" }; seen = {};
    if (top().s === "gift") back();
    giftSheet(d); follow(k, d);
  });
}
const giftSheet = d => sheet(sheetHead(T.given) + `<p class="mute" style="margin-top:10px">${esc(say("givenS", { n: num(d.n) }))}</p><div class="box ad3" id="adSent">${sentCells(d)}</div><button class="cta ghost gapv" data-x>${esc(T.close)}</button>`);
const sentCells = d => [[T.sent, d.sent], [T.blockedN, d.blocked], [T.errorN, d.error], [T.left, d.wait]].map(([l, v]) => `<div><b>${num(v)}</b><small class="mute">${esc(l)}</small></div>`).join("");
// How many of the messages have arrived, while that window is open.
async function follow(k, d) {
  while (d.wait && $("adSent")) {
    await new Promise(done => setTimeout(done, 1500));
    try { d = await call("bonusnow", { k }); } catch (e) { return; }
    if ($("adSent")) $("adSent").innerHTML = sentCells(d);
  }
}

// --- A message to everyone ------------------------------------------------------------------------
function castHtml() {
  const t4 = cast.texts;
  return head(T.cast) + `<div id="adCast">${castCard()}</div>` + (t4
    ? `<p class="mute">${esc(T.edit4)}</p>` + LANGS.map(l => `<label class="adlab" for="adC${l}">${NAMES[l]}</label><textarea id="adC${l}" class="adta" data-l="${l}" maxlength="${MAX_CAST}"></textarea>`).join("") +
      `<button class="cta gapv" data-a="check" id="adGo">${esc(T.next)}</button><button class="cta ghost gapv" data-a="anew">${esc(T.again)}</button>`
    : `<label class="adlab" for="adT">${esc(T.text)}</label><textarea id="adT" class="adta tall" maxlength="${MAX_CAST}" placeholder="${esc(T.textPh)}"></textarea><small class="mute adnote">${esc(T.trS)}</small>` +
      `<button class="cta gapv" data-a="words" id="adGo">${esc(T.tr)}</button><button class="cta ghost gapv" data-a="own">${esc(T.own)}</button>`);
}
async function words() {
  const t = cast.t.trim(), b = $("adGo");
  if (b) b.textContent = T.trWait;
  await work(async () => {
    const d = await call("words", { t }, 95000);
    if (d.texts) cast.texts = Object.fromEntries(LANGS.map(l => [l, String(d.texts[l] || "")])); else { own(); toast(T.trNo); }
    kept(cast);
  });
  if (top().s === "cast") { draw(); if (cast.texts) scrollTo(0, 0); }
}
// Every language starts from what was written, so nothing is typed twice.
function own() { cast.texts = Object.fromEntries(LANGS.map(l => [l, l === h.ui() ? cast.t.trim() : ""])); }
async function check() {
  if (LANGS.some(l => !cast.texts[l].trim())) return toast(T.empty4);
  await work(async () => {
    const d = await call("cast", { texts: cast.texts });
    sheet(sheetHead(say("castQ", { n: num(d.n) })) + `<p class="mute" style="margin-top:10px">${esc(T.castW)} ${esc(T.offP)}</p>` + bubbles(LANGS.filter(l => d.by[l]).map(l => [l, d.by[l], cast.texts[l].trim()])) +
      `<div class="fixb"><button class="cta" data-a="castGo" data-k="${esc(d.k)}">${esc(T.castYes)}</button><button class="cta ghost gapv" data-x>${esc(T.cancel)}</button></div>`);
  });
}
async function castGo(k) {
  await work(async () => {
    castNow = await call("castgo", { k }, 30000);
    haptic("success"); cast = { t: "", texts: null }; kept(null); shut();
    stack = [{ s: "home" }]; load(); scrollTo(0, 0); watchCast();
  });
}
async function watchCast() {
  clearTimeout(watch);
  try { castNow = await call("castnow"); } catch (e) { return; }
  if ($("adCast")) $("adCast").innerHTML = castCard();
  if (castNow.st === "run" && h.shown()) watch = setTimeout(watchCast, 3000);
}

// One thing at a time: a second tap while the bot answers does nothing. An error is said in words.
async function work(job) {
  if (busy) return;
  busy = true;
  const b = document.activeElement && document.activeElement.closest ? document.activeElement.closest("button[data-a]") : null, go = $("adGo");
  for (const x of [b, go]) if (x) x.disabled = true;
  try { if (!(await h.ready())) throw new Error("offline"); await job(); }
  catch (e) { haptic("error"); toast(reason(e)); }
  finally { busy = false; if (b) b.disabled = false; ready(); }
}
function ready() {
  const go = $("adGo"); if (!go || busy) return;
  const s = top().s;
  go.disabled = s === "gift" ? gift.why.trim().length < 3 || !(gift.n >= 1 && gift.n <= MAX_N) : cast.texts ? LANGS.some(l => !cast.texts[l].trim()) : cast.t.trim().length < 2;
}

// --- Drawing ----------------------------------------------------------------------------------------
function draw() {
  T = A[h.ui()]; li = LANGS.indexOf(h.ui());
  const s = top().s, box = $("v-admin"), q = $("adQ");
  if (s === "people" && q && box.lang2 === h.ui()) { // only the list: the keyboard stays open
    $("adL").innerHTML = peopleRows(shown);
    box.querySelectorAll("[data-a=order]").forEach(b => { b.classList.toggle("on", b.dataset.n === order); b.setAttribute("aria-pressed", b.dataset.n === order); });
    return;
  }
  box.lang2 = h.ui();
  box.innerHTML = { home: homeHtml, fails: failsHtml, inv: invHtml, pays: paysHtml, people: peopleHtml, user: userHtml, gift: giftHtml, cast: castHtml }[s](shown);
  if ($("adQ")) $("adQ").value = query;
  if ($("adW")) $("adW").value = gift.why;
  if ($("adT")) $("adT").value = cast.t;
  if (cast.texts) box.querySelectorAll("[data-l]").forEach(a => { a.value = cast.texts[a.dataset.l]; a.style.height = "auto"; a.style.height = Math.max(96, a.scrollHeight) + "px"; });
  ready(); h.chrome();
}
const setN = n => { gift.n = Math.max(1, Math.min(MAX_N, n)); $("adN").value = gift.n; ready(); };
document.addEventListener("click", e => {
  const b = e.target.closest("[data-a]");
  if (!b) return;
  const d = b.dataset, a = d.a;
  if (a === "back") { if (!back()) h.leave(); }
  else if (a === "days") { haptic("pick"); days = Number(d.n); bar = -1; load(); }
  else if (a === "bar") { haptic("pick"); bar = bar === Number(d.n) ? -1 : Number(d.n); draw(); const x = $("v-admin").querySelector(`[data-a=bar][data-n="${d.n}"]`); if (x) x.focus({ preventScroll: true }); }
  else if (a === "ref" || a === "retry") { load(); if (top().s === "home") watchCast(); }
  else if (a === "new" || a === "act" || a === "people") { order = a === "new" ? "new" : "recent"; query = ""; many = 40; open("people"); }
  else if (a === "order") { haptic("pick"); order = d.n; many = 40; load(true); }
  else if (a === "more") { many = Math.min(200, many + 80); load(true); }
  else if (a === "user") open("user", Number(d.id));
  else if (a === "gift" || a === "giftAll") { gift = { n: a === "gift" ? 3 : 1, why: "" }; open("gift", Number(d.id) || 0); }
  else if (a === "step") { haptic("pick"); setN(gift.n + Number(d.n)); }
  else if (a === "look") look();
  else if (a === "give") give(d.k);
  else if (a === "words") words();
  else if (a === "own") { own(); kept(cast); draw(); scrollTo(0, 0); }
  else if (a === "anew") { cast.texts = null; kept(cast.t ? cast : null); draw(); scrollTo(0, 0); }
  else if (a === "check") check();
  else if (a === "castGo") castGo(d.k);
  else if (["fails", "inv", "pays", "cast"].includes(a)) open(a);
});
$("v-admin").addEventListener("input", e => {
  const x = e.target;
  if (x.id === "adQ") { clearTimeout(typing); typing = setTimeout(() => { query = x.value.trim(); many = 40; load(true); }, 350); return; }
  if (x.id === "adN") gift.n = Number(x.value.replace(/\D/g, "")) || 0;
  else if (x.id === "adW") gift.why = x.value;
  else if (x.id === "adT") { cast.t = x.value; kept(cast.t ? cast : null); }
  else if (x.dataset.l && cast.texts) { cast.texts[x.dataset.l] = x.value; kept(cast); }
  ready();
});
$("v-admin").addEventListener("focusout", e => { if (e.target.id === "adN") setN(gift.n || 1); });
$("v-admin").addEventListener("keydown", e => { if (e.key === "Enter" && (e.target.id === "adQ" || e.target.id === "adN")) e.target.blur(); });

const css = document.createElement("style");
css.textContent = `
.adseg{background:var(--s1);margin-bottom:12px}.adref{padding:0;width:44px;justify-content:center}.hrow h1{min-width:0;overflow-wrap:anywhere}
.adbig{font-size:64px;line-height:1;font-weight:800;letter-spacing:-.045em;margin:6px 0 6px}
.adch{display:grid;grid-template-columns:repeat(var(--n),minmax(0,1fr));height:132px;margin-top:18px;border-bottom:1px solid var(--line)}
.adch button{display:flex;flex-direction:column;justify-content:flex-end;align-items:center;gap:2px;height:100%;border-radius:8px 8px 0 0}
.adch i{display:block;width:min(24px,calc(100% - 2px));min-height:3px;flex:none}.adch i:first-of-type,.adch i[hidden]+i{border-radius:4px 4px 0 0}.adch .d{background:var(--lime);flex-shrink:1}.adch .f{background:#ff8d78}
.adch .on{background:#ffffff14}
.adax{display:grid;grid-template-columns:repeat(var(--n),minmax(0,1fr));margin-top:6px;font-size:12.5px;color:var(--mute);font-variant-numeric:tabular-nums;white-space:nowrap}.adax span{text-align:center;grid-row:1}.adch[style*="30"]+.adax span{text-align:left}.adch[style*="30"]+.adax .e{text-align:right}
.adlg{display:flex;gap:16px;margin-top:12px;font-size:14px}.adlg i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:7px}.adlg .d{background:var(--lime)}.adlg .f{background:#ff8d78}
.adtip{font-size:14px;margin-top:8px;min-height:21px}.adtip b{color:var(--ink);font-weight:600}.adsum{margin-top:10px;padding-top:10px;border-top:1px solid var(--line);font-size:15px}p.mute.adsum{border:0;padding:0;margin:0 0 12px}
.adg{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:10px}.adt{display:flex;flex-direction:column;justify-content:flex-start;background:var(--s1);border-radius:var(--r);padding:14px 16px;min-height:104px}.adt small{display:block;line-height:1.3}.adt b{display:block;font-size:30px;line-height:1.15;font-weight:750;letter-spacing:-.03em;margin:3px 0}
.adr{margin-bottom:10px;text-align:start}.adr strong{overflow-wrap:anywhere}.adr>svg:first-child{color:var(--mute)}.adr>svg:last-child{color:var(--mute);width:20px}.adside{display:flex;align-items:center;gap:6px;font-weight:650}
.adr .g small,.adf .g small{display:flex;flex-wrap:wrap;gap:0 10px}.adnone{text-align:center;color:var(--mute);padding:34px 16px}
.adcast{margin:0 0 10px}.adcast p{font-size:14px;margin-top:8px}.adcast h3{margin-bottom:0}.adcast.warn{box-shadow:inset 0 0 0 2px #ff8d78}
.adq{position:relative;margin:0 0 10px}.adq svg{position:absolute;left:16px;top:17px;color:var(--mute);pointer-events:none}.field.adq input{padding-left:50px;background:var(--s1);-webkit-appearance:none}.adq input::-webkit-search-cancel-button{display:none}
.adf{margin:0 0 10px;padding:0}.adf summary{display:flex;align-items:center;gap:12px;padding:14px 16px;min-height:60px;cursor:pointer;list-style:none}.adf summary::-webkit-details-marker{display:none}.adf .g{flex:1}.adf strong,.adf small{display:block;line-height:1.3}.adf strong{font-weight:600}.adf svg{width:20px;transform:rotate(90deg);color:var(--mute)}.adf[open] svg{transform:rotate(-90deg)}.adf .cta{min-height:48px;font-size:16px;width:calc(100% - 32px);margin:0 16px 16px}
.adcode{font:13px/1.45 ui-monospace,Menlo,Consolas,monospace;color:var(--mute);overflow-wrap:anywhere}.adf .adcode{padding:0 16px 14px}.box>.adcode{margin-top:4px}
.adname{font-size:28px;margin:4px 0;overflow-wrap:anywhere}.ad3{display:grid;grid-template-columns:1fr 1fr;gap:16px 12px;margin-top:16px}.ad3 b{display:block;font-size:28px;line-height:1.1;font-weight:750;letter-spacing:-.03em}.ad3 small{display:block;margin-top:2px}
#sheet .ad3{background:var(--s2)}
.adkv{display:flex;justify-content:space-between;gap:16px;padding:9px 0}.adkv+.adkv{border-top:1px solid var(--line)}.adkv span:last-child{text-align:end;overflow-wrap:anywhere;user-select:text}
.adstep{display:grid;grid-template-columns:58px 1fr 58px;gap:10px}.adstep button{height:58px;border-radius:18px;background:var(--s2);font-size:28px;text-align:center}.adstep input{width:100%;height:58px;border:0;border-radius:18px;background:var(--bg);color:inherit;font:750 30px Onest,sans-serif;text-align:center}.adstep input:focus{outline:2px solid var(--lime)}
.adlab{display:block;font-weight:600;margin:18px 0 8px}.adta{min-height:96px;font-size:17px;padding:14px 16px}.adta.tall{min-height:190px}.adnote{display:block;margin-top:8px}
.adline{margin-top:8px;font-size:18px;font-weight:600}.adbub .bub{margin:5px 0 14px;max-width:none}.adbub{margin-top:10px}`;
document.head.appendChild(css);

return { // for index.html; the texts are for the tests
  enter() { stack = [{ s: "home" }]; bar = -1; load(); watchCast(); },
  back, draw,
  again() { if (top().s === "home") { load(true); watchCast(); } },
  texts: A, why: WHY
};
};
