# Google Calendar sign-in (F-45)

AayDocCapio can copy litigation deadlines into a Google Calendar so hearings,
reply dates and limitation dates appear on your phone. Google does not allow
ordinary app passwords for Calendar, so the app signs in with Google OAuth
instead.

You do **not** need to be a programmer. You create a small, free Google Cloud
project of your own, copy two values into the app, and sign in once with your
Google account. Nothing is uploaded to us: the sign-in reply goes straight to
the app on your own computer, and the tokens stay in the local encrypted vault.

> The app requests the `calendar.app.created` scope. That scope only lets it
> manage calendars the app itself creates. It cannot read your existing
> personal calendars. The `openid email` scopes are optional identity scopes
> used only to show which account is connected.

## Before you start

- A Google account (a normal Gmail account is fine).
- A web browser on the same computer as AayDocCapio.
- About five minutes.

## Step 1 — Create a Google Cloud project

1. Open <https://console.cloud.google.com/>.
2. At the top of the page, click the project selector and choose
   **New project**.
3. Name it something you will recognise, for example
   `AayDocCapio Calendar`, and click **Create**.
4. Make sure the new project is selected in the top bar before continuing.

Using your own project means the app never shares anyone else's Google quota,
and you can delete the project at any time to revoke everything.

## Step 2 — Enable the Google Calendar API

1. In the left menu choose **APIs & Services → Library**.
2. Search for **Google Calendar API**.
3. Open it and click **Enable**.

## Step 3 — Create a Desktop app OAuth client

AayDocCapio uses the desktop sign-in pattern: Google sends the reply to a
temporary address on your own computer (`http://127.0.0.1:<a free port>/`).
This is called a loopback redirect. It is the pattern Google recommends for
desktop programs.

1. Go to **APIs & Services → OAuth consent screen**.
2. Choose **External** as the user type and click **Create**.
3. Fill in the app name (for example `AayDocCapio`), your email address and
   the developer contact email. You can leave the optional fields blank.
4. Save and continue through the scopes and test-user steps. On the scopes
   step, click **Add or remove scopes** and add
   `https://www.googleapis.com/auth/calendar.app.created`.
5. On the **Test users** step, click **Add users** and add the Google account
   you will sign in with.
6. Go to **APIs & Services → Credentials**.
7. Click **Create credentials → OAuth client ID**.
8. Choose **Desktop app** as the application type. Do **not** choose
   "TVs and Limited Input devices": that type cannot request Calendar access.
9. Give it a name such as `AayDocCapio desktop` and click **Create**.
10. Copy the **Client ID**. If Google also shows a **Client secret**, copy that
    too. The app accepts a client secret but does not require one for a
    desktop client.

You can click **Download JSON** instead and keep the file somewhere safe; the
client ID and secret are inside it.

## Step 4 — Paste the values into AayDocCapio

1. Open **Settings → Calendar → Google Calendar**.
2. Paste the **Client ID** and the **Client secret** if you copied one. You
   can also click **Import JSON…** and choose the file downloaded from Google.
3. Click **Connect Google Account**.

Your browser opens the Google consent page. Choose the account you added as a
test user, review the permissions, and click **Allow**.

The browser then shows a short "You can close this window" page. Return to
AayDocCapio; the connected account email appears, and the app creates its
`AayDocCapio Litigation` calendar automatically. Click **Sync Now** to copy the
open deadlines. **Create / Repair** verifies or recreates that calendar later;
**New Calendar…** starts a fresh one without deleting the old one in Google.

The temporary local listener closes as soon as the reply arrives. If you leave
the consent page open for more than five minutes, the attempt times out; click
**Connect Google Account** again. The **Cancel Sign-in** button stops a waiting
attempt without saving anything.

Turn on **Sync automatically after a refresh** to keep the Google calendar up
to date without clicking **Sync Now**.

## The "Google hasn't verified this app" warning

Because the project is yours and has not gone through Google's public app
review, Google shows a warning before the consent screen. This is normal for a
personal project.

1. On the warning page click **Advanced**.
2. Click **Go to AayDocCapio (unsafe)**.
3. Continue and click **Allow**.

The "unsafe" wording only means Google has not reviewed the app publicly. Your
project, your client, your data.

If Google says the app is blocked or that access is restricted, the account you
are signing in with is not on the test-user list. Add it under
**OAuth consent screen → Test users**, then try again.

## Test users and the 100-user limit

An app in **Testing** mode can only be used by accounts listed as test users,
and Google limits the list to 100 accounts. That is plenty for a single
professional's own use. If you need more, you would have to publish the app in
Google Cloud, which is outside the scope of this guide.

Test-user grants expire after seven days while the app stays in Testing mode.
If the app reports that the account needs reconnecting, click **Connect Google
account** again. You do not need to recreate the client.

## What the app stores

Stored locally in the encrypted vault (`tax_vault.json`):

- client ID (plain, it is not a secret on its own)
- client secret (encrypted)
- refresh token and access token (encrypted)
- token expiry time
- account email
- the ID and name of the calendar the app created
- the map of events it created, so later syncs update or remove them

Tokens are never written to logs, and nothing is sent anywhere except
Google's own sign-in and Calendar servers. Clearing the client secret in
Settings removes the stored copy. The access token is refreshed automatically;
a refresh token is only issued when consent includes offline access, which the
app always requests.

## Privacy switches

On the same settings page:

- **Hide client details** writes only a neutral title such as
  "Hearing — due" instead of the client name.
- **Include PAN** adds the client PAN to the event description. It is off by
  default and should stay off on shared calendars.

Use these when the Google account is shared with a colleague, family member or
an assistant.

## Disconnecting

Click **Disconnect** in Settings. The app asks Google to revoke the refresh
token and clears the stored tokens, client secret and event map. The calendar
the app created stays in your Google account; delete it from Google Calendar
if you do not want it.

To remove everything at once, delete the Google Cloud project:
**IAM & Admin → Manage resources → select the project → Delete**. That
invalidates the client ID, secret and every token issued for it.

## Troubleshooting

| What you see | What it means | Fix |
|---|---|---|
| "Google hasn't verified this app" | Normal for a personal project in Testing mode | Advanced → Go to AayDocCapio (unsafe) → Allow |
| "Access blocked: this app's request is invalid" | The OAuth client is not a Desktop app client, or the client ID is wrong | Create a Desktop app client and paste its ID again |
| "Google did not allow access for this account" | The account is not a test user, or the workspace administrator blocked the scope | Add the account under Test users, or ask your workspace admin |
| Sign-in times out | The consent page was left open too long | Click Connect again |
| "Google rejected the sign-in" | The saved refresh token was revoked or expired | Click Connect again |
| The browser opens but the app does not react | A firewall is blocking the temporary local address | Allow the app through the firewall, or use another browser |
| Calendar events missing after a sync | The app creates its own calendar, separate from your personal one | In Google Calendar, enable the calendar named `AayDocCapio` |
