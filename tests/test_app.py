"""End-to-end tests. Run:  python -m unittest tests.test_app -v"""
import os, sys, tempfile, unittest
from datetime import datetime, timedelta

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["MG_DB"] = _tmp.name
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as mg            # noqa: E402
import services as svc      # noqa: E402
from database import get_db  # noqa: E402

FIXED = datetime(2026, 10, 17, 15, 0, tzinfo=svc.TZ)   # pretend it is 3:00 PM


class Base(unittest.TestCase):
    def setUp(self):
        svc.now = lambda: FIXED
        conn = get_db()
        for t in ("notifications", "medication_history", "reminders", "medicines", "caregivers", "users", "search_log"):
            conn.execute(f"DELETE FROM {t}")
        conn.commit(); conn.close()
        self.c = mg.app.test_client()

    def post(self, url, data=None, client=None):
        c = client or self.c
        c.get("/login")                                   # ensures a CSRF token exists
        with c.session_transaction() as s:
            tok = s.get("csrf")
        d = dict(data or {}); d["csrf"] = tok
        return c.post(url, data=d, follow_redirects=True)

    def register(self, name="Asha Rao", email="asha@example.com", client=None):
        return self.post("/register", {"name": name, "email": email, "password": "secret123"}, client)

    def seed(self, hhmm="09:00", created=None):
        """Medicine + reminder for user 1."""
        conn = get_db()
        uid = conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
        cur = conn.execute("INSERT INTO medicines (user_id,name,dosage,stock,created_at) VALUES (?,?,?,?,?)",
                           (uid, "Paracetamol 500mg", "1 tablet", 10, FIXED.isoformat()))
        mid = cur.lastrowid
        created = created or (FIXED - timedelta(days=1)).isoformat()
        cur = conn.execute("INSERT INTO reminders (user_id,medicine_id,reminder_time,active,created_at) VALUES (?,?,?,1,?)",
                           (uid, mid, hhmm, created))
        conn.commit(); conn.close()
        return uid, mid, cur.lastrowid


class Auth(Base):
    def test_01_eight_tables_exist(self):
        conn = get_db()
        names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        for t in ("users", "caregivers", "medicine_master", "medicines", "reminders",
                  "medication_history", "notifications", "search_log"):
            self.assertIn(t, names)

    def test_02_register_and_land_on_add_medicine(self):
        r = self.register()
        self.assertIn(b"Add a medicine", r.data)

    def test_03_register_validation(self):
        r = self.post("/register", {"name": "A", "email": "bad", "password": "1"})
        self.assertIn(b"enter your full name", r.data)

    def test_04_duplicate_email_rejected(self):
        self.register(); c2 = mg.app.test_client()
        r = self.register(client=c2)
        self.assertIn(b"already exists", r.data)

    def test_05_login_wrong_password(self):
        self.register(); c2 = mg.app.test_client()
        r = self.post("/login", {"email": "asha@example.com", "password": "nope"}, c2)
        self.assertIn(b"incorrect", r.data)

    def test_06_login_success_and_logout(self):
        self.register(); c2 = mg.app.test_client()
        r = self.post("/login", {"email": "asha@example.com", "password": "secret123"}, c2)
        self.assertIn(b"Good", r.data)
        r = self.post("/logout", client=c2)
        self.assertIn(b"Sign in", r.data)

    def test_07_pages_require_login(self):
        for url in ("/today", "/medicines", "/reminders", "/history", "/caregivers", "/api/due"):
            self.assertEqual(self.c.get(url).status_code, 302, url)

    def test_08_csrf_blocks_forged_post(self):
        r = self.c.post("/login", data={"email": "a@b.co", "password": "x"})
        self.assertEqual(r.status_code, 400)

    def test_09_password_is_hashed(self):
        self.register()
        conn = get_db(); h = conn.execute("SELECT password_hash FROM users").fetchone()[0]; conn.close()
        self.assertNotIn("secret123", h)


class Features(Base):
    def setUp(self):
        super().setUp(); self.register()

    def test_10_add_medicine_then_reminder_flow(self):
        r = self.post("/medicines/add", {"name": "Dolo 650", "dosage": "1 tablet", "stock": "20"})
        self.assertIn(b"When do you take it", r.data)
        conn = get_db(); mid = conn.execute("SELECT id FROM medicines").fetchone()[0]; conn.close()
        r = self.post("/reminders/add", {"medicine_id": mid, "times": ["08:00", "20:00"], "days": list("0123456")})
        self.assertIn(b"2 reminders saved", r.data)

    def test_11_medicine_requires_fields(self):
        r = self.post("/medicines/add", {"name": "", "dosage": ""})
        self.assertIn(b"medicine name", r.data)

    def test_12_medicine_search(self):
        self.post("/today")  # noop
        r = self.c.get("/api/medicine-search?q=metf")
        names = [m["name"] for m in r.get_json()]
        self.assertTrue(any("Metformin" in n for n in names))
        self.assertEqual(len(names), 2)

    def test_13_upcoming_dose_shown(self):
        self.seed("18:00")
        r = self.c.get("/today")
        self.assertIn(b"Next dose", r.data); self.assertIn(b"6:00", r.data)

    def test_14_due_dose_can_be_taken(self):
        _, mid, rid = self.seed("14:45")
        self.assertIn(b"Time to take", self.c.get("/today").data)
        r = self.post(f"/dose/{rid}/taken")
        self.assertIn(b"marked as taken", r.data)
        conn = get_db()
        st = conn.execute("SELECT status FROM medication_history").fetchone()[0]
        stock = conn.execute("SELECT stock FROM medicines").fetchone()[0]; conn.close()
        self.assertEqual(st, "Taken"); self.assertEqual(stock, 9)

    def test_15_taking_twice_does_not_double_count(self):
        _, _, rid = self.seed("14:30")
        self.post(f"/dose/{rid}/taken"); r = self.post(f"/dose/{rid}/taken")
        self.assertIn(b"Already marked", r.data)
        conn = get_db(); stock = conn.execute("SELECT stock FROM medicines").fetchone()[0]; conn.close()
        self.assertEqual(stock, 9)

    def test_16_all_done_state(self):
        _, _, rid = self.seed("14:30"); self.post(f"/dose/{rid}/taken")
        self.assertIn(b"handled today", self.c.get("/today").data)

    def test_17_low_stock_warning(self):
        self.seed("18:00")
        conn = get_db(); conn.execute("UPDATE medicines SET stock=3"); conn.commit(); conn.close()
        self.assertIn(b"will last about 3 days", self.c.get("/today").data)

    def test_18_pause_and_delete_reminder(self):
        _, _, rid = self.seed("18:00")
        self.post(f"/reminders/{rid}/toggle")
        conn = get_db(); a = conn.execute("SELECT active FROM reminders").fetchone()[0]; conn.close()
        self.assertEqual(a, 0)
        self.post(f"/reminders/{rid}/delete")
        conn = get_db(); n = conn.execute("SELECT COUNT(*) FROM reminders").fetchone()[0]; conn.close()
        self.assertEqual(n, 0)

    def test_19_users_cannot_touch_each_others_data(self):
        _, mid, rid = self.seed("14:30")
        c2 = mg.app.test_client(); self.register("Ben", "ben@example.com", c2)
        self.post(f"/dose/{rid}/taken", client=c2)
        self.post(f"/medicines/{mid}/delete", client=c2)
        conn = get_db()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM medicines").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM medication_history").fetchone()[0], 0)
        conn.close()


class Caregivers(Base):
    def setUp(self):
        super().setUp(); self.register()

    def test_20_add_caregiver_and_validate(self):
        r = self.post("/caregivers", {"name": "Meera", "email": "nope"})
        self.assertIn(b"valid email", r.data)
        r = self.post("/caregivers", {"name": "Meera", "email": "meera@example.com", "relation": "Daughter"})
        self.assertIn(b"Meera", r.data)

    def test_21_taken_creates_caregiver_notification_record(self):
        self.post("/caregivers", {"name": "Meera", "email": "meera@example.com"})
        _, _, rid = self.seed("14:30"); self.post(f"/dose/{rid}/taken")
        conn = get_db(); row = conn.execute("SELECT kind,recipient,status FROM notifications").fetchone(); conn.close()
        self.assertEqual((row["kind"], row["recipient"]), ("taken", "meera@example.com"))
        self.assertIn(row["status"], ("sent", "not_configured"))

    def test_22_test_message_button(self):
        self.post("/caregivers", {"name": "Meera", "email": "meera@example.com"})
        conn = get_db(); cid = conn.execute("SELECT id FROM caregivers").fetchone()[0]; conn.close()
        r = self.post(f"/caregivers/{cid}/test")
        self.assertTrue(b"isn't set up" in r.data or b"Test message sent" in r.data)


class Missed(Base):
    def setUp(self):
        super().setUp(); self.register()
        self.post("/caregivers", {"name": "Meera", "email": "meera@example.com"})

    def test_23_unconfirmed_dose_becomes_missed_after_grace(self):
        self.seed("14:00")                       # 60 min ago, grace is 30
        self.assertEqual(svc.check_missed_doses(), 1)
        conn = get_db(); row = conn.execute("SELECT status FROM medication_history").fetchone()
        n = conn.execute("SELECT COUNT(*) FROM notifications WHERE kind='missed'").fetchone()[0]; conn.close()
        self.assertEqual(row["status"], "Missed"); self.assertEqual(n, 1)

    def test_24_within_grace_period_stays_pending(self):
        self.seed("14:45")                       # 15 min ago
        self.assertEqual(svc.check_missed_doses(), 0)
        conn = get_db(); st = conn.execute("SELECT status FROM medication_history").fetchone()[0]; conn.close()
        self.assertEqual(st, "Pending")

    def test_25_missed_alert_sent_only_once(self):
        self.seed("14:00"); svc.check_missed_doses(); svc.check_missed_doses()
        conn = get_db(); n = conn.execute("SELECT COUNT(*) FROM notifications WHERE kind='missed'").fetchone()[0]; conn.close()
        self.assertEqual(n, 1)

    def test_26_taken_dose_is_never_missed(self):
        _, _, rid = self.seed("14:00"); self.post(f"/dose/{rid}/taken")
        self.assertEqual(svc.check_missed_doses(), 0)

    def test_27_reminder_created_after_dose_time_is_not_missed(self):
        self.seed("09:00", created=(FIXED - timedelta(hours=1)).isoformat())
        self.assertEqual(svc.check_missed_doses(), 0)

    def test_28_late_confirmation_fixes_missed_record(self):
        _, _, rid = self.seed("14:00"); svc.check_missed_doses()
        self.post(f"/dose/{rid}/taken")
        conn = get_db(); st = conn.execute("SELECT status FROM medication_history").fetchone()[0]; conn.close()
        self.assertEqual(st, "Taken")

    def test_29_history_page_and_adherence(self):
        _, _, rid = self.seed("14:00"); svc.check_missed_doses()
        r = self.c.get("/history")
        self.assertIn(b"Missed", r.data); self.assertIn(b"No alert sent", r.data)
        conn = get_db(); uid = conn.execute("SELECT id FROM users").fetchone()[0]
        self.assertEqual(svc.adherence(conn, uid)["missed"], 1); conn.close()

    def test_30_dashboard_marks_missed_without_scheduler(self):
        """Opening the dashboard must mark an overdue dose Missed and log the caregiver alert."""
        self.seed("14:00")
        r = self.c.get("/dashboard")
        self.assertIn(b"stat missed", r.data)
        conn = get_db()
        st = conn.execute("SELECT status FROM medication_history").fetchone()[0]
        n = conn.execute("SELECT COUNT(*) FROM notifications WHERE kind='missed'").fetchone()[0]; conn.close()
        self.assertEqual(st, "Missed"); self.assertEqual(n, 1)

    def test_31_undelivered_alert_is_retried_once_email_works(self):
        """Missed dose whose email failed earlier is re-sent when SMTP is available."""
        self.seed("14:00"); svc.check_missed_doses()
        conn = get_db(); conn.execute("UPDATE medication_history SET alert_sent=0"); conn.commit(); conn.close()
        sent = []
        old_cfg, old_send = svc.smtp_configured, svc.send_email
        svc.smtp_configured = lambda: True
        svc.send_email = lambda *a, **k: (sent.append(a[2]) or "sent")
        try:
            svc.check_missed_doses(); svc.check_missed_doses()
        finally:
            svc.smtp_configured, svc.send_email = old_cfg, old_send
        self.assertEqual(sent, ["meera@example.com"])          # retried exactly once

    def test_32_dose_missed_while_app_was_closed_is_caught_next_day(self):
        """Server was off when the dose was due yesterday - it still becomes Missed."""
        self.seed("09:00", created=(FIXED - timedelta(days=2)).isoformat())
        svc.check_missed_doses()
        conn = get_db()
        rows = conn.execute("SELECT scheduled_date, status FROM medication_history ORDER BY scheduled_date").fetchall(); conn.close()
        self.assertGreaterEqual(len(rows), 2)
        self.assertTrue(all(r["status"] == "Missed" for r in rows))


class Stock(Base):
    def setUp(self):
        super().setUp(); self.register()

    def _med(self, stock, dose_qty=1, times=("08:00", "20:00"), days="0123456", unit="tablets"):
        conn = get_db(); uid = conn.execute("SELECT id FROM users").fetchone()[0]
        mid = conn.execute("INSERT INTO medicines (user_id,name,dosage,dose_qty,stock,stock_unit,created_at) VALUES (?,?,?,?,?,?,?)",
                           (uid, "Paracetamol", "500 mg", dose_qty, stock, unit, FIXED.isoformat())).lastrowid
        rids = [conn.execute("INSERT INTO reminders (user_id,medicine_id,reminder_time,days,active,created_at) VALUES (?,?,?,?,1,?)",
                             (uid, mid, t, days, (FIXED - timedelta(days=1)).isoformat())).lastrowid for t in times]
        conn.commit(); conn.close(); return uid, mid, rids

    def report(self):
        conn = get_db(); uid = conn.execute("SELECT id FROM users").fetchone()[0]
        r = svc.stock_report(conn, uid)[0]; conn.close(); return r

    def test_31_spec_example_20_tablets_2_per_day_is_10_days(self):
        self._med(20)
        r = self.report()
        self.assertAlmostEqual(r["days_left"], 10.0); self.assertEqual(r["level"], "ok")

    def test_32_dose_quantity_is_used(self):
        self._med(20, dose_qty=2)                      # 4 tablets a day -> 5 days
        self.assertAlmostEqual(self.report()["days_left"], 5.0)
        self.assertEqual(self.report()["level"], "low")

    def test_33_runout_warning_at_two_days_not_just_two_doses(self):
        self._med(4)                                   # 2 per day -> 2 days -> warn
        self.assertEqual(self.report()["level"], "runout")
        self.assertIn("2 days", svc.stock_message(self.report()))

    def test_34_two_doses_left_on_a_once_daily_medicine_is_not_runout(self):
        self._med(5, times=("08:00",))                 # 5 days left: low, not 1-2 day runout
        self.assertEqual(self.report()["level"], "low")

    def test_35_weekly_schedule_stretches_estimate(self):
        self._med(10, times=("08:00",), days="024")    # 3 doses/week
        self.assertAlmostEqual(self.report()["days_left"], 10 / (3 / 7), places=3)

    def test_36_out_and_insufficient_levels(self):
        self._med(0); self.assertEqual(self.report()["level"], "out")
        conn = get_db(); conn.execute("UPDATE medicines SET stock=1, dose_qty=2"); conn.commit(); conn.close()
        self.assertEqual(self.report()["level"], "insufficient")

    def test_37_fractional_dose_deducts_correctly(self):
        _, _, rids = self._med(10, dose_qty=0.5, times=("14:30",))
        self.post(f"/dose/{rids[0]}/taken")
        conn = get_db(); st = conn.execute("SELECT stock FROM medicines").fetchone()[0]; conn.close()
        self.assertAlmostEqual(st, 9.5)

    def test_38_stock_never_goes_negative_and_warns(self):
        _, _, rids = self._med(1, dose_qty=2, times=("14:30",))
        r = self.post(f"/dose/{rids[0]}/taken")
        conn = get_db(); st = conn.execute("SELECT stock FROM medicines").fetchone()[0]; conn.close()
        self.assertEqual(st, 0); self.assertIn(b"update it", r.data)

    def test_39_stock_deducted_once_even_after_missed_then_taken(self):
        _, _, rids = self._med(10, times=("14:00",)); svc.check_missed_doses()
        self.post(f"/dose/{rids[0]}/taken"); self.post(f"/dose/{rids[0]}/taken")
        conn = get_db(); st = conn.execute("SELECT stock FROM medicines").fetchone()[0]; conn.close()
        self.assertEqual(st, 9)

    def test_40_reject_negative_stock_and_bad_numbers(self):
        for bad in ({"stock": "-3"}, {"dose_qty": "0"}, {"stock": "abc"}):
            d = {"name": "X", "dosage": "5 mg", "dose_qty": "1", "stock": "5", "stock_unit": "tablets"}; d.update(bad)
            r = self.post("/medicines/add", d)
            self.assertTrue(b"negative" in r.data or b"more than zero" in r.data or b"must be numbers" in r.data, bad)
        conn = get_db(); self.assertEqual(conn.execute("SELECT COUNT(*) FROM medicines").fetchone()[0], 0); conn.close()

    def test_41_add_stock_and_set_stock(self):
        _, mid, _ = self._med(5)
        self.post(f"/medicines/{mid}/stock", {"stock": "20", "mode": "add"})
        conn = get_db(); self.assertEqual(conn.execute("SELECT stock FROM medicines").fetchone()[0], 25); conn.close()
        self.post(f"/medicines/{mid}/stock", {"stock": "7", "mode": "set"})
        conn = get_db(); self.assertEqual(conn.execute("SELECT stock FROM medicines").fetchone()[0], 7); conn.close()
        r = self.post(f"/medicines/{mid}/stock", {"stock": "-1", "mode": "set"})
        self.assertIn(b"can&#39;t be negative", r.data)

    def test_42_edit_medicine(self):
        _, mid, _ = self._med(10)
        r = self.post(f"/medicines/{mid}/edit", {"name": "Dolo 650", "dosage": "650 mg", "dose_qty": "1.5",
                                                  "stock": "12", "stock_unit": "tablets", "instructions": "After food"})
        self.assertIn(b"Changes saved", r.data)
        conn = get_db(); row = conn.execute("SELECT * FROM medicines").fetchone(); conn.close()
        self.assertEqual((row["name"], row["dose_qty"], row["stock"]), ("Dolo 650", 1.5, 12))

    def test_43_cannot_edit_other_users_medicine(self):
        _, mid, _ = self._med(10)
        c2 = mg.app.test_client(); self.register("Ben", "ben@example.com", c2)
        c2.get("/login")
        with c2.session_transaction() as s: tok = s["csrf"]
        r = c2.post(f"/medicines/{mid}/edit", data={"csrf": tok, "name": "Hacked", "dosage": "x", "dose_qty": "1", "stock": "1"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(c2.get(f"/medicines/{mid}/edit").status_code, 404)

    def test_44_dashboard_counts(self):
        self._med(20, times=("09:00", "14:00", "18:00"))
        svc.check_missed_doses()                       # 09:00 and 14:00 are past grace -> missed
        conn = get_db(); uid = conn.execute("SELECT id FROM users").fetchone()[0]
        doses = svc.today_schedule(conn, uid); conn.close()
        c = svc.dashboard_counts(doses, 1)
        self.assertEqual((c["scheduled"], c["missed"], c["pending"], c["taken"]), (3, 2, 1, 0))
        page = self.c.get("/dashboard").data
        self.assertIn(b"doses today", page); self.assertIn(b"pending", page)

    def test_45_weekday_schedule_respected(self):
        # FIXED is Saturday (weekday 5). A Mon-Fri reminder must not show up or be marked missed.
        self.assertEqual(FIXED.weekday(), 5)
        self._med(20, times=("09:00",), days="01234")
        self.assertEqual(svc.check_missed_doses(), 0)
        conn = get_db(); uid = conn.execute("SELECT id FROM users").fetchone()[0]
        self.assertEqual(svc.today_schedule(conn, uid), []); conn.close()

    def test_46_reminder_form_saves_chosen_days(self):
        _, mid, _ = self._med(20, times=("07:00",))
        self.post("/reminders/add", {"medicine_id": mid, "times": ["21:00"], "days": ["5", "6"]})
        conn = get_db(); d = conn.execute("SELECT days FROM reminders WHERE reminder_time='21:00'").fetchone()[0]; conn.close()
        self.assertEqual(d, "56")
        r = self.post("/reminders/add", {"medicine_id": mid, "times": ["22:00"]})
        self.assertIn(b"at least one day", r.data)

    def test_47_history_has_medicine_id_and_no_duplicates(self):
        _, mid, rids = self._med(20, times=("14:00",))
        svc.check_missed_doses(); svc.check_missed_doses(); self.post(f"/dose/{rids[0]}/taken")
        conn = get_db(); rows = conn.execute("SELECT * FROM medication_history").fetchall(); conn.close()
        self.assertEqual(len(rows), 1); self.assertEqual(rows[0]["medicine_id"], mid)


class Search(Base):
    def setUp(self):
        super().setUp(); self.register()

    FAKE = {"results": [{"openfda": {"brand_name": ["TYLENOL"], "generic_name": ["ACETAMINOPHEN"], "manufacturer_name": ["Acme"]},
                         "indications_and_usage": ["Temporarily reduces fever and relieves minor aches."],
                         "dosage_and_administration": ["Adults: 2 tablets every 6 hours."],
                         "adverse_reactions": ["Rare allergic reactions."],
                         "warnings": ["Liver warning: do not exceed the daily maximum."]}]}

    def _opener(self, payload=None, error=None):
        import io, json, urllib.error
        def opener(req, timeout=0):
            if error == "net": raise OSError("offline")
            if error == 404: raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
            class R(io.BytesIO):
                def __enter__(s): return s
                def __exit__(s, *a): return False
            return R(json.dumps(payload).encode())
        return opener

    def test_48_parses_all_four_sections(self):
        import fda
        r = fda.search("paracetamol", opener=self._opener(self.FAKE))
        labels = [s["label"] for s in r["results"][0]["sections"]]
        self.assertEqual(r["status"], "ok")
        self.assertEqual(labels, ["Uses", "Dosage and administration", "Side effects", "Warnings and precautions"])

    def test_49_paracetamol_alias_and_url(self):
        import fda
        self.assertIn("acetaminophen", fda.build_url("Paracetamol"))
        self.assertIn("acetaminophen", fda.build_url("Dolo 650"))

    def test_50_no_result_and_offline_are_handled(self):
        import fda
        self.assertEqual(fda.search("zzzz", opener=self._opener(error=404))["status"], "none")
        self.assertEqual(fda.search("zzzz", opener=self._opener(error="net"))["status"], "unavailable")

    def test_51_search_page_shows_disclaimer_logs_search_and_survives_offline(self):
        import fda
        orig = fda.search
        try:
            fda.search = lambda q, **k: orig(q, opener=self._opener(self.FAKE))
            r = self.c.get("/search?q=tylenol")
            self.assertIn(b"does not replace advice from your doctor or pharmacist", r.data)
            self.assertIn(b"Liver warning", r.data); self.assertIn(b"Side effects", r.data)
            fda.search = lambda q, **k: {"status": "unavailable", "results": []}
            self.assertIn(b"can't be reached", self.c.get("/search?q=tylenol").data)
        finally:
            fda.search = orig
        conn = get_db(); n = conn.execute("SELECT COUNT(*) FROM search_log").fetchone()[0]; conn.close()
        self.assertEqual(n, 2)

    def test_52_search_page_requires_login(self):
        self.assertEqual(mg.app.test_client().get("/search?q=x").status_code, 302)

    def test_53_search_finds_users_own_medicine(self):
        self.post("/medicines/add", {"name": "Metformin 500mg", "dosage": "500 mg", "dose_qty": "1", "stock": "30", "stock_unit": "tablets"})
        import fda; orig = fda.search
        fda.search = lambda q, **k: {"status": "none", "results": []}
        try: r = self.c.get("/search?q=metformin")
        finally: fda.search = orig
        self.assertIn(b"In your medicines", r.data)


class Pwa(Base):
    def test_30_service_worker_and_manifest(self):
        self.assertEqual(self.c.get("/sw.js").status_code, 200)
        self.assertEqual(self.c.get("/manifest.webmanifest").status_code, 200)
        self.assertEqual(self.c.get("/nope").status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
