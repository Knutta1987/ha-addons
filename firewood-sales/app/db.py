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
    "info_henting": (
        "Hei {fornavn}! Veden ({produkter}) hentes etter avtale, senest {siste_utlevering}. {avsender}"
    ),
    "info_levering": (
        "Hei {fornavn}! Veden ({produkter}) leveres etter avtale, senest {siste_utlevering}. {avsender}"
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
    "info_henting": "Info om henting",
    "info_levering": "Info om levering",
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
  sort INTEGER NOT NULL DEFAULT 0,
  returnable INTEGER NOT NULL DEFAULT 0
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
  via_sms INTEGER NOT NULL DEFAULT 0,
  via_telefon INTEGER NOT NULL DEFAULT 0,
  via_epost INTEGER NOT NULL DEFAULT 0,
  notes TEXT DEFAULT '',
  no_messages INTEGER NOT NULL DEFAULT 0,
  season_consent INTEGER NOT NULL DEFAULT 0,
  season_consent_date TEXT DEFAULT '',
  season_consent_how TEXT DEFAULT '',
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
  notes TEXT DEFAULT '',
  bags_returned INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS reservation_lines (
  id INTEGER PRIMARY KEY,
  reservation_id INTEGER NOT NULL REFERENCES reservations(id) ON DELETE CASCADE,
  product_id INTEGER NOT NULL REFERENCES products(id),
  qty INTEGER NOT NULL,
  unit_price INTEGER NOT NULL,
  stock_season_id INTEGER,
  external INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY,
  reservation_id INTEGER NOT NULL REFERENCES reservations(id) ON DELETE CASCADE,
  paid_date TEXT NOT NULL,
  amount INTEGER NOT NULL,
  method TEXT NOT NULL,
  note TEXT DEFAULT '',
  external_amount INTEGER NOT NULL DEFAULT 0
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

CREATE TABLE IF NOT EXISTS message_log (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  reservation_id INTEGER REFERENCES reservations(id) ON DELETE CASCADE,
  season_id INTEGER,
  kind TEXT NOT NULL,
  via TEXT NOT NULL DEFAULT 'sms',
  ts TEXT NOT NULL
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
        # 0.4.0: lager per sesong / eksternt lager per linje, notsekker, herav eksternt i innbetalinger
        for table, col, ddl in (("products", "returnable", "INTEGER NOT NULL DEFAULT 0"),
                                ("reservations", "bags_returned", "INTEGER NOT NULL DEFAULT 0"),
                                ("reservation_lines", "stock_season_id", "INTEGER"),
                                ("reservation_lines", "external", "INTEGER NOT NULL DEFAULT 0"),
                                ("payments", "external_amount", "INTEGER NOT NULL DEFAULT 0")):
            if col not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        # 0.6.0: ja til beskjed om ny sesong (samtykke) med dato og måte
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(customers)")}
        # 0.6.0: også SMS, telefon og e-post som måte kunden tok kontakt på
        for col, ddl in (("season_consent", "INTEGER NOT NULL DEFAULT 0"), ("season_consent_date", "TEXT DEFAULT ''"),
                         ("season_consent_how", "TEXT DEFAULT ''"), ("via_sms", "INTEGER NOT NULL DEFAULT 0"),
                         ("via_telefon", "INTEGER NOT NULL DEFAULT 0"), ("via_epost", "INTEGER NOT NULL DEFAULT 0")):
            if col not in cols:
                conn.execute(f"ALTER TABLE customers ADD COLUMN {col} {ddl}")
        conn.execute("""UPDATE reservation_lines SET stock_season_id =
                          (SELECT season_id FROM reservations r WHERE r.id = reservation_lines.reservation_id)
                        WHERE stock_season_id IS NULL AND external = 0""")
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


# Hvordan kunden tok kontakt: (kolonne, navn, css-klasse)
CHANNELS = (("via_sms", "SMS", "sms"), ("via_telefon", "Telefon", "telefon"), ("via_epost", "E-post", "epost"),
            ("via_messenger", "Messenger", "messenger"), ("via_finn", "Finn", "finn"))


def contact_channels(c) -> list:
    keys = c.keys() if hasattr(c, "keys") else c
    return [label for col, label, _ in CHANNELS if col in keys and c[col]]


def channel_class(label: str) -> str:
    return next((cls for _, lab, cls in CHANNELS if lab == label), "")


def social_channels(c) -> list:
    """Kanaler der teksten må limes inn for hånd (ikke SMS eller e-post fra appen)."""
    return [label for label in contact_channels(c) if label in ("Messenger", "Finn")]


def clean_via(via) -> dict:
    via = via or {}
    return {col: int(bool(via.get(col))) for col, _, _ in CHANNELS}


def add_channels(conn, customer_id, via):
    """Legg til kanaler på kunden (fjerner ingen)."""
    for col, label, _ in CHANNELS:
        if (via or {}).get(col):
            conn.execute(f"UPDATE customers SET {col}=1 WHERE id=?", (customer_id,))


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
                      postcode="0000", city="Testby", via={"via_finn": True})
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
                         WHERE l.external = 0 AND l.stock_season_id = ? AND l.product_id = p.id AND r.status != 'avbestilt'), 0) AS reserved,
               COALESCE((SELECT SUM(l.qty) FROM reservation_lines l
                         JOIN reservations r ON r.id = l.reservation_id
                         WHERE l.external = 0 AND l.stock_season_id = ? AND l.product_id = p.id AND r.status = 'levert'), 0) AS delivered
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


CONSENT_HOW = ("muntlig", "SMS", "e-post", "Messenger", "Finn", "annet")


def clean_consent(consent, how="", when="", no_messages=False):
    """Ja til beskjed om ny sesong. Uten ja (eller med «ønsker ikke meldinger») lagres ingenting."""
    if not consent or no_messages:
        return 0, "", ""
    how = how if how in CONSENT_HOW else "muntlig"
    d = parse_date(when)
    return 1, (d or today()).isoformat(), how


def cap_first(text: str) -> str:
    """«muntlig» → «Muntlig», «e-post» → «E-post». SMS beholdes som det er."""
    return (text[:1].upper() + text[1:]) if text else ""


def consent_text(c) -> str:
    """F.eks. «muntlig 18.12.2026». Tom tekst når kunden ikke har sagt ja."""
    if not c["season_consent"]:
        return ""
    return " ".join(x for x in (cap_first(c["season_consent_how"] or ""), fmt_date(c["season_consent_date"])) if x)


def add_customer(conn, name, phone="", email="", address="", notes="", demo=False, no_messages=False,
                 postcode="", city="", via=None, consent=False, consent_how="", consent_date=""):
    sc, sc_date, sc_how = clean_consent(consent, consent_how, consent_date, no_messages)
    v = clean_via(via)
    cur = conn.execute(
        """INSERT INTO customers(name, phone, email, address, postcode, city, via_sms, via_telefon, via_epost,
                                 via_messenger, via_finn, notes, is_demo, no_messages,
                                 season_consent, season_consent_date, season_consent_how, created)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (name.strip(), phone.strip(), email.strip(), address.strip(), clean_postcode(postcode), city.strip(),
         v["via_sms"], v["via_telefon"], v["via_epost"], v["via_messenger"], v["via_finn"],
         notes.strip(), int(demo), int(no_messages), sc, sc_date, sc_how, now_str()),
    )
    if sc:
        add_log(conn, f"Ja til beskjed om ny sesong ({sc_how}, {fmt_date(sc_date)})", customer_id=cur.lastrowid)
    return cur.lastrowid


def update_customer(conn, cid, name, phone="", email="", address="", postcode="", city="", notes="",
                    no_messages=False, via=None, consent=False, consent_how="", consent_date=""):
    old = conn.execute("SELECT season_consent, season_consent_date, season_consent_how FROM customers WHERE id=?", (cid,)).fetchone()
    sc, sc_date, sc_how = clean_consent(consent, consent_how, consent_date, no_messages)
    v = clean_via(via)
    conn.execute(
        """UPDATE customers SET name=?, phone=?, email=?, address=?, postcode=?, city=?, notes=?, no_messages=?,
                                via_sms=?, via_telefon=?, via_epost=?, via_messenger=?, via_finn=?,
                                season_consent=?, season_consent_date=?, season_consent_how=?
           WHERE id=?""",
        (name.strip(), phone.strip(), email.strip(), address.strip(), clean_postcode(postcode), city.strip(),
         notes.strip(), int(bool(no_messages)), v["via_sms"], v["via_telefon"], v["via_epost"], v["via_messenger"],
         v["via_finn"], sc, sc_date, sc_how, cid),
    )
    if old is not None:
        if sc and (not old["season_consent"] or old["season_consent_date"] != sc_date or old["season_consent_how"] != sc_how):
            add_log(conn, f"Ja til beskjed om ny sesong ({cap_first(sc_how)}, {fmt_date(sc_date)})", customer_id=cid)
        elif not sc and old["season_consent"]:
            add_log(conn, "Ja til beskjed om ny sesong fjernet", customer_id=cid)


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
               via_sms=0, via_telefon=0, via_epost=0,
               season_consent=0, season_consent_date='', season_consent_how='', anonymized=1, no_messages=1
           WHERE id=?""",
        (f"Slettet kunde #{customer_id}", customer_id),
    )
    conn.execute("UPDATE reservations SET notes='' WHERE customer_id=?", (customer_id,))
    conn.execute("UPDATE payments SET note='' WHERE reservation_id IN (SELECT id FROM reservations WHERE customer_id=?)", (customer_id,))
    conn.execute("DELETE FROM log WHERE customer_id=? OR reservation_id IN (SELECT id FROM reservations WHERE customer_id=?)", (customer_id, customer_id))
    conn.execute("DELETE FROM message_log WHERE customer_id=?", (customer_id,))
    add_log(conn, "Kunden ble anonymisert", customer_id=customer_id)


def export_customer(conn, customer_id) -> dict:
    c = dict(conn.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone())
    c["sendte_meldinger"] = [{"melding": m["label"], "tidspunkt": m["ts"], "måte": m["via_label"]}
                             for m in messages_for(conn, customer_id=customer_id)]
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
    """lines: (product_id, antall, pris) eller (product_id, antall, pris, kilde).
    kilde er en sesong-id (eget lager for den sesongen) eller «ekstern». Standard er reservasjonens sesong."""
    cur = conn.execute(
        "INSERT INTO reservations(customer_id, season_id, delivery_type, delivery_price, created, notes) VALUES (?,?,?,?,?,?)",
        (customer_id, season_id, delivery_type, int(delivery_price or 0), now_str(), notes.strip()),
    )
    rid = cur.lastrowid
    insert_lines(conn, rid, season_id, lines)
    add_log(conn, "Reservasjon opprettet: " + lines_text(conn, rid, with_source=True), rid, customer_id)
    return rid


def insert_lines(conn, rid, season_id, lines):
    for line in lines:
        product_id, qty, price = line[:3]
        source = line[3] if len(line) > 3 else season_id
        if qty > 0:
            external = source == EXTERNAL
            conn.execute(
                """INSERT INTO reservation_lines(reservation_id, product_id, qty, unit_price, stock_season_id, external)
                   VALUES (?,?,?,?,?,?)""",
                (rid, product_id, qty, price, None if external else int(source or season_id), int(external)),
            )


EXTERNAL = "ekstern"


def external_name(conn) -> str:
    return (get_setting(conn, "external_name", "") or "").strip() or "Eksternt lager"


def parse_source(value, default_season_id):
    """Verdien fra «Fra lager»-valget: «ekstern» eller en sesong-id."""
    if value == EXTERNAL:
        return EXTERNAL
    try:
        return int(value)
    except (TypeError, ValueError):
        return default_season_id


def source_options(conn, current_season_id, keep_ids=()):
    """Valg i «Fra lager»: aktiv sesong, sesonger med beholdning, sesonger som allerede er brukt, og eksternt lager."""
    out = []
    for s in conn.execute("SELECT * FROM seasons ORDER BY name DESC").fetchall():
        free = {x["id"]: x["free"] for x in stock_overview(conn, s["id"])}
        has_stock = conn.execute("SELECT COALESCE(SUM(produced),0) FROM stock WHERE season_id=?", (s["id"],)).fetchone()[0] > 0
        if s["id"] == current_season_id or has_stock or s["id"] in keep_ids:
            out.append({"value": str(s["id"]), "label": f"Eget lager {s['name']}", "free": free})
    out.append({"value": EXTERNAL, "label": external_name(conn), "free": None})
    return out


def lines_for(conn, rid):
    return conn.execute(
        """SELECT l.*, p.name AS product_name, p.returnable, s.name AS stock_season_name
           FROM reservation_lines l JOIN products p ON p.id = l.product_id
           LEFT JOIN seasons s ON s.id = l.stock_season_id
           WHERE l.reservation_id=? ORDER BY p.sort""",
        (rid,),
    ).fetchall()


def line_source_label(conn, line, reservation_season_id=None) -> str:
    """Kort merke for hvor linjen tas fra. Tom tekst når den tas fra reservasjonens egen sesong."""
    if line["external"]:
        return external_name(conn)
    if reservation_season_id is not None and line["stock_season_id"] == reservation_season_id:
        return ""
    return f"Lager {line['stock_season_name']}" if line["stock_season_name"] else ""


def lines_text(conn, rid, with_source=False):
    """Produktliste. Uten lagerkilde som standard, fordi teksten også brukes i SMS til kunden."""
    parts = []
    season_id = None
    if with_source:
        row = conn.execute("SELECT season_id FROM reservations WHERE id=?", (rid,)).fetchone()
        season_id = row["season_id"] if row else None
    for l in lines_for(conn, rid):
        t = f"{l['qty']} × {l['product_name']}"
        if with_source:
            src = line_source_label(conn, l, season_id)
            if src:
                t += f" ({src})"
        parts.append(t)
    return ", ".join(parts) or "ingen produkter"


def external_money(conn, rid):
    """Hvor mye av bestillingen som gjelder eksternt lager, og hvor mye av det som er betalt."""
    total = conn.execute("SELECT COALESCE(SUM(qty*unit_price),0) FROM reservation_lines WHERE reservation_id=? AND external=1",
                         (rid,)).fetchone()[0]
    paid = conn.execute("SELECT COALESCE(SUM(external_amount),0) FROM payments WHERE reservation_id=?", (rid,)).fetchone()[0]
    return {"total": total, "paid": paid, "remaining": total - paid}


def suggest_external_share(conn, rid, amount, method):
    """Foreslått del av en innbetaling som gjelder eksternt lager: fordeles etter hva som gjenstår."""
    ext = external_money(conn, rid)
    if ext["total"] == 0:
        return 0
    amount = signed_amount(amount, method)
    m = reservation_money(conn, rid)
    if amount < 0:  # tilbakebetaling: fordel etter det som er innbetalt
        if m["paid"] <= 0:
            return 0
        return -min(ext["paid"], round(-amount * ext["paid"] / m["paid"]))
    rest = max(m["remaining"], 0)
    ext_rest = max(ext["remaining"], 0)
    if rest <= 0 or ext_rest <= 0:
        return 0
    return min(ext_rest, round(amount * ext_rest / rest))


def bags_out(conn, rid):
    """Notsekker (returnerbare sekker) på en levert reservasjon: utlevert, returnert og ute."""
    r = conn.execute("SELECT status, bags_returned FROM reservations WHERE id=?", (rid,)).fetchone()
    total = conn.execute(
        """SELECT COALESCE(SUM(l.qty),0) FROM reservation_lines l JOIN products p ON p.id=l.product_id
           WHERE l.reservation_id=? AND p.returnable=1""", (rid,)).fetchone()[0]
    returned = min(r["bags_returned"] or 0, total)
    out = total - returned if r["status"] == "levert" else 0
    return {"total": total, "returned": returned, "out": out}


def bags_out_list(conn, customer_id=None):
    """Leverte reservasjoner med notsekker som ikke er returnert."""
    sql = """SELECT r.id, r.customer_id, c.name AS customer_name, s.name AS season_name, r.delivered_date
             FROM reservations r JOIN customers c ON c.id=r.customer_id JOIN seasons s ON s.id=r.season_id
             WHERE r.status='levert'"""
    args = []
    if customer_id:
        sql += " AND r.customer_id=?"
        args.append(customer_id)
    out = []
    for r in conn.execute(sql + " ORDER BY r.delivered_date", args).fetchall():
        b = bags_out(conn, r["id"])
        if b["out"] > 0:
            d = dict(r)
            d.update(b)
            out.append(d)
    return out


def get_reservation(conn, rid):
    return conn.execute(
        """SELECT r.*, c.name AS customer_name, c.phone, c.email, c.address, c.postcode, c.city, c.via_messenger, c.via_finn,
                  c.via_sms, c.via_telefon, c.via_epost,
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


def add_payment(conn, rid, paid_date, amount, method, note="", external_amount=None):
    """external_amount: hvor mye som gjelder eksternt lager. None = foreslås automatisk."""
    if external_amount is None:
        external_amount = suggest_external_share(conn, rid, amount, method)
    amount = signed_amount(amount, method)
    external_amount = clamp_external(amount, external_amount)
    r = conn.execute("SELECT customer_id FROM reservations WHERE id=?", (rid,)).fetchone()
    conn.execute(
        "INSERT INTO payments(reservation_id, paid_date, amount, method, note, external_amount) VALUES (?,?,?,?,?,?)",
        (rid, paid_date, int(amount), method, note.strip(), external_amount),
    )
    label = "Tilbakebetaling" if amount < 0 else "Innbetaling"
    extra = f", herav {fmt_kr(abs(external_amount))} kr {external_name(conn)}" if external_amount else ""
    add_log(conn, f"{label} {fmt_kr(abs(int(amount)))} kr ({METHOD_NAMES.get(method, method)}{extra})", rid, r["customer_id"])


def clamp_external(amount, external_amount):
    """Delen for eksternt lager har samme fortegn som beløpet og kan ikke være større enn det."""
    ext = abs(int(external_amount or 0))
    ext = min(ext, abs(int(amount)))
    return -ext if amount < 0 else ext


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
    elif status == "utestaende":
        sql += " AND r.status = 'levert'"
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
        if status in ("ubetalt", "utestaende") and d["money"]["remaining"] <= 0:
            continue
        out.append(d)
    return out


def totals(conn, opts=None):
    """Tall til oversikt og HA-sensorer."""
    opts = opts or load_options()
    season = current_season(conn)
    outstanding = overdue = overdue_count = 0
    undelivered_kr = 0
    for r in conn.execute("SELECT id, status, season_id FROM reservations WHERE status != 'avbestilt'"):
        m = reservation_money(conn, r["id"])
        if r["status"] == "reservert" and r["season_id"] == season["id"]:
            undelivered_kr += max(m["remaining"], 0)
        if m["remaining"] > 0:
            if r["status"] == "levert":
                outstanding += m["remaining"]
            ds = due_summary(conn, r["id"], opts)
            if ds["overdue"] > 0:
                overdue += ds["overdue"]
                overdue_count += 1
    to_deliver = conn.execute(
        "SELECT COUNT(*) FROM reservations WHERE status='reservert' AND season_id=?", (season["id"],)
    ).fetchone()[0]
    season_paid = conn.execute(
        """SELECT p.method, COALESCE(SUM(p.amount - p.external_amount),0) AS own, COALESCE(SUM(p.external_amount),0) AS ext
           FROM payments p JOIN reservations r ON r.id=p.reservation_id
           WHERE r.season_id=? GROUP BY p.method""",
        (season["id"],),
    ).fetchall()
    by_method = {row["method"]: row["own"] for row in season_paid}
    ext_by_method = {row["method"]: row["ext"] for row in season_paid}
    ext_sold = conn.execute(
        """SELECT COALESCE(SUM(l.qty),0) AS qty, COALESCE(SUM(l.qty*l.unit_price),0) AS kr FROM reservation_lines l
           JOIN reservations r ON r.id=l.reservation_id WHERE r.season_id=? AND l.external=1 AND r.status!='avbestilt'""",
        (season["id"],),
    ).fetchone()
    bags = sum(b["out"] for b in bags_out_list(conn))
    return {
        "outstanding": outstanding,
        "overdue": overdue,
        "overdue_count": overdue_count,
        "to_deliver": to_deliver,
        "undelivered_kr": undelivered_kr,
        "vipps": by_method.get("vipps", 0),
        "kontant": by_method.get("kontant", 0),
        "ext_vipps": ext_by_method.get("vipps", 0),
        "ext_kontant": ext_by_method.get("kontant", 0),
        "ext_refund": ext_by_method.get("tilbakebetalt", 0),
        "ext_qty": ext_sold["qty"],
        "ext_kr": ext_sold["kr"],
        "external_name": external_name(conn),
        "bags_out": bags,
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
    if key not in ("info_henting", "info_levering"):
        info_key = "info_levering" if r["delivery_type"] == "levering" else "info_henting"
        values["leveringsinfo"] = fill_template(conn, info_key, rid, opts)
    text = get_template(conn, key)
    for k, v in values.items():
        text = text.replace("{" + k + "}", str(v))
    return tidy_text(text)


# ---------------------------------------------------------------- sendte meldinger

MESSAGE_VIA = {"sms": "SMS", "epost": "e-post", "kopiert": "kopiert"}

MAIL_SUBJECTS = {
    "sms_bekreftelse": "Bekreftelse på reservasjon av ved",
    "sms_klar": "Veden din er klar",
    "sms_paaminnelse": "Påminnelse om betaling for ved",
    "info_henting": "Henting av ved",
    "info_levering": "Levering av ved",
    "sms_aapen": "Reservasjon av ved for sesongen {sesong}",
}


def log_message(conn, customer_id, kind, via="sms", reservation_id=None, season_id=None):
    """Merk at en melding er sendt (knappen er trykket). Samme melding samme dag lagres bare én gang."""
    if kind not in TEMPLATE_LABELS:
        raise ValueError("ukjent melding")
    via = via if via in MESSAGE_VIA else "sms"
    day = today().isoformat()
    row = conn.execute(
        """SELECT id FROM message_log WHERE customer_id=? AND kind=? AND reservation_id IS ? AND season_id IS ?
           AND substr(ts,1,10)=?""", (customer_id, kind, reservation_id, season_id, day)).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO message_log(customer_id, reservation_id, season_id, kind, via, ts) VALUES (?,?,?,?,?,?)",
        (customer_id, reservation_id, season_id, kind, via, now_str()))
    add_log(conn, f"Melding sendt: «{TEMPLATE_LABELS[kind]}» ({MESSAGE_VIA[via]})", reservation_id, customer_id)
    return cur.lastrowid


def unlog_message(conn, mid):
    row = conn.execute("SELECT * FROM message_log WHERE id=?", (mid,)).fetchone()
    if not row:
        return None
    conn.execute("DELETE FROM message_log WHERE id=?", (mid,))
    add_log(conn, f"Merket som ikke sendt: «{TEMPLATE_LABELS.get(row['kind'], row['kind'])}»", row["reservation_id"], row["customer_id"])
    return row


def messages_for(conn, customer_id=None, reservation_id=None):
    sql = """SELECT m.*, s.name AS season_name FROM message_log m LEFT JOIN seasons s ON s.id = m.season_id WHERE 1=1"""
    args = []
    if customer_id is not None:
        sql += " AND m.customer_id=?"
        args.append(customer_id)
    if reservation_id is not None:
        sql += " AND m.reservation_id=?"
        args.append(reservation_id)
    rows = conn.execute(sql + " ORDER BY m.ts DESC", args).fetchall()
    return [dict(r, label=TEMPLATE_LABELS.get(r["kind"], r["kind"]), via_label=MESSAGE_VIA.get(r["via"], r["via"]))
            for r in rows]


def last_sent(conn, customer_id, kind, reservation_id=None, season_id=None):
    """Siste gang denne meldingen ble merket som sendt (for reservasjonen, eller for sesongen ved «reservasjon åpen»)."""
    sql = "SELECT * FROM message_log WHERE customer_id=? AND kind=?"
    args = [customer_id, kind]
    if reservation_id is not None:
        sql += " AND reservation_id=?"
        args.append(reservation_id)
    if season_id is not None:
        sql += " AND season_id=?"
        args.append(season_id)
    row = conn.execute(sql + " ORDER BY ts DESC LIMIT 1", args).fetchone()
    return dict(row) if row else None


def tidy_text(text: str) -> str:
    """Rydder en maltekst uten å fjerne linjeskift: doble mellomrom fjernes, maks én tom linje på rad."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    out = []
    for line in lines:
        if line == "" and (not out or out[-1] == ""):
            continue
        out.append(line)
    return "\n".join(out).strip()


def open_message(conn, name, season_name):
    text = get_template(conn, "sms_aapen")
    text = text.replace("{fornavn}", (name or "").split()[0] if name else "").replace("{sesong}", season_name)
    text = text.replace("{avsender}", get_setting(conn, "avsender", "") or "")
    return tidy_text(text)


def sms_link(phone: str, body: str) -> str:
    from urllib.parse import quote
    num = normalize_phone(phone)
    return f"sms:{num}&body={quote(body)}"


def mail_link(email: str, kind: str, body: str, season_name: str = "") -> str:
    """mailto-lenke med emne og ferdig tekst. Tom når kunden ikke har e-postadresse."""
    from urllib.parse import quote
    email = (email or "").strip()
    if not email or "@" not in email:
        return ""
    subject = MAIL_SUBJECTS.get(kind, "Ved").replace("{sesong}", season_name or "")
    body = (body or "").replace("\r\n", "\n").replace("\n", "\r\n")
    return f"mailto:{quote(email, safe='@.+-_')}?subject={quote(subject)}&body={quote(body)}"


def can_message(c) -> bool:
    """Kunden kan få en melding: har telefon, e-post eller har tatt kontakt via Messenger/Finn."""
    return bool(c["phone"] or c["email"] or c["via_messenger"] or c["via_finn"])
