# Checker

Checker monitors HTTP endpoints and sends **Telegram alerts** when a check fails and when the service recovers.

![A watchdog on my MacBook calls GET /health on the Mac mini, which checks three internet servers over HTTP.](checker-setup.png)

In this setup, the **Mac mini** runs Checker in Docker around the clock. It checks each server's HTTP status and, optionally, its response body.

**Who watches the Mac mini?** My MacBook runs a second copy of Checker as a watchdog. A [cron job](#cron-mode-without-docker) checks the mini's [`/health` endpoint](#health-endpoint) every five minutes. If Checker stops responding or a check loop stalls, the MacBook sends its own Telegram alert.

When the MacBook sleeps, only the watchdog pauses. The Mac mini keeps checking the servers.

## Features

- ✅ Configurable endpoints, intervals, and timeouts via `urls.json`
- 🔴 Telegram alert on failure (status code mismatch or body mismatch)
- 🟢 Telegram alert on recovery (when a previously failing check passes again)
- JSON deep-compare for response body validation (key order tolerant)
- Per-endpoint flags for lightweight status-only checks and minimal alert messages
- 🔕 Silence alerts from Telegram until the endpoint recovers (button or `/silence`)
- Cron mode (`check-once.sh`) for running without Docker, e.g. as a watchdog on a second machine
- `GET /health` endpoint so a watchdog can verify the checker itself is alive

---

## Project Structure

```
Checker/
├── checker.py          # Core async health checker
├── check-once.sh       # Cron wrapper: checks once and exits (no Docker)
├── requirements.txt    # Python dependencies (httpx and python-dotenv)
├── Dockerfile
├── docker-compose.yml
├── urls.json           # Endpoint configuration
├── urls.watchdog.example.json  # Example config for a watchdog on a second machine
├── .env                # Your Telegram credentials (gitignored)
└── .env.example        # Template for .env
```

---

## Setup

### 1. Prerequisites

- [Docker](https://docs.docker.com/get-docker/) with the Compose plugin

### 2. Configure endpoints

Edit `urls.json`:

```json
{
  "check_points": [
    {
      "name": "My API",
      "url": "https://example.com/health",
      "method": "GET",
      "interval": 60,
      "timeout": 10,
      "expected_status_code": 200,
      "expected_response_body": "{\"status\":\"ok\"}",
      "just_check_status": false,
      "just_send_status": false
    }
  ]
}
```

| Field | Required | Description |
|---|---|---|
| `name` | ✅ | Display name in logs and Telegram alerts |
| `url` | ✅ | Endpoint URL to check |
| `method` | ✅ | HTTP method (`GET`, `POST`, …) |
| `interval` | ✅ | Seconds between checks |
| `timeout` | ✅ | Request timeout in seconds |
| `expected_status_code` | ✅ | Expected HTTP status code |
| `expected_response_body` | ❌ | Optional. JSON string to deep-compare against response. Omit to skip body check. |
| `just_check_status` | ❌ | `true` → ignore `expected_response_body`, only check status code. Default: `false` |
| `just_send_status` | ❌ | `true` → Telegram alert only shows the status code, no body. Default: `false` |

### 3. Set up Telegram

#### a) Create a bot

1. Open Telegram and search for **@BotFather**
2. Send `/newbot` and follow the prompts
3. Copy the **API token** you receive (format: `1234567890:ABCdef...`)

#### b) Get your chat ID

1. Start a conversation with your new bot — search for it by username and send `/start`
2. Run this command (replace `<TOKEN>` with your bot token):

```bash
curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates" | python3 -m json.tool
```

3. Find the `"chat"` object in the response and copy the `"id"` value:

```json
"chat": {
  "id": 123456789,   ← this is your TELEGRAM_CHAT_ID
  ...
}
```

#### c) Create your `.env` file

```bash
cp .env.example .env
```

Then edit `.env`:

```env
TELEGRAM_BOT_TOKEN=1234567890:ABCdefGHIjklMNOpqrSTUvwxYZ
TELEGRAM_CHAT_ID=123456789
# Optional: false = only send alerts, never read button presses/commands
# TELEGRAM_COMMANDS=true
# Optional: port for GET /health; 0 disables it
# HEALTH_PORT=8080
```

### 4. Run

```bash
docker compose up -d
```

---

## Usage

```bash
# Start (detached)
docker compose up -d

# Tail logs
docker compose logs -f checker

# Stop
docker compose down

# Rebuild after editing checker.py
docker compose up -d --build
```

> **Note:** Changes to `urls.json` only require a container restart (`docker compose restart checker`), not a full rebuild.

---

## Silencing Alerts from Telegram

While an endpoint is down you get an alert on every check. To stop that (e.g. at night):

- Tap **🔕 Silence until recovery** under an alert → that endpoint stays quiet
- Send `/silence` → all currently failing endpoints stay quiet

Checks keep running and logging. As soon as the endpoint passes again you get the 🟢 recovery message and the silence ends automatically. The next failure alerts you again.

| Command | Effect |
|---|---|
| `/silence` | Silence all failing endpoints until they recover |
| `/unsilence` | Lift all silences |
| `/status` | Show 🟢 / 🔴 / 🔕 for every endpoint |

Only messages from `TELEGRAM_CHAT_ID` are accepted. The checker uses long polling (`getUpdates`), so no webhook or open port is needed.

> **One bot token, one reader.** Telegram delivers updates to only one poller per bot. If two checker instances share a bot token, give the second one `TELEGRAM_COMMANDS=false` (alerts only), or create a separate bot for it.

In Docker mode, silences live in memory and are reset on restart.

---

## Health Endpoint

In Docker mode the checker serves `GET /health` on port `8080` (change with `HEALTH_PORT` in `.env`, `0` disables it).

| Response | Meaning |
|---|---|
| `200 {"status": "ok"}` | Every endpoint loop has completed a check recently |
| `503 {"status": "stale"}` | At least one loop hasn't checked for longer than `2 × interval + timeout + 30s` (hung) |
| no answer | Checker or server is down |

It only reports whether the checker is working, not whether the watched endpoints are up, and it exposes no endpoint names. To disable it in Docker, also remove the `ports:` section from `docker-compose.yml`.

---

## Cron Mode (without Docker)

`check-once.sh` checks every endpoint once and exits. It's meant for cron, e.g. on a second machine that watches this server ("checker for the checker").

```bash
git clone <repo> Checker && cd Checker
cp .env.example .env              # bot token + chat id
cp urls.watchdog.example.json urls.watchdog.json   # set YOUR-SERVER, add more endpoints if you like
./check-once.sh urls.watchdog.json   # first run creates .venv and installs dependencies
```

Then add it to `crontab -e`:

```cron
*/5 * * * * /path/to/Checker/check-once.sh urls.watchdog.json >> /path/to/Checker/check-once.log 2>&1
```

- Needs Python 3.9+. If cron picks up the wrong `python3`, set `PYTHON=/path/to/python3` in front of the command.
- State (which endpoints are failing or silenced) is stored in `urls.watchdog.state.json`, so 🟢 recovery messages and silencing work across runs.
- Button presses and commands are picked up on the **next** run, so up to 5 minutes later.
- No startup/shutdown messages are sent in this mode.
- `interval` in the config is ignored; cron sets the rhythm.

---

## Telegram Alert Examples

![Telegram conversation showing an HTTP 502 alert followed by an HTTP 200 recovery](screen.jpg)

**Failure:**
```
🔴 My API
URL: https://example.com/health
Status: expected 200, got 503

Response body:
{"error":"service unavailable"}
```

**Recovery:**
```
🟢 My API is back up
HTTP Status Code: 200
```
