# Dummy API for the web UI

A local stand-in for the Gold Layer REST API. It returns the same `/v1` routes and typed `blocks` the web client renders. There is no model, database, or Fabric connection. Memory resets when the process stops.

Share this folder on its own. It does not need the rest of the repo.

## Run

macOS / Linux:

```bash
chmod +x run.sh
./run.sh
```

Windows:

```powershell
.\run.ps1
```

Then open:

- API: http://127.0.0.1:8090
- Which message returns which screen: http://127.0.0.1:8090/dummy/scenarios
- Interactive docs: http://127.0.0.1:8090/docs

Point the web app’s API base URL at `http://127.0.0.1:8090`.

## Auth

```http
POST /auth/dev-token
Content-Type: application/json

{"user_id": "ui-dev"}
```

Send the returned `access_token` as `Authorization: Bearer …` on every `/v1` call. Any non-empty bearer token is accepted. `/health` and `/ready` need no token.

## Chat

`POST /v1/sessions/{id}/messages` with `{"text": "..."}` streams Server-Sent Events: several `progress` events, one of `answer` / `clarification` / `not_documented` / `error`, then `done`. The terminal event includes `payload` (`payload_version` `1.0` and `blocks`).

A session named **Agreement prices** (`sess_demo`) is already loaded, with one answered turn, so history, results, and downloads work before the first message.

| Type this | You get |
|---|---|
| anything else | **random** answer type (see below) |
| random / surprise me | random answer type, even with `DUMMY_RANDOM=0` |
| text / explain … | plain text answer only (Markdown) |
| show a table | text + 3-row price table |
| empty / no rows | text + `EMPTY_RESULT` warning notice |
| how many agreements | scalar card |
| rebate on agreement 0000012345 | record |
| list the products | list |
| revenue by agreement | table (10 of 214), bar chart, “all rows in Excel?” |
| yes | Excel download for the previous table |
| what is the price of SKU 100001 | clarification; answer with `POST .../resume` `{"answer":"Agreement"}` |
| draft an email to the sales team | email card |
| export a pdf | PDF download (`powerpoint` returns pptx) |
| what is churn | not documented |
| margin accretive | unavailable locally |
| fail this | error |
| show a heatmap | unknown block, for the fallback renderer |

See `examples.json` for block shapes. Show each value’s `d`. Keep `v` for charts and downloads.

## Random answers

A message that matches none of the phrases above gets a random answer type. Send the same message a few times and you will see a mix: plain text, text + table, table + chart + Excel offer, scalar card, record, list, email, clarification, file download, empty result, not documented, unavailable, error, and an unknown block. Normal answers come up more often than failures.

- Each chat response has an `X-Dummy-Scenario` header (exposed through CORS) naming the scenario that was picked. The server console logs it too.
- `DUMMY_SEED=42 ./run.sh` makes the sequence repeat run to run, which helps for screenshots and e2e tests.
- `DUMMY_RANDOM=0 ./run.sh` turns it off: unmatched messages always get text + 3-row table.

On Windows: `$env:DUMMY_SEED=42; .\run.ps1`.

## UI handoff

Use Python 3.10+ with pip and internet access on first launch. Run the startup script from this folder. Keep the server local. All users share the same in-memory sessions. Use synthetic data only.

Open examples.json to inspect 18 sample requests and their ordered SSE events offline. IDs and download URLs in the examples belong to a temporary session. Use live responses for downloads. CSV and Excel contain sample data. PDF and PowerPoint downloads are placeholders for testing the download flow and cannot be opened as documents.

With the server running, use a second terminal to run the smoke test. It creates and deletes a temporary session and prints sample JSON.

```sh
python3 check.py
```

On Windows use `python check.py`. To test a dev proxy, pass its base URL as the first argument. For the original React client, run `NL2SQL_API_URL=http://127.0.0.1:8090 npm run dev` from web after npm ci. The client is optional and is excluded from the handoff.
