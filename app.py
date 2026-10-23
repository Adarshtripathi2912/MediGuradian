"""MediGuardian - Smart Medicine Reminder & Health Management for Elderly People."""
import os
import re
import secrets
from functools import wraps


def _load_env(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")):
    """Tiny .env reader (no extra package needed). Real environment variables win."""
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()

from flask import (Flask, abort, flash, jsonify, redirect, render_template, request,
                   send_from_directory, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import fda
import services as svc
from database import get_db, init_db

app = Flask(__name__)
app.secret_key = os.environ.get("MG_SECRET") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---------------------------------------------------------------- helpers
def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if "uid" not in session:
            return redirect(url_for("login"))
        return fn(*a, **kw)
    return wrapper


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


@app.before_request
def check_csrf():
    if request.method == "POST":
        sent, real = request.form.get("csrf", ""), session.get("csrf", "")
        if not real or not secrets.compare_digest(sent, real):
            abort(400, "Your session expired. Please go back and try again.")


@app.template_filter("t12")
def t12(hhmm):
    h, m = map(int, hhmm.split(":"))
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


@app.template_filter("dt12")
def dt12(iso):
    from datetime import datetime
    return datetime.fromisoformat(iso).strftime("%I:%M %p").lstrip("0") if iso else ""


@app.template_filter("dlabel")
def dlabel(d):
    from datetime import datetime
    return datetime.strptime(d, "%Y-%m-%d").strftime("%a %d %b")


@app.context_processor
def inject():
    return {"csrf": csrf_token, "user_name": session.get("name"), "endpoint": request.endpoint,
            "fmt": svc.fmt_qty, "qty": svc.qty_label, "days_text": svc.days_text, "days_label": svc.days_label, "day_names": svc.DAY_NAMES}


# ---------------------------------------------------------------- auth
@app.route("/")
def home():
    return redirect(url_for("today") if "uid" in session else url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        pw = request.form.get("password", "")
        if len(name) < 2:
            flash("Please enter your full name.", "error")
        elif not EMAIL_RE.match(email):
            flash("That email address doesn't look right. Check it and try again.", "error")
        elif len(pw) < 6:
            flash("Choose a password with at least 6 characters.", "error")
        else:
            conn = get_db()
            if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                flash("An account with this email already exists. Try signing in.", "error")
            else:
                cur = conn.execute(
                    "INSERT INTO users (full_name,email,password_hash,created_at) VALUES (?,?,?,?)",
                    (name, email, generate_password_hash(pw), svc.now().isoformat(timespec="seconds")))
                conn.commit()
                session.clear()
                session.update(uid=cur.lastrowid, name=name)
                conn.close()
                flash(f"Welcome, {name.split()[0]}. Start by adding your first medicine.", "success")
                return redirect(url_for("medicine_add"))
            conn.close()
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        conn = get_db()
        u = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        conn.close()
        if u and check_password_hash(u["password_hash"], request.form.get("password", "")):
            session.clear()
            session.update(uid=u["id"], name=u["full_name"])
            return redirect(url_for("today"))
        flash("Email or password is incorrect.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------- dashboard
UNITS = ["tablets", "capsules", "ml", "puffs", "drops", "sachets", "units", "patches"]


@app.route("/today")
@app.route("/dashboard")
@login_required
def today():
    svc.check_missed_doses(session["uid"])          # mark overdue doses Missed + email caregivers
    conn = get_db()
    doses = svc.today_schedule(conn, session["uid"])
    stock = svc.stock_report(conn, session["uid"])
    warnings = [{"level": s["level"], "text": svc.stock_message(s), "id": s["id"]}
                for s in stock if s["level"] != "ok"]
    has_care = conn.execute("SELECT COUNT(*) FROM caregivers WHERE user_id=?", (session["uid"],)).fetchone()[0]
    adh = svc.adherence(conn, session["uid"])
    conn.close()
    counts = svc.dashboard_counts(doses, len(stock))
    focus = next((d for d in doses if d["state"] == "due"), None) or \
            next((d for d in doses if d["state"] == "upcoming"), None)
    n = svc.now()
    greet = "Good morning" if n.hour < 12 else "Good afternoon" if n.hour < 17 else "Good evening"
    return render_template("today.html", doses=doses, focus=focus, counts=counts, warnings=warnings,
                           has_care=has_care, adh=adh, greet=greet, date_label=n.strftime("%A, %d %B"))


@app.route("/dose/<int:reminder_id>/taken", methods=["POST"])
@login_required
def dose_taken(reminder_id):
    conn = get_db()
    ok, msg, level = svc.mark_taken(conn, session["uid"], reminder_id)
    conn.close()
    flash(msg, level)
    return redirect(request.referrer or url_for("today"))


# ---------------------------------------------------------------- medicines
def _parse_medicine_form(form):
    """Validate the medicine form. Returns (values, error)."""
    name = form.get("name", "").strip()
    dosage = form.get("dosage", "").strip()
    unit = form.get("stock_unit", "tablets").strip().lower()[:20] or "tablets"
    try:
        dose_qty = float(form.get("dose_qty") or 1)
        stock = float(form.get("stock") or 0)
    except ValueError:
        return None, "Quantities must be numbers, for example 1 or 0.5."
    if not name or not dosage:
        return None, "Please enter the medicine name and its strength or dosage."
    if dose_qty <= 0:
        return None, "Amount per dose must be more than zero."
    if stock < 0:
        return None, "Stock can't be negative. Enter 0 if you have none left."
    if dose_qty > 1000 or stock > 100000:
        return None, "That number looks too large. Please check it."
    return {"name": name[:80], "dosage": dosage[:80], "dose_qty": dose_qty, "stock": stock, "stock_unit": unit,
            "instructions": form.get("instructions", "").strip()[:200]}, None


@app.route("/medicines")
@login_required
def medicines():
    conn = get_db()
    meds = svc.stock_report(conn, session["uid"])
    conn.close()
    return render_template("medicines.html", meds=meds, msg=svc.stock_message)


@app.route("/medicines/add", methods=["GET", "POST"])
@login_required
def medicine_add():
    if request.method == "POST":
        v, err = _parse_medicine_form(request.form)
        if err:
            flash(err, "error")
            return render_template("medicine_form.html", m=request.form, units=UNITS, mode="add")
        conn = get_db()
        master = conn.execute("SELECT id FROM medicine_master WHERE lower(name)=lower(?)", (v["name"],)).fetchone()
        cur = conn.execute(
            """INSERT INTO medicines (user_id,master_id,name,dosage,dose_qty,stock,stock_unit,instructions,created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (session["uid"], master["id"] if master else None, v["name"], v["dosage"], v["dose_qty"], v["stock"],
             v["stock_unit"], v["instructions"], svc.now().isoformat(timespec="seconds")))
        conn.commit()
        conn.close()
        flash(f"{v['name']} added. Now choose when to take it.", "success")
        return redirect(url_for("reminder_add", medicine=cur.lastrowid))
    prefill = {"name": request.args.get("name", ""), "stock": 30, "dose_qty": 1, "stock_unit": "tablets"}
    return render_template("medicine_form.html", m=prefill, units=UNITS, mode="add")


@app.route("/medicines/<int:mid>/edit", methods=["GET", "POST"])
@login_required
def medicine_edit(mid):
    conn = get_db()
    m = conn.execute("SELECT * FROM medicines WHERE id=? AND user_id=?", (mid, session["uid"])).fetchone()
    if not m:
        conn.close()
        abort(404)
    if request.method == "POST":
        v, err = _parse_medicine_form(request.form)
        if err:
            conn.close()
            flash(err, "error")
            return render_template("medicine_form.html", m=request.form, units=UNITS, mode="edit", mid=mid)
        conn.execute("""UPDATE medicines SET name=?,dosage=?,dose_qty=?,stock=?,stock_unit=?,instructions=?
                        WHERE id=? AND user_id=?""",
                     (v["name"], v["dosage"], v["dose_qty"], v["stock"], v["stock_unit"], v["instructions"],
                      mid, session["uid"]))
        conn.commit()
        conn.close()
        flash("Changes saved.", "success")
        return redirect(url_for("medicines"))
    conn.close()
    return render_template("medicine_form.html", m=m, units=UNITS, mode="edit", mid=mid)


@app.route("/medicines/<int:mid>/stock", methods=["POST"])
@login_required
def medicine_stock(mid):
    """Update stock after buying more: either set a new total or add to what is there."""
    try:
        amount = float(request.form.get("stock", ""))
    except ValueError:
        flash("Please enter a number.", "error")
        return redirect(url_for("medicines"))
    if amount < 0:
        flash("Stock can't be negative. Enter 0 if you have none left.", "error")
        return redirect(url_for("medicines"))
    conn = get_db()
    if request.form.get("mode") == "add":
        conn.execute("UPDATE medicines SET stock = stock + ? WHERE id=? AND user_id=?", (amount, mid, session["uid"]))
    else:
        conn.execute("UPDATE medicines SET stock = ? WHERE id=? AND user_id=?", (amount, mid, session["uid"]))
    conn.commit()
    conn.close()
    flash("Stock updated.", "success")
    return redirect(url_for("medicines"))


@app.route("/medicines/<int:mid>/delete", methods=["POST"])
@login_required
def medicine_delete(mid):
    conn = get_db()
    conn.execute("DELETE FROM medicines WHERE id=? AND user_id=?", (mid, session["uid"]))
    conn.commit()
    conn.close()
    flash("Medicine and its reminders removed. Past history is kept.", "success")
    return redirect(url_for("medicines"))


@app.route("/api/medicine-search")
@login_required
def medicine_autocomplete():
    """Fast local suggestions while typing a name (common medicines list)."""
    q = request.args.get("q", "").strip()
    if len(q) < 2:
        return jsonify([])
    conn = get_db()
    rows = conn.execute(
        """SELECT name, generic, category, typical_dosage FROM medicine_master
           WHERE name LIKE ? OR generic LIKE ? ORDER BY name LIMIT 8""", (f"%{q}%", f"%{q}%")).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


# ---------------------------------------------------------------- medicine information search (openFDA)
@app.route("/search")
@login_required
def search():
    q = request.args.get("q", "").strip()
    result, mine, local = None, [], []
    if q:
        conn = get_db()
        mine = conn.execute("SELECT id,name,dosage,instructions FROM medicines WHERE user_id=? AND name LIKE ?",
                            (session["uid"], f"%{q}%")).fetchall()
        # Search the bundled Indian brand/generic catalogue first. It works offline and
        # does not pretend that US FDA labels are Indian prescribing guidance.
        local = conn.execute("""SELECT name,generic,category FROM medicine_master
                               WHERE name LIKE ? OR generic LIKE ? OR category LIKE ?
                               ORDER BY CASE WHEN lower(name)=lower(?) THEN 0 ELSE 1 END, name LIMIT 12""",
                             (f"%{q}%", f"%{q}%", f"%{q}%", q)).fetchall()
        result = fda.search(q)
        conn.execute("INSERT INTO search_log (user_id,query,results,created_at) VALUES (?,?,?,?)",
                     (session["uid"], q[:100], len(result["results"]) + len(mine) + len(local), svc.now().isoformat(timespec="seconds")))
        conn.commit()
        conn.close()
    return render_template("search.html", q=q, result=result, mine=mine, local=local)


# ---------------------------------------------------------------- reminders
@app.route("/reminders")
@login_required
def reminders():
    conn = get_db()
    rows = conn.execute(
        """SELECT r.id, r.reminder_time, r.days, r.active, m.name, m.dosage, m.dose_qty, m.stock_unit
           FROM reminders r JOIN medicines m ON m.id=r.medicine_id WHERE r.user_id=?
           ORDER BY r.reminder_time""", (session["uid"],)).fetchall()
    conn.close()
    return render_template("reminders.html", rows=rows)


@app.route("/reminders/add", methods=["GET", "POST"])
@login_required
def reminder_add():
    conn = get_db()
    meds = conn.execute("SELECT id,name,dosage FROM medicines WHERE user_id=? ORDER BY name",
                        (session["uid"],)).fetchall()
    if request.method == "POST":
        try:
            mid = int(request.form.get("medicine_id", 0))
        except ValueError:
            mid = 0
        times = [t for t in request.form.getlist("times") if re.match(r"^([01]\d|2[0-3]):[0-5]\d$", t)]
        days = "".join(sorted({d for d in request.form.getlist("days") if d in "0123456" and len(d) == 1}))
        if not conn.execute("SELECT 1 FROM medicines WHERE id=? AND user_id=?", (mid, session["uid"])).fetchone():
            flash("Please choose a medicine.", "error")
        elif not times:
            flash("Please choose at least one time.", "error")
        elif not days:
            flash("Please choose at least one day.", "error")
        else:
            added = 0
            for t in sorted(set(times)):
                if not conn.execute("SELECT 1 FROM reminders WHERE medicine_id=? AND reminder_time=?", (mid, t)).fetchone():
                    conn.execute("INSERT INTO reminders (user_id,medicine_id,reminder_time,days,active,created_at) VALUES (?,?,?,?,1,?)",
                                 (session["uid"], mid, t, days, svc.now().isoformat(timespec="seconds")))
                    added += 1
            conn.commit()
            conn.close()
            flash(f"{added} reminder{'s' if added != 1 else ''} saved." if added else
                  "Those times already exist for this medicine.", "success")
            return redirect(url_for("today"))
    conn.close()
    return render_template("reminder_add.html", meds=meds, selected=request.args.get("medicine", type=int))


@app.route("/reminders/<int:rid>/toggle", methods=["POST"])
@login_required
def reminder_toggle(rid):
    conn = get_db()
    conn.execute("UPDATE reminders SET active = 1 - active WHERE id=? AND user_id=?", (rid, session["uid"]))
    conn.commit()
    conn.close()
    return redirect(url_for("reminders"))


@app.route("/reminders/<int:rid>/delete", methods=["POST"])
@login_required
def reminder_delete(rid):
    conn = get_db()
    conn.execute("DELETE FROM reminders WHERE id=? AND user_id=?", (rid, session["uid"]))
    conn.commit()
    conn.close()
    flash("Reminder deleted.", "success")
    return redirect(url_for("reminders"))


@app.route("/api/due")
@login_required
def api_due():
    """Doses that are due now and not yet taken - polled by the open page for browser notifications."""
    svc.check_missed_doses(session["uid"])
    conn = get_db()
    doses = svc.today_schedule(conn, session["uid"])
    conn.close()
    return jsonify([{"id": d["id"], "name": d["name"], "dosage": d["dosage"],
                     "time": d["reminder_time"]} for d in doses if d["state"] == "due"])


# ---------------------------------------------------------------- history
@app.route("/history")
@login_required
def history():
    conn = get_db()
    rows = conn.execute(
        """SELECT * FROM medication_history WHERE user_id=? AND status IN ('Taken','Missed')
           ORDER BY scheduled_at DESC LIMIT 200""", (session["uid"],)).fetchall()
    alerts = conn.execute("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 15",
                          (session["uid"],)).fetchall()
    adh = svc.adherence(conn, session["uid"], 7)
    conn.close()
    grouped = {}
    for r in rows:
        grouped.setdefault(r["scheduled_date"], []).append(r)
    return render_template("history.html", grouped=grouped, alerts=alerts, adh=adh)


# ---------------------------------------------------------------- caregivers
@app.route("/caregivers", methods=["GET", "POST"])
@login_required
def caregivers():
    conn = get_db()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        rel = request.form.get("relation", "").strip()
        if not name or not EMAIL_RE.match(email):
            flash("Please enter a name and a valid email address.", "error")
        else:
            conn.execute("INSERT INTO caregivers (user_id,name,email,relation,created_at) VALUES (?,?,?,?,?)",
                         (session["uid"], name, email, rel, svc.now().isoformat(timespec="seconds")))
            conn.commit()
            flash(f"{name} will now receive updates about your doses.", "success")
        conn.close()
        return redirect(url_for("caregivers"))
    rows = conn.execute("SELECT * FROM caregivers WHERE user_id=? ORDER BY id", (session["uid"],)).fetchall()
    conn.close()
    return render_template("caregivers.html", rows=rows, smtp=svc.smtp_configured(), grace=svc.GRACE_MINUTES)


@app.route("/caregivers/<int:cid>/test", methods=["POST"])
@login_required
def caregiver_test(cid):
    conn = get_db()
    c = conn.execute("SELECT * FROM caregivers WHERE id=? AND user_id=?", (cid, session["uid"])).fetchone()
    if c:
        st = svc.send_email(session["uid"], "test", c["email"], "MediGuardian test message",
                            f"Hello {c['name']},\n\n{session['name']} has added you as a caregiver on MediGuardian. "
                            "You will get a short email when a dose is confirmed or not confirmed.\n\n- MediGuardian", conn)
        flash({"sent": f"Test message sent to {c['email']}.",
               "failed": "The email could not be sent. Check your internet and email settings.",
               "not_configured": "Email isn't set up yet. Add BREVO_API_KEY and MG_SENDER_EMAIL in your environment settings."}[st],
              "success" if st == "sent" else "error")
    conn.close()
    return redirect(url_for("caregivers"))


@app.route("/caregivers/<int:cid>/delete", methods=["POST"])
@login_required
def caregiver_delete(cid):
    conn = get_db()
    conn.execute("DELETE FROM caregivers WHERE id=? AND user_id=?", (cid, session["uid"]))
    conn.commit()
    conn.close()
    flash("Caregiver removed.", "success")
    return redirect(url_for("caregivers"))


# ---------------------------------------------------------------- PWA files
@app.route("/sw.js")
def service_worker():
    resp = send_from_directory("static", "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/manifest.webmanifest")
def manifest():
    return send_from_directory("static", "manifest.webmanifest", mimetype="application/manifest+json")


@app.errorhandler(400)
def bad(e):
    return render_template("error.html", msg=getattr(e, "description", "Something went wrong.")), 400


@app.errorhandler(404)
def missing(e):
    return render_template("error.html", msg="We couldn't find that page."), 404


init_db()
svc.start_scheduler()          # runs however the app is launched (python app.py, flask run, gunicorn)

if __name__ == "__main__":
    app.run(host=os.environ.get("MG_HOST", "127.0.0.1"), port=int(os.environ.get("MG_PORT", "5000")),
            debug=False)
