#!/usr/bin/env python3
"""Daily Hub — Morning Briefing Updater.

Fetches morning weather & PM 2.5 for Bang Phli, Samut Prakan (Open-Meteo),
computes Smart Running Alarm & Sleep/Caffeine Window, optionally checks
Google Maps Routes API (toll vs no-toll), updates data.json, and optionally
pushes a concise HTML summary to Telegram.

Dependencies: requests only (+ Python 3 standard library).
"""

from __future__ import annotations

import csv
import html
import io
import json
import os
import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import requests
from requests.adapters import HTTPAdapter

# ---------------------------------------------------------------------------
# Configuration (override via environment variables where helpful)
# ---------------------------------------------------------------------------
ICT = timezone(timedelta(hours=7))

LAT = 13.608
LON = 100.713
LOCATION_NAME = "Bang Phli, Samut Prakan"
TIMEZONE_NAME = "Asia/Bangkok"

MORNING_HOURS = ("05:00", "06:00", "07:00")
MAX_RAIN_PROB_PCT = 40
MAX_PM25 = 50.0

WAKE_TIME_RUN = "05:00"
WAKE_TIME_REST = "07:00"
FALL_ASLEEP_BUFFER_MIN = 15

COMMUTE_ORIGIN = (os.getenv("COMMUTE_ORIGIN") or "").strip() or f"{LAT},{LON}"
COMMUTE_ORIGIN_LABEL = (os.getenv("COMMUTE_ORIGIN_LABEL") or "").strip() or "Bang Phli"
COMMUTE_DESTINATION = (
    (os.getenv("COMMUTE_DESTINATION") or "").strip() or "13.7367,100.5603"
)
COMMUTE_DESTINATION_LABEL = (
    (os.getenv("COMMUTE_DESTINATION_LABEL") or "").strip() or "Asok / Central Bangkok"
)
COMMUTE_ARRIVE_BY = (os.getenv("COMMUTE_ARRIVE_BY") or "").strip() or "09:00"
COMMUTE_BUFFER_MIN = 10
DEFAULT_TOLL_MINUTES = 42
DEFAULT_NO_TOLL_MINUTES = 65

PRICE_TRACKER_CSV_URL = (os.getenv("PRICE_TRACKER_CSV_URL") or "").strip()
VITAMIN_CSV_URL = (os.getenv("VITAMIN_CSV_URL") or "").strip()

REQUEST_TIMEOUT_SEC = 15
DATA_FILE = Path(__file__).resolve().parent / "data.json"

TRAINING_SCHEDULE: dict[int, dict[str, str]] = {
    0: {
        "title": "Easy Aerobic Run",
        "detail": "6 km @ Zone 2 conversational pace · 5 min dynamic warm-up",
    },
    1: {
        "title": "Speed Intervals",
        "detail": "2 km warm-up · 6×400m @ 5K pace (90s jog) · 1.5 km cool-down",
    },
    2: {
        "title": "Recovery Jog + Core",
        "detail": "5 km very easy shakeout · 15 min core & hip mobility",
    },
    3: {
        "title": "Tempo Run",
        "detail": "2 km warm-up · 4 km @ threshold pace · 1.5 km cool-down",
    },
    4: {
        "title": "Active Rest / Mobility",
        "detail": "Light 30 min brisk walk or indoor foam rolling & stretching",
    },
    5: {
        "title": "Progression Run",
        "detail": "8 km starting easy and finishing final 2 km steady",
    },
    6: {
        "title": "Long Easy Run",
        "detail": "10–12 km @ Zone 2 conversational pace · Hydrate every 20 min",
    },
}

DEFAULT_PRIORITIES = [
    {
        "id": "p1",
        "text": "Complete top deep-work block before noon",
        "tag": "Focus",
    },
    {
        "id": "p2",
        "text": "Clear urgent messages and align daily milestones",
        "tag": "Work",
    },
    {
        "id": "p3",
        "text": "Mobility stretch, hydrate 2.5L & wind down on time",
        "tag": "Health",
    },
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def parse_hhmm(hhmm: str) -> tuple[int, int]:
    parts = hhmm.strip().split(":")
    return int(parts[0]), int(parts[1])


def shift_hhmm(hhmm: str, delta_minutes: int) -> str:
    h, m = parse_hhmm(hhmm)
    total = (h * 60 + m + delta_minutes) % (24 * 60)
    return f"{total // 60:02d}:{total % 60:02d}"


def classify_pm25(pm25: float | None) -> str:
    if pm25 is None:
        return "Unknown"
    if pm25 <= 15.0:
        return "Good"
    if pm25 <= 37.5:
        return "Moderate"
    if pm25 <= 50.0:
        return "Sensitive"
    if pm25 <= 75.0:
        return "Unhealthy"
    return "Very Unhealthy"


def load_existing_priorities() -> list[dict[str, str]]:
    if not DATA_FILE.exists():
        return DEFAULT_PRIORITIES
    try:
        existing = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        priorities = existing.get("priorities")
        if isinstance(priorities, list) and len(priorities) > 0:
            return priorities
    except (OSError, ValueError):
        pass
    return DEFAULT_PRIORITIES


def load_existing_price_tracker() -> list[dict[str, Any]]:
    if not DATA_FILE.exists():
        return []
    try:
        existing = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        items = existing.get("price_tracker")
        if isinstance(items, list):
            return items
    except (OSError, ValueError):
        pass
    return []


def _parse_price_value(raw: str) -> int | float | str:
    text = raw.strip()
    if not text:
        return ""
    cleaned = text.replace(",", "").replace("฿", "").replace("$", "").strip()
    try:
        num = float(cleaned)
        return int(num) if num.is_integer() else round(num, 2)
    except ValueError:
        return text


def fetch_price_tracker() -> list[dict[str, Any]]:
    existing = load_existing_price_tracker()
    if not PRICE_TRACKER_CSV_URL:
        return existing

    try:
        resp = HTTP.get(PRICE_TRACKER_CSV_URL, timeout=REQUEST_TIMEOUT_SEC)
        resp.raise_for_status()
        csv_text = resp.content.decode("utf-8-sig", errors="replace")

        reader = csv.DictReader(io.StringIO(csv_text))
        parsed_items: list[dict[str, Any]] = []

        for row in reader:
            norm = {
                (k or "").strip().lower().replace(" ", "_"): (v or "").strip()
                for k, v in row.items()
            }
            name = norm.get("name") or norm.get("item") or norm.get("product") or ""
            if not name:
                continue

            parsed_items.append(
                {
                    "name": name,
                    "platform": norm.get("platform") or norm.get("store") or "",
                    "current_price": _parse_price_value(
                        norm.get("current_price") or norm.get("current") or norm.get("price") or ""
                    ),
                    "target_price": _parse_price_value(
                        norm.get("target_price") or norm.get("target") or ""
                    ),
                    "status": norm.get("status") or "",
                    "url": norm.get("url") or norm.get("link") or "",
                    "note": norm.get("note") or norm.get("notes") or "",
                }
            )

        print(f"[price_tracker] Synced {len(parsed_items)} items from Google Sheets CSV.")
        return parsed_items
    except Exception as exc:  # noqa: BLE001 — preserve existing data on fetch/parse failure
        print(f"[price_tracker] CSV fetch failed, keeping existing data: {exc}")
        return existing


def load_existing_vitamins() -> list[dict[str, Any]]:
    if not DATA_FILE.exists():
        return []
    try:
        existing = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        items = existing.get("vitamins")
        if isinstance(items, list):
            return items
    except (OSError, ValueError):
        pass
    return []


def fetch_vitamins() -> list[dict[str, Any]]:
    existing = load_existing_vitamins()
    if not VITAMIN_CSV_URL:
        return existing

    try:
        resp = HTTP.get(VITAMIN_CSV_URL, timeout=REQUEST_TIMEOUT_SEC)
        resp.raise_for_status()
        csv_text = resp.content.decode("utf-8-sig", errors="replace")

        reader = csv.DictReader(io.StringIO(csv_text))
        parsed_items: list[dict[str, Any]] = []

        for row in reader:
            norm = {
                (k or "").strip().lower().replace(" ", "_"): (v or "").strip()
                for k, v in row.items()
            }
            name = (
                norm.get("name")
                or norm.get("vitamin")
                or norm.get("supplement")
                or norm.get("ชื่อ")
                or ""
            )
            if not name:
                continue

            parsed_items.append(
                {
                    "name": name,
                    "dosage": (
                        norm.get("dosage")
                        or norm.get("dose")
                        or norm.get("amount")
                        or norm.get("ปริมาณ")
                        or norm.get("ขนาด")
                        or ""
                    ),
                    "timing": (
                        norm.get("timing")
                        or norm.get("time")
                        or norm.get("เวลา")
                        or norm.get("ช่วงเวลา")
                        or ""
                    ),
                    "pair_with": (
                        norm.get("pair_with")
                        or norm.get("pair")
                        or norm.get("take_with")
                        or norm.get("ทานคู่")
                        or norm.get("กินคู่")
                        or ""
                    ),
                    "avoid_with": (
                        norm.get("avoid_with")
                        or norm.get("avoid")
                        or norm.get("dont_mix")
                        or norm.get("เลี่ยง")
                        or norm.get("ห้ามคู่")
                        or ""
                    ),
                    "status": norm.get("status") or norm.get("สถานะ") or "",
                }
            )

        print(f"[vitamins] Synced {len(parsed_items)} items from Google Sheets CSV.")
        return parsed_items
    except Exception as exc:  # noqa: BLE001 — preserve existing data on fetch/parse failure
        print(f"[vitamins] CSV fetch failed, keeping existing data: {exc}")
        return existing


# ---------------------------------------------------------------------------
# HTTP Session (OS Trust Store + certifi, full TLS verification)
# ---------------------------------------------------------------------------
class _SystemCertAdapter(HTTPAdapter):
    """Mount OS system trust store alongside certifi so Windows/Linux CAs work."""

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> Any:
        kwargs["ssl_context"] = ssl.create_default_context()
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, *args: Any, **kwargs: Any) -> Any:
        kwargs["ssl_context"] = ssl.create_default_context()
        return super().proxy_manager_for(*args, **kwargs)


def _create_http_session() -> requests.Session:
    session = requests.Session()
    if not (os.getenv("REQUESTS_CA_BUNDLE") or os.getenv("CURL_CA_BUNDLE")):
        session.mount("https://", _SystemCertAdapter())
    return session


HTTP = _create_http_session()


# ---------------------------------------------------------------------------
# Open-Meteo Weather & Air Quality
# ---------------------------------------------------------------------------
def fetch_open_meteo_running(now_ict: datetime) -> dict[str, Any]:
    today_iso = now_ict.strftime("%Y-%m-%d")

    weather_resp = HTTP.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": LAT,
            "longitude": LON,
            "hourly": "precipitation_probability,temperature_2m",
            "timezone": TIMEZONE_NAME,
            "forecast_days": 2,
        },
        timeout=REQUEST_TIMEOUT_SEC,
    )
    weather_resp.raise_for_status()
    weather_hourly = weather_resp.json().get("hourly", {})

    aq_resp = HTTP.get(
        "https://air-quality-api.open-meteo.com/v1/air-quality",
        params={
            "latitude": LAT,
            "longitude": LON,
            "hourly": "pm2_5",
            "timezone": TIMEZONE_NAME,
            "forecast_days": 2,
        },
        timeout=REQUEST_TIMEOUT_SEC,
    )
    aq_resp.raise_for_status()
    aq_hourly = aq_resp.json().get("hourly", {})

    w_times = weather_hourly.get("time", [])
    w_rain = weather_hourly.get("precipitation_probability", [])
    w_temp = weather_hourly.get("temperature_2m", [])

    aq_times = aq_hourly.get("time", [])
    aq_pm25 = aq_hourly.get("pm2_5", [])

    weather_map: dict[str, tuple[int | None, float | None]] = {}
    for idx, ts in enumerate(w_times):
        rain_val = w_rain[idx] if idx < len(w_rain) else None
        temp_val = w_temp[idx] if idx < len(w_temp) else None
        weather_map[ts] = (
            int(round(rain_val)) if rain_val is not None else None,
            round(float(temp_val), 1) if temp_val is not None else None,
        )

    aq_map: dict[str, float | None] = {}
    fallback_pm25: float | None = None
    for idx, ts in enumerate(aq_times):
        val = aq_pm25[idx] if idx < len(aq_pm25) else None
        if val is not None:
            rounded = round(float(val), 1)
            aq_map[ts] = rounded
            if fallback_pm25 is None and ts.startswith(today_iso):
                fallback_pm25 = rounded
        else:
            aq_map[ts] = None

    hourly_window: list[dict[str, Any]] = []
    rain_samples: list[int] = []
    pm25_samples: list[float] = []
    temp_samples: list[float] = []

    for hhmm in MORNING_HOURS:
        key = f"{today_iso}T{hhmm}"
        rain_v, temp_v = weather_map.get(key, (None, None))
        pm_v = aq_map.get(key)
        if pm_v is None:
            pm_v = fallback_pm25

        if rain_v is not None:
            rain_samples.append(rain_v)
        if pm_v is not None:
            pm25_samples.append(pm_v)
        if temp_v is not None:
            temp_samples.append(temp_v)

        hourly_window.append(
            {
                "time": hhmm,
                "rain_probability_pct": rain_v if rain_v is not None else 0,
                "pm25": pm_v if pm_v is not None else 0.0,
                "temperature_c": temp_v if temp_v is not None else 0.0,
            }
        )

    max_rain = max(rain_samples) if rain_samples else 0
    max_pm25 = max(pm25_samples) if pm25_samples else 0.0
    avg_temp = round(sum(temp_samples) / len(temp_samples), 1) if temp_samples else 0.0

    rain_ok = max_rain <= MAX_RAIN_PROB_PCT
    pm_ok = max_pm25 <= MAX_PM25
    can_run = rain_ok and pm_ok

    if can_run:
        wake_time = WAKE_TIME_RUN
        status_label = "GOOD TO RUN"
        reason = (
            f"Clear morning window: rain {max_rain}% and PM 2.5 {max_pm25:.1f} µg/m³."
        )
    else:
        wake_time = WAKE_TIME_REST
        status_label = "SKIP OUTDOOR RUN"
        blockers = []
        if not rain_ok:
            blockers.append(f"high rain chance ({max_rain}%)")
        if not pm_ok:
            blockers.append(f"elevated PM 2.5 ({max_pm25:.1f} µg/m³)")
        reason = "Indoor / rest day recommended due to " + " and ".join(blockers) + "."

    training_plan = TRAINING_SCHEDULE[now_ict.weekday()]
    if not can_run:
        training_plan = {
            "title": f"Indoor Swap ({training_plan['title']})",
            "detail": "Treadmill, indoor cycling, or 25 min core & mobility instead of outdoor run",
        }

    return {
        "can_run": can_run,
        "status_label": status_label,
        "reason": reason,
        "window_label": f"{MORNING_HOURS[0]} – {MORNING_HOURS[-1]}",
        "rain_probability_pct": max_rain,
        "pm25": round(max_pm25, 1),
        "pm25_category": classify_pm25(max_pm25),
        "temperature_c": avg_temp,
        "wake_time": wake_time,
        "thresholds": {
            "max_rain_pct": MAX_RAIN_PROB_PCT,
            "max_pm25": MAX_PM25,
        },
        "training_plan": training_plan,
        "hourly_window": hourly_window,
    }


# ---------------------------------------------------------------------------
# Sleep & Caffeine Window Calculation
# ---------------------------------------------------------------------------
def build_sleep_caffeine(wake_time: str) -> dict[str, Any]:
    cycles_spec = [
        (6, "Optimal Recovery", False),
        (5, "Recommended", True),
        (4, "Latest / Max", False),
    ]

    bedtime_options = []
    recommended_bedtime = ""
    for cycles, label, is_rec in cycles_spec:
        sleep_minutes = cycles * 90
        bedtime = shift_hhmm(wake_time, -(sleep_minutes + FALL_ASLEEP_BUFFER_MIN))
        if is_rec:
            recommended_bedtime = bedtime
        bedtime_options.append(
            {
                "cycles": cycles,
                "hours": round(sleep_minutes / 60.0, 1),
                "bedtime": bedtime,
                "label": label,
                "recommended": is_rec,
            }
        )

    caffeine_early = shift_hhmm(recommended_bedtime, -10 * 60)
    caffeine_latest = shift_hhmm(recommended_bedtime, -8 * 60)

    return {
        "wake_time": wake_time,
        "fall_asleep_buffer_min": FALL_ASLEEP_BUFFER_MIN,
        "recommended_bedtime": recommended_bedtime,
        "bedtime_options": bedtime_options,
        "caffeine_cutoff": {
            "ideal_10h": caffeine_early,
            "latest_8h": caffeine_latest,
            "window_label": f"{caffeine_early} – {caffeine_latest}",
        },
    }


# ---------------------------------------------------------------------------
# Smart Commute (Google Maps Routes API v2 with Graceful Fallback)
# ---------------------------------------------------------------------------
def _to_routes_waypoint(value: str) -> dict[str, Any]:
    parts = [p.strip() for p in value.split(",")]
    if len(parts) == 2:
        try:
            return {
                "location": {
                    "latLng": {
                        "latitude": float(parts[0]),
                        "longitude": float(parts[1]),
                    }
                }
            }
        except ValueError:
            pass
    return {"address": value}


def _query_google_route_minutes(api_key: str, avoid_tolls: bool) -> int:
    url = "https://routes.googleapis.com/directions/v2:computeRoutes"
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": "routes.duration",
    }
    payload = {
        "origin": _to_routes_waypoint(COMMUTE_ORIGIN),
        "destination": _to_routes_waypoint(COMMUTE_DESTINATION),
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE",
        "routeModifiers": {"avoidTolls": avoid_tolls},
    }
    resp = HTTP.post(
        url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT_SEC
    )
    resp.raise_for_status()
    routes = resp.json().get("routes", [])
    if not routes:
        raise ValueError("Google Routes API returned no routes")
    duration_str = str(routes[0].get("duration", "0s")).rstrip("s")
    seconds = int(float(duration_str))
    return max(1, round(seconds / 60))


def build_commute() -> dict[str, Any]:
    api_key = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()
    toll_min = DEFAULT_TOLL_MINUTES
    no_toll_min = DEFAULT_NO_TOLL_MINUTES
    source = "default_estimate"

    if api_key:
        try:
            toll_min = _query_google_route_minutes(api_key, avoid_tolls=False)
            no_toll_min = _query_google_route_minutes(api_key, avoid_tolls=True)
            source = "google_routes_api"
        except Exception as exc:  # noqa: BLE001 — intentional graceful fallback
            print(f"[commute] Google Routes API failed, using defaults: {exc}")

    time_saved = max(0, no_toll_min - toll_min)
    if time_saved >= 10:
        recommended_route = "toll"
        recommended_label = "Take Expressway (Toll)"
        chosen_minutes = toll_min
    else:
        recommended_route = "no_toll"
        recommended_label = "Skip Toll (Local Route)"
        chosen_minutes = no_toll_min

    leave_by = shift_hhmm(
        COMMUTE_ARRIVE_BY, -(chosen_minutes + COMMUTE_BUFFER_MIN)
    )

    maps_url = (
        "https://www.google.com/maps/dir/?api=1"
        f"&origin={quote_plus(COMMUTE_ORIGIN)}"
        f"&destination={quote_plus(COMMUTE_DESTINATION)}"
        "&travelmode=driving"
    )
    if recommended_route == "no_toll":
        maps_url += "&avoid=tolls"

    return {
        "origin_label": COMMUTE_ORIGIN_LABEL,
        "destination_label": COMMUTE_DESTINATION_LABEL,
        "target_arrival": COMMUTE_ARRIVE_BY,
        "toll_minutes": toll_min,
        "no_toll_minutes": no_toll_min,
        "time_saved_minutes": time_saved,
        "recommended_route": recommended_route,
        "recommended_label": recommended_label,
        "leave_by": leave_by,
        "buffer_minutes": COMMUTE_BUFFER_MIN,
        "google_maps_url": maps_url,
        "source": source,
    }


# ---------------------------------------------------------------------------
# Telegram HTML Summary
# ---------------------------------------------------------------------------
def send_telegram_summary(data: dict[str, Any]) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[telegram] Skipped (TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set).")
        return

    run = data["running"]
    sleep = data["sleep_caffeine"]
    commute = data["commute"]

    run_icon = "🏃‍♂️" if run["can_run"] else "🛌"
    bed_lines = " | ".join(
        f"{opt['cycles']}c: <b>{opt['bedtime']}</b>"
        for opt in sleep["bedtime_options"]
    )

    message = (
        f"<b>☀️ Daily Hub — {html.escape(data['date_label'])}</b>\n"
        f"📍 {html.escape(data['location']['name'])}\n\n"
        f"{run_icon} <b>Running Alarm: {html.escape(run['status_label'])}</b>\n"
        f"• Wake: <b>{run['wake_time']}</b> · Rain: <b>{run['rain_probability_pct']}%</b> · "
        f"PM2.5: <b>{run['pm25']}</b> ({html.escape(run['pm25_category'])})\n"
        f"• Plan: {html.escape(run['training_plan']['title'])}\n\n"
        f"😴 <b>Sleep &amp; Caffeine</b>\n"
        f"• Bedtime: {bed_lines}\n"
        f"• ☕ Cutoff: <b>{sleep['caffeine_cutoff']['window_label']}</b>\n\n"
        f"🚗 <b>Commute ({html.escape(commute['origin_label'])} → {html.escape(commute['destination_label'])})</b>\n"
        f"• Toll: <b>{commute['toll_minutes']}m</b> vs No-Toll: <b>{commute['no_toll_minutes']}m</b> "
        f"(Save {commute['time_saved_minutes']}m)\n"
        f"• Leave by: <b>{commute['leave_by']}</b> — "
        f"<a href=\"{html.escape(commute['google_maps_url'])}\">Open Maps</a>"
    )

    resp = HTTP.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=REQUEST_TIMEOUT_SEC,
    )
    resp.raise_for_status()
    print("[telegram] Morning briefing sent.")


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
def main() -> None:
    now_ict = datetime.now(ICT)
    print(f"[daily-hub] Updating briefing for {now_ict.strftime('%Y-%m-%d %H:%M ICT')}...")

    running = fetch_open_meteo_running(now_ict)
    sleep_caffeine = build_sleep_caffeine(running["wake_time"])
    commute = build_commute()
    priorities = load_existing_priorities()
    vitamins = fetch_vitamins()
    price_tracker = fetch_price_tracker()

    payload = {
        "updated_at": now_ict.isoformat(timespec="seconds"),
        "date_iso": now_ict.strftime("%Y-%m-%d"),
        "date_label": now_ict.strftime("%a, %d %b %Y"),
        "location": {
            "name": LOCATION_NAME,
            "lat": LAT,
            "lon": LON,
            "timezone": TIMEZONE_NAME,
        },
        "running": running,
        "sleep_caffeine": sleep_caffeine,
        "commute": commute,
        "priorities": priorities,
        "vitamins": vitamins,
        "price_tracker": price_tracker,
    }

    DATA_FILE.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(
        f"[daily-hub] Wrote {DATA_FILE.name}: wake={running['wake_time']}, "
        f"rain={running['rain_probability_pct']}%, pm25={running['pm25']}, "
        f"commute={commute['toll_minutes']}m/{commute['no_toll_minutes']}m ({commute['source']})"
    )

    try:
        send_telegram_summary(payload)
    except Exception as exc:  # noqa: BLE001 — do not fail data.json update on notification error
        print(f"[telegram] Failed to send summary: {exc}")


if __name__ == "__main__":
    main()
