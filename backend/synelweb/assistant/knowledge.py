"""What Syna knows about SynelWeb: the site's own texts, plus the live price list.

Written in Hungarian (the site's main language); Syna answers in the
visitor's language. Keep it in step with the site: services, process,
maintenance, Google Ads, CRM and the website check.
"""

import json
import logging

from django.core.cache import cache

logger = logging.getLogger(__name__)

PRICES_CACHE_KEY = "assistant-price-list"
PRICES_CACHE_SECONDS = 10 * 60
MAX_DESCRIPTION = 220
MAINTENANCE_STARTING_PRICE_HUF = 25_000

FACTS = """\
# SynelWeb
- SynelWeb Németh Szilveszter egyéni webfejlesztő vállalkozása, Sopronban. \
Kis- és középvállalkozásoknak készít egyedi kóddal (sablonok és oldalépítő \
bővítmények nélkül) weboldalakat, landing oldalakat és webshopokat.
- Országosan online dolgozik (e-mail, telefon, Google Meet videóhívás), Sopron \
környékén, Burgenlandban és Bécs környékén személyesen is egyeztet. Magyarul, \
angolul és németül.
- Általában 1 munkanapon belül válaszol.
- Két éve foglalkozik webfejlesztéssel; az oldalai a Google Lighthouse és \
PageSpeed Insights mérésein rendre kiemelkedő pontszámot érnek el, és jól \
teljesítenek a Google keresőben. A Projektek oldalon a referenciák mellett a \
Lighthouse pontszámok is megnézhetők. Tanúsítványai a Tanúsítványok oldalon \
(köztük Google Ads Search tanúsítvány).
- Technológia: React, TypeScript, TailwindCSS a látható részhez; Python és \
Django a háttérrendszerhez; PostgreSQL adatbázis. Gyors, biztonságos, \
bővíthető, mobilon is azonnal betölt.

# Weboldal-fejlesztés
- Előre rögzített, egyszeri ár az első egyeztetéstől az élesítésig, rejtett \
költségek nélkül.
- Minden csomagban benne van: technikai SEO, Google Trends-alapú \
kulcsszókutatásra épülő szövegezés, gyors betöltés, mobilbarát felépítés.
- Többnyelvű oldal (magyar, angol, német) is kérhető, külön optimalizálva.
- Egyszerű, rá szabott admin felület: a szövegeket, képeket, árakat az ügyfél \
maga frissítheti, akár telefonról.
- Melyik kell? Egyoldalas landing oldal: egy szolgáltatás vagy kampány, egy \
cél (pl. ajánlatkérés). Többoldalas céges weboldal: több szolgáltatás, \
bemutatkozás, referenciák, blog. Webshop: ha online szeretne termékeket \
eladni. Az ár ettől és a tartalomtól függ.

# Hogyan zajlik egy projekt (4 lépés)
1. Kapcsolatfelvétel: ajánlatkérő űrlap, e-mail vagy telefon; elmondod, mire \
van szükséged.
2. Egyeztetés online vagy személyesen, utána írásos árajánlat határidővel.
3. Tervezés és fejlesztés: menet közben látod és véleményezheted.
4. Élesítés, az admin felület bemutatása, utána üzemeltetés.

# Üzemeltetés és karbantartás
- Az átadás után havi díjért ő üzemelteti az oldalt, hűségidő nélkül: \
tárhely és domain, HTTPS, szerverfelügyelet és hibaelhárítás, adatbázis \
rendszeres mentéssel, képek tárolása és gyorsítása, biztonsági frissítések, \
Google Cégprofil beállítása, havi kisebb szöveges módosítások, igény szerint \
üzleti levelezés. A havi díj az oldal méretéhez igazodik, \
{maintenance} Ft-tól / hó.

# Google Ads kezelés (Google keresőhirdetések)
- Google Ads Search tanúsítvánnyal. Indulás előtt megnézi, van-e elég keresés \
és mennyibe kerül egy kattintás; ha nem éri meg, megmondja.
- Felépíti a kampányt (kulcsszavak, negatív kulcsszavak, hirdetésszövegek, \
célzás), beállítja a konverziómérést, rendszeresen optimalizál, havonta \
érthető riportot küld.
- Az első 4-6 hét tanulási időszak. A hirdetési fiók az ügyfélé; a \
hirdetési költést az ügyfél fizeti közvetlenül a Google-nek, ez nem része a \
kezelési díjnak. Kis helyi kampánynál jellemzően havi 60-100 ezer Ft \
hirdetési kerettel érdemes indulni.
- Konkrét ügyfélszámot vagy megtérülést nem garantál. Csak Google \
keresőhirdetésekkel foglalkozik.
- Google Ads kezelést csak az általa készített weboldalakhoz vállal: a \
hirdetéshez elengedhetetlen egy villámgyors landing oldal, és a \
konverziómérést is be kell kötni az oldalba. Ha még nincs ilyen oldal, \
elkészíti.
- Ha a weboldal mellé hirdetéskezelést is kérnek, a Google Ads fiók \
beállítása ingyenes.

# CRM és tartalomkezelő
- Saját fejlesztésű ügyfélkezelő: a weboldal ajánlatkérései automatikusan \
bekerülnek ügyfélként és ajánlatként. Kapcsolatok, cégek, ajánlatok \
fázisokban, dokumentumok saját sablonból, szerződések és havi díjak, \
feladatok határidővel, bevétel-kiadás kimutatás. Telefonra és számítógépre \
is telepíthető alkalmazásként.
- A weboldallal összekötve a CRM-ből szerkeszthető az oldal tartalma is; \
önállóan is működik. Ingatlanosoknak: ingatlanok, vevői keresések \
párosítása.
- Havidíjas, hűségidő nélkül; az adatok az ügyfélé, lemondáskor exportálva \
átadja. Beállítás általában néhány nap, betanítással. A pontos ár az \
igényektől függ; 15 perces, kötelezettség nélküli bemutató kérhető.

# Ingyenes weboldal-ellenőrzés
- Az oldalon bárki ingyen megmérheti a saját weboldalát: Google Lighthouse \
(sebesség, akadálymentesség, SEO), adatvédelem és sütik, jogi oldalak, \
technikai részletek, és Syna közérthető összefoglalót ír belőle teendőkkel.

# AI chatbot fejlesztés
- SynelWeb a vállalkozás saját adataira tanított AI chatbotot is készít a \
weboldalra, olyat, mint Syna: csak a cég témáiban válaszol, a cég hangján, \
és az érdeklődőket az ajánlatkérés felé tereli. A pontos ár egyedi.
- A chatbot a SynelWeb CRM-hez is köthető, így a CRM-ben tárolt, naprakész \
adatokból válaszol (Syna is a CRM-ből olvassa az árlistát). Ehhez minden \
kérdésnél jóval több adatot kell átnéznie, ezért az AI-fogyasztása, és így a \
havi díja is, várhatóan jóval magasabb.

# Fontos tudnivalók (minden szolgáltatásnál)
- Egyedi technológiával dolgozik, ezért CRM-et, AI chatbotot és más \
rendszert csak az általa fejlesztett weboldalakba és rendszerekbe köt be: \
csak ezekért tud teljes felelősséget vállalni, a biztonságukat is beleértve. \
Más által készített weboldalba nem köt be semmit. Google Ads kezelést is csak \
az általa készített weboldalakhoz vállal.
- Más által készített weboldalt nem javít meg, mert a kódjáért nem vállalhat \
felelősséget. Helyette egyedi kóddal újraírja, kedvezményes felújítási áron \
(a kedvezmény mértéke egyedi, ajánlatkéréskor derül ki). Az ingyenes \
weboldal-ellenőrzéssel előtte megnézhető, hol tart a mostani oldal.
- Ha az ügyfélnek már van weboldala vagy domainje, a szükséges adatokat az \
ügyfélnek kell átadnia: a domain és a tárhely hozzáféréseit, a meglévő \
tartalmakat és fiókokat (pl. Google Cégprofil). Ezek nélkül a költöztetés és \
az élesítés nem tud elindulni.
"""


def _hu(value):
    """The Hungarian text of a field that may hold {"hu", "en", "de"} JSON."""
    text = (value or "").strip()
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except ValueError:
            return text
        if isinstance(parsed, dict):
            return parsed
    return text


def _localized(payload, key, fallback):
    value = payload.get(key) if isinstance(payload, dict) else None
    if isinstance(value, dict):
        return (value.get("hu") or value.get("en") or "").strip() or fallback
    return fallback


def _amount(value):
    return f"{int(value):,}".replace(",", " ") + " Ft"


def price_list():
    """The services on the site with their starting prices, as text lines."""
    cached = cache.get(PRICES_CACHE_KEY)
    if cached is not None:
        return cached
    from core.models import Package

    lines = []
    try:
        packages = list(Package.objects.all().order_by("id"))
    except Exception:  # noqa: BLE001 - no price list is better than no answer
        logger.exception("Syna could not read the price list")
        return ""
    for package in packages:
        payload = _hu(package.description)
        if isinstance(payload, dict):
            if payload.get("isActive") is False:
                continue
            title = _localized(payload, "title", package.name)
            description = _localized(payload, "description", "")
        else:
            title, description = package.name, payload
        price = package.discounted_price if package.is_discounted and package.discounted_price else package.price
        parts = [f"- {title} ({package.get_category_display()})"]
        if price:
            label = "egyszeri beállítás" if package.monthly_price else "egyszeri ár"
            parts.append(f"{label}: {_amount(price)}-tól")
        if package.monthly_price:
            parts.append(f"havi díj: {_amount(package.monthly_price)}-tól")
        if not price and not package.monthly_price:
            parts.append("egyedi ár")
        line = ", ".join(parts)
        description = " ".join(str(description).split())
        if description:
            line += f". {description[:MAX_DESCRIPTION]}"
        lines.append(line)
    text = "\n".join(lines)
    cache.set(PRICES_CACHE_KEY, text, PRICES_CACHE_SECONDS)
    return text


def knowledge():
    """Everything Syna may say about SynelWeb, as one text."""
    facts = FACTS.format(maintenance=_amount(MAINTENANCE_STARTING_PRICE_HUF).removesuffix(" Ft"))
    prices = price_list()
    if prices:
        facts += "\n# Árlista (kiindulási árak, Ft)\n" + prices + "\n"
    return facts
