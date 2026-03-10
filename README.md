# Checker

A lightweight, Dockerized Python service that periodically pings HTTP endpoints and sends **Telegram alerts** when something goes wrong — and again when it recovers.

![Screenshot](screen.jpg)

## Features

- ✅ Configurable endpoints, intervals, and timeouts via `urls.json`
- 🔴 Telegram alert on failure (status code mismatch or body mismatch)
- 🟢 Telegram alert on recovery (when a previously failing check passes again)
- JSON deep-compare for response body validation (key order tolerant)
- Per-endpoint flags for lightweight status-only checks and minimal alert messages

---

## Project Structure

```
Checker/
├── checker.py          # Core async health checker
├── requirements.txt    # Python dependencies (httpx only)
├── Dockerfile
├── docker-compose.yml
├── urls.json           # Endpoint configuration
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

## Telegram Alert Examples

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
