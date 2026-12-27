"""Passwords for the finished gifts: two everyday words and two digits, like "alma-csillag-47".

Easy to read out on the phone and to type. They are simple on purpose: what keeps
strangers out is the limit on wrong guesses (see gifts.py), not their length.
"""

import re
import secrets
import unicodedata

# Words that are spelled without accents, so nobody has to wonder how to type them.
WORDS = """
ablak alma almafa arany asztal bagoly balett balkon barack barka barlang berek bodza bukfenc cica cinege
cinke citrom csacsi csepp cseresznye csiga csillag csipke csokor cukor dallam delfin dinnye doboz domb ecset
eper fagyi falu fecske felleg fenyves fonal fuvola galamb gesztenye gomb gomba gyertya hajnal hangya harang
harmat hegy hinta hold jelmez kabala kacsa kakas kakukk kaland kalap kapu karamell katica kavics keksz
kenguru kert kifli kincs koala kolibri korall korona kukorica labda lakat lampion lant lazac lepke levendula
liget liliom lomb lugas malac mandarin mandula meggy menta mese mozi narancs nefelejcs nyuszi oboa opera
orgona palacsinta panda papaja paplan paprika patak perec piknik pingvin pipacs pitypang pocok polka pompom
puding ribizli rigmus rubin sajt sakk sapka selyem szalag szarka sziget szikla szilva szirom tavasz tenger
toboz toll torta vadon vitorla vonat zebra zongora zsemle
""".split()


def generate():
    first = secrets.choice(WORDS)
    second = secrets.choice([word for word in WORDS if word != first])
    return f"{first}-{second}-{secrets.randbelow(90) + 10}"


def address():
    """The end of the address of a gift, like "szirom-x7k2m9". Short, for the QR code on its card."""
    word = secrets.choice([word for word in WORDS if len(word) <= 8])
    return f"{word}-{''.join(secrets.choice('abcdefghjkmnpqrstuvwxyz23456789') for _ in range(6))}"


def plain(typed):
    """What counts of a typed password: not the capitals, the accents, the spaces or the hyphens."""
    letters = unicodedata.normalize("NFKD", typed).lower()
    return re.sub(r"[^a-z0-9]", "", letters)
