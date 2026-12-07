"""Input contracts of the two models and how their feature rows are built."""

import numpy as np
import pandas as pd

from common import DataUnavailable


# Column order must match the trained artifacts exactly.
FEATURES = ["hora", "dia_semana", "mes", "temperature_2m",
            "demanda_lag_1", "demanda_lag_24", "demanda_lag_168", "media_24h"]
PRICE_FEATURES = ["hora_local", "dia_semana", "mes", "dia_mes", "periodo",
                  "precio_actual", "precio_24h", "precio_168h", "media_24h"]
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
        raise DataUnavailable("Hay huecos en la serie; se requieren horas consecutivas.")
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


def price_features(prices: pd.Series, target: pd.Timestamp) -> pd.DataFrame:
    """One row for the hour `target`, from the hourly €/MWh prices that end just before it.

    Same definitions as the training notebook: the price of the previous hour, of the same
    hour one day and one week earlier, the mean of the last 24 hours, and the calendar and
    tariff period of the target hour.
    """
    values = pd.Series(prices, dtype="float64").reset_index(drop=True)
    if len(values) < HISTORY_HOURS or not np.isfinite(values.iloc[-HISTORY_HOURS:]).all():
        raise DataUnavailable("Se requieren 168 horas consecutivas de precio PVPC.")
    return pd.DataFrame([{
        "hora_local": target.hour, "dia_semana": target.dayofweek, "mes": target.month,
        "dia_mes": target.day, "periodo": tariff_period(target),
        "precio_actual": values.iloc[-1], "precio_24h": values.iloc[-24],
        "precio_168h": values.iloc[-HISTORY_HOURS], "media_24h": values.iloc[-24:].mean(),
    }], columns=PRICE_FEATURES)
