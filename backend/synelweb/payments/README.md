# Kártyás fizetések (`/api/payments/`)

Fizetés a Stripe saját oldalán (Checkout). A kártyaadatok soha nem jutnak el ehhez a szerverhez. Egy
`Payment` egy kifizetendő tétel; hogy mihez tartozik, és mi történik, ha kifizették, azt a forrása mondja meg
(`sources.py`):

- `merengo`: a Merengő elfogadott rendelései, maguktól jönnek létre (`merengo/card.py`)
- `synelweb`: az adminban, kézzel létrehozott fizetési kérések a Synelweb ügyfeleinek

## Végpontok

- `GET <id>/`: `{ title, description, amount, expiresAt, state: open | paid | closed, test }`
- `POST <id>/checkout/`: `{ url }`, a Stripe fizetőoldala. Hiba: `not_payable` (409), `unavailable` (503)
- `POST webhook/`: ide szól a Stripe, ha megjött a pénz. Csak az aláírt üzenetet fogadja el.

A visszatérő böngésző semmit nem bizonyít: csak a webhook után számít kifizetettnek valami.

## Beállítás

1. A Stripe-ban (előbb teszt módban) Developers > Webhooks: új végpont, `https://synelweb.fly.dev/api/payments/webhook/`,
   ezekkel az eseményekkel: `checkout.session.completed`, `checkout.session.async_payment_succeeded`.
2. `fly secrets set STRIPE_SECRET_KEY=sk_test_... STRIPE_WEBHOOK_SECRET=whsec_...`
3. A Merengőhöz: `fly secrets set MERENGO_CARD_PAYMENT=1`, a merengo.eu Vercel-projektjében pedig
   `VITE_CARD_PAYMENT=1`, és új build.
4. Próba a 4242 4242 4242 4242 tesztkártyával. **Amíg tesztkulcs van fent, a valódi vevők is csak
   tesztkártyával tudnának fizetni**, ezért a próba után a 3. lépést vond vissza, vagy válts éles kulcsra.
5. Élesben ugyanez az `sk_live_...` kulccsal és az éles módban létrehozott webhook titkával.

Kulcsot soha ne tegyél a repóba. A visszatérítés a Stripe felületén megy, az itteni állapot attól nem változik.
A számlát külön kell kiállítani.

## A Synelweb ügyfeleinek

Az adminban (Kártyás fizetések) már felvehető fizetési kérés, de link csak akkor lesz hozzá, ha a synelweb.hu-n
elkészül a fizetőoldal, és a címe be van állítva: `SYNELWEB_PAYMENT_PAGE=https://synelweb.hu/fizetes`. Az oldal
`?id=<azonosító>` paramétert kap, sikeres fizetés után `&fizetve=1` is jön. A minta hozzá a merengo repó
`pages/fizetes` mappája. A synelweb.hu már most hívhatja a végpontokat (CORS).
