"""Location lookup and edition-time weather snapshots from Open-Meteo."""

import math
import logging
from datetime import date, datetime

import requests

log = logging.getLogger(__name__)

WEATHER_ICONS = {
    "Clear sky": "☀️", "Partly cloudy": "🌤️", "Overcast": "☁️",
    "Fog": "🌫️", "Drizzle": "🌦️", "Rain": "🌧️",
    "Snow": "🌨️", "Thunderstorms": "⛈️",
}


def icon_for_condition(description):
    return WEATHER_ICONS.get(description, "🌡️")


def search_locations(query):
    response = requests.get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": query, "count": 8, "language": "en", "format": "json"},
        timeout=(5, 15),
    )
    response.raise_for_status()
    return [
        {"name": ", ".join(filter(None, [place["name"], place.get("admin1"), place.get("country")])),
         "latitude": place["latitude"], "longitude": place["longitude"]}
        for place in response.json().get("results", [])
    ]


def condition(code):
    if code == 0:
        return "Clear sky"
    if code in (1, 2, 3):
        return "Partly cloudy" if code != 3 else "Overcast"
    if code in (45, 48):
        return "Fog"
    if code in (51, 53, 55, 56, 57):
        return "Drizzle"
    if code in (61, 63, 65, 66, 67, 80, 81, 82):
        return "Rain"
    if code in (71, 73, 75, 77, 85, 86):
        return "Snow"
    if code in (95, 96, 99):
        return "Thunderstorms"
    return "Conditions unavailable"


BEAUFORT_LIMITS = (1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118)
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def number_or_none(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def optional_series(hourly, name, length):
    values = hourly.get(name)
    if not isinstance(values, list) or len(values) != length:
        return [None] * length
    return [number_or_none(value) for value in values]


def clock(timestamp):
    try:
        return datetime.fromisoformat(timestamp).strftime("%H:%M")
    except (TypeError, ValueError):
        return None


def hourly_forecast(hourly, local_date):
    fields = ("time", "temperature_2m", "precipitation_probability", "weather_code")
    values = [hourly[field] for field in fields]
    if not all(isinstance(value, list) and len(value) == len(values[0]) for value in values):
        raise ValueError("Hourly weather fields have inconsistent lengths.")
    length = len(values[0])
    extras = {name: optional_series(hourly, name, length) for name in (
        "apparent_temperature", "wind_speed_10m", "wind_direction_10m", "precipitation", "sunshine_duration")}
    hours = []
    for position, (timestamp, temperature, rain, code) in enumerate(zip(*values)):
        instant = datetime.fromisoformat(timestamp)
        if instant.date().isoformat() != local_date:
            continue
        if instant.tzinfo is not None or instant.minute or instant.second or instant.microsecond:
            raise ValueError("Hourly weather contains an invalid local time.")
        if temperature is not None and not (
                isinstance(temperature, (int, float)) and math.isfinite(temperature)):
            raise ValueError("Hourly weather contains an invalid temperature.")
        if rain is not None and not (isinstance(rain, (int, float)) and math.isfinite(rain) and 0 <= rain <= 100):
            raise ValueError("Hourly weather contains invalid precipitation.")
        feels, speed, direction, precipitation, sunshine = (
            extras[name][position] for name in ("apparent_temperature", "wind_speed_10m",
                                                "wind_direction_10m", "precipitation", "sunshine_duration"))
        hour = {"time": instant.strftime("%H:%M"), "temperature": round(temperature) if temperature is not None else None,
                "rain": rain, "condition": condition(code)}
        if feels is not None:
            hour["feels_like"] = round(feels)
        if speed is not None:
            hour["wind_kmh"] = round(speed)
            hour["wind_beaufort"] = sum(speed >= limit for limit in BEAUFORT_LIMITS)
        if direction is not None:
            hour["wind_degrees"] = round(direction) % 360
        if precipitation is not None and precipitation >= 0:
            hour["precipitation_mm"] = round(precipitation, 1)
        if sunshine is not None and sunshine >= 0:
            hour["sun"] = min(100, round(sunshine / 36))
        hours.append(hour)
    if not 23 <= len(hours) <= 25:
        raise ValueError("Hourly weather does not cover the full local day.")
    times = [hour["time"] for hour in hours]
    if times[0] != "00:00" or times[-1] != "23:00" or times != sorted(times):
        raise ValueError("Hourly weather contains an incomplete or unordered local day.")
    return hours


def fetch_forecast(location):
    response = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={"latitude": location["latitude"], "longitude": location["longitude"],
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
                "hourly": ("temperature_2m,apparent_temperature,precipitation_probability,precipitation,"
                           "weather_code,wind_speed_10m,wind_direction_10m,sunshine_duration"),
                "timezone": "auto", "forecast_days": 7, "temperature_unit": "celsius"},
        timeout=(5, 15),
    )
    response.raise_for_status()
    payload = response.json()
    daily = payload["daily"]
    dates = daily["time"]
    if len(dates) != 7:
        raise ValueError("Weather provider did not return seven forecast days.")
    days = []
    for index, day in enumerate(dates):
        date.fromisoformat(day)
        high, low = daily["temperature_2m_max"][index], daily["temperature_2m_min"][index]
        rain = daily["precipitation_probability_max"][index]
        if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (high, low)):
            raise ValueError("Weather provider returned missing temperatures.")
        if rain is not None and not (isinstance(rain, (int, float)) and math.isfinite(rain) and 0 <= rain <= 100):
            raise ValueError("Weather provider returned invalid precipitation.")
        entry = {"date": day, "condition": condition(daily["weather_code"][index]),
                 "high": round(high), "low": round(low), "rain": rain}
        for key in ("sunrise", "sunset"):
            times = daily.get(key)
            value = clock(times[index]) if isinstance(times, list) and len(times) == len(dates) else None
            if value:
                entry[key] = value
        days.append(entry)
    try:
        hours = hourly_forecast(payload["hourly"], days[0]["date"])
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        log.warning("Hourly weather unavailable for %s: %s", location.get("name", "location"), exc)
        hours = []
    return {"timezone": payload["timezone"], "days": days, "hours": hours}


def wind_label(degrees):
    return COMPASS[round(degrees / 45) % 8]


def present(forecast):
    """Add display-only values (chart geometry, compass labels) to a stored forecast snapshot."""
    days = forecast.get("days") or []
    if not days:
        return forecast
    top = max(day["high"] for day in days)
    bottom = min(day["low"] for day in days)
    span = max(top - bottom, 1)
    width, height, pad_top, pad_bottom = 700, 210, 34, 34
    chart = []
    for index, day in enumerate(days):
        weekday = date.fromisoformat(day["date"]).weekday()
        chart.append({
            "x": round((index + .5) * width / len(days)),
            "high_y": round(pad_top + (top - day["high"]) / span * (height - pad_top - pad_bottom)),
            "low_y": round(pad_top + (top - day["low"]) / span * (height - pad_top - pad_bottom)),
            "weekday": WEEKDAYS[weekday], "weekend": weekday >= 5,
            "label": day["date"][8:] + "-" + day["date"][5:7],
            "col": index * width // len(days), "col_width": width // len(days),
            **day,
        })
    hours = []
    for hour in forecast.get("hours") or []:
        hours.append({**hour, "wind_label": wind_label(hour["wind_degrees"]) if "wind_degrees" in hour else None})
    temperatures = [hour["temperature"] for hour in hours if hour.get("temperature") is not None]
    return {**forecast, "chart": chart, "chart_width": width, "chart_height": height, "hours": hours,
            "coldest": min(temperatures) if temperatures else None,
            "warmest": max(temperatures) if temperatures else None}
