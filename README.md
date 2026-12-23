# Inbound Desk

My portfolio has a contact form. Inbound Desk decides what each message is about, looks up the sender's company, saves them to HubSpot, and tells me when it matters.

![The overview page, showing leads by category, using made-up data](docs/overview.png)

## What happens to a message

```mermaid
flowchart LR
    Form[Contact form] -->|signed request| API[FastAPI]
    API --> DB[(PostgreSQL)]
    DB --> Worker
    Redis[(Redis)] <--> Worker
    Worker --> Rules[Sort the message]
    Worker --> Apollo[Look up the company]
    Worker --> Alert[Email, or Slack if email fails]
    Worker --> HubSpot[Save the contact]
```

| Category | When | Alert |
| --- | --- | --- |
| Job offer | Hiring, a role or an interview | Yes |
| Paid project | Freelance or contract work, rates or a budget | Yes |
| Networking | Connecting, advice or collaboration | No |
| Manual Review | Unclear, fits two kinds of work, or reads like a sales pitch | Yes |
| Disqualified | Only when I choose it | No |

![A job offer with the matched phrases highlighted, using made-up data](docs/lead.png)

## Design choices

- **Nothing accepted is lost.** A lead is saved to PostgreSQL before the sender gets a reply. Redis only wakes the worker, so losing it causes a delay and no lost leads.
- **Duplicates and crashes are safe.** Each form submission has a unique ID. A worker holds a lead for 60 seconds at a time, and an attempt number stops a stalled worker from overwriting newer results.
- **Only HubSpot can fail a lead.** It is retried three times and then shown with a Retry button. A failed company lookup or alert never holds a lead up.
- **Sorting is explainable.** Fixed phrase rules decide the category, and the console highlights the words that matched. Unclear messages wait for me instead of being guessed.
- **My decision is kept beside the original one.** Changing a category updates HubSpot and leaves the first result visible.
- **Strangers write the input.** Requests are signed, and text is never treated as markup. An existing HubSpot contact keeps its name and company, because anyone can type any email address into a form.

## Try it

The demo uses fictional people and companies. It needs no accounts and contacts no outside service. You need Python 3.15 and the PostgreSQL and Redis programs.

```powershell
python -m pip install -r requirements.txt
python run_demo.py
```

It opens the console and prints the password. Select **Send test lead** a few times: each click shows a different path, including a retry and a failure.

## Run it for real

Put these in `.env`:

| Setting | Value |
| --- | --- |
| `DATABASE_URL` | PostgreSQL connection |
| `REDIS_URL` | Redis connection, such as `redis://127.0.0.1:6379/0` |
| `CONSOLE_PASSWORD` | At least 16 characters |
| `WEBHOOK_SECRET` | At least 32 characters. The website signs its requests with it. |
| `APOLLO_ENABLED`, `APOLLO_API_KEY` | `1` and a key, for company lookups |
| `APOLLO_CREDIT_BUDGET` | Most lookups to ever make, from 0 to 30. Defaults to 10. |
| `HUBSPOT_ENABLED`, `HUBSPOT_ACCESS_TOKEN` | `1` and a token that can read and write contacts |
| `RESEND_API_KEY`, `ALERT_EMAIL` | For email alerts |
| `SLACK_WEBHOOK_URL` | For Slack alerts |

Only the first four are required. HubSpot also needs one single-line text field on contacts, named `inbound_desk_category`.

```powershell
python -m inbound_desk.worker init-db
python run_live.py
python -m inbound_desk.send_lead --name "Test Person" --email test@example.com --message "Hello"
```

`run_live.py` starts Redis if needed, the API and the worker. Run `send_lead` in a second terminal.

## Sending leads from a website

Send this from the website's server, never from the browser, because the secret must stay private.

```
POST /v1/sources/website/leads
Content-Type: application/json
X-Timestamp: <Unix time in seconds>
X-Signature: <hex HMAC-SHA256 of "<timestamp>.<body>" using WEBHOOK_SECRET>

{"event_id": "unique-id", "name": "...", "email": "...", "company": "Self employed", "message": "..."}
```

`202` means saved. Repeating the same `event_id` returns `200` without creating a second lead, so it is safe to try again after a timeout. [send_lead.py](inbound_desk/send_lead.py) is a working example.

## Hosting

`render.yaml` sets up a free web service and a free Redis-compatible store on Render, with the database on Supabase. `RUN_WORKER=1` runs the worker inside the web service, because the free plan has no separate one. The service sleeps after 15 quiet minutes and takes about a minute to wake, so the website should allow for a slow first reply and try again.

## Limits

- The phrase rules only understand English. Other languages go to Manual Review.
- They sort 43 of the 46 messages in [tests/messages.txt](tests/messages.txt) correctly, and the other 3 go to Manual Review. I wrote both the rules and the messages, so real messages will do worse.
- There is one password and one user.
- Messages are kept until they are deleted by hand.

## Tests

```powershell
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
$env:TEST_DATABASE_URL = "postgresql://..."   # a throwaway database
$env:TEST_REDIS_URL = "redis://..."           # a throwaway Redis
python -m pytest -q
```

Tests that need PostgreSQL or Redis are skipped without those settings. The browser tests run the real API, worker and console together.
