"""
URL Health Checker
Reads check_points from urls.json and periodically verifies each endpoint.
On failure, sends a 🔴 Telegram notification and logs the error.
On recovery (fail → pass), sends a 🟢 Telegram notification.

Telegram back channel (long polling, no webhook needed):
  - 🔕 button under every failure alert silences that endpoint until it recovers
  - /silence   silence all currently failing endpoints until they recover
  - /unsilence lift all silences
  - /status    show the current state of every endpoint
Only messages from TELEGRAM_CHAT_ID are accepted.

Modes:
  python checker.py                 run forever (Docker), one loop per endpoint;
                                    serves GET /health on $HEALTH_PORT (default 8080)
  python checker.py --once          check every endpoint once and exit (cron);
                                    state is kept in <config>.state.json
  python checker.py --config FILE   use another endpoint file
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import logging
import os
import signal
import time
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
# httpx logs every request URL at INFO — that would leak the bot token into logs
logging.getLogger("httpx").setLevel(logging.WARNING)

load_dotenv()


# ── Config ────────────────────────────────────────────────────────────────────
CONFIG_PATH = Path(os.getenv("CONFIG_PATH", "/app/urls.json"))
# false → only send alerts, never read from Telegram (no buttons, no commands).
# Use this when another checker instance already polls the same bot token.
TELEGRAM_COMMANDS = os.getenv("TELEGRAM_COMMANDS", "true").strip().lower() not in ("0", "false", "no", "off")
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
TELEGRAM_BASE = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
POLL_TIMEOUT = 50  # seconds Telegram holds a getUpdates long-poll open
# Port for GET /health in daemon mode; 0 disables it.
HEALTH_PORT = int(os.getenv("HEALTH_PORT", "8080").strip() or 0)


# ── Shared state (single event loop → no locks needed) ───────────────────────
CHECK_POINTS: list[dict] = []
FAILING: set[int] = set()   # indexes of checkpoints whose last check failed
SILENCED: set[int] = set()  # indexes silenced until their next successful check
LAST_CHECK: dict[int, float] = {}  # idx → time.monotonic() of last completed check
STARTED_AT = time.monotonic()


# ── Telegram ──────────────────────────────────────────────────────────────────
async def tg_call(
    client: httpx.AsyncClient,
    method: str,
    payload: dict,
    timeout: float = 10,
):
    """Calls a Bot API method. Returns its `result`, or None on any error."""
    try:
        resp = await client.post(f"{TELEGRAM_BASE}/{method}", json=payload, timeout=timeout)
        if not resp.is_success:
            log.error("Telegram API error in %s (%d): %s", method, resp.status_code, resp.text)
            return None
        return resp.json().get("result")
    except Exception as exc:
        log.error("Telegram call %s failed: %s", method, exc)
        return None


async def send_telegram(
    client: httpx.AsyncClient,
    text: str,
    reply_markup: dict | None = None,
) -> None:
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    await tg_call(client, "sendMessage", payload)


def silence_button(idx: int) -> dict:
    return {
        "inline_keyboard": [[
            {"text": "🔕 Silence until recovery", "callback_data": f"silence:{idx}"}
        ]]
    }


async def send_alert(client: httpx.AsyncClient, idx: int, name: str, msg: str) -> None:
    """Sends a failure alert with a silence button, unless the endpoint is silenced."""
    if idx in SILENCED:
        log.info("[%s] Alert suppressed (silenced)", name)
        return
    await send_telegram(client, msg, reply_markup=silence_button(idx) if TELEGRAM_COMMANDS else None)


# ── Check logic ───────────────────────────────────────────────────────────────
async def check_endpoint(
    client: httpx.AsyncClient,
    idx: int,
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
        FAILING.add(idx)
        msg = (
            f"🔴 <b>{html.escape(name)}</b>\n"
            f"URL: {html.escape(url)}\n"
            f"Error: {html.escape(str(exc))}"
        )
        await send_alert(client, idx, name, msg)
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
        FAILING.discard(idx)
        was_silenced = idx in SILENCED
        SILENCED.discard(idx)  # silence only lasts until recovery
        if was_failing:
            # Recovery: previous check was failing, now it's back
            msg = (
                f"🟢 <b>{html.escape(name)}</b> is back up\n"
                f"HTTP Status Code: {actual_status}"
            )
            if was_silenced:
                msg += "\n🔔 Silence lifted"
            await send_telegram(client, msg)
        return False  # no longer failing

    # ── Failure path ──────────────────────────────────────────────────────────
    FAILING.add(idx)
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

    await send_alert(client, idx, name, msg)
    return True  # still failing


# ── Per-checkpoint loop ───────────────────────────────────────────────────────
async def run_checkpoint_loop(idx: int, cp: dict, stop_event: asyncio.Event) -> None:
    interval: int = cp.get("interval", 60)
    name = cp["name"]
    log.info("[%s] Starting — interval=%ds", name, interval)

    was_failing = False
    async with httpx.AsyncClient() as client:
        while not stop_event.is_set():
            try:
                was_failing = await check_endpoint(client, idx, cp, was_failing)
            except Exception as exc:
                log.error("[%s] Unexpected error during check: %s", name, exc)
            LAST_CHECK[idx] = time.monotonic()
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass  # Normal: interval elapsed, run next check


# ── Telegram back channel ─────────────────────────────────────────────────────
HELP_TEXT = (
    "🔕 Tap <b>Silence until recovery</b> under an alert to mute that endpoint "
    "until it passes again.\n\n"
    "/silence — silence all failing endpoints until they recover\n"
    "/unsilence — lift all silences\n"
    "/status — show the state of every endpoint"
)

BOT_COMMANDS = [
    {"command": "silence", "description": "Silence all failing endpoints until recovery"},
    {"command": "unsilence", "description": "Lift all silences"},
    {"command": "status", "description": "Show the state of every endpoint"},
]


def is_authorized(chat: dict) -> bool:
    return str(chat.get("id")) == TELEGRAM_CHAT_ID.strip()


def cp_name(idx: int) -> str:
    return html.escape(CHECK_POINTS[idx]["name"])


def status_text() -> str:
    lines = []
    for idx in range(len(CHECK_POINTS)):
        if idx in SILENCED:
            icon = "🔕"
        elif idx in FAILING:
            icon = "🔴"
        else:
            icon = "🟢"
        lines.append(f"{icon} {cp_name(idx)}")
    return "<b>Status</b>\n" + "\n".join(lines)


async def handle_callback(client: httpx.AsyncClient, cq: dict) -> None:
    message = cq.get("message") or {}
    chat = message.get("chat") or {}
    if not is_authorized(chat):
        log.warning("Ignoring button press from unauthorized chat %s", chat.get("id"))
        await tg_call(client, "answerCallbackQuery",
                      {"callback_query_id": cq["id"], "text": "Not authorized"})
        return

    data = cq.get("data") or ""
    action, _, raw_idx = data.partition(":")
    if action != "silence" or not raw_idx.isdigit() or int(raw_idx) >= len(CHECK_POINTS):
        await tg_call(client, "answerCallbackQuery",
                      {"callback_query_id": cq["id"], "text": "Unknown action"})
        return

    idx = int(raw_idx)
    name = CHECK_POINTS[idx]["name"]
    if idx not in FAILING:
        toast = f"{name} is OK again — nothing to silence"
    elif idx in SILENCED:
        toast = f"{name} is already silenced"
    else:
        SILENCED.add(idx)
        toast = f"🔕 {name} silenced until recovery"
        log.info("[%s] Silenced via Telegram button", name)
        await send_telegram(client, f"🔕 <b>{cp_name(idx)}</b> silenced until it recovers")

    await tg_call(client, "answerCallbackQuery",
                  {"callback_query_id": cq["id"], "text": toast})
    # Remove the button from the tapped alert
    if "message_id" in message:
        await tg_call(client, "editMessageReplyMarkup", {
            "chat_id": chat["id"],
            "message_id": message["message_id"],
            "reply_markup": {"inline_keyboard": []},
        })


async def handle_message(client: httpx.AsyncClient, msg: dict) -> None:
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return
    chat = msg.get("chat") or {}
    if not is_authorized(chat):
        log.warning("Ignoring command from unauthorized chat %s", chat.get("id"))
        return

    cmd = text.split()[0][1:].split("@")[0].lower()  # "/silence@MyBot" → "silence"

    if cmd == "silence":
        newly = FAILING - SILENCED
        if not FAILING:
            reply = "Nothing is failing right now — nothing to silence."
        elif not newly:
            reply = "All failing endpoints are already silenced."
        else:
            SILENCED.update(newly)
            names = ", ".join(CHECK_POINTS[i]["name"] for i in sorted(newly))
            log.info("Silenced via /silence: %s", names)
            reply = "🔕 Silenced until recovery:\n" + "\n".join(
                f"- {cp_name(i)}" for i in sorted(newly)
            )
    elif cmd == "unsilence":
        if not SILENCED:
            reply = "Nothing is silenced."
        else:
            lifted = sorted(SILENCED)
            SILENCED.clear()
            log.info("All silences lifted via /unsilence")
            reply = "🔔 Silence lifted:\n" + "\n".join(f"- {cp_name(i)}" for i in lifted)
    elif cmd == "status":
        reply = status_text()
    elif cmd in ("start", "help"):
        reply = HELP_TEXT
    else:
        reply = f"Unknown command.\n\n{HELP_TEXT}"

    await send_telegram(client, reply)


async def handle_update(client: httpx.AsyncClient, update: dict) -> None:
    try:
        if "callback_query" in update:
            await handle_callback(client, update["callback_query"])
        elif "message" in update:
            await handle_message(client, update["message"])
    except Exception as exc:
        log.error("Error handling Telegram update: %s", exc)


async def telegram_command_loop(stop_event: asyncio.Event) -> None:
    """Long-polls Telegram for button presses and commands."""
    async with httpx.AsyncClient() as client:
        # Drop updates that queued up while the checker was offline, so a stale
        # button press doesn't silence anything after a restart.
        offset = None
        pending = await tg_call(client, "getUpdates", {
            "offset": -1,
            "timeout": 0,
            "allowed_updates": ["message", "callback_query"],
        })
        if pending:
            offset = pending[-1]["update_id"] + 1

        log.info("Telegram command listener started")
        stop_wait = asyncio.create_task(stop_event.wait())
        try:
            while not stop_event.is_set():
                payload: dict = {
                    "timeout": POLL_TIMEOUT,
                    "allowed_updates": ["message", "callback_query"],
                }
                if offset is not None:
                    payload["offset"] = offset
                poll = asyncio.create_task(
                    tg_call(client, "getUpdates", payload, timeout=POLL_TIMEOUT + 10)
                )
                await asyncio.wait({poll, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
                if stop_event.is_set():
                    poll.cancel()
                    break

                updates = poll.result()
                if updates is None:
                    # API/network error (logged in tg_call) — back off a bit
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=5)
                    except asyncio.TimeoutError:
                        pass
                    continue

                for update in updates:
                    offset = update["update_id"] + 1
                    await handle_update(client, update)
        finally:
            stop_wait.cancel()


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


# ── Health endpoint (daemon mode) ────────────────────────────────────────────
def is_healthy() -> bool:
    """True if every checkpoint loop has completed a check recently."""
    now = time.monotonic()
    for idx, cp in enumerate(CHECK_POINTS):
        # Allow one missed round plus the request timeout and some slack
        max_age = 2 * cp.get("interval", 60) + cp.get("timeout", 10) + 30
        if now - LAST_CHECK.get(idx, STARTED_AT) > max_age:
            return False
    return True


async def handle_health(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Minimal HTTP/1.1 handler: GET|HEAD /health → 200 ok / 503 stale."""
    try:
        request_line = await asyncio.wait_for(reader.readline(), timeout=5)
        for _ in range(100):  # skip headers
            line = await asyncio.wait_for(reader.readline(), timeout=5)
            if line in (b"\r\n", b"\n", b""):
                break
        parts = request_line.decode("latin-1").split()
        method = parts[0].upper() if parts else ""
        path = parts[1].split("?", 1)[0] if len(parts) > 1 else ""

        if path != "/health":
            status, body = "404 Not Found", {"status": "not found"}
        elif method not in ("GET", "HEAD"):
            status, body = "405 Method Not Allowed", {"status": "method not allowed"}
        elif is_healthy():
            status, body = "200 OK", {"status": "ok"}
        else:
            status, body = "503 Service Unavailable", {"status": "stale"}
            log.warning("Health check answered 503 — a check loop is stale")

        payload = json.dumps(body).encode()
        head = (
            f"HTTP/1.1 {status}\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(payload)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode()
        writer.write(head if method == "HEAD" else head + payload)
        await writer.drain()
    except Exception:
        pass  # client went away or sent garbage
    finally:
        writer.close()


async def start_health_server() -> asyncio.base_events.Server | None:
    if not HEALTH_PORT:
        return None
    try:
        server = await asyncio.start_server(handle_health, "0.0.0.0", HEALTH_PORT)
    except OSError as exc:
        log.error("Health endpoint could not listen on port %d: %s", HEALTH_PORT, exc)
        return None
    log.info("Health endpoint listening on :%d/health", HEALTH_PORT)
    return server


# ── One-shot mode (cron) ──────────────────────────────────────────────────────
def state_path(config_path: Path) -> Path:
    return config_path.with_name(config_path.stem + ".state.json")


def load_state(path: Path) -> None:
    """Restores FAILING/SILENCED from the previous run (stored by endpoint name)."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return
    except Exception as exc:
        log.warning("Could not read state file %s: %s — starting fresh", path, exc)
        return
    by_name = {cp["name"]: idx for idx, cp in enumerate(CHECK_POINTS)}
    FAILING.update(by_name[n] for n in data.get("failing", []) if n in by_name)
    SILENCED.update(by_name[n] for n in data.get("silenced", []) if n in by_name)


def save_state(path: Path) -> None:
    data = {
        "failing": [CHECK_POINTS[i]["name"] for i in sorted(FAILING)],
        "silenced": [CHECK_POINTS[i]["name"] for i in sorted(SILENCED)],
    }
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


async def process_pending_updates(client: httpx.AsyncClient) -> None:
    """Handles button presses/commands that arrived since the last run."""
    updates = await tg_call(client, "getUpdates", {
        "timeout": 0,
        "allowed_updates": ["message", "callback_query"],
    })
    if not updates:
        return
    for update in updates:
        await handle_update(client, update)
    # Confirm the processed updates so the next run doesn't see them again
    await tg_call(client, "getUpdates", {"offset": updates[-1]["update_id"] + 1, "timeout": 0})


async def run_once(config_path: Path) -> None:
    path = state_path(config_path)
    load_state(path)
    async with httpx.AsyncClient() as client:
        if TELEGRAM_COMMANDS:
            await process_pending_updates(client)
        previously_failing = set(FAILING)
        results = await asyncio.gather(
            *(
                check_endpoint(client, idx, cp, idx in previously_failing)
                for idx, cp in enumerate(CHECK_POINTS)
            ),
            return_exceptions=True,
        )
    for cp, result in zip(CHECK_POINTS, results):
        if isinstance(result, BaseException):
            log.error("[%s] Unexpected error during check: %s", cp["name"], result)
    save_state(path)


# ── Main ──────────────────────────────────────────────────────────────────────
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="URL health checker with Telegram alerts")
    parser.add_argument("--once", action="store_true",
                        help="check every endpoint once and exit (for cron)")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH,
                        help=f"endpoint file (default: {CONFIG_PATH}, or $CONFIG_PATH)")
    return parser.parse_args()


async def main() -> None:
    args = parse_args()
    config_path: Path = args.config
    config = json.loads(config_path.read_text())
    check_points: list[dict] = config["check_points"]
    CHECK_POINTS.extend(check_points)

    if not check_points:
        log.warning("No check_points defined in %s", config_path)
        return

    log.info("Loaded %d check_point(s) from %s", len(check_points), config_path)

    if args.once:
        await run_once(config_path)
        return

    endpoint_lines = "\n".join(f"- {describe_checkpoint(cp)}" for cp in check_points)
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    startup_msg = (
        f"🟢 <b>Checker</b> started at {started_at} — watching {len(check_points)} endpoint(s):\n"
        f"{html.escape(endpoint_lines)}"
    )
    async with httpx.AsyncClient() as client:
        await send_telegram(client, startup_msg)
        if TELEGRAM_COMMANDS:
            await tg_call(client, "setMyCommands", {"commands": BOT_COMMANDS})

    stop_event = asyncio.Event()
    health_server = await start_health_server()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    tasks = [
        asyncio.create_task(run_checkpoint_loop(idx, cp, stop_event))
        for idx, cp in enumerate(check_points)
    ]
    if TELEGRAM_COMMANDS:
        tasks.append(asyncio.create_task(telegram_command_loop(stop_event)))

    try:
        await asyncio.gather(*tasks)
    finally:
        if health_server is not None:
            health_server.close()
        async with httpx.AsyncClient() as client:
            await send_telegram(client, "🔴 <b>Checker</b> shutting down")
        log.info("Checker stopped.")


if __name__ == "__main__":
    asyncio.run(main())
