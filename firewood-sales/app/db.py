"""SQLite-database og forretningslogikk for Vedsalg."""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

DATA_DIR = Path(os.environ.get("VEDSALG_DATA", "/data"))
DB_PATH = DATA_DIR / "vedsalg.db"

PHASES = [
    ("hogst", "Hogst og pakking"),
    ("torker", "Tørker – reservasjon åpen"),
    ("klar", "Klar for levering"),
    ("avsluttet", "Avsluttet"),
]
PHASE_NAMES = dict(PHASES)

DEFAULT_TEMPLATES = {
    "sms_bekreftelse": (
        "Hei {fornavn}! Takk for reservasjonen: {produkter}. Totalt {total} kr. "
        "Levering senest innen {siste_utlevering}. "
        "Vi lagrer navn, telefon og adresse for å håndtere bestillingen – si fra om du vil se eller slette opplysningene. {avsender}"
    ),
    "sms_klar": "Hei {fornavn}! Veden din ({produkter}) er klar. Når passer det med {levering}? {avsender}",
    "sms_paaminnelse": (
        "Hei {fornavn}! En vennlig påminnelse om {forfalt} kr for ved (forfall {frist}). "
        "Gi beskjed om noe er uklart. {avsender}"
    ),
    "sms_aapen": (
        "Hei {fornavn}! Reservasjon av ved for sesongen {sesong} er nå åpen. "
        "Svar på denne meldingen om du vil reservere. Svar STOPP om du ikke ønsker flere meldinger. {avsender}"
    ),
}

TEMPLATE_LABELS = {
    "sms_bekreftelse": "Bekreftelse på reservasjon",
    "sms_klar": "Veden er klar",
    "sms_paaminnelse": "Betalingspåminnelse",
    "sms_aapen": "Reservasjon åpen",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS products (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  description TEXT DEFAULT '',
  volume_l INTEGER,
  wood TEXT DEFAULT '',
  length_cm INTEGER,
  price INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  sort INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS seasons (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  phase TEXT NOT NULL DEFAULT 'hogst',
  last_delivery TEXT,
  is_current INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stock (
  season_id INTEGER NOT NULL REFERENCES seasons(id),
  product_id INTEGER NOT NULL REFERENCES products(id),
  produced INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (season_id, product_id)
);

CREATE TABLE IF NOT EXISTS customers (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  phone TEXT DEFAULT '',
  email TEXT DEFAULT '',
  address TEXT DEFAULT '',
  postcode TEXT DEFAULT '',
  city TEXT DEFAULT '',
  via_messenger INTEGER NOT NULL DEFAULT 0,
  via_finn INTEGER NOT NULL DEFAULT 0,
  notes TEXT DEFAULT '',
  no_messages INTEGER NOT NULL DEFAULT 0,
  anonymized INTEGER NOT NULL DEFAULT 0,
  is_demo INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reservations (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers(id),
  season_id INTEGER NOT NULL REFERENCES seasons(id),
  delivery_type TEXT NOT NULL DEFAULT 'henting',
  delivery_price INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'reservert',
  created TEXT NOT NULL,
  delivered_date TEXT,
  cancelled_date TEXT,
  cancel_reason TEXT DEFAULT '',
  due_date TEXT,
  snooze_until TEXT,
  notes TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS reservation_lines (
  id INTEGER PRIMARY KEY,
  reservation_id INTEGER NOT NULL REFERENCES reservations(id) ON DELETE CASCADE,
  product_id INTEGER NOT NULL REFERENCES products(id),
  qty INTEGER NOT NULL,
  unit_price INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY,
  reservation_id INTEGER NOT NULL REFERENCES reservations(id) ON DELETE CASCADE,
  paid_date TEXT NOT NULL,
  amount INTEGER NOT NULL,
  method TEXT NOT NULL,
  note TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS installments (
  id INTEGER PRIMARY KEY,
  reservation_id INTEGER NOT NULL REFERENCES reservations(id) ON DELETE CASCADE,
  due_date TEXT NOT NULL,
  amount INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS log (
  id INTEGER PRIMARY KEY,
  reservation_id INTEGER,
  customer_id INTEGER,
  ts TEXT NOT NULL,
  text TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification_log (
  id INTEGER PRIMARY KEY,
  reservation_id INTEGER,
  kind TEXT NOT NULL,
  sent_date TEXT NOT NULL
);
"""


# ---------------------------------------------------------------- tilkobling

def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def today() -> date:
    return date.today()


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def parse_date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def init_db(demo: bool = True) -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        # 0.1.3: tilbakebetalinger lagret med positivt fortegn rettes
        conn.execute("UPDATE payments SET amount = -ABS(amount) WHERE method='tilbakebetalt' AND amount > 0")
        # 0.3.0: postnummer, poststed og hvor kunden tok kontakt
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(customers)")}
        for col, ddl in (("postcode", "TEXT DEFAULT ''"), ("city", "TEXT DEFAULT ''"),
                         ("via_messenger", "INTEGER NOT NULL DEFAULT 0"), ("via_finn", "INTEGER NOT NULL DEFAULT 0")):
            if col not in cols:
                conn.execute(f"ALTER TABLE customers ADD COLUMN {col} {ddl}")
        if get_setting(conn, "address_split") is None:
            split_old_addresses(conn)
            set_setting(conn, "address_split", "1")
        # 0.2.0: testkunder får numre som ikke kan tilhøre noen
        conn.execute("UPDATE customers SET phone=?, email='' WHERE is_demo=1 AND name='Ola Testmann'", (TEST_PHONES[0],))
        conn.execute("UPDATE customers SET phone=? WHERE is_demo=1 AND name='Kari Prøvesen'", (TEST_PHONES[1],))
        if conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
            seed_products(conn)
        if conn.execute("SELECT COUNT(*) FROM seasons").fetchone()[0] == 0:
            seed_season(conn)
        if demo and get_setting(conn, "demo_seeded") is None:
            seed_demo(conn)
            set_setting(conn, "demo_seeded", "1")


_ADDR_RE = re.compile(r"^(.*\S)[,\s]+(\d{4})\s+(\D.*)$")


def split_old_addresses(conn):
    """Adresser fra før 0.3.0 lå i ett felt. «Gate 1, 1234 Sted» deles i adresse, postnummer og poststed.
    Adresser som ikke følger mønsteret blir stående urørt i adressefeltet."""
    rows = conn.execute("SELECT id, address FROM customers WHERE address != '' AND postcode = '' AND city = ''").fetchall()
    for r in rows:
        m = _ADDR_RE.match(r["address"].strip())
        if m:
            conn.execute("UPDATE customers SET address=?, postcode=?, city=? WHERE id=?",
                         (m.group(1).strip(" ,"), m.group(2), m.group(3).strip(), r["id"]))


def clean_postcode(value: str) -> str:
    """Bare sifre, ledende null beholdes (f.eks. 0150)."""
    return "".join(ch for ch in (value or "") if ch.isdigit())[:4]


def full_address(c) -> str:
    """Adresse, postnummer og poststed som én linje."""
    place = " ".join(x for x in ((c["postcode"] or "").strip(), (c["city"] or "").strip()) if x)
    return ", ".join(x for x in ((c["address"] or "").strip(), place) if x)


def contact_channels(c) -> list:
    out = []
    if c["via_messenger"]:
        out.append("Messenger")
    if c["via_finn"]:
        out.append("Finn")
    return out


def seed_products(conn):
    items = [
        ("Eksempel – 40 L sekk", "Eksempelprodukt – endre eller skjul under Produkter", 40, "", 30, 100, 1),
        ("Eksempel – 1000 L sekk", "Eksempelprodukt – endre eller skjul under Produkter", 1000, "", 30, 1000, 2),
        ("Eksempel – 1500 L sekk", "Eksempelprodukt – endre eller skjul under Produkter", 1500, "", 30, 1500, 3),
    ]
    conn.executemany(
        "INSERT INTO products(name, description, volume_l, wood, length_cm, price, sort) VALUES (?,?,?,?,?,?,?)",
        items,
    )


def seed_season(conn):
    t = today()
    # Sesongen som leveres neste sommer: høst 2026 -> «2026/27»
    start = t.year if t.month >= 9 else t.year - 1
    name = f"{start}/{str(start + 1)[-2:]}"
    conn.execute(
        "INSERT INTO seasons(name, phase, last_delivery, is_current, created) VALUES (?,?,?,?,?)",
        (name, "hogst", f"{start + 1}-08-31", 1, now_str()),
    )


# Numre som ikke kan tilhøre noen (norske numre begynner aldri på 1), så test-SMS aldri går til en fremmed
TEST_PHONES = ("123 45 678", "123 45 679")


def seed_demo(conn):
    season = current_season(conn)
    sid = season["id"]
    prods = conn.execute("SELECT id, price FROM products ORDER BY sort").fetchall()
    for p in prods:
        conn.execute("INSERT OR IGNORE INTO stock(season_id, product_id, produced) VALUES (?,?,?)", (sid, p["id"], 10))
    c1 = add_customer(conn, "Ola Testmann", TEST_PHONES[0], "ola@example.invalid", "Testveien 1", "Testkunde", demo=True,
                      postcode="0000", city="Testby")
    c2 = add_customer(conn, "Kari Prøvesen", TEST_PHONES[1], "", "Prøvegata 2", "Testkunde – betaler i avdrag", demo=True,
                      postcode="0000", city="Testby", via_finn=True)
    t = today()
    # Ola: levert, ikke betalt, forfalt
    r1 = add_reservation(conn, c1, sid, [(prods[2]["id"], 2, prods[2]["price"])], "levering", 300, "Testreservasjon")
    conn.execute(
        "UPDATE reservations SET status='levert', delivered_date=?, due_date=? WHERE id=?",
        ((t - timedelta(days=20)).isoformat(), (t - timedelta(days=6)).isoformat(), r1),
    )
    # Kari: 12 000 kr i tre avdrag, ett betalt
    r2 = add_reservation(conn, c2, sid, [(prods[0]["id"], 6, 2000)], "levering", 0, "Avtalt pris inkl. levering (test)")
    conn.execute("UPDATE reservations SET status='levert', delivered_date=? WHERE id=?", ((t - timedelta(days=45)).isoformat(), r2))
    for i, offset in enumerate((-30, 1, 31)):
        conn.execute(
            "INSERT INTO installments(reservation_id, due_date, amount) VALUES (?,?,?)",
            (r2, (t + timedelta(days=offset)).isoformat(), 4000),
        )
    add_payment(conn, r2, (t - timedelta(days=31)).isoformat(), 4000, "vipps", "1. avdrag")
    # Ola: også en reservasjon som er avbestilt
    r3 = add_reservation(conn, c1, sid, [(prods[1]["id"], 1, prods[1]["price"])], "henting", 0, "")
    cancel_reservation(conn, r3, "Trenger ikke likevel (test)")


# ---------------------------------------------------------------- innstillinger

def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key, value):
    conn.execute("INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def get_template(conn, key):
    return get_setting(conn, f"tpl_{key}", DEFAULT_TEMPLATES[key])


def load_options() -> dict:
    defaults = {
        "notify_service": "",
        "default_due_days": 14,
        "reminder_hour": 9,
        "repeat_reminder_days": 7,
        "morning_summary": True,
        "neutral_notifications": False,
        "inactive_years": 3,
        "demo_data": True,
    }
    path = DATA_DIR / "options.json"
    if path.exists():
        try:
            defaults.update(json.loads(path.read_text()))
        except (ValueError, OSError):
            pass
    return defaults


# ---------------------------------------------------------------- logg

def add_log(conn, text, reservation_id=None, customer_id=None):
    conn.execute(
        "INSERT INTO log(reservation_id, customer_id, ts, text) VALUES (?,?,?,?)",
        (reservation_id, customer_id, now_str(), text),
    )


# ---------------------------------------------------------------- sesonger og lager

def current_season(conn):
    row = conn.execute("SELECT * FROM seasons WHERE is_current=1").fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM seasons ORDER BY id DESC LIMIT 1").fetchone()
    return row


def seasons(conn):
    return conn.execute("SELECT * FROM seasons ORDER BY name DESC").fetchall()


def stock_overview(conn, season_id):
    """Produsert, reservert (inkl. levert) og ledig per aktivt produkt."""
    rows = conn.execute(
        """
        SELECT p.id, p.name, p.active,
               COALESCE(s.produced, 0) AS produced,
               COALESCE((SELECT SUM(l.qty) FROM reservation_lines l
                         JOIN reservations r ON r.id = l.reservation_id
                         WHERE r.season_id = ? AND l.product_id = p.id AND r.status != 'avbestilt'), 0) AS reserved,
               COALESCE((SELECT SUM(l.qty) FROM reservation_lines l
                         JOIN reservations r ON r.id = l.reservation_id
                         WHERE r.season_id = ? AND l.product_id = p.id AND r.status = 'levert'), 0) AS delivered
        FROM products p
        LEFT JOIN stock s ON s.product_id = p.id AND s.season_id = ?
        ORDER BY p.sort, p.name
        """,
        (season_id, season_id, season_id),
    ).fetchall()
    out = []
    for r in rows:
        if not r["active"] and r["produced"] == 0 and r["reserved"] == 0:
            continue
        d = dict(r)
        d["free"] = d["produced"] - d["reserved"]
        out.append(d)
    return out


def adjust_produced(conn, season_id, product_id, delta):
    conn.execute(
        "INSERT INTO stock(season_id, product_id, produced) VALUES (?,?,0) ON CONFLICT DO NOTHING",
        (season_id, product_id),
    )
    conn.execute(
        "UPDATE stock SET produced = MAX(0, produced + ?) WHERE season_id=? AND product_id=?",
        (delta, season_id, product_id),
    )


# ---------------------------------------------------------------- kunder

def normalize_phone(phone: str) -> str:
    digits = "".join(ch for ch in (phone or "") if ch.isdigit() or ch == "+")
    if not digits:
        return ""
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    if not digits.startswith("+") and len(digits) == 8:
        digits = "+47" + digits
    return digits


def add_customer(conn, name, phone="", email="", address="", notes="", demo=False, no_messages=False,
                 postcode="", city="", via_messenger=False, via_finn=False):
    cur = conn.execute(
        """INSERT INTO customers(name, phone, email, address, postcode, city, via_messenger, via_finn,
                                 notes, is_demo, no_messages, created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (name.strip(), phone.strip(), email.strip(), address.strip(), clean_postcode(postcode), city.strip(),
         int(bool(via_messenger)), int(bool(via_finn)), notes.strip(), int(demo), int(no_messages), now_str()),
    )
    return cur.lastrowid


def update_customer(conn, cid, name, phone="", email="", address="", postcode="", city="", notes="",
                    no_messages=False, via_messenger=False, via_finn=False):
    conn.execute(
        """UPDATE customers SET name=?, phone=?, email=?, address=?, postcode=?, city=?, notes=?, no_messages=?,
                                via_messenger=?, via_finn=? WHERE id=?""",
        (name.strip(), phone.strip(), email.strip(), address.strip(), clean_postcode(postcode), city.strip(),
         notes.strip(), int(bool(no_messages)), int(bool(via_messenger)), int(bool(via_finn)), cid),
    )


def search_customers(conn, q, limit=8):
    like = f"%{q.strip()}%"
    digits = "".join(ch for ch in q if ch.isdigit())
    rows = conn.execute(
        """SELECT * FROM customers WHERE anonymized = 0 AND (name LIKE ? OR REPLACE(phone,' ','') LIKE ?)
           ORDER BY name LIMIT ?""",
        (like, f"%{digits}%" if digits else like, limit),
    ).fetchall()
    return rows


def customer_stats(conn, customer_id):
    rows = conn.execute("SELECT status FROM reservations WHERE customer_id=?", (customer_id,)).fetchall()
    total = len(rows)
    cancelled = sum(1 for r in rows if r["status"] == "avbestilt")
    delivered = sum(1 for r in rows if r["status"] == "levert")
    balance = 0
    for r in conn.execute("SELECT id FROM reservations WHERE customer_id=? AND status!='avbestilt'", (customer_id,)):
        balance += reservation_money(conn, r["id"])["remaining"]
    overdue_count = conn.execute(
        "SELECT COUNT(*) FROM log WHERE customer_id=? AND text LIKE 'Forfalt%'", (customer_id,)
    ).fetchone()[0]
    return {"total": total, "cancelled": cancelled, "delivered": delivered, "balance": balance,
            "warn": total >= 2 and cancelled * 2 >= total, "overdue_history": overdue_count}


def delete_reservation(conn, rid):
    """Fjern reservasjonen helt (feilregistrering). Lageret frigjøres av seg selv."""
    r = conn.execute("SELECT customer_id FROM reservations WHERE id=?", (rid,)).fetchone()
    if r is None:
        return None
    for table in ("payments", "installments", "reservation_lines"):
        conn.execute(f"DELETE FROM {table} WHERE reservation_id=?", (rid,))
    conn.execute("DELETE FROM log WHERE reservation_id=?", (rid,))
    conn.execute("DELETE FROM notification_log WHERE reservation_id=?", (rid,))
    conn.execute("DELETE FROM reservations WHERE id=?", (rid,))
    return r["customer_id"]


def delete_customer(conn, customer_id):
    """Fjern kunden og absolutt alt om kunden."""
    for row in conn.execute("SELECT id FROM reservations WHERE customer_id=?", (customer_id,)).fetchall():
        delete_reservation(conn, row["id"])
    conn.execute("DELETE FROM log WHERE customer_id=?", (customer_id,))
    conn.execute("DELETE FROM customers WHERE id=?", (customer_id,))


def anonymize_customer(conn, customer_id):
    conn.execute(
        """UPDATE customers SET name=?, phone='', email='', address='', postcode='', city='', notes='', via_messenger=0, via_finn=0,
               anonymized=1, no_messages=1
           WHERE id=?""",
        (f"Slettet kunde #{customer_id}", customer_id),
    )
    conn.execute("UPDATE reservations SET notes='' WHERE customer_id=?", (customer_id,))
    conn.execute("UPDATE payments SET note='' WHERE reservation_id IN (SELECT id FROM reservations WHERE customer_id=?)", (customer_id,))
    conn.execute("DELETE FROM log WHERE customer_id=? OR reservation_id IN (SELECT id FROM reservations WHERE customer_id=?)", (customer_id, customer_id))
    add_log(conn, "Kunden ble anonymisert", customer_id=customer_id)


def export_customer(conn, customer_id) -> dict:
    c = dict(conn.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone())
    res = []
    for r in conn.execute("SELECT * FROM reservations WHERE customer_id=? ORDER BY created", (customer_id,)):
        rd = dict(r)
        rd["linjer"] = [dict(x) for x in conn.execute(
            "SELECT p.name AS produkt, l.qty AS antall, l.unit_price AS pris FROM reservation_lines l JOIN products p ON p.id=l.product_id WHERE reservation_id=?", (r["id"],))]
        rd["innbetalinger"] = [dict(x) for x in conn.execute("SELECT paid_date, amount, method, note FROM payments WHERE reservation_id=?", (r["id"],))]
        rd["avdrag"] = [dict(x) for x in conn.execute("SELECT due_date, amount FROM installments WHERE reservation_id=?", (r["id"],))]
        res.append(rd)
    return {"kunde": c, "reservasjoner": res, "eksportert": now_str()}


def inactive_customers(conn, years):
    cutoff = (today() - timedelta(days=365 * years)).isoformat()
    return conn.execute(
        """SELECT c.*, (SELECT MAX(created) FROM reservations WHERE customer_id=c.id) AS last_order
           FROM customers c WHERE c.anonymized=0
           AND COALESCE((SELECT MAX(created) FROM reservations WHERE customer_id=c.id), c.created) < ?
           ORDER BY last_order""",
        (cutoff,),
    ).fetchall()


# ---------------------------------------------------------------- reservasjoner

def add_reservation(conn, customer_id, season_id, lines, delivery_type, delivery_price, notes=""):
    cur = conn.execute(
        "INSERT INTO reservations(customer_id, season_id, delivery_type, delivery_price, created, notes) VALUES (?,?,?,?,?,?)",
        (customer_id, season_id, delivery_type, int(delivery_price or 0), now_str(), notes.strip()),
    )
    rid = cur.lastrowid
    for product_id, qty, price in lines:
        if qty > 0:
            conn.execute(
                "INSERT INTO reservation_lines(reservation_id, product_id, qty, unit_price) VALUES (?,?,?,?)",
                (rid, product_id, qty, price),
            )
    add_log(conn, "Reservasjon opprettet: " + lines_text(conn, rid), rid, customer_id)
    return rid


def lines_for(conn, rid):
    return conn.execute(
        """SELECT l.*, p.name AS product_name FROM reservation_lines l
           JOIN products p ON p.id = l.product_id WHERE l.reservation_id=? ORDER BY p.sort""",
        (rid,),
    ).fetchall()


def lines_text(conn, rid):
    return ", ".join(f"{l['qty']} × {l['product_name']}" for l in lines_for(conn, rid)) or "ingen produkter"


def get_reservation(conn, rid):
    return conn.execute(
        """SELECT r.*, c.name AS customer_name, c.phone, c.email, c.address, c.postcode, c.city, c.via_messenger, c.via_finn,
                  c.no_messages, c.anonymized,
                  s.name AS season_name, s.last_delivery
           FROM reservations r JOIN customers c ON c.id=r.customer_id JOIN seasons s ON s.id=r.season_id
           WHERE r.id=?""",
        (rid,),
    ).fetchone()


def reservation_money(conn, rid):
    r = conn.execute("SELECT delivery_price, status FROM reservations WHERE id=?", (rid,)).fetchone()
    goods = conn.execute("SELECT COALESCE(SUM(qty*unit_price),0) FROM reservation_lines WHERE reservation_id=?", (rid,)).fetchone()[0]
    total = goods + (r["delivery_price"] or 0)
    paid = conn.execute("SELECT COALESCE(SUM(amount),0) FROM payments WHERE reservation_id=?", (rid,)).fetchone()[0]
    remaining = total - paid
    if r["status"] == "avbestilt":
        status = "tilgode" if paid > 0 else "avbestilt"
    elif paid <= 0:
        status = "ubetalt"
    elif remaining > 0:
        status = "delbetalt"
    elif remaining < 0:
        status = "overbetalt"
    else:
        status = "betalt"
    return {"goods": goods, "total": total, "paid": paid, "remaining": remaining, "status": status}


def schedule(conn, rid, opts=None):
    """Forfallsplan: liste med {due, amount, covered, outstanding, overdue}.

    Med avdrag: hvert avdrag dekkes av innbetalinger i rekkefølge.
    Uten avdrag: hele beløpet forfaller på due_date, eller levert + standardfrist.
    """
    opts = opts or load_options()
    r = conn.execute("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
    money = reservation_money(conn, rid)
    if r["status"] == "avbestilt":
        return []
    inst = conn.execute("SELECT * FROM installments WHERE reservation_id=? ORDER BY due_date", (rid,)).fetchall()
    items = []
    if inst:
        for i in inst:
            items.append({"id": i["id"], "due": parse_date(i["due_date"]), "amount": i["amount"]})
        planned = sum(i["amount"] for i in items)
        if planned < money["total"]:
            # Rest som ikke er fordelt på avdrag forfaller med siste avdrag
            items.append({"id": None, "due": items[-1]["due"], "amount": money["total"] - planned, "rest": True})
    else:
        due = parse_date(r["due_date"])
        if due is None and r["status"] == "levert":
            delivered = parse_date(r["delivered_date"]) or today()
            due = delivered + timedelta(days=int(opts["default_due_days"]))
        if due is None:
            return [{"id": None, "due": None, "amount": money["total"], "covered": min(money["paid"], money["total"]),
                     "outstanding": max(0, money["total"] - money["paid"]), "overdue": False}]
        items.append({"id": None, "due": due, "amount": money["total"]})
    pool = money["paid"]
    t = today()
    for it in items:
        cov = min(pool, it["amount"])
        pool -= cov
        it["covered"] = cov
        it["outstanding"] = it["amount"] - cov
        it["overdue"] = it["due"] is not None and it["due"] < t and it["outstanding"] > 0
    return items


def due_summary(conn, rid, opts=None):
    """Hva som er forfalt nå, og neste frist."""
    items = schedule(conn, rid, opts)
    overdue = sum(i["outstanding"] for i in items if i["overdue"])
    oldest = min((i["due"] for i in items if i["overdue"]), default=None)
    upcoming = [i for i in items if i["outstanding"] > 0 and i["due"] and i["due"] >= today()]
    nxt = upcoming[0] if upcoming else None
    return {"overdue": overdue, "oldest_due": oldest, "next": nxt, "items": items}


def set_status(conn, rid, status, delivered_date=None):
    r = get_reservation(conn, rid)
    if status == "levert":
        conn.execute("UPDATE reservations SET status='levert', delivered_date=? WHERE id=?",
                     (delivered_date or today().isoformat(), rid))
        add_log(conn, "Markert som levert", rid, r["customer_id"])
    elif status == "reservert":
        conn.execute("UPDATE reservations SET status='reservert', delivered_date=NULL, cancelled_date=NULL WHERE id=?", (rid,))
        add_log(conn, "Satt tilbake til reservert", rid, r["customer_id"])


def cancel_reservation(conn, rid, reason=""):
    r = conn.execute("SELECT customer_id FROM reservations WHERE id=?", (rid,)).fetchone()
    conn.execute(
        "UPDATE reservations SET status='avbestilt', cancelled_date=?, cancel_reason=? WHERE id=?",
        (today().isoformat(), reason.strip(), rid),
    )
    add_log(conn, "Avbestilt" + (f": {reason.strip()}" if reason.strip() else ""), rid, r["customer_id"])


def reopen_reservation(conn, rid):
    r = conn.execute("SELECT customer_id FROM reservations WHERE id=?", (rid,)).fetchone()
    conn.execute("UPDATE reservations SET status='reservert', cancelled_date=NULL, cancel_reason='' WHERE id=?", (rid,))
    add_log(conn, "Reservasjonen ble gjenåpnet", rid, r["customer_id"])


def signed_amount(amount, method):
    """Tilbakebetaling lagres alltid som negativt beløp, alt annet som positivt."""
    amount = abs(int(amount))
    return -amount if method == "tilbakebetalt" else amount


def add_payment(conn, rid, paid_date, amount, method, note=""):
    amount = signed_amount(amount, method)
    r = conn.execute("SELECT customer_id FROM reservations WHERE id=?", (rid,)).fetchone()
    conn.execute(
        "INSERT INTO payments(reservation_id, paid_date, amount, method, note) VALUES (?,?,?,?,?)",
        (rid, paid_date, int(amount), method, note.strip()),
    )
    label = "Tilbakebetaling" if amount < 0 else "Innbetaling"
    add_log(conn, f"{label} {fmt_kr(abs(int(amount)))} kr ({METHOD_NAMES.get(method, method)})", rid, r["customer_id"])


QUICK_NOTE = "Betalt ved levering"

METHOD_NAMES = {"vipps": "Vipps", "kontant": "Kontant", "tilbakebetalt": "Tilbakebetalt"}


# ---------------------------------------------------------------- oversikt

def active_reservations(conn, season_id=None, status=None, q=None):
    sql = """SELECT r.*, c.name AS customer_name, c.phone, s.name AS season_name
             FROM reservations r JOIN customers c ON c.id=r.customer_id JOIN seasons s ON s.id=r.season_id WHERE 1=1"""
    args = []
    if season_id:
        sql += " AND r.season_id=?"
        args.append(season_id)
    if status == "ubetalt":
        sql += " AND r.status != 'avbestilt'"
    elif status:
        sql += " AND r.status=?"
        args.append(status)
    if q:
        sql += " AND c.name LIKE ?"
        args.append(f"%{q}%")
    sql += " ORDER BY CASE r.status WHEN 'reservert' THEN 0 WHEN 'levert' THEN 1 ELSE 2 END, r.created DESC"
    rows = conn.execute(sql, args).fetchall()
    out = []
    opts = load_options()
    for r in rows:
        d = dict(r)
        d["money"] = reservation_money(conn, r["id"])
        d["lines"] = lines_text(conn, r["id"])
        d["due"] = due_summary(conn, r["id"], opts) if r["status"] != "avbestilt" else None
        if status == "ubetalt" and d["money"]["remaining"] <= 0:
            continue
        out.append(d)
    return out


def totals(conn, opts=None):
    """Tall til oversikt og HA-sensorer."""
    opts = opts or load_options()
    season = current_season(conn)
    outstanding = overdue = overdue_count = 0
    for r in conn.execute("SELECT id FROM reservations WHERE status != 'avbestilt'"):
        m = reservation_money(conn, r["id"])
        if m["remaining"] > 0:
            outstanding += m["remaining"]
            ds = due_summary(conn, r["id"], opts)
            if ds["overdue"] > 0:
                overdue += ds["overdue"]
                overdue_count += 1
    to_deliver = conn.execute(
        "SELECT COUNT(*) FROM reservations WHERE status='reservert' AND season_id=?", (season["id"],)
    ).fetchone()[0]
    season_paid = conn.execute(
        """SELECT p.method, COALESCE(SUM(p.amount),0) AS s FROM payments p JOIN reservations r ON r.id=p.reservation_id
           WHERE r.season_id=? GROUP BY p.method""",
        (season["id"],),
    ).fetchall()
    by_method = {row["method"]: row["s"] for row in season_paid}
    return {
        "outstanding": outstanding,
        "overdue": overdue,
        "overdue_count": overdue_count,
        "to_deliver": to_deliver,
        "vipps": by_method.get("vipps", 0),
        "kontant": by_method.get("kontant", 0),
        "season": season,
    }


# ---------------------------------------------------------------- tekst

def fmt_kr(n) -> str:
    try:
        return f"{int(n):,}".replace(",", " ")
    except (TypeError, ValueError):
        return str(n)


def fmt_date(d) -> str:
    if isinstance(d, str):
        d = parse_date(d)
    if not d:
        return ""
    return d.strftime("%d.%m.%Y")


def short_name(name: str) -> str:
    if (name or "").startswith("Slettet kunde"):
        return name
    parts = (name or "").split()
    if len(parts) >= 2:
        return f"{parts[0]} {parts[-1][0]}."
    return name


def fill_template(conn, key, rid, opts=None):
    r = get_reservation(conn, rid)
    money = reservation_money(conn, rid)
    ds = due_summary(conn, rid, opts)
    frist = ds["oldest_due"] or (ds["next"]["due"] if ds["next"] else None)
    values = {
        "fornavn": (r["customer_name"] or "").split()[0] if r["customer_name"] else "",
        "navn": r["customer_name"],
        "produkter": lines_text(conn, rid),
        "total": fmt_kr(money["total"]),
        "gjenstar": fmt_kr(money["remaining"]),
        "forfalt": fmt_kr(ds["overdue"] or money["remaining"]),
        "frist": fmt_date(frist) if frist else "",
        "sesong": r["season_name"],
        "siste_utlevering": fmt_date(r["last_delivery"]) if r["last_delivery"] else "august",
        "levering": "levering" if r["delivery_type"] == "levering" else "henting",
        "avsender": get_setting(conn, "avsender", "") or "",
    }
    text = get_template(conn, key)
    for k, v in values.items():
        text = text.replace("{" + k + "}", str(v))
    return " ".join(text.split())


def open_message(conn, name, season_name):
    text = get_template(conn, "sms_aapen")
    text = text.replace("{fornavn}", (name or "").split()[0] if name else "").replace("{sesong}", season_name)
    text = text.replace("{avsender}", get_setting(conn, "avsender", "") or "")
    return " ".join(text.split())


def sms_link(phone: str, body: str) -> str:
    from urllib.parse import quote
    num = normalize_phone(phone)
    return f"sms:{num}&body={quote(body)}"
