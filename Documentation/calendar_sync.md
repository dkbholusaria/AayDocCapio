# Litigation Calendar Sync (CalDAV)

F-45 connects the Litigation → Calendar tab to an external CalDAV calendar so
hearings, reply deadlines and limitation dates appear on a phone or another
computer.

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

## Privacy and safety

- The app talks directly to the calendar provider you choose. No AayDocCapio
  server sits in the middle.
- The app password is encrypted in the local vault, the same way SMTP passwords
  are stored.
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
