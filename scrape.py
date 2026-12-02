#!/usr/bin/env python3
"""
Scraper du programme de l'Opéra Orchestre national Montpellier.

Lit la page "Saison 2026-2027", visite chaque page spectacle, puis produit :
  - data/events.json  : toutes les données structurées (sert aussi au relecteur de flyers)
  - public/agenda.ics : calendrier auquel on peut s'abonner par URL
  - public/index.html : petite page de présentation avec le lien d'abonnement

Usage :
    python scrape.py                # run complet
    python scrape.py --limit 5      # test sur 5 spectacles
"""
import argparse
import html as htmllib
import json
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BASE = "https://www.opera-orchestre-montpellier.fr"
LIST_URL = BASE + "/saison-26-27/saison-2026-2027/"
SEASON_START_YEAR = 2026  # sept -> déc = 2026 ; janv -> août = 2027. À changer chaque saison.
PARIS = ZoneInfo("Europe/Paris")
UA = "Mozilla/5.0 (compatible; agenda-opera-bot/1.0; calendrier personnel)"
DELAY = 0.7  # secondes entre deux requêtes : on reste poli avec le site
DEFAULT_DURATION = timedelta(hours=2)

FR_DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MONTHS = {
    "janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5,
    "juin": 6, "juillet": 7, "août": 8, "aout": 8, "septembre": 9, "octobre": 10,
    "novembre": 11, "décembre": 12, "decembre": 12,
}
# Ordre important : "Complet"/"Annulé" l'emportent sur "Réserver".
STATUS_PATTERNS = [
    ("cancelled", "annulé"), ("sold_out", "complet"), ("soon", "bientôt en vente"),
    ("free", "gratuit"), ("on_sale", "réserver"),
]
STATUS_LABEL = {
    "cancelled": "Annulé", "sold_out": "Complet", "soon": "Bientôt en vente",
    "free": "Gratuit", "on_sale": "Billetterie ouverte",
}
# Adresses connues, ajoutées à la localisation de l'événement dans l'ICS.
KNOWN_VENUES = {
    "opéra comédie": "Place de la Comédie, 34000 Montpellier",
    "le corum": "Esplanade Charles de Gaulle, 34000 Montpellier",
}

DATE_RE = re.compile(
    r"\b(lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)\s+(\d{1,2})(?:er)?\s+([a-zéèêûôîàç]+)",
    re.I,
)
TIME_RE = re.compile(r"(?<!\d)(\d{1,2})\s*[h:]\s*(\d{2})?(?!\d)")


# --------------------------------------------------------------------------- réseau
def make_session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "fr-FR,fr;q=0.9"})
    return s


def fetch(session, url, retries=3):
    last = None
    for attempt in range(retries):
        try:
            r = session.get(url, timeout=30)
            r.raise_for_status()
            r.encoding = r.encoding or "utf-8"
            return r.text
        except requests.RequestException as e:
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"échec de récupération de {url} : {last}")


# --------------------------------------------------------------------------- parsing
CARD_MONTHS = {
    "janv": 1, "févr": 2, "fevr": 2, "mars": 3, "avr": 4, "mai": 5, "juin": 6,
    "juil": 7, "août": 8, "aout": 8, "sept": 9, "oct": 10, "nov": 11, "déc": 12, "dec": 12,
}
_MON = "|".join(CARD_MONTHS)
CARD_TAIL_RE = re.compile(rf"((?:\d{{1,2}}\s*(?:{_MON})\.?\s*\|?\s*)+)$", re.I)
CARD_DATE_RE = re.compile(rf"(\d{{1,2}})\s*({_MON})", re.I)


def parse_card_dates(text):
    """Dates affichées sur la carte de la page programme, ex. '22 déc. | 23 déc.'.
    Contrairement aux pages spectacle, elles incluent aussi les dates passées."""
    before = re.split(r"découvrir", text, flags=re.I)[0].strip()
    m = CARD_TAIL_RE.search(before)
    if not m:
        return []
    dates = []
    for day, mon in CARD_DATE_RE.findall(m.group(1)):
        month = CARD_MONTHS[mon.lower()]
        try:
            iso = date(infer_year(month), month, int(day)).isoformat()
        except ValueError:
            continue
        if iso not in dates:
            dates.append(iso)
    return dates


def parse_listing(page_html):
    """Retourne {url_spectacle: (statut, dates_de_la_carte)} d'après la page programme."""
    soup = BeautifulSoup(page_html, "html.parser")
    found = {}
    for a in soup.select('a[href*="/evenements/"]'):
        url = urljoin(BASE, a["href"]).split("#")[0].split("?")[0]
        if not re.search(r"/evenements/[^/]+/?$", url):
            continue
        raw = a.get_text(" ", strip=True)
        status = next((code for code, word in STATUS_PATTERNS if word in raw.lower()), None)
        dates = parse_card_dates(raw)
        # Si le même lien apparaît plusieurs fois, on garde le plus d'informations.
        old_status, old_dates = found.get(url, (None, []))
        found[url] = (old_status or status, old_dates + [d for d in dates if d not in old_dates])
    return found


def text_lines(soup):
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in soup.get_text("\n").split("\n")]
    return [ln for ln in lines if ln]


def infer_year(month):
    return SEASON_START_YEAR if month >= 9 else SEASON_START_YEAR + 1


def parse_sessions(lines):
    """Lit le bloc 'Prochaines dates' : une date puis son horaire, répété."""
    start = next(
        (i for i, ln in enumerate(lines) if re.fullmatch(r"prochaines dates?", ln, re.I)), None
    )
    if start is None:
        return [], False
    sessions, cur, stray = [], None, 0
    for ln in lines[start + 1:]:
        if re.match(r"(accessibilité|autour du spectacle|partager)", ln, re.I):
            break
        dm = DATE_RE.search(ln)
        if dm:
            cur = {"weekday": dm.group(1).lower(), "day": int(dm.group(2)),
                   "month_name": dm.group(3).lower(), "times": [], "notes": []}
            sessions.append(cur)
            stray = 0
            tm = TIME_RE.search(ln[dm.end():])
            if tm:
                cur["times"].append(f"{int(tm.group(1)):02d}:{int(tm.group(2) or 0):02d}")
            continue
        tm = TIME_RE.fullmatch(ln)
        if tm and cur is not None:
            cur["times"].append(f"{int(tm.group(1)):02d}:{int(tm.group(2) or 0):02d}")
            stray = 0
            continue
        if cur is None or len(ln) > 60:
            break  # on est déjà dans le texte de présentation
        cur["notes"].append(ln)
        stray += 1
        if stray >= 3:
            break
    return sessions, True


def parse_sessions_fallback(soup):
    """Plan B : les liens 'Ajouter au calendrier' (jour + date, sans horaire)."""
    seen, sessions = set(), []
    for a in soup.select('a[href*="/ics/?specid="]'):
        dm = DATE_RE.search(a.get_text(" ", strip=True))
        if dm and dm.group(0) not in seen:
            seen.add(dm.group(0))
            sessions.append({"weekday": dm.group(1).lower(), "day": int(dm.group(2)),
                             "month_name": dm.group(3).lower(), "times": [], "notes": []})
    return sessions


def grab(label_regex, text):
    m = re.search(label_regex + r"\s*:\s*([^\n]+)", text, re.I)
    return m.group(1).strip() if m else None


def parse_duration(txt):
    if not txt:
        return None
    m = re.search(r"(\d+)\s*h\s*(\d{2})?", txt, re.I)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2) or 0)
    m = re.search(r"(\d+)\s*min", txt, re.I)
    return int(m.group(1)) if m else None


def parse_event(url, status, page_html, card_dates=None):
    soup = BeautifulSoup(page_html, "html.parser")
    warnings = []

    h1 = soup.find("h1")
    title = h1.get_text(" ", strip=True) if h1 else None
    if not title:
        og = soup.find("meta", property="og:title")
        title = (og["content"] if og and og.get("content") else soup.title.get_text()).split("|")[0].strip()

    m = re.search(r"specid=(\d+)", page_html)
    spec_id = m.group(1) if m else None

    ticket = soup.select_one('a[href*="billetterie.opera-orchestre-montpellier.fr/agenda"]')
    ticket_url = ticket["href"] if ticket else None

    lines = text_lines(soup)
    text = "\n".join(lines)
    sessions, found_block = parse_sessions(lines)
    if not found_block:
        sessions = parse_sessions_fallback(BeautifulSoup(page_html, "html.parser"))
        warnings.append("bloc 'Prochaines dates' introuvable : horaires inconnus")

    occurrences = []
    for s in sessions:
        month = MONTHS.get(s["month_name"])
        if not month:
            warnings.append(f"mois inconnu : {s['month_name']}")
            continue
        try:
            d = date(infer_year(month), month, s["day"])
        except ValueError:
            warnings.append(f"date invalide : {s['day']} {s['month_name']}")
            continue
        if FR_DAYS[d.weekday()] != s["weekday"]:
            warnings.append(
                f"{s['weekday']} {s['day']} {s['month_name']} : le jour de semaine ne colle pas "
                f"avec {d.isoformat()} (année déduite fausse ?)"
            )
        times = s["times"] or [None]
        if not s["times"]:
            warnings.append(f"pas d'horaire pour le {d.isoformat()}")
        for t in times:
            occurrences.append({"date": d.isoformat(), "time": t, "note": " ".join(s["notes"]) or None})

    # Dates passées : absentes de la page spectacle mais présentes sur la carte du programme.
    have = {o["date"] for o in occurrences}
    from_card = [d for d in (card_dates or []) if d not in have]
    for d in from_card:
        occurrences.append({"date": d, "time": None, "note": None})
    if from_card:
        warnings = [w for w in warnings if not w.startswith("pas d'horaire")]
        warnings.append(f"{len(from_card)} date(s) issue(s) de la page programme, sans horaire")

    lieu = grab(r"Lieu", text)
    duree = grab(r"Durée", text)
    tarifs = grab(r"Tarifs?", text)
    prices = sorted({float(p.replace(",", ".")) for p in re.findall(r"(\d+(?:[.,]\d+)?)\s*€", tarifs or "")},
                    reverse=True)
    if not occurrences:
        warnings.append("aucune date trouvée")
    if not lieu:
        warnings.append("lieu introuvable")

    return {
        "id": spec_id or url.rstrip("/").rsplit("/", 1)[-1],
        "title": title,
        "url": url,
        "ticket_url": ticket_url,
        "status": status,
        "lieu": lieu,
        "duration_text": duree,
        "duration_min": parse_duration(duree),
        "tarifs_text": tarifs,
        "prices": prices,
        "occurrences": occurrences,
        "warnings": warnings,
    }


# --------------------------------------------------------------------------- fusion avec l'historique
def merge_history(events, previous, today):
    """Garde les dates déjà passées (la page ne les affiche plus forcément),
    pour que le calendrier reste complet sur toute la saison."""
    by_url = {e["url"]: e for e in events}
    for old in previous:
        past = [o for o in old.get("occurrences", []) if o["date"] < today.isoformat()]
        if not past:
            continue
        cur = by_url.get(old["url"])
        if cur is None:
            old = dict(old, occurrences=past)
            events.append(old)
            by_url[old["url"]] = old
        else:
            have = {(o["date"], o["time"]) for o in cur["occurrences"]}
            cur["occurrences"] += [o for o in past if (o["date"], o["time"]) not in have]
    for e in events:
        e["occurrences"].sort(key=lambda o: (o["date"], o["time"] or ""))
    events.sort(key=lambda e: (e["occurrences"][0]["date"] if e["occurrences"] else "9999", e["title"]))
    return events


# --------------------------------------------------------------------------- ICS
def esc(s):
    return (s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
             .replace("\r\n", "\n").replace("\n", "\\n"))


def fold(line):
    raw, parts, limit = line.encode("utf-8"), [], 75
    while len(raw) > limit:
        cut = limit
        while cut > 0 and (raw[cut] & 0xC0) == 0x80:  # ne pas couper un caractère UTF-8
            cut -= 1
        parts.append(raw[:cut])
        raw, limit = raw[cut:], 74
    parts.append(raw)
    return "\r\n ".join(p.decode("utf-8") for p in parts)


def utc(d, hhmm):
    h, m = map(int, hhmm.split(":"))
    dt = datetime(d.year, d.month, d.day, h, m, tzinfo=PARIS)
    return dt, dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def location_for(lieu):
    if not lieu:
        return None
    parts = [p.strip() for p in lieu.split("|")]
    low = lieu.lower()
    for key, address in KNOWN_VENUES.items():
        if key in low:
            return ", ".join(parts + [address])
    return ", ".join(parts)


def build_ics(events, now):
    out = [
        "BEGIN:VCALENDAR", "VERSION:2.0",
        "PRODID:-//agenda-opera//Opera Orchestre Montpellier 26-27//FR",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
        "X-WR-CALNAME:Opéra Orchestre Montpellier 2026-2027",
        "X-WR-TIMEZONE:Europe/Paris",
        "REFRESH-INTERVAL;VALUE=DURATION:PT12H", "X-PUBLISHED-TTL:PT12H",
    ]
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    count = 0
    for e in events:
        loc = location_for(e.get("lieu"))
        for o in e["occurrences"]:
            d = date.fromisoformat(o["date"])
            desc = [f"Statut : {STATUS_LABEL[e['status']]}" if e.get("status") else None,
                    f"Durée : {e['duration_text']}" if e.get("duration_text") else None,
                    f"Tarifs : {e['tarifs_text']}" if e.get("tarifs_text") else None,
                    o.get("note"),
                    f"Programme : {e['url']}",
                    f"Billetterie : {e['ticket_url']}" if e.get("ticket_url") else None]
            summary = ("[ANNULÉ] " if e.get("status") == "cancelled" else "") + e["title"]
            uid = f"{e['id']}-{o['date']}-{(o['time'] or 'jour').replace(':', '')}@opera-agenda"
            ev = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}"]
            if o["time"]:
                start, start_utc = utc(d, o["time"])
                minutes = e.get("duration_min")
                end = start + (timedelta(minutes=minutes) if minutes else DEFAULT_DURATION)
                ev += [f"DTSTART:{start_utc}", f"DTEND:{end.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"]
            else:
                ev += [f"DTSTART;VALUE=DATE:{d:%Y%m%d}", f"DTEND;VALUE=DATE:{d + timedelta(days=1):%Y%m%d}"]
            ev += [f"SUMMARY:{esc(summary)}"]
            if loc:
                ev.append(f"LOCATION:{esc(loc)}")
            ev += [f"DESCRIPTION:{esc(chr(10).join(x for x in desc if x))}", f"URL:{e['url']}"]
            if e.get("status") == "cancelled":
                ev.append("STATUS:CANCELLED")
            ev.append("END:VEVENT")
            out += ev
            count += 1
    out.append("END:VCALENDAR")
    return "\r\n".join(fold(line) for line in out) + "\r\n", count


# --------------------------------------------------------------------------- page d'accueil
def build_index(events, now, base_url):
    rows = []
    for e in events:
        dates = ", ".join(
            f"{o['date'][8:10]}/{o['date'][5:7]}" + (f" {o['time']}" if o["time"] else "")
            for o in e["occurrences"][:6]
        ) + (" …" if len(e["occurrences"]) > 6 else "")
        rows.append(
            f"<tr><td><a href='{htmllib.escape(e['url'])}'>{htmllib.escape(e['title'])}</a></td>"
            f"<td>{htmllib.escape(dates)}</td><td>{htmllib.escape(e.get('lieu') or '')}</td>"
            f"<td>{htmllib.escape(e.get('tarifs_text') or '')}</td>"
            f"<td>{STATUS_LABEL.get(e.get('status'), '')}</td></tr>"
        )
    link = base_url.rstrip("/") + "/agenda.ics" if base_url else "agenda.ics"
    return f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Agenda Opéra Orchestre Montpellier 26-27</title>
<style>body{{font:15px system-ui;max-width:1000px;margin:2rem auto;padding:0 1rem}}
td,th{{padding:.35rem .6rem;border-bottom:1px solid #ddd;text-align:left;vertical-align:top}}
code{{background:#f2f2f2;padding:.1rem .3rem}}</style>
<h1>Opéra Orchestre Montpellier — saison 2026-2027</h1>
<p>Abonnement calendrier : <code>{htmllib.escape(link)}</code> (Google Agenda : « Autres agendas » → « À partir de l'URL »).</p>
<p>Mis à jour le {now.astimezone(PARIS):%d/%m/%Y à %H:%M} · {len(events)} spectacles · <a href="events.json">données JSON</a></p>
<table><tr><th>Spectacle</th><th>Dates</th><th>Lieu</th><th>Tarifs</th><th>Statut</th></tr>
{''.join(rows)}</table>"""


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="public")
    ap.add_argument("--data", default="data/events.json")
    ap.add_argument("--limit", type=int, default=0, help="ne traiter que N spectacles (test)")
    ap.add_argument("--base-url", default="", help="URL publique du dossier public/ (pour l'index)")
    args = ap.parse_args()

    now = datetime.now(timezone.utc)
    today = now.astimezone(PARIS).date()
    data_path, out_dir = Path(args.data), Path(args.out)
    previous = []
    if data_path.exists():
        previous = json.loads(data_path.read_text(encoding="utf-8")).get("events", [])
    prev_by_url = {e["url"]: e for e in previous}

    session = make_session()
    listing = parse_listing(fetch(session, LIST_URL))
    print(f"{len(listing)} spectacles trouvés sur la page programme")
    if len(listing) < 20:
        sys.exit("Trop peu de spectacles trouvés : la structure du site a sans doute changé. Abandon.")
    items = list(listing.items())[: args.limit or None]

    events, failures = [], 0
    for i, (url, (status, card_dates)) in enumerate(items, 1):
        try:
            events.append(parse_event(url, status, fetch(session, url), card_dates))
        except Exception as exc:  # une page en échec ne doit pas bloquer les autres
            failures += 1
            print(f"  ! {url} : {exc}", file=sys.stderr)
            if url in prev_by_url:
                events.append(prev_by_url[url])
        if i % 20 == 0:
            print(f"  {i}/{len(items)}")
        time.sleep(DELAY)

    if previous and not args.limit and len(events) < 0.6 * len(previous):
        sys.exit(f"Seulement {len(events)} spectacles contre {len(previous)} avant : abandon par prudence.")

    events = merge_history(events, previous, today)
    ics, n = build_ics(events, now)

    out_dir.mkdir(parents=True, exist_ok=True)
    data_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"generated_at": now.isoformat(), "source": LIST_URL, "events": events}
    data_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "events.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (out_dir / "agenda.ics").write_text(ics, encoding="utf-8", newline="")
    (out_dir / "index.html").write_text(build_index(events, now, args.base_url), encoding="utf-8")

    warned = [e for e in events if e["warnings"]]
    print(f"OK : {len(events)} spectacles, {n} représentations dans l'ICS, {failures} échec(s).")
    for e in warned:
        print(f"  ⚠ {e['title']} : {'; '.join(e['warnings'])}")


if __name__ == "__main__":
    main()
