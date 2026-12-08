"""Electricity price: PVPC history (ESIOS indicator 1001) and the price model (XGBoost V06).

A price forecast covers `horizon` hours from the current hour. ESIOS publishes each day's
PVPC the evening before, so the hours already published are returned as official PVPC and
only the rest are estimated. The model predicts a whole day from the same hour 1, 7 and 14
days earlier and the means of the previous 24 h and 7 days; for a day whose previous day is
not published yet, those inputs include the model's own estimate of that day.
"""

import json
import logging
import threading
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from common import LOCAL_ZONE, DataUnavailable, ModelUnavailable
from esios import ESIOS_URL, esios_headers
from features import price_features


LOGGER = logging.getLogger(__name__)
PVPC_INDICATOR = 1001
PENINSULA_GEO_ID = 8741
HISTORY_DAYS = (1, 2, 3, 7)
HORIZONS = (6, 12, 24, 48)
STALE_AFTER = pd.Timedelta(hours=26)
# The 336-hour lag plus the 7-day mean of the first estimated day, with margin.
MODEL_HISTORY = pd.Timedelta(days=17)
# Beyond this delay of ESIOS the estimates would rest on too many estimates.
MAX_PUBLICATION_DELAY = pd.Timedelta(hours=48)
# ESIOS publishes once a day, so the downloaded history is reused for a few minutes.
MODEL_HISTORY_TTL = pd.Timedelta(minutes=10)
PRICE_COLUMNS = ["timestamp_utc", "price_eur_mwh"]


def _check_pvpc(indicator: dict) -> None:
    """Reject any answer that is not the peninsular PVPC price in €/MWh."""
    if int(indicator.get("id", -1)) != PVPC_INDICATOR:
        raise DataUnavailable("ESIOS devolvió un indicador distinto del PVPC 1001.")
    # The geography is confirmed below by geo_id: ESIOS no longer says "Península" in the name.
    name = f'{indicator.get("name", "")} {indicator.get("short_name", "")}'.lower()
    if "pvpc" not in name:
        raise DataUnavailable("ESIOS no confirma PVPC en la respuesta.")
    magnitude_text = " ".join(
        str(value) for magnitude in indicator.get("magnitud", []) if isinstance(magnitude, dict)
        for value in (magnitude.get("name", ""), magnitude.get("unit", ""))).lower()
    if "precio" not in magnitude_text or "mwh" not in magnitude_text:
        raise DataUnavailable("ESIOS no confirmó magnitud de precio expresada por MWh.")
    peninsular = any(str(geo.get("geo_id")) == str(PENINSULA_GEO_ID)
                     or "penins" in str(geo.get("geo_name", "")).lower()
                     for geo in indicator.get("geos", []) if isinstance(geo, dict))
    if not peninsular:
        raise DataUnavailable("ESIOS no confirmó la geografía Península (geo_id 8741).")


def _parse_prices(records) -> pd.DataFrame:
    raw = pd.DataFrame(records)
    if raw.empty or not {"datetime_utc", "value"}.issubset(raw.columns):
        raise DataUnavailable("ESIOS no devolvió fechas y valores PVPC.")
    if "geo_id" in raw:
        raw = raw.loc[pd.to_numeric(raw.geo_id, errors="coerce").eq(PENINSULA_GEO_ID)]
    frame = pd.DataFrame({
        "timestamp_utc": pd.to_datetime(raw.datetime_utc, utc=True, errors="coerce"),
        "price_eur_mwh": pd.to_numeric(raw.value, errors="coerce"),
    }).dropna()
    frame = frame.loc[np.isfinite(frame.price_eur_mwh)]
    return frame.drop_duplicates("timestamp_utc", keep="last").sort_values("timestamp_utc")


class PriceService:
    def __init__(self, model, model_info, token: str = "", cache_dir: Path | None = None):
        self.model = model
        self.model_info = model_info
        self.token = token.strip()
        self.cache_path = cache_dir / "esios_pvpc_1001.parquet" if cache_dir else None
        self.last_success_at = None
        self.last_error = None
        self._history = None              # (downloaded at, published series) for the model
        self._history_lock = threading.Lock()
        self._read_cache_metadata()

    def history(self, days: int = 1) -> dict:
        """Observed PVPC prices of the last `days`; cached values if ESIOS is unreachable."""
        if days not in HISTORY_DAYS:
            raise ValueError("El periodo de precios debe ser 1, 2, 3 o 7 días.")
        now = pd.Timestamp.now(tz="UTC")
        start = now - pd.Timedelta(days=days)
        status, error = "connected", None
        if not self.token:
            status, error = "not_configured", "Falta ESIOS_TOKEN."
            frame = self._cached()
        else:
            try:
                frame = self._fetch(start, now)
                self.last_success_at = now.isoformat()
                self._write_cache(frame)
                self.last_error = None
            except (requests.RequestException, ValueError, KeyError, TypeError,
                    DataUnavailable) as exc:
                status, error = "unavailable", f"{type(exc).__name__}: {exc}"
                self.last_error = error
                LOGGER.warning("PVPC ESIOS no disponible (%s).", type(exc).__name__)
                frame = self._cached()
        recent = frame.loc[frame.timestamp_utc.between(start, now)]
        newest = frame.timestamp_utc.max() if not frame.empty else None
        return {
            "status": status, "error": error, "source": "ESIOS",
            "indicator_id": PVPC_INDICATOR, "market": "PVPC 2.0TD", "geography": "Península",
            "unit": "€/MWh", "frequency": "nativa ESIOS; sin remuestreo",
            "timezone": "UTC timestamps", "requested_days": days,
            "last_observation_utc": newest.isoformat() if newest is not None else None,
            "last_success_at_utc": self.last_success_at,
            "data_origin": (
                "live" if status == "connected" else "cache" if not recent.empty else "none"),
            "stale": bool(newest is not None and now - newest > STALE_AFTER),
            "records": [{"timestamp_utc": row.timestamp_utc.isoformat(),
                         "timestamp_local": row.timestamp_utc.tz_convert(LOCAL_ZONE).isoformat(),
                         "price_eur_mwh": float(row.price_eur_mwh)}
                        for row in recent.itertuples(index=False)],
        }

    def predict(self, horizon: int) -> dict:
        """`horizon` hours from the current one: official PVPC where published, else estimates."""
        if self.model is None:
            raise ModelUnavailable(self.model_info.get("error", "Modelo de precios no disponible."))
        if horizon not in HORIZONS:
            raise ValueError("El horizonte debe ser 6, 12, 24 o 48 horas.")
        published = self._model_history()
        last = published.index.max()
        current = pd.Timestamp.now(tz="UTC").floor("h")
        stamps = pd.date_range(current, periods=horizon, freq="h")
        prices = published.copy()
        try:
            prices = self._estimate_until(prices, last, stamps[-1])
        except DataUnavailable:
            raise
        except Exception as exc:
            raise ModelUnavailable(f"Error de inferencia ({type(exc).__name__}).") from exc
        values = prices.reindex(stamps)
        if values.isna().any() or not np.isfinite(values).all():
            raise ModelUnavailable("El modelo devolvió valores no finitos o incompletos.")
        official = stamps <= last
        return {"status": "available", "prediction_type": "pvpc_and_model_estimate",
                "model": self.model_info, "unit": "€/MWh", "frequency": "1h",
                "horizon_hours": horizon,
                "generated_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
                "last_observed_utc": last.isoformat(),
                "official_hours": int(official.sum()), "estimated_hours": int((~official).sum()),
                "timezone": LOCAL_ZONE,
                "records": [{"timestamp_utc": stamp.isoformat(),
                             "timestamp_local": stamp.tz_convert(LOCAL_ZONE).isoformat(),
                             "price_eur_mwh": float(value),
                             "source": "pvpc" if is_official else "model"}
                            for stamp, value, is_official in zip(stamps, values, official)]}

    def _estimate_until(self, prices: pd.Series, last: pd.Timestamp, end: pd.Timestamp):
        """Estimate, day by day, every hour after `last` up to `end` (UTC)."""
        if end <= last:
            return prices
        hours = pd.date_range(last + pd.Timedelta(hours=1), end, freq="h").tz_convert(LOCAL_ZONE)
        for _, day_hours in hours.to_series().groupby(hours.date):
            day = pd.DatetimeIndex(day_hours.index)
            row = price_features(prices, day)
            estimates = np.asarray(self.model.predict(row), dtype="float64").reshape(-1)
            prices = pd.concat([prices, pd.Series(estimates, index=day.tz_convert("UTC"))])
        return prices.sort_index()

    def _model_history(self) -> pd.Series:
        """Published hourly PVPC (€/MWh, UTC index) of the last 17 days, up to the newest hour."""
        if not self.token:
            raise DataUnavailable("Falta ESIOS_TOKEN: el modelo necesita los precios PVPC "
                                  "publicados de las dos últimas semanas.")
        now = pd.Timestamp.now(tz="UTC")
        with self._history_lock:   # one download even if several requests arrive at once
            if self._history is not None and now - self._history[0] < MODEL_HISTORY_TTL:
                series = self._history[1]
            else:
                series = self._download_history(now)
        last = series.index.max()
        if now.floor("h") - last > MAX_PUBLICATION_DELAY:
            raise DataUnavailable("Los precios PVPC disponibles están desactualizados "
                                  f"(último dato {last.isoformat()}).")
        return series

    def _download_history(self, now: pd.Timestamp) -> pd.Series:
        """Hourly published PVPC from ESIOS; only a live answer is kept for reuse."""
        try:
            # End two days ahead: ESIOS publishes the next day's PVPC around 20:30.
            frame = self._fetch(now - MODEL_HISTORY, now + pd.Timedelta(days=2))
            live = True
        except (requests.RequestException, ValueError, KeyError, TypeError,
                DataUnavailable) as exc:
            LOGGER.warning("PVPC ESIOS no disponible para el modelo (%s).", type(exc).__name__)
            frame, live = self._cached(), False
        if frame.empty:
            raise DataUnavailable("No hay precios PVPC recientes de ESIOS para el modelo.")
        series = frame.set_index("timestamp_utc").price_eur_mwh
        series = series.loc[~series.index.duplicated(keep="last")].sort_index()
        series = series.resample("h").mean().dropna()
        self._history = (now, series) if live else None
        return series

    def _fetch(self, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
        response = requests.get(
            f"{ESIOS_URL}/{PVPC_INDICATOR}",
            params={"start_date": start.isoformat(), "end_date": end.isoformat(),
                    "geo_ids[]": PENINSULA_GEO_ID},
            headers=esios_headers(self.token), timeout=(3, 12))
        response.raise_for_status()
        indicator = response.json().get("indicator", {})
        _check_pvpc(indicator)
        return _parse_prices(indicator.get("values", []))

    def _read_cache_metadata(self) -> None:
        if self.cache_path is None:
            return
        metadata_path = self.cache_path.with_suffix(".json")
        try:
            if metadata_path.is_file():
                self.last_success_at = json.loads(
                    metadata_path.read_text(encoding="utf-8")).get("last_success_at_utc")
        except (OSError, ValueError, TypeError):
            LOGGER.warning("No se pudo leer metadato de caché PVPC.")

    def _cached(self) -> pd.DataFrame:
        if not self.cache_path or not self.cache_path.is_file():
            return pd.DataFrame(columns=PRICE_COLUMNS)
        frame = pd.read_parquet(self.cache_path)
        frame["timestamp_utc"] = pd.to_datetime(frame.timestamp_utc, utc=True)
        return frame.dropna().drop_duplicates("timestamp_utc", keep="last").sort_values(
            "timestamp_utc")

    def _write_cache(self, frame: pd.DataFrame) -> None:
        if self.cache_path is not None and not frame.empty:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            frame.to_parquet(self.cache_path, index=False)
            self.cache_path.with_suffix(".json").write_text(
                json.dumps({"last_success_at_utc": self.last_success_at}), encoding="utf-8")
