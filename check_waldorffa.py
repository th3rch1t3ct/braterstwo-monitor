#!/usr/bin/env python3
"""
Sprawdza wolne miejsca na szkoleniu "Kolekcja" (sekcja "Szkolenia kolekcjonerskie")
na Strzelnicy Waldorffa na braterstwo.eu i wysyła powiadomienie push przez ntfy.sh.

Zmienne środowiskowe (w GitHub Actions ustawiane jako Secrets):
  BRATERSTWO_EMAIL     - e-mail do logowania na braterstwo.eu
  BRATERSTWO_PASSWORD  - hasło do braterstwa
  NTFY_TOPIC           - nazwa tematu w aplikacji ntfy (trudna do zgadnięcia)
Opcjonalne:
  NTFY_SERVER          - domyślnie https://ntfy.sh
  TEST_NOTIFY=1        - wyślij testowe powiadomienie z aktualnym stanem, nawet bez wolnych miejsc
  SCHEDULE             - cron, który uruchomił workflow (github.event.schedule); służy do
                         pomijania uruchomień niepasujących do aktualnej strefy czasowej (czas letni/zimowy)
"""
import os
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BASE = "https://braterstwo.eu"
LOCATION_KEYWORD = "Waldorffa"
SECTION_ID = "kolekcja"
WARSAW = ZoneInfo("Europe/Warsaw")

# Dwa harmonogramy z workflow: zimowy (UTC+1) i letni (UTC+2) -> zawsze 8:07, 11:07, 14:07, 17:07, 20:07 w Warszawie
CRON_WINTER = "7 7,10,13,16,19 * * *"
CRON_SUMMER = "7 6,9,12,15,18 * * *"

SPACES_RE = re.compile(r"\((>?\s*\d+)\)")


def log(msg):
    print(f"[{datetime.now(WARSAW):%Y-%m-%d %H:%M}] {msg}", flush=True)


def should_skip_for_dst():
    """GitHub cron działa w UTC. Uruchamiamy oba warianty i pomijamy ten, który nie pasuje do bieżącego czasu."""
    schedule = (os.environ.get("SCHEDULE") or "").strip()
    if not schedule:
        return False  # uruchomienie ręczne
    offset_h = datetime.now(WARSAW).utcoffset().total_seconds() / 3600
    if schedule == CRON_WINTER and offset_h != 1:
        return True
    if schedule == CRON_SUMMER and offset_h != 2:
        return True
    return False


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
    """Zwraca (lista_terminów, czy_znaleziono_sekcję). Termin: dict(name, date, time, spaces, free, cls)."""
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


def main():
    if should_skip_for_dst():
        log("Pomijam: ten wariant harmonogramu nie pasuje do bieżącego czasu (letni/zimowy).")
        return 0

    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (osobisty monitor wolnych miejsc; 5x dziennie)"

    try:
        login(session)
        resp = session.get(f"{BASE}/szkolenia", timeout=30)
        resp.raise_for_status()
        if is_logged_out(resp):
            notify("Nie udało się zalogować na braterstwo.eu – sprawdź e-mail/hasło w GitHub Secrets.",
                   title="Braterstwo: błąd logowania", priority="default", tags="warning")
            return 1
    except Exception as e:  # sieć, zmiana strony itp.
        log(f"Błąd: {e}")
        notify(f"Monitor Waldorffa: błąd ({type(e).__name__}). Sprawdź log w GitHub Actions.",
               title="Braterstwo: błąd", priority="default", tags="warning")
        return 1

    terms, section_found = parse_waldorffa(resp.text)
    if not section_found:
        notify("Nie znalazłem sekcji 'Szkolenia kolekcjonerskie' – strona mogła się zmienić.",
               title="Braterstwo: błąd", priority="default", tags="warning")
        return 1

    for t in terms:
        log(f"{t['name']} {t['date']} {t['time']} | miejsca: {t['spaces']} | {t['cls']}")

    free = [t for t in terms if t["free"]]
    if free:
        lines = [f"{t['date']}, {t['time']}, miejsca: {t['spaces']}" for t in free]
        notify("Kolekcja Waldorffa:\n" + "\n".join(lines), title="WOLNE miejsce – Waldorffa!")
    else:
        log(f"Brak wolnych miejsc na Waldorffa ({len(terms)} terminów, wszystkie zajęte).")
        if os.environ.get("TEST_NOTIFY") == "1":
            dates = ", ".join(t["date"].split(":")[0] for t in terms) or "brak terminów"
            notify(f"TEST: brak wolnych miejsc na Kolekcji Waldorffa. Terminy: {dates}",
                   title="Braterstwo – test", priority="default", tags="test_tube")
    return 0


if __name__ == "__main__":
    sys.exit(main())
