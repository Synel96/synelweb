from unittest import mock

from django.test import SimpleTestCase

from .legal_pages import apply_legal_page_findings, check_legal_pages, inspect_legal_page, text_blocks
from .privacy_audit import legal_link_targets, privacy_audit
from .safe_fetch import FetchError

LAYOUT = "<html lang='hu'><body><nav>Főoldal Szolgáltatások Kapcsolat</nav>{}<footer>© Minta Szalon</footer></body></html>"
HOME = LAYOUT.format("<main><h1>Fodrászat Sopronban</h1><p>Időpontfoglalás egyszerűen.</p></main>")

IMPRINT_OK = LAYOUT.format(
    "<main><h1>Impresszum</h1><p>Szolgáltató: Kovács Anna egyéni vállalkozó. Székhely: 9400 Sopron, Fő tér 1. "
    "E-mail: info@szalon.hu. Adószám: 12345678-1-08. Nyilvántartási szám: 12345678. "
    "Tárhelyszolgáltató: Példa Hosting Kft., 1234 Budapest, Fő utca 2., info@hosting.hu</p></main>"
)
PRIVACY_TEXT = "Az adatkezelő a személyes adatokat a GDPR szerint kezeli. " * 20


def privacy_page(extra=""):
    return LAYOUT.format(f"<main><h1>Adatkezelési tájékoztató</h1><p>{PRIVACY_TEXT}{extra}</p></main>")


def fetch_returning(pages):
    def fake(url, **_kwargs):
        page = pages[url]
        if isinstance(page, Exception):
            raise page
        status, html = page
        return url, status, {}, html.encode()

    return fake


class InspectLegalPageTests(SimpleTestCase):
    home_blocks = set(text_blocks(HOME))

    def test_a_complete_imprint_passes(self):
        self.assertEqual(inspect_legal_page("imprint", IMPRINT_OK, self.home_blocks), {"checked": True})

    def test_an_imprint_without_tax_number_and_hosting_is_incomplete(self):
        page = LAYOUT.format(
            "<main><h1>Impresszum</h1><p>Kovács Anna egyéni vállalkozó, 9400 Sopron, Fő tér 1. "
            "Kapcsolat: info@szalon.hu, telefon: +36 30 123 4567. Nyitvatartás hétfőtől péntekig.</p></main>"
        )
        found = inspect_legal_page("imprint", page, self.home_blocks)
        self.assertEqual(found["missing"], ["taxNumber", "hosting"])

    def test_a_privacy_notice_without_the_naih_is_flagged(self):
        found = inspect_legal_page("privacyPolicy", privacy_page(), self.home_blocks)
        self.assertTrue(found["noAuthority"])
        self.assertEqual(found["authority"], "naih")

    def test_a_privacy_notice_naming_the_naih_passes(self):
        page = privacy_page("Panaszával a Nemzeti Adatvédelmi és Információszabadság Hatósághoz (NAIH) fordulhat.")
        self.assertEqual(inspect_legal_page("privacyPolicy", page, self.home_blocks), {"checked": True})

    def test_a_german_notice_needs_a_supervisory_authority_not_the_naih(self):
        page = "<html lang='de'><body>" + ("Wir verarbeiten Ihre Daten gemäß DSGVO. " * 30) + "Beschwerde bei der Datenschutzbehörde.</body></html>"
        self.assertEqual(inspect_legal_page("privacyPolicy", page, set()), {"checked": True})

    def test_a_draft_left_in_by_a_generator_is_caught(self):
        page = privacy_page("Tervezet – élesítés előtt jogi tanácsadóval átnézni. NAIH")
        self.assertEqual(inspect_legal_page("privacyPolicy", page, self.home_blocks)["placeholder"], "jogi tanácsadóval")

    def test_a_page_with_only_the_menu_and_footer_is_empty(self):
        page = LAYOUT.format("<main><h1>Adatkezelési tájékoztató</h1></main>")
        self.assertTrue(inspect_legal_page("privacyPolicy", page, self.home_blocks)["empty"])

    def test_a_real_imprint_is_not_empty_beside_a_long_home_page(self):
        # The home page has far more text than the imprint; the imprint's
        # text is still its own.
        home = LAYOUT.format("<main>" + "<p>Weboldalt készítek kisvállalkozásoknak, gyorsan és szépen.</p>" * 60 + "</main>")
        self.assertEqual(inspect_legal_page("imprint", IMPRINT_OK, set(text_blocks(home))), {"checked": True})

    def test_a_soft_404_is_broken(self):
        page = "<html><head><title>404 – Az oldal nem található</title></head><body>Hoppá!</body></html>"
        self.assertEqual(inspect_legal_page("privacyPolicy", page, set()), {"broken": True})

    def test_a_page_drawn_in_the_browser_is_not_judged_by_its_text(self):
        page = "<html><body><div id='root'></div><script src='/app.js'></script></body></html>"
        self.assertEqual(inspect_legal_page("imprint", page, set()), {"checked": False})


class CheckLegalPagesTests(SimpleTestCase):
    def test_fetches_each_linked_page_and_reports_what_is_behind(self):
        home = HOME.replace(
            "</main>",
            "<a href='/Impresszum'>Impresszum</a><a href='/adatvedelem'>Adatvédelem</a><a href='mailto:x@y.hu'>ÁSZF</a></main>",
        )
        pages = {
            "https://szalon.hu/Impresszum": (200, IMPRINT_OK),
            "https://szalon.hu/adatvedelem": (404, "<html>Not found</html>"),
        }
        with mock.patch("sitecheck.legal_pages.safe_get", side_effect=fetch_returning(pages)):
            findings = check_legal_pages("https://szalon.hu/", legal_link_targets(home), home)
        self.assertEqual(findings, {"imprint": {"checked": True}, "privacyPolicy": {"broken": True, "httpStatus": 404}})

    def test_an_unreachable_page_counts_as_broken(self):
        home = HOME.replace("</main>", "<a href='/adatvedelem'>Adatvédelem</a></main>")
        with mock.patch("sitecheck.legal_pages.safe_get", side_effect=FetchError("unreachable")):
            findings = check_legal_pages("https://szalon.hu/", legal_link_targets(home), home)
        self.assertTrue(findings["privacyPolicy"]["broken"])

    def test_findings_change_the_status_of_the_privacy_items(self):
        home = HOME.replace("</main>", "<a href='/adatvedelem'>Adatvédelem</a><a href='/impresszum'>Impresszum</a></main>")
        items = privacy_audit(home, {}, None)
        apply_legal_page_findings(
            items,
            {"privacyPolicy": {"broken": True, "httpStatus": 404}, "imprint": {"checked": True, "missing": ["taxNumber"]}},
        )
        by_id = {item["id"]: item for item in items}
        self.assertEqual(by_id["privacyPolicy"]["status"], "fail")
        self.assertEqual(by_id["privacyPolicy"]["data"]["problem"], "broken")
        self.assertEqual(by_id["imprint"]["status"], "warn")
        self.assertEqual(by_id["imprint"]["data"]["problem"], "missing")

    def test_a_missing_link_is_left_as_it_was(self):
        items = privacy_audit(HOME, {}, None)
        apply_legal_page_findings(items, {})
        self.assertEqual({i["id"]: i["status"] for i in items}["privacyPolicy"], "fail")
        self.assertNotIn("problem", {i["id"]: i for i in items}["privacyPolicy"]["data"])
