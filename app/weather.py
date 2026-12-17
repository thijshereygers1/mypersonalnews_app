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


def hourly_forecast(hourly, local_date):
    fields = ("time", "temperature_2m", "precipitation_probability", "weather_code")
    values = [hourly[field] for field in fields]
    if not all(isinstance(value, list) and len(value) == len(values[0]) for value in values):
        raise ValueError("Hourly weather fields have inconsistent lengths.")
    hours = []
    for timestamp, temperature, rain, code in zip(*values):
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
        hours.append({"time": instant.strftime("%H:%M"), "temperature": round(temperature) if temperature is not None else None,
                      "rain": rain, "condition": condition(code)})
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
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "hourly": "temperature_2m,precipitation_probability,weather_code",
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
        days.append({"date": day, "condition": condition(daily["weather_code"][index]),
                     "high": round(high), "low": round(low), "rain": rain})
    try:
        hours = hourly_forecast(payload["hourly"], days[0]["date"])
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        log.warning("Hourly weather unavailable for %s: %s", location.get("name", "location"), exc)
        hours = []
    return {"timezone": payload["timezone"], "days": days, "hours": hours}
