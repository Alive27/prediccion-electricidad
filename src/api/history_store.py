"""Histórico de demanda y temperatura en Supabase/PostgreSQL, con los Parquet como respaldo.

Lee las tablas que ya define schema_bbdd.sql y carga load_to_db.py:

    electricity_demand("timestamp", demand_mw, price_mwh)    demanda peninsular (REData)
    weather_data("timestamp", city, temperature, ...)         temperatura de Madrid

y guarda en electricity_demand las horas reales que la API recibe de REData, de modo que la
base de datos acumula también la demanda reciente.

La base de datos es opcional. Sin DATABASE_URL, o si no responde (por ejemplo, un proyecto
gratuito de Supabase pausado por inactividad), DemandService usa los Parquet de data/raw
como hasta ahora. Tras un fallo no se reintenta durante RETRY_AFTER, para que una base de
datos caída no ralentice cada petición.
"""

import logging
from datetime import UTC, datetime, timedelta

import pandas as pd

from common import DEMAND_COLUMNS, WEATHER_COLUMNS


LOGGER = logging.getLogger(__name__)
CITY = "madrid"
# The history barely changes, so it is read again only every half hour.
CACHE_TTL = timedelta(minutes=30)
RETRY_AFTER = timedelta(minutes=5)

SELECT_DEMAND = """
    SELECT "timestamp", demand_mw FROM electricity_demand
    WHERE demand_mw IS NOT NULL ORDER BY "timestamp"
"""
SELECT_WEATHER = """
    SELECT "timestamp", temperature FROM weather_data
    WHERE city = %s AND temperature IS NOT NULL ORDER BY "timestamp"
"""
# Only the demand: the price column, loaded from ESIOS, is never overwritten.
UPSERT_DEMAND = """
    INSERT INTO electricity_demand ("timestamp", demand_mw) VALUES (%s, %s)
    ON CONFLICT ("timestamp") DO UPDATE SET demand_mw = EXCLUDED.demand_mw
"""


class HistoryStore:
    def __init__(self, database_url: str | None, connect=None):
        self.database_url = (database_url or "").strip()
        self._connect = connect
        self.last_error: str | None = None
        self._failed_at: datetime | None = None
        self._cache: dict[str, tuple[datetime, pd.DataFrame]] = {}

    @property
    def configured(self) -> bool:
        return bool(self.database_url)

    @property
    def available(self) -> bool:
        """False without a database, or for a few minutes after it failed to answer."""
        if not self.configured:
            return False
        return self._failed_at is None or datetime.now(UTC) - self._failed_at >= RETRY_AFTER

    def demand(self) -> pd.DataFrame:
        """Hourly demand (timestamp_utc, value); empty if the database cannot be read."""
        return self._read("demand", SELECT_DEMAND, (), DEMAND_COLUMNS)

    def weather(self) -> pd.DataFrame:
        """Hourly Madrid temperature (timestamp_utc, temperature_2m); empty on failure."""
        return self._read("weather", SELECT_WEATHER, (CITY,), WEATHER_COLUMNS)

    def save_demand(self, observed: pd.DataFrame) -> int:
        """Upsert REData observations into electricity_demand. Returns the rows written."""
        if not self.available or observed.empty:
            return 0
        rows = [(stamp.to_pydatetime(), float(value))
                for stamp, value in zip(pd.to_datetime(observed.timestamp_utc, utc=True),
                                        observed.value) if pd.notna(value)]
        try:
            connection = self._connection()
            try:
                with connection.cursor() as cursor:
                    cursor.executemany(UPSERT_DEMAND, rows)
                connection.commit()
            finally:
                connection.close()
        except Exception as error:
            self._fail("guardar la demanda observada", error)
            return 0
        self._cache.pop("demand", None)
        return len(rows)

    def _read(self, key: str, query: str, params: tuple, columns: list[str]) -> pd.DataFrame:
        cached = self._cache.get(key)
        if cached and datetime.now(UTC) - cached[0] < CACHE_TTL:
            return cached[1].copy()
        if not self.available:
            return pd.DataFrame(columns=columns)
        try:
            connection = self._connection()
            try:
                with connection.cursor() as cursor:
                    cursor.execute(query, params)
                    rows = cursor.fetchall()
            finally:
                connection.close()
        except Exception as error:
            self._fail("leer el histórico", error)
            return pd.DataFrame(columns=columns)
        frame = pd.DataFrame(rows, columns=columns)
        frame["timestamp_utc"] = pd.to_datetime(frame.timestamp_utc, utc=True)
        frame[columns[1]] = pd.to_numeric(frame[columns[1]], errors="coerce")
        self.last_error, self._failed_at = None, None
        self._cache[key] = (datetime.now(UTC), frame)
        return frame.copy()

    def _connection(self):
        if self._connect is not None:
            return self._connect()
        import psycopg2  # imported lazily: the API must start without a database

        return psycopg2.connect(self.database_url, connect_timeout=5)

    def _fail(self, action: str, error: Exception) -> None:
        # Only the error type and first line: never the connection string.
        detail = str(error).strip().splitlines()[0][:160] if str(error).strip() else ""
        self.last_error = f"{type(error).__name__}{': ' + detail if detail else ''}"
        self._failed_at = datetime.now(UTC)
        LOGGER.warning("Histórico en base de datos: no se pudo %s (%s). Se usan los Parquet.",
                       action, self.last_error)
