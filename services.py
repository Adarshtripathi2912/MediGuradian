"""Business logic: time, email, dose status, missed-dose detection, background scheduler."""
import os
import smtplib
import threading
import time as _time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from database import get_db

# Fixed UTC offset (default India, +05:30). Avoids tzdata problems on Termux/Android.
_off = float(os.environ.get("MG_UTC_OFFSET", "5.5"))
TZ = timezone(timedelta(hours=_off))
GRACE_MINUTES = int(os.environ.get("MG_GRACE_MINUTES", "30"))   # wait this long before calling a dose missed
CHECK_EVERY_SECONDS = int(os.environ.get("MG_CHECK_SECONDS", "60"))


def now():
    return datetime.now(TZ)


def scheduled_dt(date_str, hhmm):
    h, m = map(int, hhmm.split(":"))
    d = datetime.strptime(date_str, "%Y-%m-%d")
    return datetime(d.year, d.month, d.day, h, m, tzinfo=TZ)


# ---------------------------------------------------------------- email
import json
import urllib.request
import urllib.error


def smtp_configured():
    # Keep the existing function name for compatibility.
    return bool(os.environ.get("BREVO_API_KEY", "").strip())


def send_email(user_id, kind, to_addr, subject, body, conn=None):
    """Send email through Brevo (free, no domain needed) and record the outcome."""
    status = "not_configured"
    api_key = os.environ.get("BREVO_API_KEY", "").strip()
    sender_email = os.environ.get("MG_SENDER_EMAIL", "").strip()

    if api_key and sender_email:
        try:
            payload = {
                "sender": {"name": "MediGuardian", "email": sender_email},
                "to": [{"email": to_addr}],
                "subject": subject,
                "textContent": body,
            }

            req = urllib.request.Request(
                "https://api.brevo.com/v3/smtp/email",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "api-key": api_key,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": "MediGuardian/1.0",
                },
                method="POST",
            )

            with urllib.request.urlopen(req, timeout=20) as response:
                status = "sent" if 200 <= response.status < 300 else "failed"

        except urllib.error.HTTPError as exc:
            details = exc.read().decode("utf-8", errors="replace")
            print(f"[mail] Brevo HTTP error {exc.code}: {details}")
            status = "failed"

        except Exception as exc:
            print(f"[mail] failed: {exc}")
            status = "failed"

    own = conn is None
    conn = conn or get_db()

    try:
        conn.execute(
            """INSERT INTO notifications
               (user_id, kind, recipient, subject, status, created_at)
               VALUES (?,?,?,?,?,?)""",
            (
                user_id,
                kind,
                to_addr,
                subject,
                status,
                now().isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
    finally:
        if own:
            conn.close()

    return status


def notify_caregivers(conn, user_id, kind, subject, body):
    sent_any = False

    caregivers = conn.execute(
        "SELECT * FROM caregivers WHERE user_id=?", (user_id,)
    ).fetchall()

    for caregiver in caregivers:
        if send_email(
            user_id, kind, caregiver["email"], subject, body, conn
        ) == "sent":
            sent_any = True

    return sent_any


# ---------------------------------------------------------------- doses
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def days_label(days):
    if len(days) == 7:
        return "Every day"
    if days == "01234":
        return "Weekdays"
    if days == "56":
        return "Weekends"
    return ", ".join(DAY_NAMES[int(d)] for d in days)


def fmt_qty(x):
    try:
        x = float(x or 0)
    except (TypeError, ValueError):
        return str(x)                      # re-showing a bad form value, e.g. "abc"
    return str(int(x)) if x == int(x) else f"{x:.2f}".rstrip("0").rstrip(".")


def ensure_today_rows(conn, user_id=None, lookback_days=2):
    """Create a Pending history row for every active reminder whose time has passed.

    Also looks back a couple of days so doses are still caught if the app/server was
    closed when they were due (otherwise they would never show as Missed).
    """
    n = now()
    q = """SELECT r.*, m.name AS med_name, m.dosage, m.id AS mid FROM reminders r
           JOIN medicines m ON m.id = r.medicine_id WHERE r.active = 1"""
    args = []
    if user_id:
        q += " AND r.user_id = ?"
        args.append(user_id)
    reminders = conn.execute(q, args).fetchall()
    for back in range(lookback_days, -1, -1):
        day = n - timedelta(days=back)
        day_str = day.strftime("%Y-%m-%d")
        for r in reminders:
            if str(day.weekday()) not in r["days"]:
                continue
            sched = scheduled_dt(day_str, r["reminder_time"])
            if sched > n:
                continue
            if datetime.fromisoformat(r["created_at"]) > sched:   # created after that dose time
                continue
            conn.execute(
                """INSERT OR IGNORE INTO medication_history
                   (user_id, reminder_id, medicine_id, medicine_name, dosage, scheduled_date, scheduled_at, status)
                   VALUES (?,?,?,?,?,?,?, 'Pending')""",
                (r["user_id"], r["id"], r["mid"], r["med_name"], r["dosage"], day_str,
                 sched.isoformat(timespec="seconds")),
            )
    conn.commit()


def mark_taken(conn, user_id, reminder_id):
    """Record a dose as taken and deduct stock exactly once. Returns (ok, message, level)."""
    r = conn.execute(
        """SELECT r.*, m.name AS med_name, m.dosage, m.stock, m.dose_qty, m.stock_unit, m.id AS mid
           FROM reminders r JOIN medicines m ON m.id = r.medicine_id WHERE r.id=? AND r.user_id=?""",
        (reminder_id, user_id),
    ).fetchone()
    if not r:
        return False, "Reminder not found.", "error"
    n = now()
    today = n.strftime("%Y-%m-%d")
    sched = scheduled_dt(today, r["reminder_time"])
    row = conn.execute(
        "SELECT * FROM medication_history WHERE reminder_id=? AND scheduled_date=?", (reminder_id, today)
    ).fetchone()
    if row and row["status"] == "Taken":
        return True, "Already marked as taken. Stock was not changed again.", "success"
    if row:
        conn.execute("UPDATE medication_history SET status='Taken', taken_at=? WHERE id=?",
                     (n.isoformat(timespec="seconds"), row["id"]))
    else:
        conn.execute(
            """INSERT INTO medication_history (user_id, reminder_id, medicine_id, medicine_name, dosage,
               scheduled_date, scheduled_at, taken_at, status) VALUES (?,?,?,?,?,?,?,?, 'Taken')""",
            (user_id, reminder_id, r["mid"], r["med_name"], r["dosage"], today,
             sched.isoformat(timespec="seconds"), n.isoformat(timespec="seconds")),
        )
    # Stock: deduct once, never below zero.
    msg, level = f"{r['med_name']} marked as taken.", "success"
    stock, qty, unit = float(r["stock"] or 0), float(r["dose_qty"] or 1), r["stock_unit"]
    if stock >= qty:
        conn.execute("UPDATE medicines SET stock = stock - ? WHERE id=?", (qty, r["mid"]))
    else:
        conn.execute("UPDATE medicines SET stock = 0 WHERE id=?", (r["mid"],))
        msg += (f" Warning: only {fmt_qty(stock)} {unit} were recorded but one dose uses {fmt_qty(qty)}. "
                "Stock is now 0 - please update it.")
        level = "warn"
    conn.commit()
    user = conn.execute("SELECT full_name FROM users WHERE id=?", (user_id,)).fetchone()
    notify_caregivers(
        conn, user_id, "taken",
        f"MediGuardian: {user['full_name']} took {r['med_name']}",
        f"{user['full_name']} confirmed taking {r['med_name']} ({r['dosage']}) at {n.strftime('%I:%M %p')}.\n"
        f"It was scheduled for {sched.strftime('%I:%M %p')}.\n\n- MediGuardian",
    )
    return True, msg, level


def _alert_missed(conn, d):
    """Email caregivers about one missed dose. Returns True if at least one email was sent."""
    user = conn.execute("SELECT full_name FROM users WHERE id=?", (d["user_id"],)).fetchone()
    if not user:
        return False
    when = datetime.fromisoformat(d["scheduled_at"]).strftime("%I:%M %p on %d %b")
    return notify_caregivers(
        conn, d["user_id"], "missed",
        f"MediGuardian: {user['full_name']} missed {d['medicine_name']}",
        f"{user['full_name']} has not confirmed taking {d['medicine_name']} ({d['dosage']}) "
        f"scheduled for {when}.\n\nThis does not prove the dose was missed - they may have taken it "
        f"without confirming. A quick call to check in may help.\n\n- MediGuardian",
    )


def check_missed_doses(user_id=None):
    """Mark pending doses Missed after the grace period and alert caregivers.

    Safe to call often (background job AND every dashboard load). Also retries emails for
    doses that are already Missed but whose alert was never delivered (SMTP was down,
    not configured yet, or no caregiver existed at that moment).
    Returns the number of doses newly marked Missed.
    """
    conn = get_db()
    try:
        ensure_today_rows(conn, user_id)
        cutoff = (now() - timedelta(minutes=GRACE_MINUTES)).isoformat(timespec="seconds")
        sql = "SELECT * FROM medication_history WHERE status='Pending' AND scheduled_at <= ?"
        args = [cutoff]
        if user_id:
            sql += " AND user_id = ?"
            args.append(user_id)
        overdue = conn.execute(sql, args).fetchall()
        fresh_ids = set()
        for d in overdue:
            conn.execute("UPDATE medication_history SET status='Missed' WHERE id=? AND status='Pending'", (d["id"],))
            conn.commit()
            fresh_ids.add(d["id"])
            if _alert_missed(conn, d):            # always logged in notifications (sent/failed/not_configured)
                conn.execute("UPDATE medication_history SET alert_sent=1 WHERE id=?", (d["id"],))
                conn.commit()

        # Retry alerts that never got delivered earlier (SMTP was down / not set up yet / caregiver added later)
        if smtp_configured():
            sql = """SELECT * FROM medication_history WHERE status='Missed' AND alert_sent=0
                     AND scheduled_date >= ?"""
            args = [(now() - timedelta(days=2)).strftime("%Y-%m-%d")]
            if user_id:
                sql += " AND user_id = ?"
                args.append(user_id)
            for d in conn.execute(sql, args).fetchall():
                if d["id"] in fresh_ids:
                    continue
                if not conn.execute("SELECT 1 FROM caregivers WHERE user_id=?", (d["user_id"],)).fetchone():
                    continue
                if _alert_missed(conn, d):
                    conn.execute("UPDATE medication_history SET alert_sent=1 WHERE id=?", (d["id"],))
                    conn.commit()
        return len(overdue)
    except Exception as exc:
        print(f"[missed-check] error: {exc}")
        return 0
    finally:
        conn.close()


def today_schedule(conn, user_id):
    """One entry per active reminder that applies today, with a live status."""
    ensure_today_rows(conn, user_id)
    n = now()
    today = n.strftime("%Y-%m-%d")
    rows = conn.execute(
        """SELECT r.id, r.reminder_time, r.days, m.name, m.dosage, m.dose_qty, m.stock_unit,
                  m.instructions, m.stock, h.status, h.taken_at
           FROM reminders r JOIN medicines m ON m.id = r.medicine_id
           LEFT JOIN medication_history h ON h.reminder_id = r.id AND h.scheduled_date = ?
           WHERE r.user_id = ? AND r.active = 1 ORDER BY r.reminder_time""",
        (today, user_id),
    ).fetchall()
    out = []
    for r in rows:
        if str(n.weekday()) not in r["days"]:
            continue
        sched = scheduled_dt(today, r["reminder_time"])
        if r["status"] == "Taken":
            state = "taken"
        elif r["status"] == "Missed":
            state = "missed"
        elif sched <= n:
            state = "due"
        else:
            state = "upcoming"
        out.append({**dict(r), "state": state, "sched": sched})
    return out


_SINGULAR = {"tablets": "tablet", "capsules": "capsule", "sachets": "sachet", "patches": "patch",
             "puffs": "puff", "drops": "drop", "units": "unit"}


def qty_label(q, unit):
    """'1 tablet', '2 tablets', '0.5 tablets', '5 ml'."""
    try:
        one = float(q) == 1
    except (TypeError, ValueError):
        one = False
    return f"{fmt_qty(q)} {_SINGULAR.get(unit, unit) if one else unit}"


def days_text(d):
    """Shared wording for the runout estimate so the card and the warning always agree."""
    if d is None:
        return ""
    if d < 1:
        return "less than a day"
    v = round(d, 1) if d < 10 else round(d)
    v = int(v) if float(v) == int(v) else v
    return f"{v} day{'' if v == 1 else 's'}"


LOW_DAYS = 5      # "low stock" when it will last this many days or fewer
RUNOUT_DAYS = 2   # "running out" warning when it will last about 1-2 days or fewer


def stock_report(conn, user_id):
    """Per-medicine stock status using the real schedule: days left = stock / (dose_qty x doses per day)."""
    meds = conn.execute("SELECT * FROM medicines WHERE user_id=? ORDER BY name", (user_id,)).fetchall()
    out = []
    for m in meds:
        rems = conn.execute("SELECT days FROM reminders WHERE medicine_id=? AND active=1", (m["id"],)).fetchall()
        per_week = sum(len(r["days"]) for r in rems)             # doses per week
        daily_use = float(m["dose_qty"]) * per_week / 7.0
        stock = float(m["stock"] or 0)
        days_left = (stock / daily_use) if daily_use > 0 else None
        if stock <= 0:
            level = "out"
        elif stock < float(m["dose_qty"]):
            level = "insufficient"
        elif days_left is not None and days_left <= RUNOUT_DAYS:
            level = "runout"
        elif days_left is not None and days_left <= LOW_DAYS:
            level = "low"
        elif days_left is None and stock <= 5:
            level = "low"                      # no schedule yet, fall back to a simple count
        else:
            level = "ok"
        out.append({**dict(m), "per_day": per_week / 7.0, "daily_use": daily_use,
                    "days_left": days_left, "level": level, "n_rem": len(rems)})
    return out


def stock_message(s):
    if s["level"] == "out":
        return f"{s['name']} is out of stock. Refill it now."
    if s["level"] == "insufficient":
        return (f"{s['name']}: only {qty_label(s['stock'], s['stock_unit'])} left, "
                f"not enough for one dose ({qty_label(s['dose_qty'], s['stock_unit'])}).")
    if s["level"] in ("runout", "low") and s["days_left"] is not None:
        return (f"{s['name']} will last {'less than a day' if s['days_left'] < 1 else 'about ' + days_text(s['days_left'])} "
                f"({qty_label(s['stock'], s['stock_unit'])} left).")
    return f"{s['name']} is running low: {qty_label(s['stock'], s['stock_unit'])} left."


def dashboard_counts(doses, n_medicines):
    c = {"medicines": n_medicines, "scheduled": len(doses), "taken": 0, "missed": 0, "pending": 0}
    for d in doses:
        if d["state"] == "taken":
            c["taken"] += 1
        elif d["state"] == "missed":
            c["missed"] += 1
        else:
            c["pending"] += 1
    return c


def adherence(conn, user_id, days=7):
    since = (now() - timedelta(days=days)).strftime("%Y-%m-%d")
    row = conn.execute(
        """SELECT SUM(status='Taken') t, SUM(status='Missed') m FROM medication_history
           WHERE user_id=? AND scheduled_date>=? AND status IN ('Taken','Missed')""",
        (user_id, since),
    ).fetchone()
    t, m = (row["t"] or 0), (row["m"] or 0)
    return {"taken": t, "missed": m, "pct": round(100 * t / (t + m)) if (t + m) else None}


# ---------------------------------------------------------------- scheduler
_started = False


def start_scheduler():
    """Run check_missed_doses every minute. Uses APScheduler if installed, else a plain thread."""
    global _started
    if _started:
        return
    _started = True
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        sched = BackgroundScheduler(timezone=TZ)
        sched.add_job(check_missed_doses, "interval", seconds=CHECK_EVERY_SECONDS,
                      id="missed_dose_checker", max_instances=1, coalesce=True)
        sched.start()
        print("[scheduler] APScheduler started")
    except Exception as exc:
        print(f"[scheduler] APScheduler unavailable ({exc}); using thread fallback")

        def loop():
            while True:
                _time.sleep(CHECK_EVERY_SECONDS)
                try:
                    check_missed_doses()
                except Exception as e:
                    print(f"[scheduler] error: {e}")
        threading.Thread(target=loop, daemon=True).start()
