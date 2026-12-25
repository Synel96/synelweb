"""What an order costs, in forints. The amounts are final: no VAT is added.

merengo.eu shows the same prices (src/prices.ts there) and sends the name of the
list it showed. To raise them, add a new list here first and put this live, then
switch the site over: whoever has the form open meanwhile still gets the price
they saw. An old list can go a few days later; orders keep their own price.
"""

from .models import FIGURES_INCLUDED, PLACES_INCLUDED, Order

PRICES = {
    # scene: a main scene of their own, which costs at least this much more
    "2026-12": {"base": 12_500, "place": 2_500, "figure": 2_000, "scene": 5_000},
}


def forints(amount):
    return f"{amount:,} Ft".replace(",", "\u00a0")


def price_of(name, scene, places, figures):
    prices = PRICES[name]
    lines = [{"name": "Alapcsomag", "amount": prices["base"]}]
    if scene == Order.Scene.CUSTOM:
        lines.append({"name": "Egyedi fő helyszín", "amount": prices["scene"]})
    extra = len(places) - PLACES_INCLUDED
    if extra > 0:
        lines.append({"name": f"{extra} további helyszín", "amount": extra * prices["place"]})
    for kind, label in (("person", "személy"), ("pet", "kisállat")):
        extra = sum(figure["kind"] == kind for figure in figures) - FIGURES_INCLUDED[kind]
        if extra > 0:
            lines.append({"name": f"{extra} további {label}", "amount": extra * prices["figure"]})
    return {
        "lines": lines,
        "total": sum(line["amount"] for line in lines),
        # The exact price is agreed on by e-mail.
        "atLeast": scene == Order.Scene.CUSTOM,
    }


def price_text(price):
    if not price:
        return ""
    return forints(price["total"]) + ("-tól" if price["atLeast"] else "")
