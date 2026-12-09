"""Histórico desde la base de datos con los Parquet como respaldo."""

from datetime import timedelta
from pathlib import Path
import sys
import unittest

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import history_store  # noqa: E402
from demand import DemandService, _local_year  # noqa: E402
from history_store import HistoryStore  # noqa: E402

DATA_DIR = Path(__file__).resolve().parents[3] / "data" / "raw"
HOURS = pd.date_range("2025-01-01", periods=3, freq="h", tz="UTC")


class FakeDatabase:
    """Answers SELECT with fixed rows and records every write."""

    def __init__(self, rows=None, fail=False):
        self.rows, self.fail = rows or [], fail
        self.connections, self.written = 0, []

    def connect(self):
        self.connections += 1
        if self.fail:
            raise ConnectionError("project paused")
        return self

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=()):
        self.query = query

    def executemany(self, query, rows):
        self.written.extend(rows)

    def fetchall(self):
        return self.rows

    def commit(self):
        pass

    def close(self):
        pass


class HistoryStoreTests(unittest.TestCase):
    def test_reads_demand_and_reuses_it_for_half_an_hour(self):
        database = FakeDatabase([(stamp.to_pydatetime(), 30_000.0 + i)
                                 for i, stamp in enumerate(HOURS)])
        store = HistoryStore("postgresql://test", connect=database.connect)
        frame = store.demand()
        self.assertEqual(list(frame.columns), ["timestamp_utc", "value"])
        self.assertEqual(frame.value.tolist(), [30_000.0, 30_001.0, 30_002.0])
        self.assertEqual(str(frame.timestamp_utc.dt.tz), "UTC")
        store.demand()
        self.assertEqual(database.connections, 1)

    def test_failure_returns_nothing_and_waits_before_retrying(self):
        database = FakeDatabase(fail=True)
        store = HistoryStore("postgresql://test", connect=database.connect)
        self.assertTrue(store.demand().empty)
        self.assertIn("ConnectionError", store.last_error)
        self.assertNotIn("postgresql://", store.last_error)
        self.assertFalse(store.available)
        store.weather()
        self.assertEqual(database.connections, 1)   # no new attempt during RETRY_AFTER
        store._failed_at -= history_store.RETRY_AFTER + timedelta(seconds=1)
        self.assertTrue(store.available)

    def test_saves_only_valid_demand_hours(self):
        database = FakeDatabase()
        store = HistoryStore("postgresql://test", connect=database.connect)
        observed = pd.DataFrame({"timestamp_utc": HOURS, "value": [1.0, None, 3.0]})
        self.assertEqual(store.save_demand(observed), 2)
        self.assertEqual([value for _, value in database.written], [1.0, 3.0])

    def test_without_database_url_nothing_is_attempted(self):
        store = HistoryStore(None)
        self.assertFalse(store.available)
        self.assertTrue(store.demand().empty)
        self.assertEqual(store.save_demand(pd.DataFrame({"timestamp_utc": HOURS,
                                                         "value": 1.0})), 0)


class DemandHistorySourceTests(unittest.TestCase):
    def service(self, store):
        return DemandService(None, {}, DATA_DIR, history_store=store)

    def test_database_is_used_when_it_answers(self):
        database = FakeDatabase([(stamp.to_pydatetime(), 30_000.0) for stamp in HOURS])
        service = self.service(HistoryStore("postgresql://test", connect=database.connect))
        self.assertEqual(len(service.local_demand()), 3)
        self.assertEqual(service.history_sources["demand"], "database")

    @unittest.skipUnless((DATA_DIR / "redata_demanda_2024.parquet").is_file(),
                         "Requiere el Parquet versionado de 2024.")
    def test_parquet_is_used_when_the_database_fails(self):
        store = HistoryStore("postgresql://test", connect=FakeDatabase(fail=True).connect)
        service = self.service(store)
        demand, weather = service.local_demand(), service.local_weather()
        self.assertEqual(len(demand), 8784)
        self.assertEqual(len(weather), 8784)
        source = service.history_source()
        self.assertEqual(source["history_source"],
                         "Archivos Parquet (la base de datos no responde)")
        self.assertFalse(source["history_from_database"])
        self.assertIn("ConnectionError", source["history_database_error"])

    @unittest.skipUnless((DATA_DIR / "redata_demanda_2024.parquet").is_file(),
                         "Requiere el Parquet versionado de 2024.")
    def test_without_database_the_parquet_is_the_source(self):
        service = self.service(None)
        self.assertEqual(len(service.local_demand()), 8784)
        self.assertEqual(service.history_source()["history_source"], "Archivos Parquet")

    def test_evaluation_keeps_the_2024_period(self):
        hours = pd.date_range("2023-12-31 22:00", "2025-01-01 01:00", freq="h", tz="UTC")
        frame = pd.DataFrame({"timestamp_utc": hours, "value": 1.0})
        local = _local_year(frame, 2024).timestamp_utc.dt.tz_convert("Europe/Madrid")
        self.assertTrue((local.dt.year == 2024).all())
        self.assertEqual(len(local), 8784)


if __name__ == "__main__":
    unittest.main()
