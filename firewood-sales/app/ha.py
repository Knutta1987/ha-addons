"""Kobling mot Home Assistant via Supervisor: sensorer og varsler."""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import date, datetime, timedelta

import aiohttp

from . import db

log = logging.getLogger("vedsalg.ha")

TOKEN = os.environ.get("SUPERVISOR_TOKEN")
API = "http://supervisor/core/api"


def enabled() -> bool:
    return bool(TOKEN)


def _headers():
    return {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}


async def _post(session, path, payload):
    try:
        async with session.post(f"{API}{path}", headers=_headers(), json=payload, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status >= 400:
                log.warning("HA %s svarte %s: %s", path, resp.status, await resp.text())
            return resp.status
    except Exception as exc:  # noqa: BLE001
        log.warning("Klarte ikke kontakte HA (%s): %s", path, exc)
        return None


# ---------------------------------------------------------------- sensorer

async def push_sensors(session):
    opts = db.load_options()
    with db.connect() as conn:
        t = db.totals(conn, opts)
        season = t["season"]
        stock = db.stock_overview(conn, season["id"])
    sensors = {
        "sensor.vedsalg_utestaende": (t["outstanding"], {"unit_of_measurement": "kr", "friendly_name": "Vedsalg utestående (levert, ikke betalt)", "icon": "mdi:cash-clock", "state_class": "measurement"}),
        "sensor.vedsalg_ikke_levert": (t["undelivered_kr"], {"unit_of_measurement": "kr", "friendly_name": "Vedsalg ikke levert", "icon": "mdi:package-variant", "state_class": "measurement", "antall": t["to_deliver"]}),
        "sensor.vedsalg_forfalt": (t["overdue"], {"unit_of_measurement": "kr", "friendly_name": "Vedsalg forfalt", "icon": "mdi:cash-remove", "state_class": "measurement"}),
        "sensor.vedsalg_forfalt_antall": (t["overdue_count"], {"friendly_name": "Vedsalg forfalte reservasjoner", "icon": "mdi:alert-circle-outline"}),
        "sensor.vedsalg_leveranser_igjen": (t["to_deliver"], {"friendly_name": "Vedsalg leveranser igjen", "icon": "mdi:truck-delivery", "season": season["name"]}),
        "sensor.vedsalg_sesong_fase": (db.PHASE_NAMES.get(season["phase"], season["phase"]), {"friendly_name": "Vedsalg sesongfase", "icon": "mdi:calendar-range", "season": season["name"]}),
    }
    for s in stock:
        slug = "".join(ch if ch.isalnum() else "_" for ch in s["name"].lower()
                       .replace("æ", "ae").replace("ø", "o").replace("å", "a")).strip("_")
        while "__" in slug:
            slug = slug.replace("__", "_")
        sensors[f"sensor.vedsalg_ledig_{slug}"] = (
            s["free"],
            {"unit_of_measurement": "sekker", "friendly_name": f"Ledig {s['name']}", "icon": "mdi:sack",
             "beholdning": s["produced"], "reserved": s["reserved"], "season": season["name"]},
        )
    for entity_id, (state, attrs) in sensors.items():
        await _post(session, f"/states/{entity_id}", {"state": state, "attributes": attrs})


# ---------------------------------------------------------------- varsler
#
# Varslene inneholder aldri navn, beløp, telefonnummer eller meldingstekst, og har ingen knapper.
# De sier bare at noe trenger oppmerksomhet. Trykk på varselet åpner Oversikt i appen.

_PANEL_URL: str | None = None


async def panel_url(session) -> str:
    """Adressen til appen i HA-menyen (/hassio/ingress/<slug>), brukt når man trykker på et varsel."""
    global _PANEL_URL
    if _PANEL_URL:
        return _PANEL_URL
    slug = ""
    try:
        async with session.get("http://supervisor/addons/self/info", headers=_headers(),
                               timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status < 400:
                slug = ((await resp.json()).get("data") or {}).get("slug") or ""
    except Exception as exc:  # noqa: BLE001
        log.info("Fant ikke app-slug via Supervisor (%s)", exc)
    if not slug:
        # Supervisor gir containeren vertsnavnet <slug> med bindestrek i stedet for understrek.
        slug = (os.environ.get("HOSTNAME") or "").replace("-", "_")
    _PANEL_URL = f"/hassio/ingress/{slug}" if slug else "/"
    return _PANEL_URL


async def notify(session, title, message, tag=None):
    opts = db.load_options()
    service = (opts.get("notify_service") or "").strip()
    if not service:
        log.info("Ingen varslingstjeneste satt – varsel ikke sendt")
        return None
    if service.startswith("notify."):
        service = service[len("notify."):]
    url = await panel_url(session)
    data = {"url": url, "clickAction": url, "push": {"thread-id": "vedsalg"}}
    if tag:
        data["tag"] = tag
    return await _post(session, f"/services/notify/{service}", {"title": title, "message": message, "data": data})


def _already_sent(conn, rid, kind, within_days=None, on_date=None):
    if on_date:
        row = conn.execute("SELECT 1 FROM notification_log WHERE reservation_id IS ? AND kind=? AND sent_date=?",
                           (rid, kind, on_date)).fetchone()
        return row is not None
    row = conn.execute("SELECT MAX(sent_date) AS d FROM notification_log WHERE reservation_id IS ? AND kind=?",
                       (rid, kind)).fetchone()
    if not row or not row["d"]:
        return False
    if within_days is None:
        return True
    return db.parse_date(row["d"]) > db.today() - timedelta(days=within_days)


def _mark_sent(conn, rid, kind):
    conn.execute("INSERT INTO notification_log(reservation_id, kind, sent_date) VALUES (?,?,?)",
                 (rid, kind, db.today().isoformat()))


def _count_text(n, one, many):
    return one if n == 1 else f"{n} {many}"


async def run_daily_reminders(session):
    """Kjøres én gang per dag ved valgt time. Samler alt i ett varsel per type, uten personopplysninger."""
    opts = db.load_options()
    t = db.today()
    queued = []
    tomorrow = overdue = 0
    with db.connect() as conn:
        rows = conn.execute("SELECT id FROM reservations WHERE status != 'avbestilt'").fetchall()
        for row in rows:
            rid = row["id"]
            r = db.get_reservation(conn, rid)
            if (db.parse_date(r["snooze_until"]) or date.min) > t:
                continue
            money = db.reservation_money(conn, rid)
            if money["remaining"] <= 0:
                continue
            ds = db.due_summary(conn, rid, opts)
            # Forfaller i morgen
            nxt = ds["next"]
            if nxt and nxt["due"] == t + timedelta(days=1) and not _already_sent(conn, rid, f"imorgen_{nxt['due']}"):
                tomorrow += 1
                _mark_sent(conn, rid, f"imorgen_{nxt['due']}")
            # Forfalt
            if ds["overdue"] > 0 and not _already_sent(conn, rid, "forfalt", within_days=int(opts["repeat_reminder_days"])):
                overdue += 1
                _mark_sent(conn, rid, "forfalt")
                db.add_log(conn, f"Forfalt: {db.fmt_kr(ds['overdue'])} kr – varsel sendt", rid, r["customer_id"])
        if tomorrow:
            queued.append(("Vedsalg – forfall i morgen",
                           f"{_count_text(tomorrow, 'En betaling', 'betalinger')} forfaller i morgen. Sjekk Vedsalg.",
                           "vedsalg_imorgen"))
        if overdue:
            queued.append(("Vedsalg – forfalt betaling",
                           f"{_count_text(overdue, 'En betaling', 'betalinger')} har forfalt. Sjekk innbetaling og oppdater.",
                           "vedsalg_forfalt"))

        season = db.current_season(conn)
        totals = db.totals(conn, opts)
        # Morgenoppsummering i leveringssesongen (bare antall)
        if opts["morning_summary"] and season["phase"] == "klar" and not _already_sent(conn, None, "oppsummering", on_date=t.isoformat()):
            if totals["to_deliver"] or totals["overdue_count"]:
                queued.append(("Vedsalg i dag",
                               f"{totals['to_deliver']} leveranser igjen, {totals['overdue_count']} forfalte betalinger.",
                               "vedsalg_oppsummering"))
            _mark_sent(conn, None, "oppsummering")
        # Siste utlevering nærmer seg
        last = db.parse_date(season["last_delivery"])
        if last and totals["to_deliver"] and t == last - timedelta(days=30) and not _already_sent(conn, None, f"frist_{last}"):
            queued.append(("Vedsalg – frist for utlevering",
                           f"{totals['to_deliver']} reservasjoner er ikke levert. Siste utlevering er {db.fmt_date(last)}.",
                           "vedsalg_frist"))
            _mark_sent(conn, None, f"frist_{last}")
    for title, msg, tag in queued:
        await notify(session, title, msg, tag)


async def scheduler(session):
    """Oppdater sensorer hvert 10. minutt og kjør påminnelser én gang per dag."""
    last_daily = None
    while True:
        try:
            await push_sensors(session)
            opts = db.load_options()
            now = datetime.now()
            if now.hour >= int(opts["reminder_hour"]) and last_daily != now.date():
                await run_daily_reminders(session)
                last_daily = now.date()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Feil i planlegger")
        await asyncio.sleep(600)


async def start_background():
    if not enabled():
        log.info("Ingen SUPERVISOR_TOKEN – kjører uten HA-kobling")
        return []
    session = aiohttp.ClientSession()
    return [asyncio.create_task(scheduler(session)), session]


async def refresh_now():
    """Kalles etter endringer i appen, så sensorene er ferske."""
    if not enabled():
        return
    async with aiohttp.ClientSession() as session:
        await push_sensors(session)


async def send_test_notification():
    if not enabled():
        return "Ingen kobling til Home Assistant (kjører utenfor HA)."
    async with aiohttp.ClientSession() as session:
        status = await notify(session, "Vedsalg", "Testvarsel fra Vedsalg – det virker! 🪵")
    if status and status < 400:
        return "Testvarsel sendt."
    if status is None and not (db.load_options().get("notify_service") or "").strip():
        return "Ingen varslingstjeneste er satt. Fyll inn notify_service under Konfigurasjon på appen i HA."
    return f"Klarte ikke sende varsel (svar: {status}). Sjekk navnet på varslingstjenesten."
