"""
URL Health Checker
Reads check_points from urls.json and periodically verifies each endpoint.
On failure, sends a 🔴 Telegram notification and logs the error.
On recovery (fail → pass), sends a 🟢 Telegram notification.
"""

import asyncio
import html
import json
import logging
import os
import signal
from datetime import datetime
from pathlib import Path

import httpx
from dotenv import load_dotenv


# ── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger("checker")

load_dotenv()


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
        if not resp.is_success:
            log.error(
                "Telegram API error %d: %s",
                resp.status_code,
                resp.text,
            )
        resp.raise_for_status()
    except httpx.HTTPStatusError:
        pass  # already logged above
    except Exception as exc:
        log.error("Failed to send Telegram message: %s", exc)


# ── Check logic ───────────────────────────────────────────────────────────────
async def check_endpoint(
    client: httpx.AsyncClient,
    cp: dict,
    was_failing: bool,
) -> bool:
    """
    Runs a single check for the given checkpoint.
    Returns True if the check FAILED (so the caller can track state).
    """
    name = cp["name"]
    url = cp["url"]
    method = cp.get("method", "GET").upper()
    timeout = cp.get("timeout", 10)
    expected_status: int | None = cp.get("expected_status_code")
    expected_body_raw: str | None = cp.get("expected_response_body")
    just_check_status: bool = cp.get("just_check_status", False)
    just_send_status: bool = cp.get("just_send_status", False)

    # ── HTTP request ──────────────────────────────────────────────────────────
    try:
        response = await client.request(method, url, timeout=timeout)
    except Exception as exc:
        log.error("[%s] Request failed: %s", name, exc)
        msg = (
            f"🔴 <b>{html.escape(name)}</b>\n"
            f"URL: {html.escape(url)}\n"
            f"Error: {html.escape(str(exc))}"
        )
        await send_telegram(client, msg)
        return True  # treat connection errors as failure

    actual_status = response.status_code
    actual_body_text = response.text
    status_ok = True if expected_status is None else actual_status == expected_status

    # ── Body check (skipped when just_check_status=true) ─────────────────────
    body_ok = True
    if not just_check_status and expected_body_raw is not None:
        try:
            expected_json = json.loads(expected_body_raw)
            try:
                actual_json = response.json()
                body_ok = actual_json == expected_json
            except Exception:
                body_ok = False  # response not valid JSON
        except Exception:
            # expected_response_body is plain string — fall back to string compare
            body_ok = actual_body_text.strip() == expected_body_raw.strip()

    check_passed = status_ok and body_ok

    # ── OK path ───────────────────────────────────────────────────────────────
    if check_passed:
        log.info("[%s] OK — %d", name, actual_status)
        if was_failing:
            # Recovery: previous check was failing, now it's back
            msg = (
                f"🟢 <b>{html.escape(name)}</b> is back up\n"
                f"HTTP Status Code: {actual_status}"
            )
            await send_telegram(client, msg)
        return False  # no longer failing

    # ── Failure path ──────────────────────────────────────────────────────────
    issues: list[str] = []
    if not status_ok:
        issues.append(f"Status: expected <b>{expected_status}</b>, got <b>{actual_status}</b>")
    if not body_ok:
        issues.append("Body mismatch")

    log.error(
        "[%s] FAIL — status=%d, body_ok=%s | body: %s",
        name, actual_status, body_ok, actual_body_text[:500],
    )

    if just_send_status:
        msg = (
            f"🔴 <b>{html.escape(name)}</b>\n"
            f"HTTP Status Code: {actual_status}"
        )
    else:
        body_snippet = actual_body_text[:800] + ("…" if len(actual_body_text) > 800 else "")
        body_escaped = html.escape(body_snippet)
        msg = (
            f"🔴 <b>{html.escape(name)}</b>\n"
            f"URL: {html.escape(url)}\n"
            + "\n".join(issues)
            + f"\n\nResponse body:\n<pre>{body_escaped}</pre>"
        )

    await send_telegram(client, msg)
    return True  # still failing


# ── Per-checkpoint loop ───────────────────────────────────────────────────────
async def run_checkpoint_loop(cp: dict, stop_event: asyncio.Event) -> None:
    interval: int = cp.get("interval", 60)
    name = cp["name"]
    log.info("[%s] Starting — interval=%ds", name, interval)

    was_failing = False
    async with httpx.AsyncClient() as client:
        while not stop_event.is_set():
            try:
                was_failing = await check_endpoint(client, cp, was_failing)
            except Exception as exc:
                log.error("[%s] Unexpected error during check: %s", name, exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass  # Normal: interval elapsed, run next check


def describe_checkpoint(cp: dict) -> str:
    """One-line human summary of what a checkpoint expects."""
    url = cp["url"].split("://", 1)[-1]  # strip scheme for a compact display
    just_check_status: bool = cp.get("just_check_status", False)
    expected_body_raw: str | None = cp.get("expected_response_body")
    expected_status = cp.get("expected_status_code")

    if not just_check_status and expected_body_raw:
        return f"{url} expects content {expected_body_raw}"
    if expected_status is not None:
        return f"{url} expects http code {expected_status}"
    return f"{url}"


# ── Main ──────────────────────────────────────────────────────────────────────
async def main() -> None:
    config = json.loads(CONFIG_PATH.read_text())
    check_points: list[dict] = config["check_points"]

    if not check_points:
        log.warning("No check_points defined in %s", CONFIG_PATH)
        return

    log.info("Loaded %d check_point(s) from %s", len(check_points), CONFIG_PATH)

    endpoint_lines = "\n".join(f"- {describe_checkpoint(cp)}" for cp in check_points)
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    startup_msg = (
        f"🟢 <b>Checker</b> started at {started_at} — watching {len(check_points)} endpoint(s):\n"
        f"{html.escape(endpoint_lines)}"
    )
    async with httpx.AsyncClient() as client:
        await send_telegram(client, startup_msg)

    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    tasks = [
        asyncio.create_task(run_checkpoint_loop(cp, stop_event))
        for cp in check_points
    ]

    try:
        await asyncio.gather(*tasks)
    finally:
        async with httpx.AsyncClient() as client:
            await send_telegram(client, "🔴 <b>Checker</b> shutting down")
        log.info("Checker stopped.")


if __name__ == "__main__":
    asyncio.run(main())
