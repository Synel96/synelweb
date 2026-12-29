# Merengő-rendelések (`/api/merengo/`)

A merengo.eu rendelési oldala ide küldi a rendeléseket, bejelentkezés nélkül.
Külön app: a Synelweb többi részéből csak a CRM-et és a Cloudinary-fiókot használja.

## Menete

1. `POST orders/` – üres rendelés, `{ id, token, limits }`. A többi hívás
   törzsében ott kell lennie a `token`-nek; a szerver csak a hashét tárolja.
2. `POST orders/<id>/files/` (`kind`: `memory` | `place` | `model` | `audio`, `name`, `size`) –
   aláírás **egyetlen** fájlhoz. A böngésző az `upload.fields` mezőkkel és a
   fájllal közvetlenül az `upload.url` címre tölt fel.
   `memory`: emlékkép a fő helyszínre, `place`: kép az
   egyik további helyszínről, `model`: kép emberről vagy állatról, akiből 3D modell készül.
   `POST orders/<id>/files/<n>/remove/` törli.
3. `POST orders/<id>/submit/` – az űrlap és a fájlok (`files: [{ id, note, place, figure }]`).
   `scene`: a fő helyszín, a merengo.eu mintáinak azonosítója vagy `egyedi`; az
   utóbbihoz `sceneIdea` is kell. `sceneTitle`: a felirat fölötte. `places`: 1–5
   további helyszín (`[{ title, story }]`), a `title` a felirat. `reference`: megmutatható-e
   referenciaként (nem kötelező). Kell legalább egy
   emlékkép, és minden további helyszínhez egy `place` kép, a helyszín sorszámával
   (`place`, 1-től). `figures`: 0–6 személy vagy kisállat, akiből modell készül
   (`[{ kind: person | pet, name, about }]`), mindegyikhez kell `model` kép, a sorszámával
   (`figure`). A zene (`audio`) a `place`
   helyszíné, e nélkül a fő helyszíné. Az emlékképekhez kötelező a `note` (ki vagy mi van rajta). A
   szerver ekkor kérdezi le a Cloudinarytól, mi érkezett meg valójában.

Hibakódok (`code`): `too_large`, `too_many`, `files_missing`, `no_memories`,
`no_place_images`, `no_figure_images`, `notes_missing`,
`already_sent`, `expired`, `unavailable`.

## A kész ajándék

Minden emlék kézzel készül a merengo repóban (ott a README „Az elkészült ajándék” része írja le), a címe
`merengo.eu/ajandek/<slug>` (angolul `/en/gift/`, németül `/de/geschenk/`, a rendelés nyelve szerint). A személyes tartalma titkosítva van kint, a kulcsát ez a szerver őrzi, és csak a jelszóra
adja ki (`POST /api/merengo/gifts/<slug>/unlock/`, `gifts.py`). A CRM rendelésoldala fizetés után:

- `GET|POST /crm-api/merengo/orders/<id>/gift/` (`link`): a kész emlék linkje, a végén `#` után a kulccsal. Csak
  akkor fogadja el, ha már kint van az oldalon. A vevő a kulcs nélküli címet kapja.
- `GET .../card/`: a választott QR-kártya (`cards.py`). A sablonjait a merengo repó `scripts/qr-card.mjs templates <mappa>`
  parancsa rajzolja, a kódot a szerver írja bele.
- `POST .../deliver/` (`note`): levél a vevőnek a címmel, a jelszóval és a kártyával (PNG és nyomtatható PDF).
  „Átadva” lesz, és ettől számít a két év; ha a levél nem megy el, semmi sem változik. Újraküldhető.

A lejáratkor a rendeléssel a kulcs is törlődik, onnantól a kint maradt titkosított tartalom olvashatatlan.

## Adatvédelem

- A fájlok „authenticated” típusúak: nincs nyilvános címük. Az adminból nyíló
  link 10 percig él.
- A feliratok, a történetek és a levél csak az adminban látszik; a CRM, az értesítés és az
  e-mail csak hivatkozik a rendelésre.
- Naponta fut a `clean_merengo_files`: a lezárt (átadott vagy lemondott)
  rendelések fájljait 30 nap, magát a rendelést egy év után törli, az el nem küldött rendeléseket
  mindenestül 3 nap után. Egy rendelés törlése a fájljait is törli.

## Beállítások (mind elhagyható)

`MERENGO_ORIGINS`, `MERENGO_MAX_IMAGES`, `MERENGO_MAX_PLACE_IMAGES`, `MERENGO_MAX_MODEL_IMAGES`, `MERENGO_MAX_AUDIOS`,
`MERENGO_MAX_IMAGE_MB`, `MERENGO_MAX_AUDIO_MB`, `MERENGO_DRAFT_DAYS`,
`MERENGO_KEEP_DAYS`, `MERENGO_FORGET_DAYS`, `MERENGO_ORDER_RATE`, `MERENGO_ORDER_GLOBAL_RATE`

Értesítés oda megy, ahová az ajánlatkéréseké (`QUOTE_NOTIFY_EMAIL`, CRM push).

## E-mailek a vevőknek

`emails.py`, a sablonok a `templates/merengo/mail/` mappában: visszaigazolás a beérkezett rendelésről, és
igazolás az elállásról. A szerver ugyanaz, mint a többi levélnél (`EMAIL_HOST`), a postafiók külön:
`MERENGO_EMAIL_USER`, `MERENGO_EMAIL_PASSWORD`. Amíg ezek nincsenek beállítva, a vevők nem kapnak
levelet. A válasz a `MERENGO_REPLY_TO` címre megy. A fejléc képe a merengo.eu oldalról jön.

## Elállás

`POST withdrawals/` (`name`, `email`, `contract`, `note`) – a merengo.eu/elallas űrlapja (45/2014. Korm.
rendelet 22. §). A nyilatkozat mindenképp megmarad (admin: Elállások); a válaszban a `receipt` mondja
meg, elment-e az igazolás. Ha nem, kézzel kell elküldeni, erre az értesítés is figyelmeztet.

## Elfogadás és fizetés

`offers.py`, a CRM rendelésoldalának gombjai hívják:

- `POST /crm-api/merengo/orders/<id>/offer/` (`price`, `days`, `note`): a végleges ár, a határidő és az
  utalás adatai levélben. Az állapot „Fizetésre vár” lesz; ha a levél nem megy el, semmi sem változik.
- `POST /crm-api/merengo/orders/<id>/paid/`: megjött a pénz. „Készül” lesz, és visszaigazolás megy a
  szerződésről, mellette az ÁSZF (`<MERENGO_SITE_URL>/aszf.pdf`).
- `POST /crm-api/merengo/orders/<id>/invoice/` (`sent`): elküldted a számlát (`false`: mégsem). Kifizetés után a
  CRM addig jelzi a rendelésnél, hogy számlát kell küldeni, amíg ezt meg nem nyomod.

A vevő azon a nyelven kap minden levelet, amelyiken rendelt (`language`: hu, en, de). A sablonokban a magyar mondat a
kulcs (`{% t %}…{% endt %}`), a fordítások a `locales/` mappában vannak, a hiányzót a teszt jelzi. Külföldre a számlaszám
helyett IBAN megy, ezt a szerver számolja ki; a BIC-et a `MERENGO_BANK_BIC` adja meg.

A számlaszám nélkül (`MERENGO_BANK_ACCOUNT`) nem lehet elfogadni. Továbbiak: `MERENGO_BANK_HOLDER`,
`MERENGO_BANK_NAME`. A számlázási adatok (`billing`), a fizetés módja (`payment`) és az azonnali kezdés
kérése (`earlyStart`) az űrlappal érkeznek; a kezdés kérését az űrlap megköveteli, az API nem. A számlát kézzel kell kiállítani.

### Kártyával

`card.py`, a `payments` app használatával (annak a README-je írja le a Stripe beállítását). Ha a
`MERENGO_CARD_PAYMENT` értéke `1`, és a Stripe kulcsai is megvannak, az elfogadó levélbe egy „Fizetés
bankkártyával” gomb is bekerül: a merengo.eu/fizetes oldalra visz, onnan a Stripe-ra. Ha fizettek, a rendelés
magától „Készül” lesz, elmegy a visszaigazolás, és mi is kapunk értesítést. Átutaláskor továbbra is a CRM
gombját kell megnyomni; ez a kártyás fizetést le is zárja. Újra elküldött ajánlatnál a régi link megszűnik.
Ha mégis olyan rendelésre jön kártyás fizetés, amely már nem arra várt, arról külön figyelmeztetés megy.

## Az ajándék jelszava

Két hétköznapi szó és két számjegy, ékezet nélkül: `alma-csillag-47` (`passwords.py`). A kis- és nagybetű, az
ékezet, a szóköz és a kötőjel beíráskor nem számít. Napi 30 hibás próba után aznapra zárol (`Gift.TRIES`).

- `POST /crm-api/merengo/orders/<id>/password/`: a CRM kéri el; először létrehozza, `{"renew": true}` újat ad,
  és a régi azonnal érvénytelen. Csak kifizetett rendeléshez. A rendelések listájában soha nincs benne.
- `POST /api/merengo/gifts/<ajándék>/unlock/` (`password`): az ajándék oldala kérdezi, a saját szerveréről.
  Válasz: `open`, `wrong_password` vagy `too_many_tries` (`retryAfter`: másodperc). A `since` új jelszónál változik.

A `Gift` külön él a rendeléstől, így a 2 év után is nyitva hagyott ajándék működik tovább; név nincs benne.

## Lejárat

Az átadott emlék 2 évig érhető el, és a rendelés is addig marad meg (`Order.online_until`). Lejárat előtt 45
nappal a napi futás (`clean_merengo_files`) levelet küld a vevőnek, nekünk pedig értesítést (`expiry.py`). Ha a
levél nem megy el, másnap újra próbálja, és erről is szól. A levél után legalább 30 napig semmi sem törlődik,
ahogy az ÁSZF ígéri. Az emlék oldalát nem ez kapcsolja le, azt kézzel kell.

Hosszabbítás: `POST /crm-api/merengo/orders/<id>/extension/` (`years`, `price`, `note`, `until`: a CRM-ben látott
lejárat, hogy két gombnyomás ne hosszabbítson kétszer). A megbeszélt díj beérkezése után kell megnyomni; az évek a
mostani lejárattól számítanak, a vevő levelet kap az új dátumról, és az új lejárat előtt megint szólunk neki.

## A CRM-ben

A CRM „Merengő” oldala az `addon:merengo:orders` gyűjteményből olvas (`crm/mappers.py`), és csak az
állapotot írhatja, azt is csak akkor, ha a hozzá tartozó levél már elment. A fájlokat a `crm.py` adja ki, bejelentkezve, `business` jogosultsággal:

- `GET /crm-api/merengo/files/<id>/preview/`: kisebb JPG, illetve MP3, a szerveren át (a zene
  tekerhető). A Cloudinary-cím, amiről olvas, nem jár le, ezért nem kerülhet a böngészőbe.
- `POST /crm-api/merengo/files/<id>/link/`: az eredeti fájl linkje, 10 percig él.
- `GET /crm-api/merengo/orders/<id>/package/`: minden, ami a munkához kell, egy ZIP-ben (`package.py`): leírás, és az
  eredeti fájlok helyszínenként, szereplőnként külön mappában. Elérhetőség és számlázási adat nincs benne.
- `GET /crm-api/merengo/orders/<id>/brief/`: ugyanez a leírás szövegként, másoláshoz.

## Prices and music

`prices.py` works out the price; merengo.eu shows the same list (`src/prices.ts`). To
raise prices, add a new list here, put it live, then switch the site to it. Orders keep
the price they were sent in with. The ids of the royalty-free music are in
`Order.Music`, the files on merengo.eu (`public/zene/`).
