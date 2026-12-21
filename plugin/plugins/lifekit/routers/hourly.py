"""Hourly-forecast router (next 48 hours)."""

from __future__ import annotations

from typing import Any, Dict, List

from plugin.sdk.plugin import Ok, plugin_entry, quick_action, tr
from plugin.sdk.shared.core.router import PluginRouter

from .._api import RAIN_CODES, ForecastError, fetch_forecast
from .._chat import push_lifekit_content
from .._coerce import clamp_int, timezone_name
from .._contracts import HourlyForecastParams, HourlyForecastResult
from .._location import LocationPurpose
from .._location_entry import (
    apply_location_assumption,
    location_unavailable_result,
    upstream_unavailable_result,
)

_HOURLY_VARS = (
    "temperature_2m,apparent_temperature,precipitation_probability,"
    "precipitation,weather_code,wind_speed_10m,uv_index"
)


class HourlyForecastRouter(PluginRouter):
    """hourly_forecast entry: hourly weather for the next 48 hours."""

    def __init__(self):
        super().__init__(name="hourly_forecast")

    @plugin_entry(
        id="hourly_forecast",
        name=tr("entries.hourlyForecast.name", default="Hourly forecast"),
        description=tr("entries.hourlyForecast.description", default="Get hourly temperature, precipitation, and wind forecasts for up to 168 hours."),
        params=HourlyForecastParams,
        llm_result_model=HourlyForecastResult,
    )
    @quick_action(icon="📊", priority=8)
    async def hourly_forecast(
        self,
        params: HourlyForecastParams | None = None,
        city: str = "",
        hours: int = 48,
        **_,
    ):
        if params is not None:
            city = params.city
            hours = params.hours

        plugin = self.main_plugin
        plugin._resolve_locale()
        i18n = plugin._i18n
        hours = clamp_int(hours, 48, 1, 168)

        loc, loc_err = await plugin._resolve_location(city, purpose=LocationPurpose.WEATHER)
        if not loc:
            return location_unavailable_result(loc_err, i18n)

        tz = timezone_name(loc.get("timezone"), plugin._cfg.get("timezone"))

        try:
            data = await fetch_forecast(
                loc["lat"], loc["lon"],
                days=1,
                tz=tz,
                hourly_vars=_HOURLY_VARS,
                forecast_hours=hours,
            )
        except ForecastError as e:
            err_key = "error.forecast_timeout" if e.cause == "timeout" else "error.fetch_failed"
            return upstream_unavailable_result(
                i18n.t(err_key, city=loc["city"]), i18n, location=loc,
            )

        hourly = data.get("hourly", {})
        times = hourly.get("time", [])
        result_hours: List[Dict[str, Any]] = []

        for i, t in enumerate(times):
            code = _safe_idx(hourly, "weather_code", i)
            result_hours.append({
                "time": t,
                "temp": _safe_idx(hourly, "temperature_2m", i),
                "feels_like": _safe_idx(hourly, "apparent_temperature", i),
                "precip_prob": _safe_idx(hourly, "precipitation_probability", i),
                "precip_mm": _safe_idx(hourly, "precipitation", i),
                "weather": plugin._wmo_text(code) if code is not None else "",
                "weather_code": code,
                "wind_speed": _safe_idx(hourly, "wind_speed_10m", i),
                "uv_index": _safe_idx(hourly, "uv_index", i),
            })

        # Generate a summary: temperature range and precipitation periods
        temps = [h["temp"] for h in result_hours if h["temp"] is not None]
        rain_hours = [
            h["time"] for h in result_hours
            if isinstance(h.get("weather_code"), int) and h["weather_code"] in RAIN_CODES
        ]

        parts = [f"{loc['city']}"]
        if temps:
            parts.append(i18n.t(
                "summary.hourly_temp_range",
                low=min(temps), high=max(temps), count=len(result_hours),
            ))
        if rain_hours:
            # Show only the first few precipitation periods
            shown = rain_hours[:4]
            suffix = f" (+{len(rain_hours) - 4})" if len(rain_hours) > 4 else ""
            parts.append(i18n.t(
                "summary.hourly_rain_times",
                times=", ".join(t.split("T")[1] if "T" in t else t for t in shown) + suffix,
            ))
        else:
            parts.append(i18n.t("summary.hourly_no_rain"))

        summary = " | ".join(parts)

        # Push an hourly-forecast card to the chat window
        hour_lines = []
        for h in result_hours[:8]:
            t_str = h["time"].split("T")[1][:5] if "T" in h["time"] else h["time"]
            temp_str = f"{h['temp']}°C" if h["temp"] is not None else "—"
            hour_lines.append(f"{t_str}  {h['weather']}  {temp_str}  {i18n.t('runtime.rain_chance', percent=h.get('precip_prob', 0))}")

        blocks = [
            {"type": "text", "text": f"{loc['city']} — {i18n.t('runtime.hourly_title')}"},
        ]
        if temps:
            blocks.append({"type": "text", "text": f"{min(temps)}~{max(temps)}°C"})
        if hour_lines:
            blocks.append({"type": "text", "text": "\n".join(hour_lines)})
        if len(result_hours) > 8:
            blocks.append({"type": "text", "text": f"… +{len(result_hours) - 8} {i18n.t('runtime.more_hours')}"})

        push_lifekit_content(plugin, blocks)

        return Ok(apply_location_assumption({
            "status": "ready",
            "city": loc["city"],
            "summary": summary,
            "hours": result_hours,
            "total_hours": len(result_hours),
        }, loc, i18n))


def _safe_idx(data: Dict[str, Any], field: str, idx: int) -> Any:
    arr = data.get(field)
    if isinstance(arr, list) and 0 <= idx < len(arr):
        return arr[idx]
    return None
