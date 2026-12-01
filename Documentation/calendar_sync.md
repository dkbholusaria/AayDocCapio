# Litigation Calendar Sync (CalDAV + ntfy)

F-45 connects the Litigation → Calendar tab to an external CalDAV calendar so
hearings, reply deadlines and limitation dates appear on a phone or another
computer. An optional **ntfy** channel pushes the same deadlines as phone or
desktop notifications and acts as a fallback when CalDAV is not set up or a
sync fails.

Three delivery channels:

| Channel | What it does | Best for |
|---|---|---|
| CalDAV calendar | Copies open deadlines into your own calendar | iCloud, Fastmail, Nextcloud, Yandex, custom servers |
| Google Calendar | Copies open deadlines into an app-created secondary Google calendar | Gmail / Google Workspace users |
| ntfy reminders | Push notification at 7 / 1 days before and on the day | Alerts without setting up a calendar; fallback when a calendar sync fails |

## What is synced

Only open deadlines are published:

- reply due
- hearing
- limitation

Replied, ignored, closed and satisfied items are removed from the external
calendar on the next sync, so the phone view matches the app.

Each event carries the client name, court/forum, case type, assessment year,
case reference, matter title, status, urgency and the deadline date. Push the
event into any CalDAV client and it shows the same details.

## Supported providers

| Provider | Username | Password |
|---|---|---|
| iCloud | Apple ID email | App-Specific Password from appleid.apple.com |
| Fastmail | Full email | App password from Settings → Privacy & Security |
| Yandex | Full Yandex email | App password from id.yandex.ru → Security |
| Nextcloud | Nextcloud login | Login password or app password |
| Custom | Server login | Server password or app password |

Google Calendar does **not** accept app-password CalDAV. Google is planned as a
separate OAuth integration; use iCloud, Fastmail, Nextcloud, Yandex or a custom
CalDAV server for now.

## Setup

1. Open **Settings → Calendar → Calendar Sync…** (or the **Sync calendar…**
   button on the Litigation → Calendar tab).
2. Pick the provider.
3. Enter the server address, username and app password.
4. Click **Test & Load**.
5. Choose an existing calendar, or click **Create** to make one named
   `AayDocCapio Litigation`.
6. Click **Save**, then **Sync Now**.

The first sync creates the events. Later syncs update changed events and remove
events that are no longer open.

## Automatic sync

Turn on **Sync automatically after a refresh** in the calendar dialog. The app
then syncs in the background whenever the Litigation hub refreshes. Manual
**Sync Now** always works, even with automatic sync off.

## Google Calendar

Google does not allow app-password CalDAV, so this channel uses Google OAuth.
You create a free Desktop app OAuth client in your own Google Cloud project
and paste its client ID and secret into **Settings → Calendar → Google
Calendar**. The app requests only `calendar.app.created`, creates a separate
`AayDocCapio Litigation` calendar, and never reads your personal calendars.

Full walkthrough: `Documentation/google_calendar_setup.md`.

## ntfy reminders (fallback)

ntfy is a free push service. It is not a calendar and cannot be subscribed to
as one; it delivers notifications, which makes it a good safety net when the
calendar channel is unavailable.

1. Install the **ntfy** app (Android, iPhone, desktop) and choose a topic name.
2. Open **Settings → Calendar → Calendar Sync… → ntfy Reminders**.
3. Enter the server (default `https://ntfy.sh`), the topic, and enable the
   channel.
4. Choose reminder lead times (7, 5, 3, 2, 1 days and the day itself) and a
   priority.
5. Click **Send Test Notification**, then **Save**.

**Topic privacy:** anyone who knows a public topic name can read it. Use a long
random name, or protect the topic with a login (username and password) or an
access token on a self-hosted or ntfy Pro account.

**Fallback behaviour:** when CalDAV is not connected, or an automatic sync
fails, the app sends the reminder and a daily digest through ntfy instead. Each
reminder is sent once per deadline and lead time; a digest is sent at most
once a day unless nothing has changed. Cancelling the checkbox
`Also push a digest when CalDAV sync fails` keeps ntfy for per-deadline
reminders only.

## Privacy and safety

- The app talks directly to the calendar provider you choose. No AayDocCapio
  server sits in the middle.
- The app password is encrypted in the local vault, the same way SMTP passwords
  are stored. The ntfy login or access token is encrypted the same way.
- ntfy notifications travel to the ntfy server you choose. Keep the default
  public server only with a hard-to-guess topic, or use your own server.
- Only events the app created are updated or deleted. Other events in the same
  calendar are left alone.
- The app never deletes a whole calendar.
- **Hide client name and case details** removes the client name and case
  reference from external events if the calendar is shared.
- **Include PAN** is off by default.

## Troubleshooting

| Message | Meaning |
|---|---|
| Rejected the username or app password | Use an app password, not the normal login, where the provider requires one |
| Could not find the calendar home | Check the server address; for Nextcloud it ends in `/remote.php/dav/` |
| No CalDAV calendar was found | Create a calendar in the provider first, or use **Create** |
| Choose a calendar before syncing | Select a calendar in the dialog and click Save |
