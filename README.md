# ⚡ Predicción de demanda y precio de la electricidad en España

<!-- Insignias de las tecnologías -->
![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-005571?style=for-the-badge&logo=fastapi)
![Streamlit](https://img.shields.io/badge/Streamlit-FF4B4B?style=for-the-badge&logo=Streamlit&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?style=for-the-badge&logo=docker&logoColor=white)

Aplicación de preview para consultar el estado de los modelos y datos, y generar predicciones horarias de consumo y de precios. FastAPI sirve ambos modelos de forma independiente; Streamlit consume la API interna.

---

## 🎯 Objetivo

El objetivo general del proyecto es desarrollar un sistema que prediga la demanda eléctrica horaria de España peninsular para las próximas horas (horizontes de 6, 12, 24 o 48 h). Como objetivo secundario, el sistema también estima el precio horario de la tarifa regulada (PVPC), que muestra oficial cuando ya está publicado y estimado cuando no. Finalmente, las predicciones se expondrán mediante una API REST y un dashboard interactivo.

## 👥 Miembros del equipo

| Nombre | Rol | Responsabilidades clave |
| :--- | :--- | :--- |
| **David Lopez Solera** | 🗄️ Data Engineer | Ingesta, copia local, limpieza, alineación horaria y almacenamiento. |
| **Kevin Tortosa Villanueva** | ⚙️ Platform / MLOps | Repositorio, tablero, Docker, CI, secretos, despliegue y reuniones. |
| **Pablo Fernandez Fernandez** | 🧠 ML Engineer | Análisis exploratorio, baseline, modelos y evaluación. |
| **Juan Carlos Castro Pazo** | 📊 API y Dashboard | Endpoints de FastAPI, dashboard y visualizaciones. |

## 📂 Organización del repositorio

El repositorio, llamado `prediccion-electricidad`, tiene esta estructura:

```text
📦 prediccion-electricidad
 ┣ 📂 .github/workflows/    # Integración continua (CI): flake8 y tests
 ┣ 📂 blender/              # Scripts para regenerar la ciudad 3D del Resumen (opcional)
 ┣ 📂 data/
 ┃ ┣ 📂 raw/                # Parquet de 2024 (REData y Open-Meteo) y PVPC de 2025 (Parquet y CSV), solo lectura
 ┃ ┗ 📂 cache/              # Caché en ejecución (no se versiona)
 ┣ 📂 docs/                 # Documentación de las fases (PDF)
 ┣ 📂 models/               # Modelos versionados: demanda (RandomForest) y precio (XGBoost V06)
 ┣ 📂 notebooks/            # EDA de demanda y entrenamiento del modelo de precio V06
 ┣ 📂 src/
 ┃ ┣ 📂 api/                # FastAPI (módulos descritos más abajo) y sus tests
 ┃ ┣ 📂 dashboard/          # Streamlit: app.py, views/, components/, services/, static/ y tests
 ┃ ┣ 📂 features/           # eda.py: funciones del análisis exploratorio
 ┃ ┣ 📂 ingestion/          # Scripts de descarga: REData, Open-Meteo y ESIOS
 ┃ ┗ 📂 models/             # Scripts de reentrenamiento (demanda; precio: ver «Ingesta y reentrenamiento») y sus tests
 ┣ 📂 tests/                # Prueba mínima para pytest
 ┣ 📜 docker-compose.yml    # Levanta la API y el dashboard
 ┣ 📜 load_to_db.py         # Carga los Parquet en Supabase (opcional)
 ┣ 📜 schema_bbdd.sql       # Esquema de la base de datos
 ┣ 📜 requirements-ingesta.txt  # Dependencias de ingesta y carga a la base de datos
 ┣ 📜 .gitignore            # Omite datos pesados, cachés y secretos
 ┗ 📜 .env.example          # Plantilla de variables de entorno y claves privadas
```

---

## ⚙️ Datos y modelo

*   **Demanda reciente peninsular:** endpoint `GET /es/datos/demanda/evolucion`, con `time_trunc=hour`, `geo_trunc=electric_system`, `geo_limit=peninsular` y `geo_ids=8741`. El widget demanda-tiempo-real devuelve datos nacionales y falla con HTTP 502 al aplicarle el filtro peninsular en esta consulta; no se usa esa serie nacional para el modelo peninsular. `evolucion` devuelve el indicador horario regional Demanda; no requiere token. El servicio conserva en caché el instante UTC y el *last-update* que informa REData.
*   **Curvas recientes oficiales:** ESIOS `/indicators/1293` (demanda real peninsular) y `/indicators/544` (demanda prevista peninsular), conservando los instantes recibidos y midiendo la resolución desde ellos. Requieren `ESIOS_TOKEN` personal. El endpoint interno `/curves` informa el estado y error de cada curva y persiste una caché separada; nunca interpola ni presenta puntos ausentes como observados.
*   **Histórico:** la API lo lee de Supabase si `DATABASE_URL` está configurada y la base responde; si no, de `data/raw/redata_demanda_2024.parquet` y `data/raw/openmeteo_madrid_2024.parquet`, que permanecen intactos (ver «Base de datos»). La vista Datos muestra su cobertura y el origen en uso, y la evaluación retrospectiva (`/evaluation`) se calcula siempre sobre 2024; nunca se emplea el histórico para afirmar que la demanda es actual.
*   **Meteorología interna del modelo:** temperatura horaria a 2 m de Madrid desde Open-Meteo Forecast API. El servicio no comercial no requiere clave; requiere atribución CC BY 4.0. Es una variable de entrada del modelo, no una sección pública del dashboard.
*   **Previsión:** `models/modelo_demanda_v01.joblib` (puede repetirse el entrenamiento con `src/models/entrenar_demanda.py`; ver «Ingesta y reentrenamiento»). El artefacto es `RandomForestRegressor` y espera, en este orden: `hora`, `dia_semana`, `mes`, `temperature_2m`, `demanda_lag_1`, `demanda_lag_24`, `demanda_lag_168` y `media_24h`. La preparación conserva las definiciones del notebook (desplazamientos 23/167 y media móvil de 24 filas). La API predice recursivamente hasta 48 horas.

> **Comportamiento de REData:** Consulta una ventana de 14 días, tiene timeouts y un reintento acotado que conserva el código HTTP y el detalle final. Se persiste la última respuesta válida en `data/cache/redata_demanda_live.parquet`, separada del Parquet original de 2024. El estado distingue la conexión, la última observación, su antigüedad, la última consulta y el *last-update* de REData. 
> 
> *Nota sobre frescura de datos:* El límite por defecto es de 6 horas. Una previsión actual exige observaciones recientes y temperaturas futuras. Si el último dato está obsoleto, el usuario puede confirmar explícitamente una simulación histórica; ésta usa temperaturas del archivo Open-Meteo Archive, conserva el origen/fecha de referencia y nunca se etiqueta como previsión actual. Si faltan horas o temperaturas, la API explica la carencia y no interpola ni inventa datos.

---

## 🖥️ Dashboard

*   **Resumen:** Última demanda real disponible y resumen/gráfica de su previsión horaria cuando el modelo y sus entradas están listos.
*   **Modelo:** Predicción de consumo con el artefacto existente, selector de 6, 12, 24 o 48 horas, resumen, gráficas y tabla horaria. Las simulaciones con datos antiguos requieren confirmación explícita.
*   **Precios:** Previsión bajo demanda con `models/modelo_precios_xgboost_v06.joblib` (XGBoost, versión V06): se elige 6, 12, 24 o 48 horas desde la hora actual y se pulsa «Generar previsión». ESIOS publica el PVPC de cada día la tarde anterior, así que las horas ya publicadas se muestran con el **PVPC oficial** y solo se estiman las demás (barras rayadas en la gráfica y columna «Origen» en la tabla). El modelo predice un día completo a partir del precio de la misma hora de hace 1, 7 y 14 días, las medias de las 24 h y los 7 días anteriores, el calendario y el periodo tarifario 2.0TD; si el día previo aún no está publicado, usa su propia estimación. La API toma de ESIOS las dos últimas semanas de PVPC, devuelve €/MWh y la página muestra €/kWh con franjas valle/llano/punta. **Requiere `ESIOS_TOKEN`:** sin él, Precios no está disponible (la API responde 503 «Falta ESIOS_TOKEN»), pero el resto de la aplicación funciona. `models/` solo contiene los dos modelos que usa la aplicación.
    *Entrenamiento del precio:* `notebooks/modelo_precios_futuro_24h.ipynb` con `data/raw/precios_pvpc_2025_completo.csv` (PVPC 2025, indicador 1001). En la prueba (desde el 22-10-2025, 1.705 horas) el modelo V06 obtiene MAE 17,26 €/MWh y R² 0,82 prediciendo cada día completo por adelantado.
*   **Datos y Estado del sistema:** Cobertura de los datos cargados, disponibilidad de la API, fuentes y estado independiente de los modelos de consumo y precios.

> **Interfaz de Usuario (UI):** Las curvas temporales permiten desplazamiento y zoom, tooltips unificados y botón «Restablecer vista». Las horas se almacenan y comparan en UTC; la interfaz las presenta en Europe/Madrid, incluyendo la zona en el tooltip y las horas de cambio estacional.

---

## 🛠️ Configuración e Instalación

Copia `.env.example` a `.env` si quieres cambiar los valores predeterminados. REData no requiere token; ESIOS sí necesita un token personal (`ESIOS_TOKEN`). Solicítalo a REE/ESIOS y añádelo solo a `.env` local o al gestor de secretos del despliegue, **nunca al repositorio**. Sin token, ESIOS se marca como no configurado y se conserva una caché anterior si existe; además no están disponibles la previsión de precios ni el respaldo con ESIOS cuando REData va retrasado (este solo cubre huecos de hasta 48 horas), de modo que, con REData muy retrasado, la previsión de demanda actual queda bloqueada.

Variables de entorno principales:
```env
MAX_DEMAND_AGE_HOURS=6
DEMAND_LOOKBACK_DAYS=14
API_TIMEOUT_SECONDS=35
LIVE_DEMAND_CACHE_PATH=/cache/redata_demanda_live.parquet
PRICE_MODEL_PATH=/models/modelo_precios_xgboost_v06.joblib
```

### Desarrollo local (Sin Docker)

Instala las dependencias:
```bash
python -m pip install -r src/api/requirements.txt
python -m pip install -r src/dashboard/requirements.txt
```

Configura las variables de entorno para el modelo y datos (ejemplo PowerShell), y ejecuta FastAPI:
```powershell
$env:MODEL_PATH = (Resolve-Path .\models\modelo_demanda_v01.joblib).Path
$env:DATA_DIR = (Resolve-Path .\data\raw).Path
uvicorn main:app --app-dir src/api --host 127.0.0.1 --port 8000
```

En otra terminal, configura la URL de la API y ejecuta Streamlit:
```powershell
$env:API_BASE_URL = "http://127.0.0.1:8000"
streamlit run src/dashboard/app.py
```
*(Dentro de Compose el dashboard utiliza `http://api:8000`)*.

---

## 🐳 Docker Compose

Los montajes de `models/` y `data/raw/` son de solo lectura. Para arrancar y probar localmente:

```bash
docker compose config --quiet
docker compose up --build
```

*   **Dashboard:** [http://localhost:8501](http://localhost:8501)
*   **API (Docs):** [http://localhost:8000/docs](http://localhost:8000/docs)

`/health` es liveness y no depende de fuentes externas; `/ready` distingue la capacidad de simulación histórica de la disponibilidad de previsión actual. Compose monta el caché REData en `data/cache/`, separado y escribible, mientras conserva `data/raw/` como solo lectura.

---

## 🔌 API Endpoints

*   `GET /health`: Liveness de FastAPI y estado de carga del artefacto.
*   `GET /ready`: Informa conexión de REData/Open-Meteo, última observación, frescura, entradas históricas para simulación, origen del histórico (Supabase o Parquet) y disponibilidad de previsión actual. Devuelve 503 cuando no puede producirse una previsión actual.
*   `GET /model/info`: Tipo de modelo y contrato validado de variables.
*   `GET /history?limit=168`: Observaciones de demanda con procedencia; admite `start` y `end` ISO 8601.
*   `GET /curves?hours=168`: Indicadores ESIOS 1293 y 544, separados y con metadatos de resolución, frescura y conexión; requiere `ESIOS_TOKEN`.
*   `GET /comparison?hours=48`: Comparación REData/ESIOS únicamente en marcas temporales UTC exactamente coincidentes.
*   `POST /predict`: Cuerpo `{"horizon_hours":48}`; horizontes permitidos 6, 12, 24 o 48, en horas. Para datos obsoletos se requiere además `{"allow_stale_simulation":true}` y las temperaturas históricas exactas deben estar disponibles.
*   `GET /evaluation`: Evaluación retrospectiva técnica, no expuesta en las páginas públicas.
*   `GET /prices/history?days=1`: histórico PVPC real del indicador ESIOS 1001 para Península (requiere `ESIOS_TOKEN`); admite 1, 2, 3 o 7 días y devuelve unidad, origen, frescura y timestamps UTC/local.
*   `GET /prices/model`: estado y esquema del modelo de precios cargado.
*   `POST /prices/predict`: cuerpo `{"horizon_hours":24}`; acepta 6, 12, 24 o 48 y devuelve el PVPC oficial de las horas ya publicadas y estimaciones etiquetadas como salida del modelo para el resto. Requiere `ESIOS_TOKEN` (503 sin él).
*   `GET /predictions/tracking?days=7`: previsiones de demanda registradas en la base de datos frente a la demanda real publicada después, con su error medio (MAE y MAPE).

### Estructura del código de la API (`src/api/`)

| Módulo | Responsabilidad |
|---|---|
| `main.py` | Aplicación FastAPI: configuración, carga de modelos al arrancar y rutas. |
| `demand.py` | `DemandService`: demanda real (REData), temperatura (Open-Meteo), comprobaciones de `/ready` y previsión recursiva. |
| `prices.py` | `PriceService`: histórico PVPC (ESIOS 1001) y estimación del modelo de precios. |
| `esios.py` | Curvas oficiales de ESIOS (demanda real y prevista) con caché en disco. |
| `evaluation.py` | Evaluación retrospectiva del modelo de demanda sobre el histórico de 2024. |
| `features.py` | Contrato de variables de los dos modelos y construcción de la fila de entrada. |
| `artifacts.py` | Carga y validación de los artefactos `.joblib`. |
| `prediction_store.py` | Registro de previsiones en la tabla `predictions` (Supabase). |
| `history_store.py` | Lectura del histórico de demanda y temperatura desde Supabase (con los Parquet como respaldo) y guardado de la demanda real que llega de REData. |
| `common.py` | Errores, utilidades de fechas, peticiones HTTP y limpieza de series. |

### Base de datos (Supabase)

El esquema de `schema_bbdd.sql` está creado en PostgreSQL (Supabase) y tiene tres usos:

*   **Histórico para el modelo:** `load_to_db.py` carga el histórico en `electricity_demand`, `weather_data` y `demanda_clima_historico` (2023 a 2025). La API lee de `electricity_demand` y `weather_data` la demanda y la temperatura históricas que usa para las previsiones, la simulación histórica y la evaluación. La evaluación retrospectiva se limita a 2024, el periodo de los Parquet, para que sus métricas no cambien según la fuente.
*   **Demanda real reciente:** cada consulta correcta a REData guarda sus horas en `electricity_demand` (solo la demanda; el precio no se toca), así que la base de datos acumula también los datos recientes.
*   **Seguimiento del modelo:** cada previsión **actual** de demanda generada por la API se guarda en la tabla `predictions` (`predicted_demand`), y `actual_demand` se completa cuando REData publica la demanda real de esa hora. La página *Modelo* del dashboard muestra previsto frente a real y el error medio. Las simulaciones históricas no se registran.

La conexión se configura con `DATABASE_URL` en el `.env` (cadena del *Session pooler* de Supabase, ver `.env.example`); nunca se versiona. Es opcional: sin ella la API y el dashboard funcionan igual y el registro aparece como no configurado.

> **Respaldo:** si `DATABASE_URL` no está configurada o la base de datos no responde (por ejemplo, un proyecto gratuito de Supabase pausado por inactividad), la API usa los Parquet de `data/raw/` como antes y las previsiones siguen funcionando. Tras un fallo no se reintenta durante 5 minutos, para no ralentizar cada petición, y el histórico leído se reutiliza 30 minutos. La página Datos indica en cada momento de dónde sale el histórico. La tabla `features_ml` no se usa: la API calcula las variables del modelo en cada previsión.

ESIOS requiere `ESIOS_TOKEN`. El indicador 1001 es PVPC (término de energía de la tarifa regulada); no debe confundirse con el indicador 600, que es el mercado diario SPOT. El modelo de precio V06 usa precios PVPC de días anteriores, calendario y periodo tarifario; no incorpora variables de oferta o demanda futuras (renovables, gas, demanda prevista), así que sus estimaciones son orientativas y nunca sustituyen al PVPC oficial publicado.

---

## 🧪 Pruebas

Para ejecutar las pruebas del proyecto:

```bash
python -m unittest discover -s src/api/tests
python -m unittest discover -s src/dashboard/tests
python -m unittest discover -s src/models/tests
python -m pytest tests/
```

La integración continua (`.github/workflows/ci.yml`) ejecuta estas cuatro series de tests y `flake8` en cada push y pull request.

Comprobación de estilo de código:
```bash
flake8 src/ --max-line-length=100
```

Validación de Docker:
```bash
docker compose config --quiet
docker compose up --build
```

---

## 🔁 Ingesta y reentrenamiento

Son pasos manuales y opcionales: el repositorio ya incluye los datos de `data/raw/` y los modelos versionados, y la aplicación funciona sin ejecutarlos. Se ejecutan desde la raíz del repositorio.

```bash
python -m pip install -r requirements-ingesta.txt
python src/ingestion/descargar_redata.py       # demanda (REData, sin token)
python src/ingestion/descargar_openmeteo.py    # temperatura (Open-Meteo)
python src/ingestion/descargar_esios.py        # precio del mercado diario SPOT (requiere ESIOS_TOKEN en .env)
python src/models/entrenar_demanda.py          # reentrena el modelo de demanda
```

**Qué generan los scripts de ingesta.** Guardan en `data/raw/` ficheros de 2023 a 2025 con nombre propio (`redata_demanda_2023_2025.parquet`, `openmeteo_madrid_2023_2025.parquet` y `esios_precio_2023_2025.parquet`). Son distintos de los ficheros versionados que usan la API y el entrenamiento (`*_2024.parquet`) y no los sustituyen. Además, `descargar_esios.py` descarga el indicador 600 (mercado diario SPOT), no el PVPC (indicador 1001) con el que se entrenó el modelo de precio. Los nombres y el periodo no se han unificado a propósito, para no arriesgar el funcionamiento del producto; queda como mejora futura.

**Demanda.** `entrenar_demanda.py` entrena con los Parquet versionados de 2024 y reproduce el modelo (MAE de unos 500 MW). Por defecto guarda en `models/reentrenado/` y no sustituye al versionado; para sustituirlo se indica `--salida models/<nombre>.joblib`.

**Precio.** El modelo V06 (`models/modelo_precios_xgboost_v06.joblib`) se entrena con `notebooks/modelo_precios_futuro_24h.ipynb` y `data/raw/precios_pvpc_2025_completo.csv`, ambos versionados. `src/models/entrenar_precio.py` es el entrenador del modelo anterior (calendario, sin variables de precios previos) y **no genera el modelo V06**, por lo que no se debe usar para reproducirlo.

---

*Nota:* Las pruebas de API que utilizan el artefacto requieren el modelo local. La validación de la conexión real requiere conectividad a Internet; REData no requiere credenciales. Si la fuente no está disponible, el dashboard muestra HTTP/error y la fecha de caché más reciente sin presentar 2024 como actual.
