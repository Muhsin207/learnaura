# Learn-Aura

A Flask tuition-center portal for attendance, chapter-wise recorded lessons, student progress, and WhatsApp updates.
By default, staff open prefilled chats in WhatsApp Business and tap Send; automatic delivery is
available through the official WhatsApp Business Cloud API. Requires Python 3.10+.

**Features:** attendance sessions with live totals · WhatsApp absence alerts · class-wide parent announcements · classes and
students (CSV import) · chapter video lessons and per-student watch reports · study documents · class-test marks · private student/parent portal · reports
with CSV export and print view · role-based access · student feedback and private complaints · profile
photos and contact details · mobile-friendly pages · password self-service · backups, health check,
Docker and CI.

## How the WhatsApp rule works

1. A teacher sees the current school-local time and their scheduled class. They can start attendance
   only during that class's timetable slot; the app opens or creates its sheet automatically. Teachers
   cannot create manual sessions or take attendance for another class or time.
2. In one transaction the app:
   - saves any marks on screen,
   - sets every student **left unmarked** to **absent** (flagged `auto`),
   - records the finalizer and locks the sheet.
3. By default, finalizing prepares an individual **Open WhatsApp** link for each absent student's
   guardian. Staff review each prefilled message and tap **Send** in WhatsApp Business; messages are
   not sent automatically in this mode.
4. For automatic delivery instead, configure `WHATSAPP_PROVIDER=cloud_api`. The app queues one
   message per absent student, sends after attendance commits, and logs failures for retry; WhatsApp
   outages never undo finalized attendance.
5. After the last scheduled class ends, an admin can finalize any remaining open sheets and send a
   daily attendance summary to each scheduled teacher's personal WhatsApp number. This requires the
   Cloud API and an approved one-variable daily-summary template.

> Interpretation used: "not marked" = marked absent **or** left blank at finalize. Late students are
> treated as present and are not messaged. The rule lives in one place:
> `queue_absence_notifications` in `app/notifications/service.py`.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export SECRET_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")
flask --app run create-user            # creates the first admin (prompts for a password)
python run.py                          # http://127.0.0.1:5000
```

Then: add a class (or **Students → Import CSV**) → have an admin assign its teacher and periods in
**Timetable** → teachers use **Take attendance** during the currently scheduled period.

By default `WHATSAPP_PROVIDER=click_to_chat`: finalizing a sheet prepares links to open the guardian
chats in WhatsApp Business; staff must tap **Send** for each message. The browser/device must be
signed in to the tuition's WhatsApp Business account. This does not require Meta API credentials and
does not report delivery status. End-of-day teacher summaries are only available with
`WHATSAPP_PROVIDER=cloud_api`; `WHATSAPP_PROVIDER=console` logs test messages without sending.

## Screens

| Screen | Who | What it does |
|---|---|---|
| Dashboard | everyone | Today's sessions, finalized present/absent chart, open sessions; teachers see only timetable-allocated classes and their schedule; admin also sees teacher contacts and open complaints |
| Attendance | view / mark / finalize | Teachers can take attendance only for the currently scheduled class; admins can create sessions and finalize the day |
| Students | view / add / manage | Search; teachers can add; admins can edit, deactivate, and **Import CSV** |
| Classes | manage | Add classes, see student counts |
| Timetable | admin / teacher | Admins assign classes and schedule periods; teachers see only their own timetable |
| Study materials | admin / teacher | Upload class-scoped PDF, DOCX, JPG, or PNG documents |
| Video lessons | admin / teacher | Upload recorded, chapter-wise MP4/WebM lessons and optional PDFs; review class and per-student watch progress |
| Class tests | admin / teacher | Enter marks as drafts, then publish to linked portal accounts |
| Online tests | admin / teacher; students take them | Schedule class-specific multiple-choice quizzes with a duration, publish them to the student portal, and review scores and attempt status |
| Notifications | admin / teacher; linked portal accounts | Send in-app class announcements; admins configure automatic updates; students and parents see updates in a prominent portal feed |
| Student / parent portal | linked accounts | View that student's class materials, on-demand lessons, attendance, published marks, and relevant notifications; students can take scheduled online tests |
| Portal access | admin | Send one-time student and parent account setup links |
| Reports | everyone with attendance access | Per-student % for a date range and class; **Export CSV**, **Print** |
| WhatsApp log | admin | Delivery status and retries when using the Cloud API |
| Parent messages | admin | Class announcements when using the Cloud API |
| Users | admin | Create/deactivate accounts; maintain staff phone, email, and photo |
| Feedback | admin / teacher; student replies | Teachers/admins ask questions; only admin/principal can review replies |
| Complaints | student submits; admin/principal reviews | Students see their own complaints; staff other than admin cannot view them |
| Password | everyone | Change your password or request a WhatsApp reset code |

Sign-in pages use a local arithmetic CAPTCHA and adapt to mobile screens. This lightweight check
discourages simple automated attempts but is not a substitute for rate limiting or a stronger CAPTCHA
service. Student and parent sign-in remain separate at `/portal/student/login` and
`/portal/parent/login`.

## Importing students (CSV)

Students → **Import CSV**. Columns: `class, roll_no, name, guardian_phone` (+ optional `guardian_name`);
download the template on that page. Rules: missing classes are created; students that already exist
(same class and roll number) are skipped, so re-uploading is safe; **if any row is invalid nothing is
imported** and every problem is listed. In Excel, format the phone column as **Text** and save as
**CSV UTF-8**. Limit: 2000 rows / 1 MB per file.

## Study materials, class tests, and portal accounts

Teachers and admins can upload class materials in PDF, DOCX, JPG, or PNG format (10 MB maximum).
Files are stored outside the public static directory and are only served to staff or portal accounts
linked to students in that class.

From **Video lessons**, teachers and admins can publish pre-recorded MP4/WebM lessons (up to 180 minutes),
organized by class, subject, and chapter, with an optional PDF handout (10 MB maximum). Video files are
stored privately beside the database in `study_videos/`; the configurable upload limit is 2 GB by default
(`STUDY_VIDEO_MAX_BYTES`). Students can watch on demand, save private chapter notes, and see their own
progress. Playback progress is reported while the page is visible and the video is playing. Staff reports
show each active student's watched time and furthest progress. Completion is recorded after at least 80%
of the lesson has been watched and the student reaches its final 10%. This module does not create live
classes. Back up `study_videos/` along with the database and `study_documents/`. If deployed behind a
reverse proxy, configure its request-body limit to allow the chosen video upload size.

Create a class test with a subject, title, date, and maximum marks. Save student marks as a draft;
publishing requires a mark for every active student. Published marks are read-only and appear only
to that student's linked portal accounts.

For online tests, open **Online tests**, create a class-specific draft, add multiple-choice questions,
set its scheduled start and duration, and publish it when ready. Students in that class receive an
in-app update and can take each published quiz once from the **Online tests** tab in their student
portal. The start time and deadline are checked by the server; leaving the test tab or fullscreen
ends the active attempt and records a zero. This browser monitoring is best-effort and cannot prevent
switching applications or devices. Scores and attempt status are available to staff, and parents see
result or missed-test notifications. Correct answers are not exposed in the student quiz or results
view.

The **Notifications** area shows recent in-app updates to staff and portal users. Admins can choose
which automatic notification types are enabled from **Notification settings**. Teachers and admins
can send in-app class announcements without using WhatsApp; parent accounts receive only their
child's attendance and test-related updates.

Student and parent accounts are separate. From **Portal access**, an admin sends a one-time setup
link for each account type to the student's stored guardian WhatsApp number. The recipient chooses
a username and password. Links expire after `PORTAL_INVITE_HOURS` (24 by default); sending another
invite invalidates the previous unused link for that account.

Admins can also open **Timetable** to assign classes to teachers by adding weekday, time, subject,
and room entries. A teacher's allocated classes are the classes listed in their timetable. Teachers
see only those classes and their own schedule on the dashboard; only admins can add or remove
timetable entries. If a teacher is already assigned during an overlapping time, the admin must
confirm **Schedule anyway** before saving the additional assignment.

After the final timetable period of the day ends, the admin dashboard offers **Finalize day &
WhatsApp teachers**. It finalizes every still-open attendance sheet (unmarked students become absent),
dispatches queued guardian alerts, and sends each scheduled teacher an individual summary to the
phone number in that teacher's staff profile. Set `WHATSAPP_TEACHER_DAILY_TEMPLATE_NAME` to an
approved Cloud API template with one body variable (`{{1}}`) for the report. Teachers must have a
valid personal WhatsApp number in their staff profiles and have opted in to receive these updates.
Retryable teacher delivery failures are kept in the outbox and can be retried by submitting the
end-of-day action again; already-sent reports are not sent twice. Correct a missing/invalid staff
phone number before retrying.

After setup, students sign in at `/portal/student/login` and parents at `/portal/parent/login`.
Each sign-in page accepts only its matching account type. The old `/portal/login` address redirects
to the student sign-in page. The permanent student and parent links are shown on the staff
**Portal access** page.

One sign-in remains active across that account's portal pages; it is not necessary to sign in again
for each feature. Staff, student, and parent sessions refresh on use and expire after 30 days without
activity. Local runs without `SECRET_KEY` keep a generated signing key in the ignored `instance/`
folder so app restarts do not end sessions; production deployments should set a stable `SECRET_KEY`
environment variable. Sign out on shared devices.

To send invitations, configure `WHATSAPP_PROVIDER=cloud_api`, the normal Cloud API credentials, and
an approved invitation template in Meta. Set `WHATSAPP_PORTAL_INVITE_TEMPLATE_NAME` to a template
whose body has one variable (`{{1}}`) for the setup URL, and set `PORTAL_BASE_URL` to the app's public
HTTPS address. Invite sending is disabled for the console provider. Both student and parent setup
links are sent to the guardian number.

## Password recovery, profiles, and student voice

Password recovery matches the username and registered phone before sending a six-digit OTP to
WhatsApp. Staff use their profile phone; parents use the student's guardian phone; students use their
own phone when saved, otherwise the guardian phone. Configure `WHATSAPP_PROVIDER=cloud_api`, the
Cloud API credentials, `WHATSAPP_PASSWORD_RESET_TEMPLATE_NAME`, and optionally
`WHATSAPP_PASSWORD_RESET_TEMPLATE_LANG` and `PASSWORD_RESET_OTP_MINUTES`. The approved utility
template must contain one body variable (`{{1}}`) for the code. Without this configuration, recovery
is disabled and users should contact the administrator. The app does not send OTPs through the
console provider.

Admin/principal and teacher accounts can publish feedback questions. Only student accounts can
respond; only admin/principal accounts can review responses. Students can submit private complaints
and see their own submissions; only admin/principal accounts can review or update them. Parents and
teachers cannot open student feedback or complaint pages.

Staff and student profile photos are private, stored outside the static directory beside the database
in `profile_photos/`, and served only through permission-checked routes. Back up this directory along
with the database and `instance/study_documents/`.

The sign-in background is a locally served campus image sourced from [Unsplash](https://unsplash.com/),
under the [Unsplash License](https://unsplash.com/license). Source image:
[`photo-1562774053-701939374585`](https://images.unsplash.com/photo-1562774053-701939374585).

## Reports

Only **finalized** sessions count; late counts as attended. Students under `LOW_ATTENDANCE_PERCENT`
(default 75) are highlighted. Exports neutralise spreadsheet formulas (`=`, `+`, `-`, `@`).

## Roles (module-based access)

Permissions are `<module>.<action>`; roles are bundles of them (`app/security.py`).

| Permission              | admin | teacher | viewer |
|-------------------------|:-----:|:-------:|:------:|
| students.view           |  ✔    |  ✔      |  ✔     |
| students.add            |  ✔    |  ✔      |        |
| students.manage (incl. classes, CSV import) | ✔ | | |
| study.manage            |  ✔    |  ✔      |        |
| marks.manage            |  ✔    |  ✔      |        |
| portal.manage (send invitations) | ✔ | | |
| attendance.view (incl. reports) |  ✔ | ✔ | ✔ |
| attendance.mark         |  ✔    |  ✔      |        |
| attendance.finalize (prepares WhatsApp links or sends via API; teachers limited to today's timetable) | ✔ | ✔ |        |
| notifications.view / send |  ✔  |         |        |
| notifications.in_app / configure | ✔ |       |        |
| announcements.send | ✔ | ✔ | |
| users.manage            |  ✔    |         |        |
| feedback.manage         |  ✔    | ✔       |        |
| feedback.responses      |  ✔    |         |        |
| complaints.view         |  ✔    |         |        |

## Sending real WhatsApp messages

Uses Meta's WhatsApp Business **Cloud API**. Set `WHATSAPP_PROVIDER=cloud_api`, `WHATSAPP_TOKEN`,
`WHATSAPP_PHONE_NUMBER_ID` (see `.env.example`).

- Sign in to [Meta for Developers](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started),
  create an app using the WhatsApp use case, then use **API Setup** to connect a WhatsApp Business
  account and get the phone number ID and a temporary test token. Add a test recipient there.
- Create and get approval for the message templates before sending messages outside the 24-hour
  customer-service window. Use the template name and language exactly as shown in WhatsApp Manager.
- For a local PowerShell run, set these in the same terminal before `python run.py` (enter the token
  locally; never commit it or paste it into chat):

  ```powershell
  $env:WHATSAPP_PROVIDER = "cloud_api"
  $env:WHATSAPP_TOKEN = "<Meta access token>"
  $env:WHATSAPP_PHONE_NUMBER_ID = "<Meta phone number ID>"
  $env:WHATSAPP_BROADCAST_TEMPLATE_NAME = "<approved one-variable template name>"
  $env:WHATSAPP_BROADCAST_TEMPLATE_LANG = "en"
  $env:WHATSAPP_TEACHER_DAILY_TEMPLATE_NAME = "<approved one-variable daily summary template>"
  $env:WHATSAPP_TEACHER_DAILY_TEMPLATE_LANG = "en"
  python run.py
  ```

- Messages to guardians are business-initiated, so Meta requires an **approved message template**.
  Create one in Meta Business Manager with three body variables, e.g.
  `Dear parent, {{1}} of {{2}} was marked absent on {{3}}. Please contact the school if unexpected.`
  and put its name in `WHATSAPP_TEMPLATE_NAME`. Without a template the app sends plain text, which
  WhatsApp only delivers inside a 24-hour customer-reply window (so it will usually fail).
- Check Meta's current rules on recipient opt-in and pricing before going live.
- **Not verified:** the request format follows Meta's published API reference, but it has **not** been
  tested against a real WhatsApp Business account. Test with one number first.

For class announcements, configure `WHATSAPP_BROADCAST_TEMPLATE_NAME` with a separate approved
template whose body contains one variable (`{{1}}`) for the announcement text. Set its language with
`WHATSAPP_BROADCAST_TEMPLATE_LANG`. Without this template the app sends plain text, which is only
deliverable during WhatsApp's 24-hour customer-service window. Only send announcements to parents
who have opted in to WhatsApp messages; deliveries and retryable failures appear under **Parent
messages**.

The app currently defaults to Graph API `v27.0`; override `WHATSAPP_API_VERSION` only if Meta's
dashboard or documentation directs you to another supported version. Test first with a small class
whose guardian numbers are added as Meta test recipients.

For large classes, cron `flask --app run send-pending` to deliver anything that did not fit in the
web request's time budget (`DISPATCH_TIME_BUDGET_SECONDS`).

## Production

**Option A: Docker (recommended)**

```bash
export SECRET_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")
docker compose up -d --build
docker compose exec web flask --app run create-user
```
The database lives in the `attendance-data` volume. Put it behind an HTTPS reverse proxy
(Caddy, nginx, a cloud load balancer) and set `SESSION_COOKIE_SECURE=1`.

**Option B: plain server** - set `SECRET_KEY` and `SESSION_COOKIE_SECURE=1`, then
`gunicorn "app:create_app()"`. SQLite suits a single school: run **one machine**.

**Option C: GitHub + Render**

1. Create a **private** GitHub repository. Install Git for Windows if needed, then from this
   project folder run:

   ```powershell
   git init -b main
   git add .
   git commit -m "Prepare Learn Aura for deployment"
   git remote add origin https://github.com/Muhsin207/Learn-Aura.git
   git push -u origin main
   ```

   `.gitignore` excludes `.env`, the local database, instance uploads, and development caches.
   Never commit student records, uploaded files, or API tokens.
2. In Render, choose **New → Blueprint**, connect that private repository, and apply `render.yaml`.
   It builds the existing Dockerfile, uses `/health` for health checks, enables HTTPS cookies, and
   generates `SECRET_KEY`. Render's `RENDER_EXTERNAL_URL` is used for portal invitation links;
   set `PORTAL_BASE_URL` in the service environment if you later use a custom domain.
3. Review the price before applying: the configuration uses Render's paid `0.5c-512mb` web plan
   and a 1 GB persistent disk. Render's free filesystem is temporary and would lose the SQLite
   database and uploaded documents/videos/photos on redeploy. The disk is attached to one instance,
   so keep the service at one instance.
4. After the first deploy, open the service's **Shell** and create the first administrator with
   `flask --app run create-user`. Configure optional WhatsApp credentials only in Render's
   environment settings, never in the repository. Pushes to `main` trigger automatic deploys.

The Render service starts with a **new, empty database**; the ignored local `instance/` database is
not uploaded to GitHub. If you need existing student records, back up and transfer them securely
before switching users to the hosted service.

**Backups** (the database holds student and guardian phone numbers - protect the copies):

```bash
flask --app run backup                      # instance/backups/attendance-<time>.sqlite3, keeps newest 14
flask --app run backup --to /safe/place/a.sqlite3
```
Run it daily from cron and copy the files off the machine. Study documents are stored separately in
`instance/study_documents/`; include that directory in backups as well.

**Monitoring:** `GET /health` returns `{"status":"ok"}` (503 if the database is unreachable).

**Other:** forgot a password? `flask --app run reset-password` (also clears a lockout). Accounts lock
for 15 minutes after 5 consecutive failed logins. Pages are served with a strict
Content-Security-Policy and load nothing from third parties.

## Layout

```
app/
  __init__.py        application factory, /health
  config.py          environment-driven settings
  db.py, schema.sql  SQLite access and schema
  security.py        login, roles/permissions, CSRF, security headers (incl. CSP)
  auth/ dashboard/ students/ attendance/ reports/ notifications/ study/ portal/ users/    one blueprint per module
  students/importer.py        CSV import rules
  study/routes.py             private class documents and draft/published marks
  portal/routes.py            one-time invitations and linked student/parent views
  reports/service.py          report queries
  attendance/service.py       business rules (marking, finalizing)
  notifications/service.py    queue + delivery with retries
  notifications/whatsapp.py   console and Cloud API providers
  cli.py             create-user, reset-password, send-pending, backup
  static/            style.css (theme), app.js (no inline scripts)
tests/                   tests for the features above
Dockerfile, docker-compose.yml, .github/workflows/ci.yml
```

Run the tests: `python -m unittest discover -s tests -v`

## Known limitations

- No guardian opt-in field yet and no audit log of changes (good next steps).
- Parent and student accounts are linked separately per student; both invitations go to the
  guardian phone on file.
- Sending is synchronous within the request, bounded by the time budget above; there is no
  background worker (use the `send-pending` cron for big classes).
- If the process dies between a successful send and recording it, that one message may be re-sent
  after the 10-minute stale-claim window.
