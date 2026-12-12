# Ijrochi uchun qo'llanma

> _Oxirgi tahrir: 2026-12-05_ · DOCX: `ProFK_Инструкция_исполнителя_v2.0.0_2026-12-05_uz.docx`
>
> 🇷🇺 На русском: [03-executor.md](03-executor.md)

Bu qo'llanma arizalarni bajaradigan xodimlar uchun: ustalar, santexniklar, elektriklar, farroshlar. Telegram mini-ilovasida yoki bot chatida ishlash mumkin, arizalar esa bir xil.

*Skrinshotlar namunaviy ma'lumotlarda olingan. Rasmlardagi raqamlar yonidagi matndagi qadam raqamlariga mos keladi.*

## Qayerda ishlaysiz

| Usul | Kim uchun | Qanday ochiladi |
| --- | --- | --- |
| Mini-ilova, oddiy rejim | Asosiy usul | Bot chatidagi «Ilova» tugmasi |
| Mini-ilova, sodda rejim | Menejer sodda rejimni yoqib bergan xodimlar: katta tugmalar, minimal matn | Xuddi shu tugma, ilova o'zi sodda rejimda ochiladi |
| Bot chati | Yozishmada tugmalar bilan ishlash qulayroq bo'lsa | Botning asosiy menyusi |

Sodda rejimni menejer xodim kartochkasida yoqadi va o'chiradi. Siz uni o'zingiz almashtira olmaysiz.

**Asosiy qoida.** Arizani olish, «Xarid»ga o'tkazish va ishga qaytarish faqat ariza sizga tayinlangan va siz faol smenada bo'lsangiz mumkin. **O'z arizangizni smena tugagandan keyin ham yopish mumkin.**

## Smena

Smena ikki usulda ochiladi:

- **Jadval bo'yicha.** Agar menejer sizni jadvalga qo'ygan bo'lsa, smena oyna boshlanganda o'zi boshlanadi va oyna tugaganda o'zi tugaydi.
- **Qo'lda.** Ilovada — «Smena» bo'limi → «Smenani boshlash». Botda — «🔄 Smena» → «🔄 Smenani qabul qilish». Jadvalda smena bo'lmasa, rejadan tashqari smena ochiladi, uni qo'lda tugatish kerak.

Faol smenasiz arizani olib, «Xarid»ga o'tkazib va ishga qaytarib bo'lmaydi. Smena tugagan bo'lsa, ilova «Smena tugagan. Davom etish uchun smenani boshlang» deb yozadi.

**Smenani uzatish.** «Smena» bo'limi → «Mening smenalarim» → «Smenani uzatish»: sababini, shoshilinchligini va izohni ko'rsating. Qabul qiluvchi uzatishni qabul qiladi yoki rad etadi, holati «Mening uzatishlarim»da ko'rinadi.

## Arizalar qayerdan keladi

1. **Menejer tayinlagan** — shaxsan sizga yoki mutaxassislik guruhingizga.
2. **Avtomatik taqsimlash** — yangi ariza darhol kerakli mutaxassislikdagi navbatchi ijrochiga tayinlanadi yoki guruhning umumiy pulida paydo bo'ladi.
3. **O'zingiz olgansiz** bo'sh arizalar pulidan. Faqat o'z mutaxassisligingizdagi arizani va faqat smenada olish mumkin. Agar uni allaqachon olishgan bo'lsa, ilova «Arizani boshqa ijrochi allaqachon olgan» deb yozadi.

## Ishdan oldingi suratlar

Ishni boshlashdan oldin joyni suratga oling: oqish, buzilish, aralashuvdan oldingi holat. Ishdan oldingi suratlarni yashovchi va menejer ko'radi, ish hisobotida esa ular ishdan keyingi suratlar yonida turadi. Agar keyin yashovchi «shunday edi» yoki «nimanidir buzdingiz» desa, bu suratlar buni ko'rsatadi.

- Majburiy emas, lekin har bir ariza uchun tavsiya etiladi.
- Faqat o'z arizangizda, ish topshirilmaguncha: «Yangi», «Jarayonda», «Xarid», «Aniqlashtirish», «Qaytarildi» holatlarida. «Bajarildi»dan keyin ishdan oldingi surat qo'shib bo'lmaydi.
- Bitta arizaga 4 tagacha surat. Ariza holati bundan o'zgarmaydi.

Qanday qo'shish mumkin:

1. **Oddiy rejim.** Ariza kartochkasidagi «Ishdan oldingi suratlar» bo'limida «Ishdan oldingi surat qo‘shish»ni bosing. Yonida «Ishdan oldingi suratlar: N / 4» hisoblagichi ko'rinadi.
2. **Sodda rejim.** Kartochkada «Ishdan oldingi surat»ni bosing, joyni suratga oling va yuboring. Aloqa bo'lmasa, surat navbatga turadi va o'zi yuboriladi, kartochkada «Ishdan oldingi surat yuborilishini kutmoqda» yoziladi. Bu «Tayyor» tugmasini to'smaydi.
3. **Bot chati.** Ariza kartochkasida «📷 Ishdan oldingi surat»ni bosing, 4 tagacha surat yuboring va «✅ Tayyor»ni bosing. Bot «📷 Ishdan oldingi suratlar yuklandi: N» deb javob beradi.

Agar ilova yoki bot arizada allaqachon 4 ta ishdan oldingi surat borligini yozsa, limit tugagan: qolgan suratlarni bajarish hisobotiga qo'shing.

## Mini-ilovaning oddiy rejimi

Pastda beshta bo'lim: «Vazifalar», «Smena», «Xarid», «Arxiv», «Profil».

<img src="img/executor-uz/exec-1.png" alt="Vazifalar, ariza kartochkasi va hisobot" width="720">

1. **Vazifalar.** Holati bo'yicha guruhlangan arizalaringiz: «Jarayonda», «Aniqlashtirish», «Yangi».
2. **Ariza kartochkasi.** Manzil, tavsif, yashovchining surati va yashovchi bilan muloqot. Pastda holatga qarab amallar: «Bajarildi», «Xarid», «Ishga olish», «Ishga qaytarish».
3. **Bajarish hisoboti.** Nima qilinganini yozing, ish suratini kameradan yoki galereyadan qo'shing va «Bajarilgan deb belgilash»ni bosing.

**Xarid.** Materiallar kerak bo'lsa, «Xarid»ni bosing va nima sotib olish kerakligini yozing. Ariza «Xarid» holatiga o'tadi va shu nomdagi bo'limda paydo bo'ladi. Materiallar olinganda «Ishga qaytarish»ni bosing.

**Qaytarilgan ariza.** Agar yashovchi ishni qaytargan bo'lsa, arizada qaytarish sababi ko'rinadi. Keyingi qadamni menejer hal qiladi: arizani sizga ishga qaytaradi yoki yopadi. Hozircha hech narsa qilish shart emas.

**Ustaga topshirish.** Bu tugmani faqat muhandislar muhandislik arizalarida ko'radi. U arizani boshqa ijrochiga topshiradi va har birida nechta ariza ishda ekanini ko'rsatadi.

<img src="img/executor-uz/exec-2.png" alt="Smena va arxiv" width="720">

1. **Smena.** Faol smena taymeri, «Smenani boshlash» yoki «Smenani tugatish», «Mening smenalarim» tarixi.
2. **Arxiv.** Bajarilgan va yopilgan arizalar, bajarilganlar hisoblagichi bilan.

## Mini-ilovaning sodda rejimi

Sodda rejim obyektda bir qo'l bilan ishlash uchun qilingan: katta tugmalar, rang, belgi va har bir amal uchun bitta so'z. Pastda ikkita bo'lim: «Arizalarim» va «Olish».

<img src="img/executor-uz/simple-1.png" alt="Til tanlash, arizalarim, kartochka" width="720">

1. **Til.** Birinchi kirishda O‘zbekcha, Ўзбекча yoki Русский ni tanlang.
2. **Arizalarim.** Sizning arizalaringiz. Soatli kulrang «Menejerni kutmoqda» belgisi — ariza «Xarid», «Aniqlashtirish» yoki «Yangi» holatida. Olov belgisi — shoshilinch ariza. «Qaytarildi» — yashovchi ishni qaytargan.
3. **Kartochka.** Manzil, tavsif, yashovchining surati va «Tayyor», «Muammo» hamda «Ishdan oldingi surat» tugmalari («Ishdan oldingi suratlar» bo'limiga qarang).

<img src="img/executor-uz/simple-2.png" alt="Rasm bilan tayyor, muammo, smena" width="720">

1. **Tayyor.** Natijani suratga oling va «Yuborish»ni bosing. Aloqa bo'lmasa, surat saqlanadi va keyin o'zi yuboriladi, plitkada esa «Yuborilishini kutmoqda» yoziladi.
2. **Muammo.** Sababini tanlang: «Material yo‘q», «Kiritishmadi», «Uy egasi uyda yo‘q», «Usta kerak» yoki «Yozish» — o'z so'zlaringiz bilan. Menejer darhol xabar oladi. Yashovchi muammoni ko'rmaydi, ariza holati o'zgarmaydi.
3. **Smena.** «Boshlash» va «Tugatish». Agar suratlar hali yuborilmagan bo'lsa, ilova ogohlantiradi va yuborilishini kutishni so'raydi.

«Olish» bo'limida — mutaxassisligingizdagi bo'sh arizalar va «Olish» tugmasi. Smenada bo'lmasangiz, ilova «Smenani boshlash»ni taklif qiladi.

## Bot chati

Ijrochining asosiy menyusi: «🔄 Smena», «📋 Mening smenalarim», «📋 Mening arizalarim», «🆓 Bo'sh arizalar». Liftlarga xizmat ko'rsatsangiz, «🛗 Liftlar» paydo bo'ladi.

- **Puldan olish.** «🆓 Bo'sh arizalar» → «🙋 Arizani olish». Guruhdagi boshqa navbatchilarga ariza allaqachon olingani haqida xabar boradi.
- **Xarid.** «Jarayonda» holatidagi ariza kartochkasida xaridni tanlang va nima sotib olish kerakligini yozing.
- **Materiallar.** «📦 Materiallar» tugmasi arizani ilovada ochadi: sarflangan materiallarni, qoldiqlarni va materiallar suratini kiriting. Ular surat bilan «Tayyor» bosilganda hisobdan chiqariladi. Tugma UK materiallar hisobini yuritganda bo‘ladi.
- **Yakunlash.** Yakunlashni tanlang, hisobot yozing, surat qo'shing yoki «✅ Mediasiz yakunlash»ni bosing. Tasdiqlang — ariza menejerga tekshiruvga ketadi. Hisobotga faqat surat qabul qilinadi: video va fayllarni bot olmaydi.

**Ishchi guruhda «tayyor».** Agar ishchi guruhga ariza tegi bilan birga «готово», «сделал» yoki «tayyor» deb yozsangiz, bot yangi ariza yaratmaydi. Buning o'rniga u shaxsiy chatga «✅ Qaysi arizani yopdingiz?» xabarini ishdagi arizalaringiz ro'yxati bilan yuboradi. Arizani bosing va rasm oling. Agar guruhdagi xabarga rasm qo'shgan bo'lsangiz, bot arizani shu rasm bilan yopishni taklif qiladi.

**Eslatma.** Soat 18:00 da va smena tugagandan keyin, agar ishdagi arizalaringiz qolgan bo'lsa, bot «🔔 Yopilmagan arizalar: N» deb eslatadi. Bitta ariza bo'yicha — kuniga bir martadan ko'p emas.

## Suv va isitishni o'chirish (santexniklar uchun)

Suv yoki isitishni yopdingizmi — bu haqda aholiga o'zingiz, bitta tugma bilan xabar bering. «Suvni o'chirdim» tugmasini faqat santexnik ko'radi, u faqat faol smenada ishlaydi; smenadan tashqarida ilova «Avval smenani boshlang» deb yozadi. Tugma mini-ilovada, oddiy va sodda rejimda bor. Bot chatida bunday tugma yo'q.

1. Smena ekranida «Suvni o'chirdim» tugmasini bosing.
2. Uchta savolga javob bering: «Nima o'chirildi?» (suv yoki isitish), «Qaysi uylarda?», «Qancha vaqtga?» (1 soat, 2 soat, 4 soat, kun oxirigacha, «Bilmayman»).
3. «Aholiga xabar berilsinmi?» savolini tasdiqlang. Tanlangan uylar aholisi darhol Telegramda xabar oladi, menejerlar ham.
4. Ta'minot tiklanganda «Suv yoqildi» yoki «Isitish yoqildi» tugmasini bosing va tasdiqlang. Aholi ikkinchi xabarni oladi.

O'chirishni uni e'lon qilgan kishi (smenadan keyin ham) yoki smenadagi istalgan santexnik yopa oladi. Unutgan bo'lsangiz, bot eslatadi: «O'chirish muddati tugadi… Yoqildimi?» yoki «Smena tugadi, lekin o'chirish yopilmagan» — xabardagi «✅ Yoqildi» tugmasini bosing.

| Nimani ko'ryapsiz | Bu nimani anglatadi |
| --- | --- |
| «Bu uy bo'yicha allaqachon e'lon qilingan» | Bu uy bo'yicha shunday o'chirish allaqachon ochiq, ikkinchi marta e'lon qilish shart emas |
| «Faqat santexnik e'lon qiladi» | Sizda «santexnik» ixtisosligi yo'q — menejerga murojaat qiling |
| «Bir soatda juda ko'p e'lon» | Bir soatda oltitadan ko'p e'lon mumkin emas; kuting yoki menejerga xabar bering |
| «Faqat muallif yoki smenadagi santexnik yopa oladi» | Smenani boshlang yoki muallifdan so'rang |

Elektr, gaz va internet o'chirilishini menejer e'lon qiladi.

## Tozalash va qo'ng'iroq bo'yicha arizalar

- **Farroshlarga.** Podyezdlarni tozalash topshiriqlari — mini-ilovaning «Tozalash» bo'limida. Ishlash va suratga olish tartibi alohida qo'llanmada: [cleaning-cleaner.uz.md](cleaning-cleaner.uz.md).
- **Dispetcherlarga.** Agar sizga «Dispetcher» roli berilgan bo'lsa, bot menyusida «📞 Qo'ng'iroq bo'yicha ariza» tugmasi bor: qo'ng'iroq qiluvchining telefoni, ma'lumotnomadagi manzil, nima bo'lgani, tavsif, shoshilinchlik. Tizim yashovchini faqat to'liq telefon raqami bo'yicha qidiradi.

## Yakunlangandan keyin nima bo'ladi

1. Ariza «Bajarildi» holatiga o'tadi va menejerga tekshiruvga ketadi.
2. Menejer uni «Ijro etildi» holatiga o'tkazadi yoki izohlar bilan sizga qaytaradi.
3. Yashovchi ishni baho bilan qabul qiladi («Qabul qilindi») yoki qayta ishlashga qaytaradi. Yashovchi arizani qaytarsa, bot sababi va «📂 Ochish» tugmasi bilan «↩️ #N ariza tuzatishga qaytarildi» xabarini yuboradi. Keyingi qadamni menejer hal qiladi.

Xodimlar ishchi guruh orqali yaratgan arizalar yashovchiga qabulga yuborilmaydi: menejer tekshirgandan keyin ular darhol «Qabul qilindi» bo'ladi.

## Holatlar bo'yicha eslatma

| Holat | Sizning amallaringiz |
| --- | --- |
| Yangi | Agar ariza guruhingiz pulida bo'lsa, olish |
| Jarayonda | Xarid, materiallarni hisobdan chiqarish, yakunlash, muammo haqida xabar berish |
| Xarid | Materiallar olinganda ishga qaytarish |
| Aniqlashtirish | Yashovchining javobini kutish, keyin ishga qaytarish. Menejer bunday arizani sizga darhol tayinlashi mumkin — unda u «Jarayonda» holatida keladi |
| Bajarildi | Menejer tekshiruvini kutish |
| Qaytarildi | Menejer qarorini kutish |

## Ko'p beriladigan savollar

| Nimani ko'ryapsiz | Nima qilish kerak |
| --- | --- |
| «Smena tugagan. Davom etish uchun smenani boshlang» | Smenani boshlang. O'z arizangizni smenasiz ham yopish mumkin |
| «Arizani olib bo'lmaydi: siz smenada emassiz yoki u sizning mutaxassisligingiz uchun emas» | Profilda smena va mutaxassislikni tekshiring, xato bo'lsa — menejerga murojaat qiling |
| «Arizani boshqa ijrochi allaqachon olgan» | Boshqa arizani tanlang |
| «Ariza yakunlandi, lekin №… rasm(lar) yuklanmadi» | Ariza allaqachon yopilgan. Yetishmagan rasmlarni menejerga yuboring |
| «Surat juda katta. Yana bir bor oling» | Yangi surat oling |
| «Bo'sh arizalar» ko'rinmayapti | Bo'lim faqat faol smenada ko'rinadi |
| «📦 Materiallar» tugmasi yo‘q | Tugma sizga tayinlangan «Jarayonda» holatidagi arizada va faqat UK materiallar hisobini yuritganda bo‘ladi |

Tayinlash, smenalar va materiallar bo'yicha menejerga murojaat qiling. Bot javob bermasa, `/start` yuboring.
