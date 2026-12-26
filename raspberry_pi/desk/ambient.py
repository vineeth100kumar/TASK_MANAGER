"""
ambient.py - the clock's quieter jobs: the weather, rain ahead and the Pi's vitals.
"""

import datetime
import os
import shutil
from typing import List, Optional, Tuple

import httpx

# Bengaluru, where LUMO has always lived, unless the Pi's environment says otherwise.
LAT = float(os.getenv("SAGE_DESK_LAT", "13.003648"))
LON = float(os.getenv("SAGE_DESK_LON", "77.628993"))
RAIN_CHANCE = 60     # percent: rain is worth a warning from here
RAIN_AHEAD = 3       # hours ahead to look
RAIN_BARS = 12


def weather_icon(code: int) -> str:
    """An open-meteo weather code as one of the clock's five icons."""
    if 1 <= code <= 3 or code in (45, 48):
        return "cloudy"
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "rain"
    if 71 <= code <= 77 or code in (85, 86):
        return "snow"
    if 95 <= code <= 99:
        return "storm"
    return "clear"


async def fetch_weather(lat: float = LAT, lon: float = LON) -> Optional[dict]:
    """The WEATHER command for right now, or None if open-meteo can't be reached.
    With the day's high, low, sunrise and sunset (minutes of the day) when it
    has them, and under "hours" each hour's (local time, rain chance), which
    the desk keeps for itself."""
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current_weather=true"
           "&hourly=precipitation_probability,precipitation&daily=temperature_2m_max,temperature_2m_min,sunrise,sunset"
           "&timezone=auto&forecast_days=2")
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            res = await client.get(url)
        res.raise_for_status()
        data = res.json()
        current = data.get("current_weather", {})
        weather = {
            "cmd": "WEATHER",
            "temp_c": round(float(current.get("temperature", 0.0)), 1),
            "icon": weather_icon(int(current.get("weathercode", 0))),
        }
    except Exception:
        return None
    try:
        daily = data["daily"]
        weather.update(hi=round(daily["temperature_2m_max"][0]), lo=round(daily["temperature_2m_min"][0]))
        for name in ("sunrise", "sunset"):
            at = datetime.datetime.fromisoformat(daily[name][0])
            weather[name] = at.hour * 60 + at.minute
    except (KeyError, IndexError, TypeError, ValueError):
        pass
    try:
        hourly = data["hourly"]
        weather["hours"] = [(t, int(p or 0)) for t, p in zip(hourly["time"], hourly["precipitation_probability"])]
    except (KeyError, TypeError, ValueError):
        pass
    return weather


def _hour_list(hours: list, now: datetime.datetime) -> List[Tuple[datetime.datetime, int]]:
    return [(datetime.datetime.fromisoformat(t).replace(tzinfo=now.tzinfo), p) for t, p in hours]


def rain_spell(hours: list, now: datetime.datetime) -> Optional[Tuple[datetime.datetime, datetime.datetime]]:
    """(start, end) of the first run of likely-rain hours that starts within
    the next few hours (or is under way), else None."""
    start = end = None
    for at, chance in _hour_list(hours, now):
        if at + datetime.timedelta(hours=1) <= now:
            continue
        if chance >= RAIN_CHANCE and (start or at <= now + datetime.timedelta(hours=RAIN_AHEAD)):
            start = start or at
            end = at + datetime.timedelta(hours=1)
        elif start:
            break
    return (start, end) if start else None


def rain_bars(hours: list, now: datetime.datetime) -> Tuple[int, List[int]]:
    """(the first bar's hour, twelve chances from this hour on)."""
    this_hour = now.replace(minute=0, second=0, microsecond=0)
    ahead = [p for at, p in _hour_list(hours, now) if at >= this_hour][:RAIN_BARS]
    return this_hour.hour, [max(0, min(100, p)) for p in ahead] + [0] * (RAIN_BARS - len(ahead))


class Vitals:
    """CPU temperature and load, memory and disk use, read from /proc and /sys."""

    def __init__(self, root: str = "/") -> None:
        self.root = root
        self._prev: Tuple[float, float] = (0.0, 0.0)

    def _read(self, path: str) -> str:
        with open(os.path.join(self.root, path.lstrip("/"))) as f:
            return f.read()

    def cpu_temp(self) -> float:
        try:
            return round(int(self._read("/sys/class/thermal/thermal_zone0/temp").strip()) / 1000, 1)
        except (OSError, ValueError):
            return 0.0

    def cpu_pct(self) -> int:
        """Busy share since the last call."""
        try:
            parts = [float(x) for x in self._read("/proc/stat").splitlines()[0].split()[1:8]]
        except (OSError, ValueError, IndexError):
            return 0
        idle, total = parts[3] + parts[4], sum(parts)
        d_idle, d_total = idle - self._prev[0], total - self._prev[1]
        self._prev = (idle, total)
        return max(0, min(100, int((1 - d_idle / d_total) * 100))) if d_total > 0 else 0

    def ram_pct(self) -> int:
        try:
            mem = {}
            for line in self._read("/proc/meminfo").splitlines():
                name, _, rest = line.partition(":")
                if rest.split():
                    mem[name.strip()] = int(rest.split()[0])
            return int((1 - mem.get("MemAvailable", mem.get("MemFree", 0)) / mem["MemTotal"]) * 100)
        except (OSError, ValueError, KeyError, ZeroDivisionError):
            return 0

    def disk_pct(self) -> int:
        try:
            usage = shutil.disk_usage(self.root)
            return int(usage.used / usage.total * 100)
        except OSError:
            return 0

    def command(self) -> dict:
        return {
            "cmd": "SYSTEM_STATS",
            "cpu_temp": self.cpu_temp(),
            "cpu_pct": self.cpu_pct(),
            "ram_pct": self.ram_pct(),
            "disk_pct": self.disk_pct(),
        }
