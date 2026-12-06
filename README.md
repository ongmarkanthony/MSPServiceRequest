# MSP - Terminal Servicing Request

A local app for reporting, tracking, and printing merchant terminal service requests. It has two separate interfaces that share one request record:

- **Merchant Portal** (`merchant.html`) — merchants submit a terminal issue and receive an MSP Service Request Number.
- **Internal Service Desk** (`internal.html`) — MSP staff monitor, update, print, and export every request.

## Start the app

Double-click **`Start MSP - Terminal Servicing Request.bat`**.

The app opens in your browser at `http://127.0.0.1:8765/`. Choose an interface from the start page. Keep the small console window open while using the app; closing it stops the app.

> Requires Python 3 (already installed on this computer). No internet connection or extra packages are needed.

You can also open `index.html` directly. In that mode merchant records are stored only in the browser, so use the launcher for the durable data file and live sharing between the two interfaces. The Internal Service Desk is unavailable in direct-file mode because it needs the server to enforce sign-in.

## Internal sign-in

The **Internal Service Desk** is protected by a staff sign-in.

- On first use, choose **Internal Service Desk** and create the administrator account: a username plus a password of at least 8 characters.
- Credentials are stored as a salted PBKDF2 hash in `data/auth.json`; the password itself is never written to disk.
- Sign-in sessions last up to 12 hours. Use **Sign out** in the Internal header to end the session immediately.
- To reset the account, stop the app, delete `data/auth.json`, then open the Internal Service Desk again and create a new account. Deleting the account file does **not** delete service requests.
- Opening `internal.html` directly from disk is blocked; the Internal Service Desk must be accessed through the launcher so the server can enforce sign-in.

The Merchant Portal does not require a sign-in.

## Merchant Portal

- Inputs: **Merchant Name, Branch Location, TID, Contact Person, Contact Number, Error / Concern**.
- Validation for every field, including numeric-only TID and contact-number checks.
- **Auto-generated request number** in the format `MSP-SR-YYYYMMDD-0001`, restarted daily.
- **Automatic date and time reported** stamps.
- Success message with the reference number and a **printable service slip**.
- Live preview of the next request number.

## Internal Service Desk

- Live request log that updates automatically when a merchant submits from another tab.
- Dashboard counts for **Total, Reported Today, Open, In Progress, Resolved**.
- Search across merchant, branch, TID, contact details, concern, and request number.
- Status filter and per-request status updates.
- **View and print service slips**, with signature lines. Print or save as PDF from the browser.
- Delete requests with confirmation.
- **CSV export** of the full request log for Excel or other tools.
- Automatic server polling plus sync when the window regains focus.

## Where records are saved

| Mode | Storage |
| --- | --- |
| Launched with the `.bat` file | `data/store.json` on this computer |
| `index.html` opened directly | Browser local storage (per browser/profile) |

Automatic daily backups are kept in `data/backups/` (last 30 days). Use **Export CSV** regularly if you need an independent copy.

## Files

- `index.html` — start page for choosing an interface.
- `merchant.html` — Merchant Portal.
- `login.html` — Internal Service Desk sign-in and first-run account setup.
- `internal.html` — Internal Service Desk.
- `assets/styles.css` — shared styling and print layout.
- `assets/core.js` — shared data, numbering, storage, clock, slip, and CSV logic.
- `assets/merchant.js` — merchant form logic.
- `assets/login.js` — sign-in and account setup logic.
- `assets/internal.js` — desk dashboard and request-log logic.
- `server.py` — local server, sign-in sessions, and data-file storage.
- `Start MSP - Terminal Servicing Request.bat` — launcher.
- `data/store.json` — your saved requests (created after the first save).
- `data/auth.json` — the hashed Internal Service Desk account (created during first-run setup).
- `data/backups/` — automatic daily backups.

## Notes

- The app binds only to `127.0.0.1`, so it is not exposed to the local network.
- If port `8765` is busy, the server automatically tries the next free port and opens the correct address.
- Request numbers are never reused, even after a request is deleted.
- To move the app, copy the whole folder, including `data/`, to the new location.
