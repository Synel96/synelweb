# CRM API (`/crm-api/`)

A Synelweb CRM (`synelweb-crm`, `app.synelweb.hu`) ezen keresztül kezeli a
weboldal tartalmát és a saját adatait. A Django admin közben is működik.

## Bejelentkezés

Ugyanazok a Django-felhasználók, mint az adminban; csak **aktív staff**
felhasználó léphet be. Süti alapú munkamenet + CSRF (a token a `/auth/me/`
válaszában is jön, mert a CRM másik aldomainen fut). A belépési kísérletek
IP-nként korlátozottak (`CRM_LOGIN_THROTTLE_RATE`, alapból 10/óra).

## Mi hova kerül

| CRM-gyűjtemény             | Hova ír                      |
| -------------------------- | ---------------------------- |
| `addon:packages:items`     | `core.Package` (Szolgáltatások) |
| `addon:portfolio:items`    | `core.Project` + `ProjectImage` |
| `addon:articles:items`     | `blog.Article`               |
| `addon:certificates:items` | `certificates.Certificate`   |
| `addon:reviews:items`      | `core.Review` (jóváhagyás)   |
| `addon:news:items`         | `core.News` + `NewsParagraph` |
| minden más (kapcsolatok, üzletek, feladatok, …) | `crm.CrmRecord` (JSON) |

A meglévő táblákba ugyanúgy ír, mint az admin (pl. a csomagok és projektek
többnyelvű JSON-leírása), így a publikus API és a weboldal nem változik. A
CRM-ben használt, de a weboldalon nem szereplő adatok (képek alt szövege,
SEO-mezők, kiemelés) a `crm.CrmLink.extra` mezőben vannak. A mentés a
modellek signaljain át ugyanúgy elindítja a Vercel-újraépítést.

## Képfeltöltés (aláírt Cloudinary-feltöltés)

A CRM a képeket közvetlenül a Cloudinary-re tölti fel, de csak a
`POST /crm-api/media/sign/` által adott aláírással. Ezt csak bejelentkezett
staff felhasználó kaphatja meg. Az API secret a szerveren marad (a meglévő
`CLOUDINARY_URL`), nem kell upload preset, és az aláírás csak a
`CRM_MEDIA_FOLDER` (alapból `synelweb`) alatti mappákra és képformátumokra
érvényes, egy órán át.

### Szerződések (privát dokumentumok)

A CRM Szerződések moduljában feltöltött dokumentumok (`kind: "document"`)
Cloudinary „authenticated” raw fájlként tárolódnak: nincs nyilvános linkjük.
Megnyitáskor a `POST /crm-api/media/document-url/` (`{ publicId }`) ad egy
10 percig érvényes letöltési linket, csak bejelentkezett staffnak és csak a
`CRM_MEDIA_FOLDER` alatti fájlokra. Ha egy dokumentumot a CRM-ből törölsz, a
fájl a Cloudinary-n megmarad (a Media Library-ben törölhető).

## Ajánlatkérések

Minden új ajánlatkérésből (`quotes.QuoteRequest`) kapcsolat (vagy a meglévő,
azonos e-mail-című kapcsolat), egy üzlet a `CRM_QUOTE_STAGE` fázisban
(alapból `lead`) és egy e-mail tevékenység lesz az üzenettel. A korábbi
kérések a CRM első betöltésekor kerülnek át.

## Beállítás (Fly.io)

```sh
fly secrets set CRM_ORIGINS=https://app.synelweb.hu
# opcionális: CRM_QUOTE_STAGE=lead CRM_QUOTE_TAG=Weboldal CRM_LOGIN_THROTTLE_RATE=10/hour
#             CRM_MEDIA_FOLDER=synelweb
```

Helyi fejlesztéshez: `CRM_ORIGINS=http://localhost:3000` a `.env`-ben.
