# Checker

Checker monitors HTTP endpoints and reports failures and recoveries via Telegram. Both roles in the [README diagram](README.md#checker) use the same Python program, `checker.py`.

- **Primary checker (Mac mini in the example).** Docker Compose mounts `urls.json` read-only. Each endpoint has its own asyncio loop. `GET /health` reports whether the loops are keeping up. A failed HTTP check still counts as a completed check, so a server outage alone should never make the checker return 503.
- **Watchdog (MacBook in the example).** Cron runs `./check-once.sh urls.watchdog.json`. The wrapper prepares a virtual environment and invokes `checker.py --once`. Cron controls the interval. One-shot runs save failures and silences by endpoint name in a sibling `*.state.json` file. Keep names unique and stable.

## Working on Checker

- Both modes use `check_endpoint()`. When changing alert logic, check failure, silence and recovery in both modes. Recovery clears the silence. The daemon keeps this state in memory.
- Only one instance should poll Telegram per bot token. Set `TELEGRAM_COMMANDS=false` on the other instance. Keep command handling restricted to `TELEGRAM_CHAT_ID`.
- Use `.env.example` and `urls.watchdog.example.json` for examples. Keep credentials, local `urls.watchdog.json`, logs and state files out of commits. Update [README.md](README.md) and [PARAMETERS.md](PARAMETERS.md) when changing configuration.

## Verification

Run these offline checks from the repository root with Python 3 and Bash.

```sh
python3 -m py_compile checker.py
bash -n check-once.sh
python3 -m json.tool urls.json > /dev/null
python3 -m json.tool urls.watchdog.example.json > /dev/null
git diff --check
```

There is no automated test suite. For runtime checks, use an isolated directory, dummy credentials, local HTTP fixtures and a mocked Telegram API. Both launch commands in the README can send real alerts.
