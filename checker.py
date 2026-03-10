"""
URL Health Checker
Reads check_points from urls.json and periodically verifies each endpoint.
On failure, sends a Telegram notification and logs the error.
"""

import asyncio
import json
import logging
import os
import signal
from pathlib import Path

import httpx

# ── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger("checker")

# ── Config ────────────────────────────────────────────────────────────────────
CONFIG_PATH = Path(os.getenv("CONFIG_PATH", "/app/urls.json"))
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
TELEGRAM_API = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"


# ── Telegram ──────────────────────────────────────────────────────────────────
async def send_telegram(client: httpx.AsyncClient, text: str) -> None:
    try:
        resp = await client.post(
            TELEGRAM_API,
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"},
            timeout=10,
        )
        resp.raise_for_status()
    except Exception as exc:
        log.error("Failed to send Telegram message: %s", exc)


# ── Check logic ───────────────────────────────────────────────────────────────
async def check_endpoint(client: httpx.AsyncClient, cp: dict) -> None:
    name = cp["name"]
    url = cp["url"]
    method = cp.get("method", "GET").upper()
    timeout = cp.get("timeout", 10)
    expected_status = cp["expected_status_code"]
    expected_body_raw: str | None = cp.get("expected_response_body")

    try:
        response = await client.request(method, url, timeout=timeout)
    except Exception as exc:
        msg = (
            f"🔴 <b>{name}</b>\n"
            f"URL: {url}\n"
            f"Error: {exc}"
        )
        log.error("[%s] Request failed: %s", name, exc)
        await send_telegram(client, msg)
        return

    actual_status = response.status_code
    status_ok = actual_status == expected_status

    # Body comparison (JSON deep-equal, tolerates key ordering differences)
    body_ok = True
    actual_body_text = response.text
    if expected_body_raw is not None:
        try:
            expected_json = json.loads(expected_body_raw)
            try:
                actual_json = response.json()
                body_ok = actual_json == expected_json
            except Exception:
                body_ok = False  # response not valid JSON
        except Exception:
            # expected_response_body is not JSON — fall back to string compare
            body_ok = actual_body_text.strip() == expected_body_raw.strip()

    if status_ok and body_ok:
        log.info("[%s] OK — %d", name, actual_status)
        return

    # ── Build failure message ─────────────────────────────────────────────────
    issues: list[str] = []
    if not status_ok:
        issues.append(f"Status: expected <b>{expected_status}</b>, got <b>{actual_status}</b>")
    if not body_ok:
        issues.append(f"Body mismatch")

    # Truncate very long bodies so Telegram doesn't choke (max 4096 chars)
    body_snippet = actual_body_text[:800] + ("…" if len(actual_body_text) > 800 else "")

    msg = (
        f"🔴 <b>{name}</b>\n"
        f"URL: {url}\n"
        + "\n".join(issues)
        + f"\n\nResponse body:\n<pre>{body_snippet}</pre>"
    )

    log.error(
        "[%s] FAIL — status=%d, body_ok=%s | body: %s",
        name, actual_status, body_ok, actual_body_text[:500],
    )
    await send_telegram(client, msg)


# ── Per-checkpoint loop ───────────────────────────────────────────────────────
async def run_checkpoint_loop(cp: dict, stop_event: asyncio.Event) -> None:
    interval: int = cp.get("interval", 60)
    name = cp["name"]
    log.info("[%s] Starting — interval=%ds", name, interval)

    async with httpx.AsyncClient() as client:
        while not stop_event.is_set():
            await check_endpoint(client, cp)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass  # Normal: interval elapsed, run next check


# ── Main ──────────────────────────────────────────────────────────────────────
async def main() -> None:
    config = json.loads(CONFIG_PATH.read_text())
    check_points: list[dict] = config["check_points"]

    if not check_points:
        log.warning("No check_points defined in %s", CONFIG_PATH)
        return

    log.info("Loaded %d check_point(s) from %s", len(check_points), CONFIG_PATH)

    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    tasks = [
        asyncio.create_task(run_checkpoint_loop(cp, stop_event))
        for cp in check_points
    ]

    await asyncio.gather(*tasks)
    log.info("Checker stopped.")


if __name__ == "__main__":
    asyncio.run(main())
