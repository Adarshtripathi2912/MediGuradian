"""MediGuardian database layer (SQLite). Eight tables, all created automatically."""
import os
import sqlite3

DB_PATH = os.environ.get("MG_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "mediguardian.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name     TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS caregivers (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    email      TEXT NOT NULL,
    relation   TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS medicine_master (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name     TEXT NOT NULL UNIQUE,
    generic  TEXT,
    category TEXT,
    typical_dosage TEXT
);
CREATE TABLE IF NOT EXISTS medicines (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    master_id    INTEGER REFERENCES medicine_master(id),
    name         TEXT NOT NULL,
    dosage       TEXT NOT NULL,            -- strength / amount, e.g. '500 mg'
    dose_qty     REAL NOT NULL DEFAULT 1,  -- amount consumed per scheduled dose
    stock        REAL NOT NULL DEFAULT 0,  -- amount remaining
    stock_unit   TEXT NOT NULL DEFAULT 'tablets',
    instructions TEXT,
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reminders (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    medicine_id   INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    reminder_time TEXT NOT NULL,           -- 'HH:MM' 24h
    days          TEXT NOT NULL DEFAULT '0123456',  -- weekdays it repeats, Mon=0 ... Sun=6
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS medication_history (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    reminder_id    INTEGER REFERENCES reminders(id) ON DELETE SET NULL,
    medicine_id    INTEGER,
    medicine_name  TEXT NOT NULL,
    dosage         TEXT NOT NULL,
    scheduled_date TEXT NOT NULL,          -- YYYY-MM-DD
    scheduled_at   TEXT NOT NULL,          -- ISO datetime
    taken_at       TEXT,
    status         TEXT NOT NULL DEFAULT 'Pending',   -- Pending | Taken | Missed
    alert_sent     INTEGER NOT NULL DEFAULT 0,
    UNIQUE (reminder_id, scheduled_date)
);
CREATE TABLE IF NOT EXISTS notifications (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,              -- taken | missed | test
    recipient  TEXT NOT NULL,
    subject    TEXT NOT NULL,
    status     TEXT NOT NULL,              -- sent | failed | not_configured
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS search_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER,
    query      TEXT NOT NULL,
    results    INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hist_user_date ON medication_history(user_id, scheduled_date);
CREATE INDEX IF NOT EXISTS idx_rem_user ON reminders(user_id);
"""

SEED = [
    ("Paracetamol 500mg", "Paracetamol", "Pain / fever", "1 tablet"),
    ("Crocin 650", "Paracetamol", "Pain / fever", "1 tablet"),
    ("Dolo 650", "Paracetamol", "Pain / fever", "1 tablet"),
    ("Metformin 500mg", "Metformin", "Diabetes", "1 tablet"),
    ("Glycomet GP 1", "Glimepiride + Metformin", "Diabetes", "1 tablet"),
    ("Amlodipine 5mg", "Amlodipine", "Blood pressure", "1 tablet"),
    ("Telma 40", "Telmisartan", "Blood pressure", "1 tablet"),
    ("Losartan 50mg", "Losartan", "Blood pressure", "1 tablet"),
    ("Atenolol 50mg", "Atenolol", "Blood pressure / heart", "1 tablet"),
    ("Atorvastatin 10mg", "Atorvastatin", "Cholesterol", "1 tablet"),
    ("Rosuvastatin 10mg", "Rosuvastatin", "Cholesterol", "1 tablet"),
    ("Ecosprin 75", "Aspirin", "Heart", "1 tablet"),
    ("Clopidogrel 75mg", "Clopidogrel", "Heart", "1 tablet"),
    ("Pantoprazole 40mg", "Pantoprazole", "Acidity", "1 tablet"),
    ("Pan D", "Pantoprazole + Domperidone", "Acidity", "1 capsule"),
    ("Omeprazole 20mg", "Omeprazole", "Acidity", "1 capsule"),
    ("Levothyroxine 50mcg", "Levothyroxine", "Thyroid", "1 tablet"),
    ("Thyronorm 50", "Levothyroxine", "Thyroid", "1 tablet"),
    ("Calcium + Vitamin D3", "Calcium carbonate + D3", "Bones / supplement", "1 tablet"),
    ("Shelcal 500", "Calcium + Vitamin D3", "Bones / supplement", "1 tablet"),
    ("Vitamin B12", "Methylcobalamin", "Supplement", "1 tablet"),
    ("Becosules", "B-complex + Vitamin C", "Supplement", "1 capsule"),
    ("Cetirizine 10mg", "Cetirizine", "Allergy", "1 tablet"),
    ("Azithromycin 500mg", "Azithromycin", "Antibiotic", "1 tablet"),
    ("Amoxicillin 500mg", "Amoxicillin", "Antibiotic", "1 capsule"),
    ("Ibuprofen 400mg", "Ibuprofen", "Pain", "1 tablet"),
    ("Diclofenac 50mg", "Diclofenac", "Pain", "1 tablet"),
    ("Salbutamol Inhaler", "Salbutamol", "Asthma", "2 puffs"),
    ("Montelukast 10mg", "Montelukast", "Asthma / allergy", "1 tablet"),
    ("Furosemide 40mg", "Furosemide", "Heart / swelling", "1 tablet"),
    ("Insulin Glargine", "Insulin glargine", "Diabetes", "As directed"),
    ("Donepezil 5mg", "Donepezil", "Memory", "1 tablet"),
    ("Gabapentin 300mg", "Gabapentin", "Nerve pain", "1 capsule"),
    ("Warfarin 5mg", "Warfarin", "Blood thinner", "As directed"),
    ("ORS Sachet", "Oral rehydration salts", "Hydration", "1 sachet"),
]


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")   # wait for locks instead of failing at once
    conn.execute("PRAGMA journal_mode = WAL")     # readers and writers stop blocking each other
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


MIGRATIONS = [  # (table, column, definition) - upgrades databases created by older versions
    ("medicines", "dose_qty", "REAL NOT NULL DEFAULT 1"),
    ("medicines", "stock_unit", "TEXT NOT NULL DEFAULT 'tablets'"),
    ("reminders", "days", "TEXT NOT NULL DEFAULT '0123456'"),
    ("medication_history", "medicine_id", "INTEGER"),
]


def init_db():
    conn = get_db()
    conn.executescript(SCHEMA)
    for table, col, ddl in MIGRATIONS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    if conn.execute("SELECT COUNT(*) FROM medicine_master").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO medicine_master (name, generic, category, typical_dosage) VALUES (?,?,?,?)", SEED
        )
    conn.commit()
    conn.close()
