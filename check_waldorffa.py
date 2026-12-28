#!/usr/bin/env python3
"""
Sprawdza wolne miejsca na szkoleniu "Kolekcja" (sekcja "Szkolenia kolekcjonerskie")
na Strzelnicy Waldorffa na braterstwo.eu i wysyła powiadomienie push przez ntfy.sh.

Działa w pętli: sprawdza stronę co CHECK_INTERVAL sekund (domyślnie 120), aż do przerwania (Ctrl+C).
Musi działać na komputerze lub serwerze, który jest włączony. GitHub Actions nie nadaje się
do sprawdzania co 2 minuty (najkrótszy harmonogram to 5 minut, a uruchomienia bywają opóźnione).

Zmienne środowiskowe:
  BRATERSTWO_EMAIL     - e-mail do logowania na braterstwo.eu
  BRATERSTWO_PASSWORD  - hasło do braterstwa
  NTFY_TOPIC           - nazwa tematu w aplikacji ntfy (trudna do zgadnięcia)
Opcjonalne:
  NTFY_SERVER          - domyślnie https://ntfy.sh
  TEST_NOTIFY=1        - wysyłaj powiadomienie z aktualnym stanem także gdy brak wolnych miejsc
  CHECK_INTERVAL       - co ile sekund sprawdzać (domyślnie 120)
"""
import os
import re
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BASE = "https://braterstwo.eu"
LOCATION_KEYWORD = "Waldorffa"
SECTION_ID = "kolekcja"
WARSAW = ZoneInfo("Europe/Warsaw")
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL", "300"))
USER_AGENT = "Mozilla/5.0 (osobisty monitor wolnych miejsc)"
REQUIRED_ENV = ("BRATERSTWO_EMAIL", "BRATERSTWO_PASSWORD", "NTFY_TOPIC")

SPACES_RE = re.compile(r"\((>?\s*\d+)\)")


class LoginFailed(Exception):
    pass


def log(msg):
    print(f"[{datetime.now(WARSAW):%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def notify(message, title="Braterstwo", priority="high", tags="dart"):
    topic = os.environ["NTFY_TOPIC"]
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    r = requests.post(
        f"{server}/{topic}",
        data=message.encode("utf-8"),
        headers={
            "Title": title.encode("utf-8"),
            "Priority": priority,
            "Tags": tags,
            "Click": f"{BASE}/szkolenia",
        },
        timeout=20,
    )
    r.raise_for_status()
    log(f"Wysłano powiadomienie: {message}")


def login(session):
    r = session.get(f"{BASE}/zaloguj", timeout=30)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    pw = soup.find("input", {"name": "password"})
    form = pw.find_parent("form") if pw else None
    if form is None:
        raise RuntimeError("Nie znaleziono formularza logowania na /zaloguj")
    data = {}
    for inp in form.find_all("input"):
        name = inp.get("name")
        if name:
            data[name] = inp.get("value", "")
    data["email"] = os.environ["BRATERSTWO_EMAIL"]
    data["password"] = os.environ["BRATERSTWO_PASSWORD"]
    action = form.get("action") or r.url  # formularz nie ma action -> POST na ten sam adres
    if action.startswith("/"):
        action = BASE + action
    r = session.post(action, data=data, timeout=30, headers={"Referer": r.url})
    r.raise_for_status()


def is_logged_out(resp):
    return "/zaloguj" in resp.url or "niezalogowany" in resp.text


def parse_waldorffa(html):
    """Zwraca (lista_terminów, czy_znaleziono_sekcję). Termin: dict(name, date, time, spaces, free, mine, cls)."""
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.find(id=SECTION_ID)
    if heading is None:
        return [], False
    # Kafelki sekcji to pierwszy div.events-tiles po nagłówku (przed kolejnym nagłówkiem h2)
    tiles_box = None
    for sib in heading.find_next_siblings():
        if sib.name == "h2":
            break
        if "events-tiles" in (sib.get("class") or []):
            tiles_box = sib
            break
        found = sib.find("div", class_="events-tiles") if hasattr(sib, "find") else None
        if found:
            tiles_box = found
            break
    if tiles_box is None:
        return [], True  # sekcja jest, ale bez terminów

    results = []
    for city in tiles_box.find_all("div", class_="city-section"):
        header = city.find(class_="city-header")
        if not header or LOCATION_KEYWORD not in header.get_text():
            continue
        for tile in city.find_all(class_="event-tile"):
            classes = tile.get("class") or []
            get = lambda c: (tile.find(class_=c).get_text(" ", strip=True) if tile.find(class_=c) else "")
            spaces_text = get("tile-spaces")
            m = SPACES_RE.search(spaces_text)
            reg_active = "reg-active" in classes
            results.append({
                "name": get("tile-header"),
                "date": get("tile-date"),
                "time": get("tile-time"),
                "spaces": m.group(1).replace(" ", "") if m else None,
                "free": bool(m) and "full" not in classes and not reg_active,
                "mine": reg_active,
                "cls": " ".join(classes),
            })
    return results, True


def fetch_terms(session):
    """Pobiera /szkolenia. Jeśli sesja wygasła, loguje się ponownie.
    Zwraca (lista_terminów, czy_znaleziono_sekcję)."""
    resp = session.get(f"{BASE}/szkolenia", timeout=30)
    resp.raise_for_status()
    if is_logged_out(resp):
        log("Sesja wygasła, loguję ponownie.")
        login(session)
        resp = session.get(f"{BASE}/szkolenia", timeout=30)
        resp.raise_for_status()
        if is_logged_out(resp):
            raise LoginFailed("nie udało się zalogować")
    return parse_waldorffa(resp.text)


def report_error(state, text, title):
    """Loguje błąd. Powiadomienie wysyła tylko przy pierwszym błędzie z serii,
    żeby awaria strony nie generowała powiadomienia co 2 minuty."""
    log(text)
    if not state["error"]:
        notify(text, title=title, priority="default", tags="warning")
    state["error"] = True


def slot_key(t):
    return f"{t['date']} {t['time']}"


def check_once(session, state):
    try:
        terms, section_found = fetch_terms(session)
    except LoginFailed:
        report_error(state, "Nie udało się zalogować na braterstwo.eu – sprawdź e-mail/hasło w zmiennych środowiskowych.",
                     "Braterstwo: błąd logowania")
        return
    except Exception as e:  # sieć, zmiana strony itp.
        report_error(state, f"Monitor Waldorffa: błąd ({type(e).__name__}). Sprawdź log.", "Braterstwo: błąd")
        return

    if not section_found:
        report_error(state, "Nie znalazłem sekcji 'Szkolenia kolekcjonerskie' – strona mogła się zmienić.",
                     "Braterstwo: błąd")
        return
    state["error"] = False

    for t in terms:
        log(f"{t['name']} {t['date']} {t['time']} | miejsca: {t['spaces']} | {t['cls']}")

    free = [t for t in terms if t["free"]]
    free_keys = {slot_key(t) for t in free}
    # Powiadamiamy tylko o terminach, o których jeszcze nie powiadomiliśmy.
    # Termin, który znowu się zapełni, wypada z listy – jeśli się zwolni, powiadomimy ponownie.
    alerted_now = state["alerted"] & free_keys
    new = [t for t in free if slot_key(t) not in alerted_now]
    if new:
        lines = [f"{t['date']}, {t['time']}, miejsca: {t['spaces']}" for t in new]
        notify("Kolekcja Waldorffa:\n" + "\n".join(lines), title="WOLNE miejsce – Waldorffa!")
        # Zapisujemy dopiero po udanym wysłaniu, żeby nieudane powiadomienie ponowić przy następnym sprawdzeniu
        alerted_now |= {slot_key(t) for t in new}
    state["alerted"] = alerted_now
    if free and not new:
        log("Wolne terminy bez zmian – już powiadomiono.")
    if not free:
        log(f"Brak wolnych miejsc na Waldorffa ({len(terms)} terminów, wszystkie zajęte).")
        if os.environ.get("TEST_NOTIFY") == "1":
            dates = ", ".join(t["date"].split(":")[0] for t in terms) or "brak terminów"
            notify(f"TEST: brak wolnych miejsc na Kolekcji Waldorffa. Terminy: {dates}",
                   title="Braterstwo – test", priority="default", tags="test_tube")


def main():
    missing = [v for v in REQUIRED_ENV if not os.environ.get(v)]
    if missing:
        log(f"Brak zmiennych środowiskowych: {', '.join(missing)}")
        return 1

    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    state = {"error": False, "alerted": set()}

    log(f"Monitor działa, sprawdzam co {CHECK_INTERVAL} s. Przerwij Ctrl+C.")
    while True:
        started = time.monotonic()
        try:
            check_once(session, state)
        except Exception as e:  # np. ntfy niedostępny – pętla ma działać dalej
            log(f"Nieoczekiwany błąd: {type(e).__name__}: {e}")
        # Odejmujemy czas trwania sprawdzenia, żeby odstępy były równe, co ~CHECK_INTERVAL
        time.sleep(max(0.0, CHECK_INTERVAL - (time.monotonic() - started)))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("Zatrzymano.")
        sys.exit(0)
