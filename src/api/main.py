"""FastAPI entry point: demand and price forecasts, source status and the forecast log."""

from contextlib import asynccontextmanager
from datetime import datetime
import logging
import os
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from pydantic import BaseModel

from artifacts import load_model, load_price_model
from common import DataUnavailable, ModelUnavailable
from demand import DemandService
from history_store import HistoryStore
from prediction_store import PredictionStore
from prices import PriceService


MODEL_PATH = Path(os.getenv("MODEL_PATH", "/models/modelo_demanda_v01.joblib"))
PRICE_MODEL_PATH = Path(os.getenv(
    "PRICE_MODEL_PATH", "/models/modelo_precios_xgboost_v06.joblib"))
DATA_DIR = Path(os.getenv("DATA_DIR", "/data/raw"))
FRESHNESS_HOURS = int(os.getenv("MAX_DEMAND_AGE_HOURS", "6"))
MAX_BRIDGE_HOURS = int(os.getenv("MAX_BRIDGE_HOURS", "48"))
LOGGER = logging.getLogger(__name__)
Horizon = Literal[6, 12, 24, 48]


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.prediction_store = PredictionStore(os.getenv("DATABASE_URL"))
    # Demand and temperature history from the database, with the Parquet files as backup.
    history = HistoryStore(os.getenv("DATABASE_URL"))
    # The official curves stay available even if the demand artifact fails to load.
    app.state.curve_service = DemandService(None, {}, DATA_DIR, history_store=history)
    app.state.service = None
    try:
        model, model_info = load_model(MODEL_PATH)
        app.state.service = DemandService(model, model_info, DATA_DIR, FRESHNESS_HOURS,
                                          MAX_BRIDGE_HOURS, history)
        app.state.curve_service = app.state.service
    except Exception as error:
        app.state.model_error = f"No se pudo cargar el modelo ({type(error).__name__}): {error}"
        LOGGER.exception("No se pudo cargar o validar el artefacto de demanda.")

    try:
        price_model, price_info = load_price_model(PRICE_MODEL_PATH)
        app.state.price_model_error = None
    except Exception as error:
        price_model = None
        price_info = {"error": f"No se pudo cargar el modelo de precios ({type(error).__name__})."}
        app.state.price_model_error = f"{type(error).__name__}: {error}"
        LOGGER.exception("No se pudo cargar el modelo de precios.")
    app.state.price_service = PriceService(
        price_model, price_info, os.getenv("ESIOS_TOKEN", ""),
        Path(os.getenv("ESIOS_CACHE_DIR", str(DATA_DIR.parent / "cache"))))
    yield


app = FastAPI(title="Predicción de demanda eléctrica", version="0.1.0", lifespan=lifespan)


class PredictionRequest(BaseModel):
    horizon_hours: Horizon
    allow_stale_simulation: bool = False


class PricePredictionRequest(BaseModel):
    horizon_hours: Horizon


def _model_error() -> str:
    return getattr(app.state, "model_error", "Modelo no disponible.")


def get_service() -> DemandService:
    service = getattr(app.state, "service", None)
    if service is None:
        raise HTTPException(status_code=503, detail={
            "message": "El modelo no está disponible.",
            "reason": getattr(app.state, "model_error", "No se pudo cargar el modelo."),
        })
    return service


def _unavailable(error: Exception) -> HTTPException:
    return HTTPException(status_code=503, detail=str(error))


@app.get("/health")
def health():
    """Liveness probe: reports the process without calling external sources."""
    loaded = getattr(app.state, "service", None) is not None
    return {"status": "alive", "api": True, "model_loaded": loaded,
            "model_schema_valid": loaded, "reason": None if loaded else _model_error()}


@app.get("/ready")
def readiness(refresh: bool = False):
    """Readiness probe: model contract and current external inputs (503 if not ready)."""
    service = getattr(app.state, "service", None)
    if service is None:
        status = {
            "status": "degraded", "api": True, "model_loaded": False,
            "model_schema_valid": False, "data_available": False,
            "model_ready": False, "historical_simulation_available": False,
            "demand_source_status": "unavailable", "weather_source_status": "unavailable",
            "demand_fresh": False, "historical_features_available": False,
            "forecast_weather_available": False, "model_inputs_available": False,
            "future_forecast_available": False, "reason": _model_error(),
        }
    else:
        if refresh:
            service.refresh_sources()
        status = service.health()
    if not status.get("model_loaded") or not status.get("future_forecast_available"):
        raise HTTPException(status_code=503, detail=status)
    return status


@app.get("/model/info")
def model_info():
    return get_service().model_info


@app.get("/history")
def history(limit: int = Query(default=168, ge=1, le=8784),
            start: datetime | None = None, end: datetime | None = None):
    try:
        return get_service().history(limit, start, end)
    except DataUnavailable as error:
        raise _unavailable(error) from error


@app.get("/curves")
def official_curves(hours: int = Query(default=168, ge=1, le=720)):
    """Official ESIOS curves, with per-series status and real sample cadence."""
    return app.state.curve_service.esios_curves(hours)


@app.get("/comparison")
def compare_sources(hours: int = Query(default=48, ge=1, le=720)):
    """Exact timestamp comparison between REData hourly and ESIOS measured values."""
    return app.state.curve_service.compare_demand_sources(hours)


@app.post("/predict")
def predict(request: PredictionRequest, background_tasks: BackgroundTasks):
    try:
        forecast = get_service().predict(request.horizon_hours, request.allow_stale_simulation)
    except DataUnavailable as error:
        raise HTTPException(status_code=503, detail={
            "message": "No se puede generar una previsión futura válida.",
            "reason": str(error),
        }) from error
    except ModelUnavailable as error:
        raise _unavailable(error) from error
    # Logged after responding; the store itself skips historical simulations.
    background_tasks.add_task(app.state.prediction_store.save_forecast, forecast)
    return forecast


@app.get("/predictions/tracking")
def prediction_tracking(days: int = Query(default=7, ge=1, le=90)):
    """Logged forecasts against the real demand published afterwards by REData."""
    store = app.state.prediction_store
    service = getattr(app.state, "service", None)
    if store.configured and service is not None:
        try:
            store.record_actuals(service.redata_demand())
        except Exception as error:  # the log must never break the endpoint
            LOGGER.warning("No se pudo obtener la demanda real para el registro: %s", error)
    return store.tracking(days)


@app.get("/evaluation")
def evaluation():
    try:
        return get_service().evaluation()
    except DataUnavailable as error:
        raise _unavailable(error) from error


@app.get("/prices/history")
def price_history(days: int = Query(default=1, ge=1, le=7)):
    if days not in (1, 2, 3, 7):
        raise HTTPException(status_code=422, detail="El periodo debe ser 1, 2, 3 o 7 días.")
    return app.state.price_service.history(days)


@app.get("/prices/model")
def price_model_info():
    service = app.state.price_service
    return {"loaded": service.model is not None, "model": service.model_info,
            "error": app.state.price_model_error}


@app.post("/prices/predict")
def predict_price(request: PricePredictionRequest):
    try:
        return app.state.price_service.predict(request.horizon_hours)
    except (ModelUnavailable, DataUnavailable) as error:
        raise _unavailable(error) from error
