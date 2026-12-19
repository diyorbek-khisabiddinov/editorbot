# To‘rt tilda nutq va montaj sinovi

[Google FLEURS](https://huggingface.co/datasets/google/fleurs) to‘plamining har bir til uchun
`test` arxividagi dastlabki ikkita audioyozuv olindi. Har bir yozuv alohida videoga AAC
ovoz yo‘li sifatida qo‘shildi. Botda nutq tili qo‘lda tanlandi, video montaj qilindi va SRT
fayli yaratildi. Barcha sakkizta uslub ishlatildi. Ushbu sinovda tashqi AI ishlatilmadi.

| Til | Uslublar | Asl matndagi so‘zlar | Farqlar | So‘z xatosi (WER) |
|---|---|---:|---:|---:|
| O‘zbek | Premium, Business | 24 | 1 | 4,2% |
| Qozoq | Podcast, Stories | 41 | 5 | 12,2% |
| Rus | Vlog, Viral | 35 | 0 | 0% |
| Ingliz | Cinematic, Luxury | 40 | 4 | 10,0% |
| Jami | 8 ta video | 140 | 10 | 7,1% |

WER qo‘shilgan, tushib qolgan yoki almashgan so‘zlar sonining asl matndagi so‘zlar soniga
nisbatidir. Solishtirishda katta-kichik harflar va apostrof shakllari tenglashtirildi.
So‘zlar Python tilidagi `re.findall(r"\w+", text)` bilan ajratildi. Raqamlar va ularning
so‘z bilan yozilgan shakllari tenglashtirilmadi. Masalan, qozoqcha yozuvdagi 1940 yilining
bir necha so‘z bilan berilishi beshta farqqa olib keldi. O‘zbekcha yozuvda bir so‘zning
qo‘shimchasi xato tanildi.

Bu kichik sinov. Boshqa odamlar, shevalar, shovqin, aralash nutq va musiqa fonida natija
o‘zgarishi mumkin. Natijalar avtomatik til tanlash yoki tashqi AI aniqligini o‘lchamaydi.
Qo‘shimcha sinovda o‘zbekcha va qozoqcha birinchi yozuvlar avto rejimda ham to‘g‘ri ajratildi.

## Fayllarni qayta topish

| Til kodi | Birinchi WAV | Ikkinchi WAV |
|---|---|---|
| uz_uz | 10014255987590674947 | 10056895448049880924 |
| kk_kz | 10021401141536914918 | 1003383318376154990 |
| ru_ru | 10000611681338527501 | 10002861505982796062 |
| en_us | 1003119935936341070 | 10052240106321793346 |

Manba fayllari `data/<til>/audio/test.tar.gz` ichida. Har bir WAV fayl nomiga mos
`data/<til>/test.tsv` satrining uchinchi ustuni asl matn sifatida ishlatildi.
Model nomlari va til bo‘yicha sozlamalar [.env.example](.env.example) faylida berilgan.

## Qo‘shimcha tekshiruvlar

- Har bir uslub uchta formatda tekshirildi. 24 ta renderda shriftlar yuklandi.
- Harakatlanuvchi yuz, bir kadrdagi ikkita yuz, yirik plan va matn uchun alohida joy sinovdan o‘tdi.
- O‘zbekcha videodan qisqa namuna olindi. Natija ovozli, 1080 × 1350 o‘lchamli,
  9,875 soniyali video bo‘ldi.
- Tashqi AI va Telegram uchun test javoblari ishlatildi. Haqiqiy so‘rov yuborilmadi.

## Serverda jonli sinov

Admin botga shaxsiy chatda `/ai test` yuborishi yoki serverda loyiha papkasidan
`python speech_check.py` buyrug‘ini ishga tushirishi mumkin. Sinov har tildagi
birinchi yozuvni ishlatadi. API hisobidan haq olinishi mumkin. Kesh va
foydalanuvchilarning videolari ishlatilmaydi. Hisobotda til, asl matndan farqlar
soni va modellardan nechta javob kelgani ko‘rsatiladi.
