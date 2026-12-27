# Integrations

Everything here is optional. If a setting is missing, the Integrations page says "Not set up on this server" and the rest of the app works. Settings are environment variables, listed in [`.env.example`](../.env.example).

## Email notifications

Status: SMTP tested against a local mail server. Brevo is in use on the live application.

**SMTP** (local use, or a host that allows it): set `EMAIL_PROVIDER=smtp`, `EMAIL_FROM`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`. For a Gmail address, use `smtp.gmail.com`, port 587 and an [app password](https://support.google.com/accounts/answer/185833), never the account password.

**Brevo** (hosts that block SMTP, including Render's free plan): create an account at brevo.com, verify your sender address, create an API key, then set `EMAIL_PROVIDER=brevo`, `EMAIL_FROM` and `BREVO_API_KEY`. If the sender is a free address such as Gmail, Brevo replaces it with one of its own, so messages may look unfamiliar or land in spam. A domain you own avoids that.

The same provider sends password reset links.

Users confirm their address with a six-digit code before anything else is sent to it. A message is recorded as *accepted* only after the provider takes it. DocuSense does not say "delivered", because a mail server accepting a message doesn't prove it reached the inbox. Failures are retried after 5 and 30 minutes, then shown with the reason.

## Gmail import

Status: implemented and tested against a simulated Google. **Not yet authorised or tested with a live account.**

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project and enable the **Gmail API**.
2. Set up the OAuth consent screen (External) and add your own address as a test user.
3. Create an OAuth client of type *Web application* with the redirect URI `https://YOUR-ADDRESS/integrations/gmail/callback` (`http://localhost:8000/...` for local use).
4. Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `BASE_URL`.

The only permission requested is `gmail.readonly`, which Google classes as restricted. An app in testing mode works for the test users you list, and Google may ask them to reconnect regularly. Opening it to the public needs Google's verification.

The flow uses PKCE and a state check. Tokens are encrypted before storage. Messages are fetched only when the user presses Import. Disconnecting revokes the token at Google and can delete the imported emails.

## Calendar

Status: implemented, output tested. Not yet subscribed to from a live service.

A private link gives confirmed, open dates in iCalendar format. In Google Calendar: *Other calendars > From URL*. The calendar service must be able to reach the address, so this doesn't work with `localhost`. The link can be replaced or turned off. Single tasks can be downloaded as `.ics`.

## WhatsApp Business notifications

Status: implemented and tested against a simulated API. **Not yet tested with a live account.**

This sends template messages from a *business* number through Meta's official Cloud API. It can't read chats or send from a personal account.

1. Create a Meta app with WhatsApp, and note the phone number ID and a permanent token.
2. Get a **utility** template with one body variable approved, for example: `Reminder from DocuSense: {{1}}. Open the app for details.`
3. Set `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_TEMPLATE`, `WHATSAPP_APP_SECRET` and `WHATSAPP_VERIFY_TOKEN`.
4. Point the webhook at `https://YOUR-ADDRESS/webhooks/whatsapp` and subscribe to `messages`.

Users opt in explicitly and can stop at any time. A message becomes *delivered* only when Meta's signed webhook says so. Meta may charge per message.

## External language model

Set `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY` for any OpenAI-compatible service. Each user must also switch it on. The question and up to five passages are then sent. If the model fails, gives no citation or uses a number that isn't in the source, the quoted answer is used instead.
