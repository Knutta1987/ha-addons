"""Vedsalg – webapp som kjører som Home Assistant-app via ingress."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, ha

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("vedsalg")

BASE_DIR = Path(__file__).parent
ALLOWED_IPS = {"172.30.32.2", "127.0.0.1", "testclient"}
if os.environ.get("VEDSALG_ALLOW_ALL") == "1":
    ALLOWED_IPS = None  # kun for lokal utvikling


@asynccontextmanager
async def lifespan(app: FastAPI):
    opts = db.load_options()
    db.init_db(demo=bool(opts["demo_data"]))
    tasks = await ha.start_background()
    yield
    for t in tasks:
        if isinstance(t, asyncio.Task):
            t.cancel()
        else:
            await t.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.filters["kr"] = db.fmt_kr
templates.env.filters["dato"] = db.fmt_date
templates.env.globals["PHASES"] = db.PHASES
templates.env.globals["PHASE_NAMES"] = db.PHASE_NAMES
templates.env.globals["METHOD_NAMES"] = db.METHOD_NAMES
templates.env.globals["full_address"] = db.full_address
templates.env.globals["cap_first"] = db.cap_first
templates.env.globals["contact_channels"] = db.contact_channels
templates.env.globals["social_channels"] = db.social_channels
templates.env.globals["channel_class"] = db.channel_class
templates.env.globals["CHANNELS"] = db.CHANNELS
templates.env.globals["consent_text"] = db.consent_text
templates.env.globals["CONSENT_HOW"] = db.CONSENT_HOW


@app.middleware("http")
async def only_ingress(request: Request, call_next):
    if ALLOWED_IPS is not None:
        host = request.client.host if request.client else ""
        if host not in ALLOWED_IPS:
            return PlainTextResponse("Kun tilgjengelig via Home Assistant", status_code=403)
    return await call_next(request)


def parent_path(request: Request) -> str:
    """Siden ‹-knappen går til: den naturlige «foreldresiden», ikke nettleserhistorikken.
    Da havner man aldri tilbake i et skjema man nettopp har lagret."""
    parts = [p for p in request.url.path.split("/") if p]
    q = request.query_params
    if not parts:
        return "/"
    top = parts[0]
    if top == "kunder":
        if len(parts) >= 3:                      # /kunder/{id}/endre, /innsyn
            return f"/kunder/{parts[1]}"
        return "/kunder" if len(parts) == 2 else "/"
    if top == "reservasjoner":
        if len(parts) == 2 and parts[1] == "ny":
            kunde = q.get("kunde")
            return f"/kunder/{kunde}" if kunde and kunde.isdigit() else "/reservasjoner"
        return "/reservasjoner" if len(parts) >= 2 else "/"
    if top == "produkter":
        return "/produkter" if len(parts) >= 2 else "/sesonger"
    if top == "utsending":
        return "/innstillinger"
    return "/"


templates.env.globals["parent_path"] = parent_path


def customer_fields(form, prefix: str = "") -> dict:
    """Kundefeltene fra et skjema. Ny kunde i reservasjonsskjemaet bruker prefikset «new_»."""
    g = lambda k: (form.get(prefix + k) or "").strip()
    return {"name": g("name"), "phone": g("phone"), "email": g("email"), "address": g("address"),
            "postcode": g("postcode"), "city": g("city"),
            "via": {col: bool(g(col)) for col, _, _ in db.CHANNELS}, "consent": bool(g("consent")), "consent_how": g("consent_how"),
            "consent_date": g("consent_date")}


def base(request: Request) -> str:
    return request.headers.get("X-Ingress-Path", "").rstrip("/")


def go(request: Request, path: str, msg: str | None = None) -> RedirectResponse:
    url = base(request) + path
    if msg:
        sep = "&" if "?" in url else "?"
        from urllib.parse import quote
        url += f"{sep}msg={quote(msg)}"
    return RedirectResponse(url, status_code=303)


def render(request: Request, name: str, **ctx):
    ctx.setdefault("msg", request.query_params.get("msg"))
    ctx["base"] = base(request)
    ctx["request"] = request
    ctx["ha_enabled"] = ha.enabled()
    return templates.TemplateResponse(request, name, ctx)


async def after_change():
    try:
        await ha.refresh_now()
    except Exception:  # noqa: BLE001
        log.exception("Kunne ikke oppdatere sensorer")


def to_int(v, default=0):
    try:
        return int(str(v).replace(" ", "").replace(",", "").strip() or default)
    except ValueError:
        return default


# ================================================================ oversikt

@app.get("/", response_class=HTMLResponse)
async def overview(request: Request):
    opts = db.load_options()
    with db.connect() as conn:
        t = db.totals(conn, opts)
        season = t["season"]
        stock = db.stock_overview(conn, season["id"])
        overdue = [r for r in db.active_reservations(conn) if r["due"] and r["due"]["overdue"] > 0]
        soon = []
        for r in db.active_reservations(conn):
            nxt = r["due"]["next"] if r["due"] else None
            if nxt and nxt["due"] and nxt["due"] <= db.today() + timedelta(days=7) and not r["due"]["overdue"]:
                soon.append(r)
        to_deliver = db.active_reservations(conn, season_id=season["id"], status="reservert")
        over_reserved = [s for s in stock if s["free"] < 0]
        leftovers = []
        for other in db.seasons(conn):
            if other["id"] == season["id"]:
                continue
            rows = [x for x in db.stock_overview(conn, other["id"]) if x["free"] != 0]
            if rows:
                leftovers.append({"season": other, "rows": rows})
        bags = db.bags_out_list(conn)
    return render(request, "overview.html", t=t, season=season, stock=stock, overdue=overdue,
                  soon=soon, to_deliver=to_deliver[:8], over_reserved=over_reserved, leftovers=leftovers, bags=bags)


# ================================================================ reservasjoner

@app.get("/reservasjoner", response_class=HTMLResponse)
async def reservations_list(request: Request, sesong: str = "", status: str = "", q: str = ""):
    with db.connect() as conn:
        season = db.current_season(conn)
        if sesong == "alle":
            sid = None
        elif sesong:
            sid = to_int(sesong) or season["id"]
        else:
            sid = season["id"]
        rows = db.active_reservations(conn, season_id=sid, status=status or None, q=q or None)
        seasons = db.seasons(conn)
    return render(request, "reservations.html", rows=rows, seasons=seasons, sid=sid, status=status, q=q)


@app.get("/reservasjoner/ny", response_class=HTMLResponse)
async def reservation_new_form(request: Request, kunde: int | None = None):
    with db.connect() as conn:
        products = conn.execute("SELECT * FROM products WHERE active=1 ORDER BY sort, name").fetchall()
        seasons = db.seasons(conn)
        season = db.current_season(conn)
        sources = db.source_options(conn, season["id"])
        customer = conn.execute("SELECT * FROM customers WHERE id=?", (kunde,)).fetchone() if kunde else None
        stats = db.customer_stats(conn, kunde) if customer else None
    return render(request, "reservation_new.html", products=products, seasons=seasons, season=season,
                  sources=sources, customer=customer, stats=stats)


@app.post("/reservasjoner/ny")
async def reservation_new(request: Request):
    form = await request.form()
    via = {col: bool(form.get(col)) for col, _, _ in db.CHANNELS}
    with db.connect() as conn:
        cid = to_int(form.get("customer_id"))
        if not cid:
            f = customer_fields(form, "new_")
            if not f["name"]:
                return go(request, "/reservasjoner/ny", "Velg en kunde eller skriv inn navn")
            cid = db.add_customer(conn, f["name"], f["phone"], f["email"], f["address"], postcode=f["postcode"],
                                  city=f["city"], via=via,
                                  consent=f["consent"], consent_how=f["consent_how"], consent_date=f["consent_date"])
            db.add_log(conn, "Kunde opprettet", customer_id=cid)
        else:
            db.add_channels(conn, cid, via)
        season_id = to_int(form.get("season_id"))
        lines = []
        for p in conn.execute("SELECT id, price FROM products").fetchall():
            qty = to_int(form.get(f"qty_{p['id']}"))
            if qty > 0:
                lines.append((p["id"], qty, to_int(form.get(f"price_{p['id']}"), p["price"]),
                              db.parse_source(form.get(f"src_{p['id']}"), season_id)))
        if not lines:
            return go(request, f"/reservasjoner/ny?kunde={cid}", "Velg minst ett produkt")
        rid = db.add_reservation(conn, cid, season_id, lines, form.get("delivery_type", "henting"),
                                 to_int(form.get("delivery_price")), form.get("notes", ""))
    await after_change()
    return go(request, f"/reservasjoner/{rid}", "Reservasjon lagret")


@app.get("/reservasjoner/{rid}", response_class=HTMLResponse)
async def reservation_detail(request: Request, rid: int):
    opts = db.load_options()
    with db.connect() as conn:
        r = db.get_reservation(conn, rid)
        if r is None:
            return go(request, "/reservasjoner", "Fant ikke reservasjonen")
        money = db.reservation_money(conn, rid)
        ds = db.due_summary(conn, rid, opts) if r["status"] != "avbestilt" else None
        lines = db.lines_for(conn, rid)
        payments = conn.execute("SELECT * FROM payments WHERE reservation_id=? ORDER BY paid_date", (rid,)).fetchall()
        installments = conn.execute("SELECT * FROM installments WHERE reservation_id=? ORDER BY due_date", (rid,)).fetchall()
        logrows = conn.execute("SELECT * FROM log WHERE reservation_id=? ORDER BY id DESC", (rid,)).fetchall()
        stats = db.customer_stats(conn, r["customer_id"])
        products = conn.execute("SELECT * FROM products ORDER BY sort, name").fetchall()
        seasons = db.seasons(conn)
        line_src = {l["id"]: db.line_source_label(conn, l, r["season_id"]) for l in lines}
        used = {l["stock_season_id"] for l in lines if l["stock_season_id"]}
        sources = db.source_options(conn, r["season_id"], keep_ids=used)
        ext = db.external_money(conn, rid)
        bags = db.bags_out(conn, rid)
        ext_name = db.external_name(conn)
        sent_msgs = db.messages_for(conn, reservation_id=rid)
        sms = {}
        if db.can_message(r) and not r["anonymized"]:
            for key, label in db.TEMPLATE_LABELS.items():
                if key == "sms_aapen":
                    continue
                if key == "info_henting" and r["delivery_type"] == "levering":
                    continue
                if key == "info_levering" and r["delivery_type"] != "levering":
                    continue
                text = db.fill_template(conn, key, rid, opts)
                sms[label] = {"link": db.sms_link(r["phone"], text) if r["phone"] else "", "text": text, "kind": key,
                              "mail": db.mail_link(r["email"], key, text, r["season_name"]),
                              "sent": db.last_sent(conn, r["customer_id"], key, reservation_id=rid)}
    return render(request, "reservation.html", r=r, money=money, ds=ds, lines=lines, payments=payments,
                  installments=installments, logrows=logrows, stats=stats, sms=sms, products=products,
                  seasons=seasons, today=db.today().isoformat(), default_due_days=opts["default_due_days"],
                  line_src=line_src, sources=sources, ext=ext, bags=bags, sent_msgs=sent_msgs,
                  external_name=ext_name)


@app.post("/reservasjoner/{rid}/hurtig")
async def reservation_quick(request: Request, rid: int, handling: str = Form(...)):
    with db.connect() as conn:
        r = db.get_reservation(conn, rid)
        msg = ""
        if handling in ("levert_vipps", "levert_kontant", "levert"):
            if r["status"] != "levert":
                db.set_status(conn, rid, "levert")
            if handling != "levert":
                m = db.reservation_money(conn, rid)
                if m["remaining"] > 0:
                    method = handling.split("_")[1]
                    db.add_payment(conn, rid, db.today().isoformat(), m["remaining"], method, db.QUICK_NOTE)
                msg = "Levert og betalt"
            else:
                msg = "Markert som levert"
        elif handling == "reservert":
            db.set_status(conn, rid, "reservert")
            quick = conn.execute("SELECT * FROM payments WHERE reservation_id=? AND note=?", (rid, db.QUICK_NOTE)).fetchall()
            for p in quick:
                conn.execute("DELETE FROM payments WHERE id=?", (p["id"],))
                db.add_log(conn, f"Innbetaling fra levering fjernet ({db.fmt_kr(p['amount'])} kr)", rid, r["customer_id"])
            msg = "Levering angret" + (" – betalingen fra leveringen er fjernet" if quick else "")
    await after_change()
    return go(request, f"/reservasjoner/{rid}", msg)


@app.post("/reservasjoner/{rid}/innbetaling")
async def payment_add(request: Request, rid: int, amount: str = Form(...), method: str = Form("vipps"),
                      paid_date: str = Form(""), note: str = Form(""), tillat_over: str = Form(""),
                      external_amount: str = Form("")):
    amt = to_int(amount)
    if amt == 0:
        return go(request, f"/reservasjoner/{rid}", "Skriv inn et beløp")
    with db.connect() as conn:
        m = db.reservation_money(conn, rid)
        if method == "tilbakebetalt":
            if abs(amt) > max(m["paid"], 0):
                return go(request, f"/reservasjoner/{rid}",
                          f"Ikke lagret: kan ikke tilbakebetale mer enn innbetalt ({db.fmt_kr(m['paid'])} kr).")
        elif amt > max(m["remaining"], 0) and not tillat_over:
            return go(request, f"/reservasjoner/{rid}",
                      f"Ikke lagret: {db.fmt_kr(amt)} kr er mer enn gjenstående {db.fmt_kr(max(m['remaining'], 0))} kr. "
                      "Kryss av for overbetaling hvis det stemmer.")
        ext = to_int(external_amount) if external_amount.strip() != "" else None
        db.add_payment(conn, rid, paid_date or db.today().isoformat(), amt, method, note, external_amount=ext)
    await after_change()
    return go(request, f"/reservasjoner/{rid}", f"{db.fmt_kr(amt)} kr registrert")


@app.post("/innbetalinger/{pid}/endre")
async def payment_edit(request: Request, pid: int, amount: str = Form(...), method: str = Form(...),
                       paid_date: str = Form(...), note: str = Form(""), slett: str = Form(""),
                       external_amount: str = Form("0")):
    with db.connect() as conn:
        p = conn.execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone()
        rid = p["reservation_id"]
        cid = conn.execute("SELECT customer_id FROM reservations WHERE id=?", (rid,)).fetchone()[0]
        if slett:
            conn.execute("DELETE FROM payments WHERE id=?", (pid,))
            db.add_log(conn, f"Innbetaling slettet ({db.fmt_kr(p['amount'])} kr, {db.fmt_date(p['paid_date'])})", rid, cid)
            msg = "Innbetaling slettet"
        else:
            new_amt = db.signed_amount(to_int(amount), method)
            conn.execute("UPDATE payments SET amount=?, method=?, paid_date=?, note=?, external_amount=? WHERE id=?",
                         (new_amt, method, paid_date, note.strip(), db.clamp_external(new_amt, to_int(external_amount)), pid))
            db.add_log(conn, f"Innbetaling endret: {db.fmt_kr(p['amount'])} → {db.fmt_kr(db.signed_amount(to_int(amount), method))} kr", rid, cid)
            msg = "Innbetaling endret"
    await after_change()
    return go(request, f"/reservasjoner/{rid}", msg)


@app.post("/reservasjoner/{rid}/avtale")
async def plan_save(request: Request, rid: int):
    """Lagre hele betalingsavtalen (alle avdrag) på én gang."""
    form = await request.form()
    dates = form.getlist("due_date")
    amounts = form.getlist("amount")
    rows = [(d, to_int(a)) for d, a in zip(dates, amounts) if d and to_int(a) > 0]
    with db.connect() as conn:
        cid = conn.execute("SELECT customer_id FROM reservations WHERE id=?", (rid,)).fetchone()[0]
        old = conn.execute("SELECT due_date, amount FROM installments WHERE reservation_id=? ORDER BY due_date", (rid,)).fetchall()
        conn.execute("DELETE FROM installments WHERE reservation_id=?", (rid,))
        for d, a in sorted(rows):
            conn.execute("INSERT INTO installments(reservation_id, due_date, amount) VALUES (?,?,?)", (rid, d, a))
        old_txt = ", ".join(f"{db.fmt_date(o['due_date'])}: {db.fmt_kr(o['amount'])}" for o in old) or "ingen"
        new_txt = ", ".join(f"{db.fmt_date(d)}: {db.fmt_kr(a)}" for d, a in sorted(rows)) or "ingen"
        if old_txt != new_txt:
            db.add_log(conn, f"Betalingsavtale endret. Før: {old_txt}. Nå: {new_txt}", rid, cid)
        conn.execute("UPDATE reservations SET snooze_until=NULL WHERE id=?", (rid,))
    await after_change()
    return go(request, f"/reservasjoner/{rid}", "Betalingsavtale lagret")


@app.post("/reservasjoner/{rid}/avtale/del-opp")
async def plan_split(request: Request, rid: int, antall: str = Form("3"), forste: str = Form(...), intervall: str = Form("30")):
    """Lag en avtale ved å dele gjenstående beløp i like avdrag."""
    n = max(1, to_int(antall, 3))
    step = max(1, to_int(intervall, 30))
    with db.connect() as conn:
        money = db.reservation_money(conn, rid)
        cid = conn.execute("SELECT customer_id FROM reservations WHERE id=?", (rid,)).fetchone()[0]
        # Behold avdrag som allerede er dekket, fordel resten
        conn.execute("DELETE FROM installments WHERE reservation_id=?", (rid,))
        paid = money["paid"]
        remaining = money["total"] - paid
        start = db.parse_date(forste) or db.today()
        if paid > 0:
            conn.execute("INSERT INTO installments(reservation_id, due_date, amount) VALUES (?,?,?)",
                         (rid, db.today().isoformat(), paid))
        base_amt, extra = divmod(remaining, n)
        for i in range(n):
            due = start + timedelta(days=step * i)
            conn.execute("INSERT INTO installments(reservation_id, due_date, amount) VALUES (?,?,?)",
                         (rid, due.isoformat(), base_amt + (extra if i == n - 1 else 0)))
        db.add_log(conn, f"Betalingsavtale: {db.fmt_kr(remaining)} kr fordelt på {n} avdrag fra {db.fmt_date(start)}", rid, cid)
    await after_change()
    return go(request, f"/reservasjoner/{rid}", "Avtale laget")


@app.post("/reservasjoner/{rid}/frist")
async def due_set(request: Request, rid: int, due_date: str = Form("")):
    with db.connect() as conn:
        cid = conn.execute("SELECT customer_id FROM reservations WHERE id=?", (rid,)).fetchone()[0]
        conn.execute("UPDATE reservations SET due_date=?, snooze_until=NULL WHERE id=?", (due_date or None, rid))
        db.add_log(conn, f"Betalingsfrist satt til {db.fmt_date(due_date)}" if due_date else "Egen betalingsfrist fjernet", rid, cid)
    await after_change()
    return go(request, f"/reservasjoner/{rid}", "Frist lagret")


@app.post("/reservasjoner/{rid}/endre")
async def reservation_edit(request: Request, rid: int):
    form = await request.form()
    with db.connect() as conn:
        r = db.get_reservation(conn, rid)
        before = db.lines_text(conn, rid)
        before_money = db.reservation_money(conn, rid)["total"]
        before = db.lines_text(conn, rid, with_source=True)
        season_id = to_int(form.get("season_id")) or r["season_id"]
        conn.execute("DELETE FROM reservation_lines WHERE reservation_id=?", (rid,))
        lines = []
        for p in conn.execute("SELECT id, price FROM products").fetchall():
            qty = to_int(form.get(f"qty_{p['id']}"))
            if qty > 0:
                lines.append((p["id"], qty, to_int(form.get(f"price_{p['id']}"), p["price"]),
                              db.parse_source(form.get(f"src_{p['id']}"), season_id)))
        db.insert_lines(conn, rid, season_id, lines)
        conn.execute("UPDATE reservations SET delivery_type=?, delivery_price=?, season_id=?, notes=? WHERE id=?",
                     (form.get("delivery_type", "henting"), to_int(form.get("delivery_price")), to_int(form.get("season_id")),
                      (form.get("notes") or "").strip(), rid))
        after = db.lines_text(conn, rid, with_source=True)
        after_money = db.reservation_money(conn, rid)["total"]
        if before != after or before_money != after_money:
            db.add_log(conn, f"Endret: {before} ({db.fmt_kr(before_money)} kr) → {after} ({db.fmt_kr(after_money)} kr)", rid, r["customer_id"])
    await after_change()
    return go(request, f"/reservasjoner/{rid}", "Reservasjon oppdatert")


@app.post("/reservasjoner/{rid}/notsekker")
async def bags_returned(request: Request, rid: int, returned: str = Form("0")):
    with db.connect() as conn:
        b = db.bags_out(conn, rid)
        n = max(0, min(to_int(returned), b["total"]))
        cid = conn.execute("SELECT customer_id FROM reservations WHERE id=?", (rid,)).fetchone()[0]
        conn.execute("UPDATE reservations SET bags_returned=? WHERE id=?", (n, rid))
        if n != b["returned"]:
            db.add_log(conn, f"Notsekker returnert: {n} av {b['total']}", rid, cid)
    await after_change()
    return go(request, f"/reservasjoner/{rid}", f"Notsekker: {n} av {b['total']} returnert")


@app.post("/reservasjoner/{rid}/avbestill")
async def reservation_cancel(request: Request, rid: int, reason: str = Form("")):
    with db.connect() as conn:
        db.cancel_reservation(conn, rid, reason)
    await after_change()
    return go(request, f"/reservasjoner/{rid}", "Reservasjonen er avbestilt – sekkene er tilbake på lager")


@app.post("/reservasjoner/{rid}/slett")
async def reservation_delete(request: Request, rid: int, bekreft: str = Form("")):
    if bekreft.strip().upper() != "SLETT":
        return go(request, f"/reservasjoner/{rid}", "Ikke slettet: skriv SLETT for å bekrefte")
    with db.connect() as conn:
        cid = db.delete_reservation(conn, rid)
    await after_change()
    if cid:
        return go(request, f"/kunder/{cid}", "Reservasjonen er slettet – lageret er frigjort")
    return go(request, "/reservasjoner", "Fant ikke reservasjonen")


@app.post("/reservasjoner/{rid}/gjenapne")
async def reservation_reopen(request: Request, rid: int):
    with db.connect() as conn:
        db.reopen_reservation(conn, rid)
    await after_change()
    return go(request, f"/reservasjoner/{rid}", "Reservasjonen er gjenåpnet")


# ================================================================ kunder

@app.get("/kunder", response_class=HTMLResponse)
async def customers_list(request: Request, q: str = ""):
    with db.connect() as conn:
        if q:
            rows = db.search_customers(conn, q, limit=200)
        else:
            rows = conn.execute("SELECT * FROM customers WHERE anonymized=0 ORDER BY name").fetchall()
        items = [{"c": c, "stats": db.customer_stats(conn, c["id"])} for c in rows]
    return render(request, "customers.html", items=items, q=q)


@app.get("/api/kunder")
async def customers_search(q: str = ""):
    if len(q.strip()) < 2:
        return JSONResponse([])
    with db.connect() as conn:
        out = []
        for c in db.search_customers(conn, q):
            s = db.customer_stats(conn, c["id"])
            out.append({"id": c["id"], "name": c["name"], "phone": c["phone"], "address": db.full_address(c),
                        "total": s["total"], "cancelled": s["cancelled"], "warn": s["warn"], "balance": s["balance"],
                        "via": [col for col, _, _ in db.CHANNELS if c[col]]})
    return JSONResponse(out)


@app.get("/kunder/ny", response_class=HTMLResponse)
async def customer_new_form(request: Request):
    return render(request, "customer_form.html", c=None)


@app.post("/kunder/ny")
async def customer_new(request: Request):
    form = await request.form()
    f = customer_fields(form)
    if not f["name"]:
        return go(request, "/kunder/ny", "Ikke lagret: kunden må ha et navn")
    with db.connect() as conn:
        cid = db.add_customer(conn, f["name"], f["phone"], f["email"], f["address"], form.get("notes", ""),
                              no_messages=bool(form.get("no_messages")), postcode=f["postcode"], city=f["city"],
                              via=f["via"],
                              consent=f["consent"], consent_how=f["consent_how"], consent_date=f["consent_date"])
        db.add_log(conn, "Kunde opprettet", customer_id=cid)
    return go(request, f"/kunder/{cid}", "Kunde lagret")


@app.get("/kunder/{cid}", response_class=HTMLResponse)
async def customer_detail(request: Request, cid: int):
    opts = db.load_options()
    with db.connect() as conn:
        c = conn.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
        if c is None:
            return go(request, "/kunder", "Fant ikke kunden")
        stats = db.customer_stats(conn, cid)
        res = []
        for r in conn.execute("""SELECT r.*, s.name AS season_name FROM reservations r JOIN seasons s ON s.id=r.season_id
                                 WHERE customer_id=? ORDER BY r.created DESC""", (cid,)):
            d = dict(r)
            d["money"] = db.reservation_money(conn, r["id"])
            d["lines"] = db.lines_text(conn, r["id"])
            d["due"] = db.due_summary(conn, r["id"], opts) if r["status"] != "avbestilt" else None
            res.append(d)
        logrows = conn.execute("SELECT * FROM log WHERE customer_id=? AND reservation_id IS NULL ORDER BY id DESC", (cid,)).fetchall()
        sms_open = None
        if db.can_message(c) and not c["no_messages"] and not c["anonymized"]:
            season = db.current_season(conn)
            body = db.open_message(conn, c["name"], season["name"])
            sms_open = {"link": db.sms_link(c["phone"], body) if c["phone"] else "", "text": body, "season": season,
                        "mail": db.mail_link(c["email"], "sms_aapen", body, season["name"]),
                        "sent": db.last_sent(conn, cid, "sms_aapen", season_id=season["id"])}
    with db.connect() as conn:
        bags = db.bags_out_list(conn, customer_id=cid)
        sent_msgs = db.messages_for(conn, customer_id=cid)
    return render(request, "customer.html", c=c, stats=stats, res=res, logrows=logrows, bags=bags, sent_msgs=sent_msgs,
                  tel=db.normalize_phone(c["phone"]), sms_open=sms_open)


@app.get("/kunder/{cid}/endre", response_class=HTMLResponse)
async def customer_edit_form(request: Request, cid: int):
    with db.connect() as conn:
        c = conn.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
    return render(request, "customer_form.html", c=c)


@app.post("/kunder/{cid}/endre")
async def customer_edit(request: Request, cid: int):
    form = await request.form()
    f = customer_fields(form)
    if not f["name"]:
        return go(request, f"/kunder/{cid}/endre", "Ikke lagret: kunden må ha et navn")
    with db.connect() as conn:
        db.update_customer(conn, cid, f["name"], f["phone"], f["email"], f["address"], f["postcode"], f["city"],
                           form.get("notes", ""), no_messages=bool(form.get("no_messages")),
                           via=f["via"],
                           consent=f["consent"], consent_how=f["consent_how"], consent_date=f["consent_date"])
        db.add_log(conn, "Kundeopplysninger endret", customer_id=cid)
    return go(request, f"/kunder/{cid}", "Kunde oppdatert")


@app.get("/kunder/{cid}/eksport")
async def customer_export(cid: int):
    with db.connect() as conn:
        data = db.export_customer(conn, cid)
    return Response(json.dumps(data, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="kunde-{cid}.json"'})


@app.get("/kunder/{cid}/innsyn", response_class=HTMLResponse)
async def customer_access(request: Request, cid: int):
    """Lesbar oversikt over alt som er lagret om kunden – kan skrives ut, lagres som PDF eller kopieres."""
    with db.connect() as conn:
        data = db.export_customer(conn, cid)
        avsender = db.get_setting(conn, "avsender", "") or ""
        for res in data["reservasjoner"]:
            res["season_name"] = conn.execute("SELECT name FROM seasons WHERE id=?", (res["season_id"],)).fetchone()["name"]
            res["money"] = db.reservation_money(conn, res["id"])
    return render(request, "access.html", d=data, c=data["kunde"], avsender=avsender, today=db.fmt_date(db.today()))


@app.post("/kunder/{cid}/slett")
async def customer_delete(request: Request, cid: int, bekreft: str = Form("")):
    if bekreft.strip().upper() != "SLETT":
        return go(request, f"/kunder/{cid}", "Ikke slettet: skriv SLETT for å bekrefte")
    with db.connect() as conn:
        db.delete_customer(conn, cid)
    await after_change()
    return go(request, "/kunder", "Kunden og alt om kunden er slettet")


@app.post("/kunder/{cid}/anonymiser")
async def customer_anonymize(request: Request, cid: int, bekreft: str = Form("")):
    if bekreft.strip().upper() != "SLETT":
        return go(request, f"/kunder/{cid}", "Ikke anonymisert: skriv SLETT for å bekrefte")
    with db.connect() as conn:
        db.anonymize_customer(conn, cid)
    await after_change()
    return go(request, "/kunder", "Kunden er anonymisert – beløp er beholdt for regnskapet")


# ================================================================ produkter

@app.get("/produkter", response_class=HTMLResponse)
async def products_list(request: Request):
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM products ORDER BY active DESC, sort, name").fetchall()
    return render(request, "products.html", rows=rows)


@app.get("/produkter/ny", response_class=HTMLResponse)
async def product_new_form(request: Request):
    return render(request, "product_form.html", p=None)


@app.get("/produkter/{pid}", response_class=HTMLResponse)
async def product_form(request: Request, pid: int):
    with db.connect() as conn:
        p = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    return render(request, "product_form.html", p=p)


@app.post("/produkter/lagre")
async def product_save(request: Request, pid: str = Form(""), name: str = Form(...), description: str = Form(""),
                       volume_l: str = Form(""), wood: str = Form(""), length_cm: str = Form(""), price: str = Form("0"),
                       sort: str = Form("0"), active: str = Form(""), returnable: str = Form("")):
    vals = (name.strip(), description.strip(), to_int(volume_l) or None, wood.strip(), to_int(length_cm) or None,
            to_int(price), int(bool(active)), to_int(sort), int(bool(returnable)))
    with db.connect() as conn:
        if pid:
            conn.execute("""UPDATE products SET name=?, description=?, volume_l=?, wood=?, length_cm=?, price=?, active=?, sort=?,
                            returnable=? WHERE id=?""", vals + (int(pid),))
        else:
            conn.execute("""INSERT INTO products(name, description, volume_l, wood, length_cm, price, active, sort, returnable)
                            VALUES (?,?,?,?,?,?,?,?,?)""", vals)
    await after_change()
    return go(request, "/produkter", "Produkt lagret")


# ================================================================ sesonger og lager

@app.get("/sesonger", response_class=HTMLResponse)
async def seasons_page(request: Request, sesong: int | None = None, rediger: int = 0):
    with db.connect() as conn:
        rows = db.seasons(conn)
        season = db.current_season(conn)
        if sesong:
            season = conn.execute("SELECT * FROM seasons WHERE id=?", (sesong,)).fetchone() or season
        stock = db.stock_overview(conn, season["id"])
    return render(request, "seasons.html", rows=rows, season=season, stock=stock, edit=bool(rediger))


def stock_season(conn, season_id):
    """Sesongen lagerendringen gjelder: den som er valgt på Lager-siden, ellers aktiv sesong."""
    if season_id:
        row = conn.execute("SELECT * FROM seasons WHERE id=?", (season_id,)).fetchone()
        if row:
            return row
    return db.current_season(conn)


@app.post("/sesonger/lager")
async def stock_adjust(request: Request, product_id: int = Form(...), delta: int = Form(...), tilbake: str = Form("/sesonger"),
                       season_id: str = Form("")):
    with db.connect() as conn:
        season = stock_season(conn, to_int(season_id))
        db.adjust_produced(conn, season["id"], product_id, delta)
    await after_change()
    back = tilbake if tilbake.startswith("/") else "/sesonger"
    return go(request, f"{back}?sesong={season['id']}&rediger=1" if back == "/sesonger" else back)


@app.post("/sesonger/lager/sett")
async def stock_set(request: Request, product_id: int = Form(...), produced: str = Form("0"), season_id: str = Form("")):
    with db.connect() as conn:
        season = stock_season(conn, to_int(season_id))
        db.adjust_produced(conn, season["id"], product_id, 0)
        conn.execute("UPDATE stock SET produced=? WHERE season_id=? AND product_id=?",
                     (max(0, to_int(produced)), season["id"], product_id))
    await after_change()
    return go(request, f"/sesonger?sesong={season['id']}&rediger=1", f"Lager {season['name']} oppdatert")


@app.post("/sesonger/fase")
async def season_phase(request: Request, season_id: int = Form(...), phase: str = Form(...), last_delivery: str = Form("")):
    with db.connect() as conn:
        conn.execute("UPDATE seasons SET phase=?, last_delivery=? WHERE id=?", (phase, last_delivery or None, season_id))
    await after_change()
    return go(request, f"/sesonger?sesong={season_id}", f"Fase: {db.PHASE_NAMES.get(phase, phase)}")


@app.post("/sesonger/ny")
async def season_new(request: Request, name: str = Form(...), last_delivery: str = Form(""), make_current: str = Form("")):
    with db.connect() as conn:
        try:
            cur = conn.execute("INSERT INTO seasons(name, phase, last_delivery, created) VALUES (?,?,?,?)",
                               (name.strip(), "hogst", last_delivery or None, db.now_str()))
        except Exception:  # noqa: BLE001
            return go(request, "/sesonger", "Sesongen finnes allerede")
        if make_current:
            conn.execute("UPDATE seasons SET is_current = (id = ?)", (cur.lastrowid,))
    await after_change()
    return go(request, "/sesonger", "Sesong opprettet")


@app.post("/sesonger/aktiv")
async def season_current(request: Request, season_id: int = Form(...)):
    with db.connect() as conn:
        conn.execute("UPDATE seasons SET is_current = (id = ?)", (season_id,))
    await after_change()
    return go(request, "/sesonger", "Aktiv sesong byttet")


# ================================================================ innstillinger

@app.get("/innstillinger", response_class=HTMLResponse)
async def settings_page(request: Request):
    opts = db.load_options()
    with db.connect() as conn:
        tpls = {k: db.get_template(conn, k) for k in db.DEFAULT_TEMPLATES}
        demo_count = conn.execute("SELECT COUNT(*) FROM customers WHERE is_demo=1").fetchone()[0]
        inactive = db.inactive_customers(conn, int(opts["inactive_years"]))
        seasons_ = db.seasons(conn)
        season = db.current_season(conn)
        recipients = conn.execute(
            """SELECT COUNT(*) FROM customers c WHERE anonymized=0 AND no_messages=0 AND (phone != '' OR email != '' OR via_messenger=1 OR via_finn=1)
               AND NOT EXISTS (SELECT 1 FROM reservations r WHERE r.customer_id=c.id AND r.season_id=? AND r.status!='avbestilt')""",
            (season["id"],)).fetchone()[0]
    with db.connect() as conn:
        avsender = db.get_setting(conn, "avsender", "") or ""
        ext_name = db.get_setting(conn, "external_name", "") or ""
    return render(request, "settings.html", avsender=avsender, ext_name=ext_name, opts=opts, tpls=tpls, labels=db.TEMPLATE_LABELS, demo_count=demo_count,
                  inactive=inactive, recipients=recipients, season=season, seasons=seasons_)


@app.post("/innstillinger/maler")
async def settings_templates(request: Request):
    form = await request.form()
    with db.connect() as conn:
        db.set_setting(conn, "avsender", (form.get("avsender") or "").strip())
        db.set_setting(conn, "external_name", (form.get("external_name") or "").strip())
        for k in db.DEFAULT_TEMPLATES:
            v = (form.get(k) or "").strip()
            if v:
                db.set_setting(conn, f"tpl_{k}", v)
    return go(request, "/innstillinger", "Maler lagret")


@app.post("/innstillinger/maler/standard")
async def settings_templates_reset(request: Request):
    with db.connect() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'tpl_%'")
    return go(request, "/innstillinger", "Standardtekster gjenopprettet")


@app.post("/innstillinger/testvarsel")
async def settings_test_notification(request: Request):
    return go(request, "/innstillinger", await ha.send_test_notification())


@app.post("/innstillinger/paaminnelser-naa")
async def settings_run_reminders(request: Request):
    if not ha.enabled():
        return go(request, "/innstillinger", "Ingen kobling til Home Assistant")
    import aiohttp
    async with aiohttp.ClientSession() as session:
        await ha.run_daily_reminders(session)
        await ha.push_sensors(session)
    return go(request, "/innstillinger", "Påminnelser sjekket")


@app.post("/innstillinger/slett-testdata")
async def settings_delete_demo(request: Request, bekreft: str = Form("")):
    if bekreft.strip().upper() != "SLETT":
        return go(request, "/innstillinger", "Skriv SLETT for å bekrefte")
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM customers WHERE is_demo=1")]
        for cid in ids:
            rids = [r["id"] for r in conn.execute("SELECT id FROM reservations WHERE customer_id=?", (cid,))]
            for rid in rids:
                conn.execute("DELETE FROM notification_log WHERE reservation_id=?", (rid,))
                conn.execute("DELETE FROM log WHERE reservation_id=?", (rid,))
                conn.execute("DELETE FROM reservations WHERE id=?", (rid,))
            conn.execute("DELETE FROM log WHERE customer_id=?", (cid,))
            conn.execute("DELETE FROM customers WHERE id=?", (cid,))
        season = db.current_season(conn)
        conn.execute("UPDATE stock SET produced=0 WHERE season_id=?", (season["id"],))
    await after_change()
    return go(request, "/innstillinger", "Testdata slettet – lageret er nullstilt")


@app.post("/meldinger/logg")
async def message_log_add(request: Request):
    """Kalles av knappene Send/Kopier. Svarer med JSON, så siden ikke lastes på nytt."""
    form = await request.form()
    cid = to_int(form.get("customer_id"))
    kind = form.get("kind") or ""
    with db.connect() as conn:
        if not cid or kind not in db.TEMPLATE_LABELS or not conn.execute("SELECT 1 FROM customers WHERE id=?", (cid,)).fetchone():
            return JSONResponse({"ok": False}, status_code=400)
        rid = to_int(form.get("reservation_id")) or None
        sid = to_int(form.get("season_id")) or None
        mid = db.log_message(conn, cid, kind, form.get("via") or "sms", reservation_id=rid, season_id=sid)
    return JSONResponse({"ok": True, "id": mid, "date": db.fmt_date(db.today())})


@app.post("/meldinger/{mid}/angre")
async def message_log_undo(request: Request, mid: int, tilbake: str = Form("/")):
    with db.connect() as conn:
        db.unlog_message(conn, mid)
    back = tilbake if tilbake.startswith("/") else "/"
    return go(request, back, "Merket som ikke sendt")


@app.get("/utsending", response_class=HTMLResponse)
async def send_round(request: Request, bare_ja: int = 0):
    """Liste over kunder som kan få «reservasjon åpen»-SMS, én og én."""
    with db.connect() as conn:
        season = db.current_season(conn)
        rows = conn.execute(
            """SELECT * FROM customers c WHERE anonymized=0 AND no_messages=0 AND (phone != '' OR email != '' OR via_messenger=1 OR via_finn=1)
               AND NOT EXISTS (SELECT 1 FROM reservations r WHERE r.customer_id=c.id AND r.season_id=? AND r.status!='avbestilt')
               ORDER BY name""",
            (season["id"],)).fetchall()
        items = []
        for c in rows:
            body = db.open_message(conn, c["name"], season["name"])
            items.append({"c": c, "link": db.sms_link(c["phone"], body) if c["phone"] else "", "text": body,
                          "mail": db.mail_link(c["email"], "sms_aapen", body, season["name"]),
                          "sent": db.last_sent(conn, c["id"], "sms_aapen", season_id=season["id"])})
    with_consent = sum(1 for it in items if it["c"]["season_consent"])
    if bare_ja:
        items = [it for it in items if it["c"]["season_consent"]]
    items.sort(key=lambda it: (it["sent"] is not None, not it["c"]["season_consent"], it["c"]["name"]))
    return render(request, "send_round.html", items=items, season=season, unsent=sum(1 for it in items if not it["sent"]),
                  bare_ja=bool(bare_ja), with_consent=with_consent)
