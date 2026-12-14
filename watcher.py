#!/usr/bin/env python3
"""Poll iNi Cinemas' public schedule and notify when a matching show is active."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = "https://api-prod.inicinemas.com/api/v1"
SITE = "https://inicinemas.com"
CITY_ID = "019dfbba-ba89-7069-91a0-7d41a9b92a6d"
BUTWAL_LOCATION_ID = "019e3992-3c09-7475-9705-729097fc821e"
TZ = ZoneInfo("Asia/Kathmandu")
STATE_PATH = Path(os.getenv("STATE_FILE", "watcher-state.json"))
BURST_DELAYS = (0, 30, 60)


def load_env(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def http_json(url: str, *, method: str = "GET", payload: dict | None = None) -> tuple[int, object]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Content-Type": "application/json",
            "Origin": SITE,
            "Referer": SITE + "/",
            "ngrok-skip-browser-warning": "69420",
            "User-Agent": "ini-qbox-watcher/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:
        raise RuntimeError(f"HTTP request failed: {type(exc).__name__}: {exc}") from exc
    try:
        return status, json.loads(raw)
    except Exception as exc:
        raise RuntimeError(f"JSON parsing failed: {type(exc).__name__}: {exc}") from exc


def required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required .env setting: {name}")
    return value


def deliver_ntfy(topic: str, title: str, body: str, priority: int) -> None:
    req = urllib.request.Request(
        f"https://ntfy.sh/{urllib.parse.quote(topic, safe='')}",
        data=body.encode(),
        method="POST",
        headers={
            "Title": title,
            "Priority": str(priority),
            "Click": SITE,
            "Tags": "rotating_light" if priority >= 4 else "movie_camera",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        if resp.status != 200:
            raise RuntimeError(f"ntfy returned HTTP {resp.status}")


def deliver_telegram(token: str, chat_id: str, title: str, body: str) -> None:
    payload = urllib.parse.urlencode({"chat_id": chat_id, "text": f"{title}\n{body}"}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=payload, method="POST"
    )
    status, response = http_json_response(req)
    if status != 200 or not isinstance(response, dict) or response.get("ok") is not True:
        raise RuntimeError(f"Telegram delivery failed: HTTP {status}: {response}")


def http_json_response(req: urllib.request.Request) -> tuple[int, object]:
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw, status = resp.read(), resp.status
    except urllib.error.HTTPError as exc:
        raw, status = exc.read(), exc.code
    try:
        return status, json.loads(raw)
    except Exception:
        return status, raw.decode("utf-8", "replace")


def alert(title: str, body: str, priority: int = 5, *, burst: bool = True) -> None:
    topic = required("NTFY_TOPIC")
    token = required("TELEGRAM_BOT_TOKEN")
    chat_id = required("TELEGRAM_CHAT_ID")
    errors = []
    try:
        deliver_telegram(token, chat_id, title, body)
    except Exception as exc:
        errors.append(f"Telegram: {exc}")
    delays = BURST_DELAYS if burst else (0,)
    for index, delay in enumerate(delays):
        if delay:
            time.sleep(delay - delays[index - 1])
        try:
            deliver_ntfy(topic, title, body, priority)
        except Exception as exc:
            errors.append(f"ntfy: {exc}")
    if errors:
        raise RuntimeError("; ".join(errors))


def upcoming_movies() -> list[dict]:
    url = f"{BASE}/movies/upcoming?city_id={urllib.parse.quote(CITY_ID)}"
    status, payload = http_json(url)
    if status != 200:
        raise RuntimeError(f"Upcoming movies request returned HTTP {status}: {payload}")
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise RuntimeError("Upcoming movies parse failed: expected JSON object with data list")
    return payload["data"]


def available_dates() -> list[str]:
    location = urllib.parse.quote(BUTWAL_LOCATION_ID)
    url = f"{BASE}/shows/active-dates?location_id={location}"
    status, payload = http_json(url)
    if status != 200:
        raise RuntimeError(f"Advance-booking dates request returned HTTP {status}: {payload}")
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise RuntimeError("Advance-booking dates parse failed: expected JSON object with data list")
    today = datetime.now(TZ).date()
    dates = sorted({str(date.fromisoformat(value)) for value in payload["data"]
                    if date.fromisoformat(value) >= today})
    if not dates:
        raise RuntimeError("Advance-booking dates returned zero dates today or later")
    return dates


def schedule_for_date(day: str) -> list[dict]:
    url = f"{BASE}/shows/city-schedule?city_id={urllib.parse.quote(CITY_ID)}&date={urllib.parse.quote(day)}"
    status, payload = http_json(url)
    if status != 200:
        raise RuntimeError(f"Schedule request for {day} returned HTTP {status}: {payload}")
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise RuntimeError(f"Schedule parse failed for {day}: expected JSON object with data object")
    location_shows = payload["data"].get(BUTWAL_LOCATION_ID)
    if not isinstance(location_shows, list):
        raise RuntimeError(f"Schedule parse failed for {day}: missing Butwal location {BUTWAL_LOCATION_ID}")
    return location_shows


def load_state() -> dict:
    try:
        value = json.loads(STATE_PATH.read_text())
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(STATE_PATH.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    tmp.replace(STATE_PATH)


def show_line(show: dict) -> str:
    return f"{show.get('show_date', 'date unknown')} {show['start_time'][:5]} ({show.get('status')}, {show.get('audi', {}).get('name', 'screen TBD')})"


def poll(state: dict, keyword: str) -> tuple[dict, int, list[dict]]:
    try:
        movies = upcoming_movies()
        if not movies:
            raise RuntimeError("Upcoming movies returned zero titles")
        dates = available_dates()
        # Advance showtimes are date-specific; fetch every currently active date for Butwal.
        with ThreadPoolExecutor(max_workers=min(8, len(dates))) as pool:
            schedules = list(pool.map(schedule_for_date, dates))
        schedule = [show for shows in schedules for show in shows]
        allowed = {str(m.get("id")): m for m in movies if isinstance(m, dict) and m.get("id")}
        scheduled = [s for s in schedule if str((s.get("movie") or {}).get("id")) in allowed
                     and not s.get("is_dummy")
                     and str(s.get("status", "")).upper() == "OPEN"
                     and s.get("booking_enabled") is True
                     and s.get("is_booking_allowed") is True]
        movie_count = len({str((s.get("movie") or {}).get("id")) for s in scheduled})
        if movie_count == 0:
            raise RuntimeError("Advance-booking movie count at QBox Butwal is 0")
        state["consecutive_errors"] = 0
        state.pop("last_error", None)
        state["broken_alerted"] = False
        hits = [s for s in scheduled if keyword.lower() in str((s.get("movie") or {}).get("title", "")).lower()]
        if hits and not state.get("target_active"):
            title = (hits[0].get("movie") or {}).get("title", keyword)
            body = f"{title} is available for advance booking at QBox Butwal. Showtimes: " + ", ".join(show_line(s) for s in hits)
            alert("ADVANCE BOOKING | QBox Butwal", body, 5)
        state["target_active"] = bool(hits)
        state["qbox_movie_count"] = movie_count
        return state, movie_count, scheduled
    except Exception as exc:
        exact_error = str(exc)
        state["consecutive_errors"] = int(state.get("consecutive_errors", 0)) + 1
        state["last_error"] = exact_error
        if state["consecutive_errors"] >= 3 and not state.get("broken_alerted"):
            body = f"3 consecutive poll failures. Exact error: {exact_error}"
            alert("WATCHER BROKEN", body, 4)
            state["broken_alerted"] = True
        return state, 0, []


def heartbeat_due(state: dict, now: datetime) -> bool:
    if not (10 <= now.hour <= 20):
        return False
    slot = now.replace(minute=0, second=0, microsecond=0)
    if slot.hour % 2 != 0:
        return False
    key = slot.isoformat()
    return state.get("last_heartbeat_slot") != key


def main() -> int:
    load_env()
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="Run one normal poll and exit")
    parser.add_argument("--canary", action="store_true", help="Send a real alert for a current Butwal advance-booking movie")
    parser.add_argument("--test-broken-url", action="store_true", help="Run three simulated failed polls")
    args = parser.parse_args()
    state = load_state()
    keyword = os.getenv("TARGET_KEYWORD", "doomsday")
    if args.canary:
        movies = upcoming_movies()
        movie_ids = {str(m.get("id")) for m in movies if isinstance(m, dict)}
        dates = available_dates()
        with ThreadPoolExecutor(max_workers=min(8, len(dates))) as pool:
            schedules = list(pool.map(schedule_for_date, dates))
        current = [s for shows in schedules for s in shows
                   if str((s.get("movie") or {}).get("id")) in movie_ids
                   and str(s.get("status", "")).upper() == "OPEN"
                   and s.get("booking_enabled") is True
                   and s.get("is_booking_allowed") is True
                   and not s.get("is_dummy")]
        if not current:
            raise RuntimeError("Canary blocked: no advance-booking movie/showtime at Butwal")
        title = (current[0].get("movie") or {}).get("title", "")
        message = f"CANARY TEST — {title} is available for advance booking at QBox Butwal. Showtimes: " + ", ".join(
            show_line(s) for s in current if (s.get("movie") or {}).get("title") == title
        )
        alert("CANARY | QBox Butwal", message, 5)
        print(f"Canary notification accepted by both channels: {title}")
        return 0
    if args.test_broken_url:
        broken = "https://api-prod.inicinemas.com/api/v1/__codex_test_broken_url__"
        for i in range(3):
            # Keep the three-strike delivery canary independent of the live API routes.
            try:
                status, payload = http_json(broken)
                if status != 200:
                    raise RuntimeError(f"Schedule request returned HTTP {status}: {payload}")
            except Exception as exc:
                state["consecutive_errors"] = int(state.get("consecutive_errors", 0)) + 1
                state["last_error"] = str(exc)
                if state["consecutive_errors"] >= 3 and not state.get("broken_alerted"):
                    alert("WATCHER BROKEN", f"3 consecutive poll failures. Exact error: {state['last_error']}", 4)
                    state["broken_alerted"] = True
            print(f"Simulated failure {i + 1}/3 recorded: {state.get('last_error', '')}")
        save_state(state)
        print("Broken URL canary finished")
        return 0 if state.get("broken_alerted") else 1
    while True:
        state, count, shows = poll(state, keyword)
        now = datetime.now(TZ)
        if heartbeat_due(state, now) and not state.get("consecutive_errors"):
            body = f"OK | QBox advance bookings: {count} | Doomsday: {'Available' if state.get('target_active') else 'Not yet'}"
            alert("Watcher heartbeat", body, 1, burst=False)
            state["last_heartbeat_slot"] = now.replace(minute=0, second=0, microsecond=0).isoformat()
        save_state(state)
        if args.once:
            print(f"Poll complete. QBox advance-booking movies: {count}")
            return 0
        time.sleep(60 + random.uniform(5, 20))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"watcher: {exc}", file=sys.stderr)
        raise SystemExit(1)
