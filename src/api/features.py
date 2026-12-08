"""Input contracts of the two models and how their feature rows are built."""

import numpy as np
import pandas as pd

from common import DataUnavailable


# Column order must match the trained artifacts exactly.
FEATURES = ["hora", "dia_semana", "mes", "temperature_2m",
            "demanda_lag_1", "demanda_lag_24", "demanda_lag_168", "media_24h"]
# Price model V06 (XGBoost, notebooks/modelo_precios_futuro_24h.ipynb).
PRICE_FEATURES = ["hora", "dia_semana", "mes", "dia_mes", "dia_anio", "periodo",
                  "precio_lag_24", "precio_lag_168", "precio_lag_336",
                  "media_24h_previas", "media_7dias_previos",
                  "hora_sin", "hora_cos", "dia_semana_sin", "dia_semana_cos",
                  "dia_anio_sin", "dia_anio_cos", "es_fin_semana"]
PRICE_LAGS = (24, 168, 336)
HISTORY_HOURS = 168
# 2.0TD tariff: weekends and these fixed national holidays are valley (P3) all day.
NATIONAL_HOLIDAYS = {(1, 1), (1, 6), (5, 1), (8, 15), (10, 12), (11, 1), (12, 6), (12, 8), (12, 25)}
PEAK, FLAT, VALLEY = 1, 2, 3


def prepare_features(demand: pd.Series, timestamps: pd.DatetimeIndex,
                     temperatures: pd.Series) -> pd.DataFrame:
    """Reproduce the training notebook's lag and rolling-window definitions."""
    values = pd.Series(demand, dtype="float64").reset_index(drop=True)
    times = pd.DatetimeIndex(pd.to_datetime(timestamps, utc=True))
    temps = pd.Series(temperatures, dtype="float64").reset_index(drop=True)
    if len(values) < HISTORY_HOURS or len(times) != len(values) or len(temps) != len(values):
        raise DataUnavailable("Se requieren 168 horas consecutivas de demanda y temperatura.")
    if not times.is_monotonic_increasing or times.has_duplicates:
        raise DataUnavailable("La serie horaria no está ordenada o contiene duplicados.")
    intervals = times.to_series().diff().dropna()
    if not intervals.eq(pd.Timedelta(hours=1)).all():
        raise DataUnavailable("Hay huecos en la serie y se requieren horas consecutivas.")
    if not np.isfinite(values).all() or not np.isfinite(temps).all():
        raise DataUnavailable("Hay valores nulos o no finitos en los datos de entrada.")
    stamp = times[-1]
    return pd.DataFrame([{
        "hora": stamp.hour, "dia_semana": stamp.day_of_week, "mes": stamp.month,
        "temperature_2m": temps.iloc[-1], "demanda_lag_1": values.iloc[-1],
        "demanda_lag_24": values.iloc[-24], "demanda_lag_168": values.iloc[-HISTORY_HOURS],
        "media_24h": values.iloc[-24:].mean(),
    }], columns=FEATURES)


def tariff_period(stamp: pd.Timestamp) -> int:
    """2.0TD period of a local hour: 1 peak, 2 flat, 3 valley (as in the PVPC data)."""
    if stamp.dayofweek >= 5 or (stamp.month, stamp.day) in NATIONAL_HOLIDAYS or stamp.hour < 8:
        return VALLEY
    return PEAK if 10 <= stamp.hour < 14 or 18 <= stamp.hour < 22 else FLAT


def price_features(prices: pd.Series, day_hours: pd.DatetimeIndex) -> pd.DataFrame:
    """Rows of the price model for local hours of ONE day, as in the training notebook.

    `prices` is the hourly €/MWh series indexed by UTC hour (published PVPC, plus model
    estimates for hours not yet published). Each hour takes the price of the same hour 1, 7
    and 14 days earlier; the day's means are those of the 24 and 168 hours before its 00:00.
    """
    day_start = day_hours[0].normalize().tz_convert("UTC")
    week_hours = pd.date_range(end=day_start - pd.Timedelta(hours=1), periods=168, freq="h")
    before = prices.reindex(week_hours)
    if not np.isfinite(before.to_numpy(dtype="float64")).all():
        raise DataUnavailable("Se requieren las 168 horas previas de precio PVPC, sin huecos.")
    lags = {}
    for hours in PRICE_LAGS:
        values = prices.reindex(day_hours.tz_convert("UTC") - pd.Timedelta(hours=hours))
        if values.isna().any():
            raise DataUnavailable(f"Falta el precio PVPC de hace {hours} horas.")
        lags[f"precio_lag_{hours}"] = values.to_numpy(dtype="float64")
    hour, weekday, year_day = day_hours.hour, day_hours.dayofweek, day_hours.dayofyear
    return pd.DataFrame({
        "hora": hour, "dia_semana": weekday, "mes": day_hours.month, "dia_mes": day_hours.day,
        "dia_anio": year_day, "periodo": [tariff_period(stamp) for stamp in day_hours],
        **lags,
        "media_24h_previas": before.iloc[-24:].mean(),
        "media_7dias_previos": before.iloc[-168:].mean(),
        "hora_sin": np.sin(2 * np.pi * hour / 24), "hora_cos": np.cos(2 * np.pi * hour / 24),
        "dia_semana_sin": np.sin(2 * np.pi * weekday / 7),
        "dia_semana_cos": np.cos(2 * np.pi * weekday / 7),
        "dia_anio_sin": np.sin(2 * np.pi * year_day / 365),
        "dia_anio_cos": np.cos(2 * np.pi * year_day / 365),
        "es_fin_semana": (weekday >= 5).astype(int),
    }, columns=PRICE_FEATURES)
