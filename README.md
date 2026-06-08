# Willie's Monitor

Monitors [drinkwillies.com](https://drinkwillies.com) for **Willie's Remedy + 5mg THC Infused Seltzer (Black Cherry Lime 8-pack)** stock availability. Runs scheduled Playwright checks, logs results to SQLite, and sends SMS alerts via Twilio when both detection paths confirm in-stock.

## Requirements

- Python 3.11 (`runtime.txt`)
- Chromium (installed via Playwright)

## Local setup

```bash
python -m venv .venv
source .venv/bin/activate        # macOS / Linux
.venv\Scripts\activate           # Windows

pip install -r requirements.txt
playwright install chromium

cp .env.example .env
# Edit .env with your values

python main.py
```

Open the admin panel at `http://localhost:5000/admin`.

---

## Twilio setup

1. **Create a Twilio account** at [twilio.com](https://www.twilio.com) and open the Console.

2. **Get credentials** from the project dashboard:
   - `TWILIO_ACCOUNT_SID` — starts with `AC`
   - `TWILIO_AUTH_TOKEN` — your auth token

3. **Buy or provision a phone number** with SMS capability. Set it as `TWILIO_PHONE_NUMBER` in E.164 format (e.g. `+15551234567`).

4. **Set the admin number** as `ADMIN_PHONE_NUMBER` (E.164). This receives disagreement alerts, consecutive-error alerts, and weekly Railway reminders.

5. **Configure the inbound SMS webhook** (required for opt-in/opt-out):
   - In Twilio Console → Phone Numbers → your number → Messaging
   - **A MESSAGE COMES IN** webhook: `POST`
   - URL: `https://<your-public-host>/twilio/inbound`
   - Locally, use [ngrok](https://ngrok.com) or similar to expose port 5000

6. **Test outbound SMS** by adding a recipient in the admin panel (`/admin` → Add Recipient). The app sends an opt-in invite; the recipient must reply `Y` to activate alerts.

### Inbound keyword reference

| Reply | Action |
|-------|--------|
| `Y` / `YES` | Activates a pending recipient |
| `STOP` | Pauses alerts for that number |
| `KEEP` | Confirms the Railway app should keep running (admin) |
| `STOP-RAILWAY` | Returns Railway shutdown instructions (admin) |

---

## Railway deployment

1. **Push this repo** to GitHub (or connect a local repo in the Railway dashboard).

2. **Create a new Railway project** → Deploy from repo → select `willies-monitor`.

3. **Railway reads** `runtime.txt`, `requirements.txt`, and `Procfile` automatically:
   ```
   web: playwright install chromium && python main.py
   ```
   The Procfile installs Chromium on each deploy, then starts `main.py` (Flask + APScheduler).

4. **Set environment variables** in Railway → Variables (same keys as `.env.example`):
   - `TWILIO_ACCOUNT_SID`
   - `TWILIO_AUTH_TOKEN`
   - `TWILIO_PHONE_NUMBER`
   - `ADMIN_PHONE_NUMBER`
   - `SECRET_KEY` — use a long random string
   - `PORT` — Railway usually injects this; default `5000` is fine locally

5. **Generate a public domain** in Railway → Settings → Networking → Generate Domain.

6. **Point Twilio webhook** to:
   ```
   https://<your-railway-domain>/twilio/inbound
   ```

7. **Verify the deploy** by visiting `https://<your-railway-domain>/admin` and logging in.

> **Persistence:** SQLite lives at `data/willies.db`. Railway’s filesystem is ephemeral unless you attach a volume. For production, add a Railway volume mounted at `/app/data` (or your project root `data/` path) so recipients and logs survive redeploys.

---

## First run

1. Start the app (`python main.py` locally, or deploy to Railway).

2. Open **`/admin`** and log in with the default password **`changeme`** (seeded in the `settings` table on first `init_db()`).

3. **Change the admin password** immediately via the dashboard form.

4. Confirm **notifications are enabled** (toggle on the dashboard). When disabled, scheduled checks are skipped.

5. **Add SMS recipients** (phone in E.164 + optional nickname). Each receives an opt-in SMS; they must reply `Y` before alerts are sent.

6. Wait for the next scheduled check, or monitor logs:
   - Stock checks run daily at **10:00, 12:00, 14:00, 16:00, 18:00, and 20:00 US/Eastern**
   - Admin weekly reminder: **Mondays at 09:00 US/Eastern**

7. When stock is detected (`final=in_stock` with both paths agreeing), active recipients receive a stock alert SMS.

---

## Project structure

| File | Purpose |
|------|---------|
| `main.py` | Entry point — `init_db()`, APScheduler, Flask on `PORT` |
| `scraper.py` | Async Playwright fast/slow stock detection |
| `scheduler_jobs.py` | `AsyncIOScheduler` jobs (US/Eastern) |
| `sms.py` | Twilio REST API (requests) + opt-in flow |
| `admin.py` | Admin blueprint + `/twilio/inbound` webhook |
| `database.py` | SQLite (`data/willies.db`) |
| `templates/admin.html` | Admin UI |
| `static/style.css` | Admin styles |

---

## Troubleshooting

### Playwright / Chromium fails on Railway

- Confirm the Procfile runs `playwright install chromium` before `python main.py`.
- Check deploy logs for browser install errors. Playwright needs sufficient memory; upgrade the Railway plan if the container OOMs during scans.
- Error screenshots are saved to `logs/error_<timestamp>.png` when a scrape path fails.

### SMS not sending

- Verify all three Twilio env vars are set: `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER`.
- Check Railway logs for `[timestamp]` error lines from `sms.py`.
- Ensure the recipient status is **`active`** (replied `Y` to opt-in). Pending recipients do not receive stock alerts.
- Confirm **notifications are enabled** in the admin dashboard (`notifications_enabled` setting).

### Inbound SMS / opt-in not working

- Twilio webhook must be `POST` to `https://<host>/twilio/inbound` (no auth).
- Test with Twilio’s debugger or send `Y` from the recipient phone and watch Railway logs.
- Phone numbers must be E.164 (`+1...` for US).

### Cannot log in to `/admin`

- Default password is `changeme` on a fresh database.
- If you changed it and forgot, update the `settings` table: `admin_password` key, or delete `data/willies.db` to re-seed (loses all data).

### Scheduled checks not running

- `main.py` must be the process entry point (not `gunicorn` alone) so `start_scheduler()` runs.
- Checks are skipped when `notifications_enabled` is `false` in settings.
- Times are **US/Eastern** (`America/New_York`); account for DST in logs.

### Detection disagreement or errors

- **Disagreement** (fast vs slow paths differ): admin receives an SMS at `ADMIN_PHONE_NUMBER`; no stock alert goes to recipients.
- **3 consecutive errors**: admin receives an alert SMS; check `logs/` screenshots and Railway deploy logs.
- View recent results in the admin dashboard or `GET /admin/logs` (JSON, requires login).

### Database / recipients lost after redeploy

- Railway redeploys wipe the default filesystem. Mount a **volume** at `data/` or back up `data/willies.db` regularly.

---

## License

Private / internal use.
