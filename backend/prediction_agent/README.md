# Dashboard prediction agent

This package owns dashboard population and attendance forecasts. It does not
import or require `classifier_agent` (PDF extraction and application classification).

- `ReserveForces_pop.py`: population forecasting pipeline.
- `attendance.py`: attendance forecast from `data/attendance_log.jsonl`.
- `cache.py`: startup initialization and cached dashboard results.
- `data/`: prediction inputs.
- `forecast_cache.json`, `attendance_forecast_cache.json`: generated caches.

Install standalone prediction dependencies from the repository root:

```powershell
python -m pip install -r backend/prediction_agent/requirements.txt
```

The backend's existing requirements also include these dependencies. From the
`backend` directory, the API imports `prediction_agent.cache` and initializes
both forecasts on startup. Dashboard HTTP routes remain unchanged.

Population input paths use `RESERVE_FORCES_DATA_DIR` when set, otherwise this
package's `dataset/` or `data/`. Attendance inputs remain in `data/`. Generated
cache paths use `PREDICTION_CACHE_DIR` when set (the desktop app supplies its own
runtime directory), otherwise this package directory.
Population forecasting imports perform model training; attendance forecasting
can be used separately without loading the population model.

The population graph estimates the male population aged 20–29, not a count of
identified reservists. Attendance rates are the arithmetic mean of each logged
session's attended/final ratio; provisional 2026 planned headcounts are explicit
constants in `attendance.py`. Neither forecast changes personnel or training DB records.
