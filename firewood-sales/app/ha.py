"""Kobling mot Home Assistant via Supervisor: sensorer, varsler og knapper i varsler."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import date, datetime, timedelta

import aiohttp

from . import db

log = logging.getLogger("vedsalg.ha")

TOKEN = os.environ.get("SUPERVISOR_TOKEN")
API = "http://supervisor/core/api"
WS = "ws://supervisor/core/websocket"
ACTION_PREFIX = "VEDSALG_"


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
        "sensor.vedsalg_utestaende": (t["outstanding"], {"unit_of_measurement": "kr", "friendly_name": "Vedsalg utestående", "icon": "mdi:cash-clock", "state_class": "measurement"}),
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

async def notify(session, title, message, actions=None, tag=None):
    opts = db.load_options()
    service = (opts.get("notify_service") or "").strip()
    if not service:
        log.info("Ingen varslingstjeneste satt – varsel ikke sendt")
        return None
    if service.startswith("notify."):
        service = service[len("notify."):]
    data = {}
    if actions:
        data["actions"] = actions
    if tag:
        data["tag"] = tag
    data["push"] = {"thread-id": "vedsalg"}
    return await _post(session, f"/services/notify/{service}", {"title": title, "message": message, "data": data})


def _payment_actions(conn, rid):
    r = db.get_reservation(conn, rid)
    actions = []
    if r["phone"] and not r["anonymized"]:
        body = db.fill_template(conn, "sms_paaminnelse", rid)
        actions.append({"action": "URI", "title": "Send påminnelse", "uri": db.sms_link(r["phone"], body)})
    actions += [
        {"action": f"{ACTION_PREFIX}VIPPS_{rid}", "title": "Betalt Vipps"},
        {"action": f"{ACTION_PREFIX}KONTANT_{rid}", "title": "Betalt kontant"},
        {"action": f"{ACTION_PREFIX}BELOP_{rid}", "title": "Annet beløp …", "behavior": "textInput",
         "textInputButtonTitle": "Registrer", "textInputPlaceholder": "Beløp i kr (Vipps)"},
        {"action": f"{ACTION_PREFIX}UTSETT_{rid}", "title": "Utsett 14 dager"},
    ]
    return actions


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


async def run_daily_reminders(session):
    """Kjøres én gang per dag ved valgt time."""
    opts = db.load_options()
    t = db.today()
    neutral = opts["neutral_notifications"]
    queued = []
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
            who = db.short_name(r["customer_name"])
            # Forfaller i morgen
            nxt = ds["next"]
            if nxt and nxt["due"] == t + timedelta(days=1) and not _already_sent(conn, rid, f"imorgen_{nxt['due']}"):
                msg = ("En betaling forfaller i morgen." if neutral
                       else f"{who}: {db.fmt_kr(nxt['outstanding'])} kr forfaller i morgen ({db.fmt_date(nxt['due'])}).")
                queued.append(("Vedsalg – forfall i morgen", msg, None, f"vedsalg_{rid}"))
                _mark_sent(conn, rid, f"imorgen_{nxt['due']}")
            # Forfalt
            if ds["overdue"] > 0 and not _already_sent(conn, rid, "forfalt", within_days=int(opts["repeat_reminder_days"])):
                msg = ("En betaling har forfalt." if neutral
                       else f"{who}: {db.fmt_kr(ds['overdue'])} kr forfalt {db.fmt_date(ds['oldest_due'])} – betalt?")
                queued.append(("Vedsalg – forfalt betaling", msg, _payment_actions(conn, rid), f"vedsalg_{rid}"))
                _mark_sent(conn, rid, "forfalt")
                db.add_log(conn, f"Forfalt: {db.fmt_kr(ds['overdue'])} kr – varsel sendt", rid, r["customer_id"])

        season = db.current_season(conn)
        totals = db.totals(conn, opts)
        # Morgenoppsummering i leveringssesongen
        if opts["morning_summary"] and season["phase"] == "klar" and not _already_sent(conn, None, "oppsummering", on_date=t.isoformat()):
            if totals["to_deliver"] or totals["overdue_count"]:
                queued.append(("Vedsalg i dag",
                               f"{totals['to_deliver']} leveranser igjen, {totals['overdue_count']} forfalte betalinger, "
                               f"{db.fmt_kr(totals['outstanding'])} kr utestående.", None, "vedsalg_oppsummering"))
            _mark_sent(conn, None, "oppsummering")
        # Siste utlevering nærmer seg
        last = db.parse_date(season["last_delivery"])
        if last and totals["to_deliver"] and t == last - timedelta(days=30) and not _already_sent(conn, None, f"frist_{last}"):
            queued.append(("Vedsalg – frist for utlevering",
                           f"{totals['to_deliver']} reservasjoner er ikke levert. Siste utlevering er {db.fmt_date(last)}.",
                           None, "vedsalg_frist"))
            _mark_sent(conn, None, f"frist_{last}")
    for title, msg, actions, tag in queued:
        await notify(session, title, msg, actions, tag)


# ---------------------------------------------------------------- knappetrykk

def handle_action(action: str, reply_text: str | None = None) -> str | None:
    """Utfør handling fra varsel. Returnerer bekreftelsestekst."""
    if not action.startswith(ACTION_PREFIX):
        return None
    try:
        kind, rid_s = action[len(ACTION_PREFIX):].rsplit("_", 1)
        rid = int(rid_s)
    except ValueError:
        return None
    opts = db.load_options()
    with db.connect() as conn:
        r = db.get_reservation(conn, rid)
        if r is None:
            return None
        ds = db.due_summary(conn, rid, opts)
        money = db.reservation_money(conn, rid)
        amount = ds["overdue"] or money["remaining"]
        who = db.short_name(r["customer_name"])
        if kind in ("VIPPS", "KONTANT"):
            if amount <= 0:
                return f"{who}: ingenting å registrere."
            method = "vipps" if kind == "VIPPS" else "kontant"
            db.add_payment(conn, rid, db.today().isoformat(), amount, method, "Registrert fra varsel")
            return f"{who}: {db.fmt_kr(amount)} kr registrert ({db.METHOD_NAMES[method]})."
        if kind == "BELOP":
            digits = "".join(ch for ch in (reply_text or "") if ch.isdigit())
            if not digits:
                return f"{who}: fant ikke noe beløp i «{reply_text}»."
            db.add_payment(conn, rid, db.today().isoformat(), int(digits), "vipps", "Registrert fra varsel")
            return f"{who}: {db.fmt_kr(int(digits))} kr registrert (Vipps)."
        if kind == "UTSETT":
            until = db.today() + timedelta(days=14)
            conn.execute("UPDATE reservations SET snooze_until=? WHERE id=?", (until.isoformat(), rid))
            db.add_log(conn, f"Påminnelser utsatt til {db.fmt_date(until)}", rid, r["customer_id"])
            return f"{who}: påminnelser utsatt til {db.fmt_date(until)}."
    return None


async def listen_actions(session):
    """Lytt på knappetrykk i varsler via HA sin websocket."""
    while True:
        try:
            async with session.ws_connect(WS, heartbeat=30) as ws:
                await ws.receive_json()  # auth_required
                await ws.send_json({"type": "auth", "access_token": TOKEN})
                auth = await ws.receive_json()
                if auth.get("type") != "auth_ok":
                    log.error("Websocket-innlogging mot HA feilet: %s", auth)
                    await asyncio.sleep(60)
                    continue
                await ws.send_json({"id": 1, "type": "subscribe_events", "event_type": "mobile_app_notification_action"})
                log.info("Lytter på knappetrykk i varsler")
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    data = json.loads(msg.data)
                    if data.get("type") != "event":
                        continue
                    ev = data["event"].get("data", {})
                    action = ev.get("action", "")
                    if not action.startswith(ACTION_PREFIX):
                        continue
                    result = handle_action(action, ev.get("reply_text"))
                    if result:
                        await notify(session, "Vedsalg ✓", result)
                        await push_sensors(session)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("Websocket mot HA brutt (%s) – prøver igjen om 30 s", exc)
        await asyncio.sleep(30)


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
    return [asyncio.create_task(scheduler(session)), asyncio.create_task(listen_actions(session)), session]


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
