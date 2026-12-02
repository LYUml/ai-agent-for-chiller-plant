# models/load_forecaster.py

from __future__ import annotations

import joblib
import numpy as np
import pandas as pd
from typing import Any, Dict, List, Optional


def _target_steps_to_minutes(target_steps: List[Any], horizon: int) -> List[int]:
    minutes: List[int] = []
    for step in target_steps:
        text = str(step).lower().replace(" ", "")
        if text.startswith("t+"):
            text = text[2:]
        if text.endswith("min"):
            text = text[:-3]
        elif text.endswith("m"):
            text = text[:-1]
        try:
            minutes.append(int(float(text)))
        except ValueError:
            pass
    if len(minutes) >= horizon:
        return minutes[:horizon]
    return [15 * (idx + 1) for idx in range(horizon)]


class XGBLoadForecaster:
    """
    Wrapper for Hotel Icon load forecast model bundles.

    Supported bundle formats:
      - legacy: [past load lag values] + [future weather values]
      - v2: explicit feature_columns saved by train_load_models.py

    Common training-time assumptions:
      - history = 24 means past 24 x 15-min load points = past 6 hours
      - weather_cols = ["temp", "rhum"]

    Online weather convention:
      - run_online.py fills the needed t+N weather columns with the preferred
        online weather source. The current priority is HKO OCF future forecast
        first, then Meteostat/cache/default fallback.
      - If these columns are unavailable, reuse current row weather for all
        future steps.

    Output format:
      {
        "load_pred_kw": float,           # first step = t+15min
        "load_pred_seq_kw": [floats],
        "load_pred_dt_s": 900
      }
    """

    def __init__(
        self,
        model_path: str,
        default_weather_fill: float = 0.0,
    ):
        bundle = joblib.load(model_path)

        self.model = bundle["model"]
        self.history = int(bundle["history"])
        self.horizon = int(bundle["horizon"])
        self.freq = bundle.get("freq", "15min")
        self.pred_dt_s = int(bundle.get("pred_dt_s", 15 * 60))
        self.load_col = bundle.get("load_col", "load_kw")
        self.weather_cols = list(bundle.get("weather_cols", ["temp", "rhum"]))
        self.target_steps = list(
            bundle.get(
                "target_steps",
                [f"t+{15 * (idx + 1)}min" for idx in range(self.horizon)],
            )
        )
        self.target_minutes = list(
            bundle.get("target_minutes", _target_steps_to_minutes(self.target_steps, self.horizon))
        )[: self.horizon]
        if len(self.target_minutes) < self.horizon:
            self.target_minutes = [15 * (idx + 1) for idx in range(self.horizon)]
        self.feature_columns = list(bundle.get("feature_columns", []))

        self.default_weather_fill = float(default_weather_fill)

    # -------------------------
    # basic helpers
    # -------------------------
    def _safe_get(
        self,
        row: Dict[str, Any],
        key: str,
        default: Optional[float] = None,
    ) -> Optional[float]:
        v = row.get(key, default)

        if v is None:
            return default

        try:
            if pd.isna(v):
                return default
        except Exception:
            pass

        try:
            return float(v)
        except Exception:
            return default

    def _build_load_history(self, row: Dict[str, Any]) -> List[float]:
        """
        Require columns:
          load_lag_1 ... load_lag_24

        Convention:
          load_lag_1 = previous 15-min load
          ...
          load_lag_24 = load 6 hours ago
        """
        load_hist = []
        for k in range(1, self.history + 1):
            col = f"load_lag_{k}"
            v = self._safe_get(row, col, None)
            if v is None:
                raise ValueError(
                    f"Missing required load history feature: {col}. "
                    f"Please create lag features before calling the forecaster."
                )
            load_hist.append(v)
        return load_hist

    def _datetime_from_row(self, row: Dict[str, Any]) -> Optional[pd.Timestamp]:
        value = row.get("datetime_utc")
        if value is not None:
            ts = pd.to_datetime(value, utc=True, errors="coerce")
            if not pd.isna(ts):
                return ts
        value = row.get("ts")
        if value is not None:
            ts = pd.to_datetime(value, unit="s", utc=True, errors="coerce")
            if not pd.isna(ts):
                return ts
        return None

    def _derived_feature(self, row: Dict[str, Any], key: str) -> Optional[float]:
        if key == "load_kw":
            return self._safe_get(row, "load_kw", None)
        if key.startswith("load_lag_"):
            return self._safe_get(row, key, None)

        ts = self._datetime_from_row(row)
        if ts is None:
            return None
        if key == "hour_sin":
            hour = ts.hour + ts.minute / 60.0
            return float(np.sin(2 * np.pi * hour / 24.0))
        if key == "hour_cos":
            hour = ts.hour + ts.minute / 60.0
            return float(np.cos(2 * np.pi * hour / 24.0))
        if key == "dow_sin":
            return float(np.sin(2 * np.pi * ts.dayofweek / 7.0))
        if key == "dow_cos":
            return float(np.cos(2 * np.pi * ts.dayofweek / 7.0))
        if key == "month_sin":
            return float(np.sin(2 * np.pi * (ts.month - 1) / 12.0))
        if key == "month_cos":
            return float(np.cos(2 * np.pi * (ts.month - 1) / 12.0))
        return None

    def _build_explicit_features(self, row: Dict[str, Any]) -> List[float]:
        values: List[float] = []
        missing: List[str] = []
        for col in self.feature_columns:
            value = self._safe_get(row, col, None)
            if value is None:
                value = self._derived_feature(row, col)
            if value is None:
                if col.startswith("temp_t+") or col.startswith("rhum_t+"):
                    base_col = col.split("_t+", 1)[0]
                    value = self._safe_get(row, base_col, self.default_weather_fill)
                else:
                    missing.append(col)
                    value = 0.0
            values.append(float(value))
        if missing:
            raise ValueError(
                "Missing required model feature(s): " + ", ".join(missing[:10])
                + ("..." if len(missing) > 10 else "")
            )
        return values

    def _build_weather_future(self, row: Dict[str, Any]) -> List[float]:
        """
        Preferred future weather columns:
          temp_t+15, rhum_t+15
          temp_t+30, rhum_t+30
          temp_t+45, rhum_t+45
          temp_t+60, rhum_t+60

        Fallback:
          reuse current-row weather columns:
            temp, rhum
          for all 4 forecast steps
        """
        out: List[float] = []

        # check whether future weather columns exist for all needed steps
        has_future_weather = True
        for step in self.target_minutes[: self.horizon]:
            for c in self.weather_cols:
                col = f"{c}_t+{step}"
                if self._safe_get(row, col, None) is None:
                    has_future_weather = False
                    break
            if not has_future_weather:
                break

        if has_future_weather:
            for step in self.target_minutes[: self.horizon]:
                for c in self.weather_cols:
                    out.append(self._safe_get(row, f"{c}_t+{step}", self.default_weather_fill))
            return out

        # fallback: current weather repeated for each future step
        for _ in range(self.horizon):
            for c in self.weather_cols:
                out.append(self._safe_get(row, c, self.default_weather_fill))

        return out

    # -------------------------
    # public API
    # -------------------------
    def build_features_from_row(self, row: Dict[str, Any]) -> np.ndarray:
        """
        Build inference features in the exact training order.
        """
        if self.feature_columns:
            features = self._build_explicit_features(row)
        else:
            load_hist = self._build_load_history(row)
            weather_future = self._build_weather_future(row)
            features = load_hist + weather_future

        X = np.array(features, dtype=float).reshape(1, -1)
        return X

    def predict_from_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """
        Predict future 15-min load points from a single row-like dict.
        """
        X = self.build_features_from_row(row)
        y = self.model.predict(X)[0]

        y = np.asarray(y).reshape(-1)
        y = np.maximum(y, 0.0)
        if len(y) != self.horizon:
            raise ValueError(
                f"Model output length mismatch: expected {self.horizon}, got {len(y)}"
            )

        seq = [float(v) for v in y]

        return {
            "load_pred_kw": seq[0],
            "load_pred_seq_kw": seq,
            "load_pred_dt_s": self.pred_dt_s,
        }


class XGB1h4ptsLoadForecaster(XGBLoadForecaster):
    """Backward-compatible class name used by chiller_control.py."""


# -------------------------
# optional utility for replay
# -------------------------
def add_load_lags(
    df: pd.DataFrame,
    load_col: str = "load_kw",
    history: int = 24,
) -> pd.DataFrame:
    """
    Add lag columns:
      load_lag_1 ... load_lag_history
    """
    df = df.copy()
    for k in range(1, history + 1):
        df[f"load_lag_{k}"] = df[load_col].shift(k)
    return df
