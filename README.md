# MediGuardian
Smart medicine reminders and health management for elderly people. Flask + SQLite + HTML/CSS/JS.

## Run it

**Android phone (Termux)**
```
pkg install python git
cd ~/MediGuardian
bash run.sh
```
Then open Chrome and go to `http://127.0.0.1:5000`. Keep Termux open while you use the app.

**Laptop (Windows)**: double-click `run.bat`.  **Laptop (Mac/Linux)**: `bash run.sh`.

**Visit Website By Click On Link**:https://mediguradian.onrender.com

To open it on your phone from the laptop (same Wi-Fi), set `MG_HOST=0.0.0.0` in `.env`, restart, and visit `http://<laptop-ip>:5000`.

## Set up caregiver emails (Windows laptop)
1. Close the app. In this folder, copy `.env.example` and name the copy `.env`.
2. Open `.env` in Notepad. Set `MG_SMTP_USER` to the Gmail address that will send mail.
3. For Gmail, enable 2-Step Verification on that Google account, create a Google **App password**, and paste it as `MG_SMTP_PASS`. Do not use your normal Gmail password. Spaces in the app password are accepted/removed automatically.
4. Save `.env`, then restart `run.bat`.
5. In MediGuardian, open **Caregiver**, add the caregiver's real email address, and click **Send a test message**. Do not assume email works until the page says it was sent and the caregiver receives it.
6. If it fails, check the terminal window for `[mail] failed: ...`; common causes are an incorrect app password, Google account security settings, or no internet. Check History for the recorded `sent`, `failed`, or `not_configured` status.

The `.env` file must be beside `app.py`. Never share it or upload it with your project. Without valid SMTP credentials, email cannot be delivered.

## Pages
Home (dashboard) | Medicines (add, edit, delete, stock) | Search (local Indian brand/generic catalogue + optional openFDA US labels) | Schedule (times + weekdays) | History | Caregiver

## How the important parts work
- **Stock:** each confirmed dose subtracts the "amount per dose" once. Days left = stock / (amount per dose x doses per day), using your real schedule. You get a warning at 5 days or less and a "running out" warning at 2 days or less. Stock never goes below zero.
- **Missed doses:** every minute a background job marks doses unconfirmed after `MG_GRACE_MINUTES` (30) as Missed and emails caregivers once.
- **Medicine search:** the bundled local catalogue is searched first and works offline; optional openFDA label details are US data and require internet. The local catalogue is limited and is for name discovery, not medical advice or dosing.
- **Database:** 8 tables - users, caregivers, medicine_master, medicines, reminders, medication_history, notifications, search_log.

## Tests
```
python -m unittest tests.test_app -v
```

## Honest limitations 
- **Browser notifications only work while a MediGuardian page is open** (or the installed app/browser is still alive). Keep the Home page or another signed-in page open, allow notifications, and use `http://127.0.0.1:5000` on the same laptop. Notifications when the browser is fully closed need Web Push infrastructure, which is not built. Email is the dependable alert once SMTP is tested.
- The server must be running for missed-dose checks and emails. On a phone, Android may stop Termux in the background (use `termux-wake-lock`).
- **Public deployment is separate and untested.** Free hosts often wipe local SQLite files on restart, so you would need a persistent disk or a hosted database. Set `MG_SECRET`, serve over HTTPS and test it independently before relying on it.
- openFDA and Gmail were not reachable in the build environment, so live search and real email delivery must be checked on your own device (see below).
- Caregivers receive email only; they have no separate login.
- Medicine information is general. The app never prescribes or changes a dose.

## Test it on your own device 
1. Register, add "Paracetamol", amount 1, stock 4, and a reminder 2 minutes from now (twice a day).
2. Tap "I took it" and check the stock drops by 1.
3. Search "Dolo 650", "Crocin", or "Telma 40" - matching local catalogue entries should appear even if the FDA lookup is offline. US label details may appear when openFDA finds a match.
4. Add yourself as a caregiver and press "Send a test message".
5. Add a reminder a few minutes ahead. Keep a signed-in page open and allow browser notifications. Separately, add a reminder and do not confirm it; after the configured grace period it should turn Missed and attempt to email the caregiver once.

## MediGuardian

A smart medicine management and reminder system designed to help people manage their medications efficiently.

## 🌐 Live Demo: 
https://mediguradian.onrender.com

## 💻 Source Code: 
https://github.com/Adarshtripathi2912/MediGuardian
