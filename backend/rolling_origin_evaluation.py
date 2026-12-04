"""Leakage-audited evaluation of the frozen CatBoost proxy model.

This script does not fit or modify a model. It rebuilds Aug 29-30 features
from observations available strictly before each hourly forecast origin, then
scores the target only after predictions have been made. It writes only new
artifacts under cleaned/evaluation/corrected/ and refuses to overwrite them.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import platform
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pyarrow.dataset as ds

try:
    from .evaluation_integrity import HOLDOUT_DATES, two_way_cluster_bootstrap_ci
except ImportError:  # direct execution with backend/ on sys.path
    from evaluation_integrity import HOLDOUT_DATES, two_way_cluster_bootstrap_ci

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = PROJECT_ROOT / "cleaned" / "engineered_causal.parquet"
MODEL_PATH = PROJECT_ROOT / "catboost_model.pkl"
REPLAY_PATH = PROJECT_ROOT / "cleaned" / "lookups" / "replay_features.parquet"
OUTPUT_DIR = PROJECT_ROOT / "cleaned" / "evaluation" / "corrected"

SOURCE_START = "2024-08-11"
BASELINE_END = "2024-08-17"
TRAIN_END = "2024-08-24"
VALIDATION_DATES = ("2024-08-25", "2024-08-26", "2024-08-27", "2024-08-28")
FEATURE_ORDER = (
    "distance", "is_weekend", "festival", "speedLimit", "hour",
    "segment_median_density", "hour_cos", "hour_sin", "frc",
    "segment_avg_density", "prev_day_density", "prev_week_density",
    "rolling_3h_mean", "dayofweek", "clim_seg_hour", "clim_density",
    "segmentId",
)
FEATURE_DTYPES = {
    "distance": "float32",
    "is_weekend": "int8",
    "festival": "int8",
    "speedLimit": "float32",
    "hour": "int8",
    "segment_median_density": "float32",
    "hour_cos": "float32",
    "hour_sin": "float32",
    "frc": "int8",
    "segment_avg_density": "float32",
    "prev_day_density": "float32",
    "prev_week_density": "float32",
    "rolling_3h_mean": "float32",
    "dayofweek": "int8",
    "clim_seg_hour": "float32",
    "clim_density": "float64",
    "segmentId": "int64",
}
RAW_COLUMNS = (
    "date", "segmentId", "frc", "speedLimit", "distance", "hour",
    "probeCount",
)
TARGET_CAP_QUANTILE = 0.995
SHRINK_PRIOR_HOURS = 56
BASELINE_HOURS = 7 * 24


def temporal_features_for_origin(
    density_grid: np.ndarray,
    eval_day_index: int,
    hour: int,
    eval_day_of_week: int,
    all_day_of_weeks: np.ndarray,
    segment_median_density: np.ndarray,
) -> dict[str, np.ndarray]:
    """Rebuild temporal density features using grid cells before the origin.

    Grid columns are ordered by date then hour. Current and later observations
    are deliberately not read: daily/weekly lags, prior-three-hour means, and
    climatologies are calculated from strictly earlier time columns.
    """
    if density_grid.ndim != 2:
        raise ValueError("density_grid must have shape (segments, dates * 24)")
    if not 0 <= hour <= 23 or not 0 <= eval_day_index < len(all_day_of_weeks):
        raise ValueError("invalid evaluation date/hour")
    origin_column = eval_day_index * 24 + hour
    if origin_column < 168:
        raise ValueError("the selected origin lacks seven days of lag history")

    prior_three = density_grid[:, origin_column - 3:origin_column]
    if prior_three.shape[1] != 3:
        raise ValueError("three prior hourly observations are required")

    prior_same_hour_columns = np.arange(eval_day_index, dtype=np.int64) * 24 + hour
    prior_dow_days = np.flatnonzero(
        all_day_of_weeks[:eval_day_index] == int(eval_day_of_week)
    )
    prior_dow_columns = prior_dow_days * 24 + hour

    clim_seg = np.median(density_grid[:, prior_same_hour_columns], axis=1)
    if len(prior_dow_columns):
        clim_dow = np.median(density_grid[:, prior_dow_columns], axis=1)
        n_dow = len(prior_dow_columns)
        dow_weight = n_dow / (n_dow + 1.0)
        clim_density = dow_weight * clim_dow + (1.0 - dow_weight) * clim_seg
    else:
        clim_density = segment_median_density.astype(np.float64, copy=True)

    return {
        "prev_day_density": density_grid[:, origin_column - 24].copy(),
        "prev_week_density": density_grid[:, origin_column - 168].copy(),
        "rolling_3h_mean": prior_three.mean(axis=1),
        "clim_seg_hour": clim_seg,
        "clim_density": clim_density,
    }


def _metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict:
    y_true = np.asarray(y_true, dtype=np.float64)
    y_pred = np.asarray(y_pred, dtype=np.float64)
    residual = y_pred - y_true
    denominator = float(np.sum((y_true - y_true.mean()) ** 2))
    if len(y_true) < 2 or denominator == 0:
        r2 = None
        calibration_slope = None
        calibration_intercept = None
    else:
        r2 = float(1.0 - np.sum(residual ** 2) / denominator)
        design = np.column_stack((np.ones(len(y_pred)), y_pred))
        calibration_intercept, calibration_slope = np.linalg.lstsq(
            design, y_true, rcond=None
        )[0].tolist()
    return {
        "n": int(len(y_true)),
        "mae": float(np.mean(np.abs(residual))),
        "rmse": float(np.sqrt(np.mean(residual ** 2))),
        "r2": r2,
        "mean_signed_error_prediction_minus_target": float(residual.mean()),
        "calibration_target_equals_intercept_plus_slope_times_prediction": {
            "intercept": calibration_intercept,
            "slope": calibration_slope,
        },
    }


def _clustered_metric_intervals(
    output: pd.DataFrame,
    prediction_column: str,
    target_column: str,
    *,
    n_bootstrap: int = 500,
) -> dict:
    ordered = output.sort_values(["date", "hour", "segmentId"])
    unique_dates = sorted(ordered["date"].unique().tolist())
    unique_segments = sorted(ordered["segmentId"].unique().tolist())
    n_dates = len(unique_dates)
    n_segments = len(unique_segments)
    if len(ordered) != n_dates * 24 * n_segments:
        raise ValueError("date/segment/hour grid is incomplete for clustered intervals")
    residual = (
        ordered[prediction_column].to_numpy(dtype=np.float64)
        - ordered[target_column].to_numpy(dtype=np.float64)
    )
    # The holdout is a complete date x segment x hour grid. Reducing each
    # date/segment cell to its hourly mean preserves the crossed date/segment
    # bootstrap while avoiding resampling 1.2M individual rows.
    absolute_error_cells = np.abs(residual).reshape(n_dates, 24, n_segments).mean(axis=1).ravel()
    signed_error_cells = residual.reshape(n_dates, 24, n_segments).mean(axis=1).ravel()
    date_clusters = [date_text for date_text in unique_dates for _ in unique_segments]
    segment_clusters = unique_segments * n_dates
    return {
        "mae": two_way_cluster_bootstrap_ci(
            absolute_error_cells, date_clusters, segment_clusters,
            n_bootstrap=n_bootstrap, seed=42,
            cluster_a_name="date", cluster_b_name="segmentId",
        ),
        "mean_signed_error_prediction_minus_target": two_way_cluster_bootstrap_ci(
            signed_error_cells, date_clusters, segment_clusters,
            n_bootstrap=n_bootstrap, seed=43,
            cluster_a_name="date", cluster_b_name="segmentId",
        ),
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _canonical_array_bytes(array: np.ndarray) -> bytes:
    array = np.asarray(array)
    if array.dtype.kind in "iu":
        array = array.astype(array.dtype.newbyteorder("<"), copy=False)
    elif array.dtype.kind == "f":
        array = array.astype(array.dtype.newbyteorder("<"), copy=False)
    elif array.dtype.kind in "OUS":
        array = np.asarray([str(value) for value in array], dtype="S10")
    else:
        raise TypeError(f"unsupported training-hash dtype: {array.dtype}")
    return array.tobytes(order="C")


def training_selection_sha256(
    data_path: Path = DATA_PATH,
    *,
    batch_size: int = 100_000,
) -> dict:
    """Hash the reconstructed notebook train design matrix and clipped target.

    The digest includes selected row keys, model features, and target values
    from the current engineered parquet, in source row order. It documents the
    train selection reproducibly; it cannot prove that this exact matrix was
    the byte-for-byte input used to create the existing artifact.
    """
    columns = ["date", *FEATURE_ORDER, "congestion_ratio_clipped"]
    dataset = ds.dataset(str(data_path), format="parquet")
    schema_description = "\n".join(
        f"{column}:{dataset.schema.field(column).type}" for column in columns
    ).encode("utf-8")
    digest = hashlib.sha256()
    digest.update(b"PredictRoute reconstructed CatBoost train matrix v1\0")
    digest.update(schema_description)
    row_count = 0
    scanner = dataset.scanner(
        columns=columns,
        filter=ds.field("date") <= TRAIN_END,
        batch_size=batch_size,
        use_threads=False,
    )
    for batch in scanner.to_batches():
        row_count += batch.num_rows
        digest.update(batch.num_rows.to_bytes(8, "little"))
        for column in columns:
            values = batch.column(batch.schema.get_field_index(column)).to_numpy(
                zero_copy_only=False
            )
            digest.update(_canonical_array_bytes(values))
    return {
        "sha256": digest.hexdigest(),
        "rows": row_count,
        "columns": columns,
        "ordering": "source parquet order; current notebook sorts by segmentId,date,hour before feature selection",
        "scope": "reconstructed current train rows/features/upper-capped target, not an attestation of artifact fit inputs",
    }


def _build_dataset_arrays(source: pd.DataFrame) -> dict:
    dates = sorted(source["date"].unique().tolist())
    expected_dates = pd.date_range(SOURCE_START, "2024-08-30", freq="D").strftime("%Y-%m-%d").tolist()
    if dates != expected_dates:
        raise ValueError(f"source dates differ from expected grid: {dates}")

    source["hour"] = source["hour"].astype(np.int8)
    source["probe_density"] = (
        source["probeCount"].to_numpy(dtype=np.float64)
        / source["distance"].to_numpy(dtype=np.float64)
    ).astype(np.float32)
    segment_ids = np.sort(source["segmentId"].unique().astype(np.int64))
    segment_codes = pd.Index(segment_ids).get_indexer(source["segmentId"].to_numpy())
    if np.any(segment_codes < 0):
        raise ValueError("could not map all segment IDs into the evaluation grid")

    day_codes = pd.Index(dates).get_indexer(source["date"].to_numpy())
    time_codes = day_codes * 24 + source["hour"].to_numpy(dtype=np.int64)
    density_grid = np.full((len(segment_ids), len(dates) * 24), np.nan, dtype=np.float32)
    density_grid[segment_codes, time_codes] = source["probe_density"].to_numpy(dtype=np.float32)
    if not np.isfinite(density_grid).all():
        missing = int(np.isnan(density_grid).sum())
        raise ValueError(f"expected a perfect segment/date/hour grid, missing {missing} values")

    static = (
        source.sort_values(["segmentId", "date", "hour"])
        .drop_duplicates("segmentId")
        .set_index("segmentId")
        .reindex(segment_ids)
    )
    day_of_weeks = pd.DatetimeIndex(dates).dayofweek.to_numpy(dtype=np.int8)

    baseline_columns = np.arange(0, 7 * 24, dtype=np.int64)
    baseline_window = density_grid[:, baseline_columns]
    segment_median = np.median(baseline_window, axis=1).astype(np.float32)
    segment_average = baseline_window.mean(axis=1).astype(np.float32)
    global_median = float(np.median(segment_median))
    shrink_weight = BASELINE_HOURS / (BASELINE_HOURS + SHRINK_PRIOR_HOURS)
    denominator = (
        shrink_weight * segment_median.astype(np.float64)
        + (1.0 - shrink_weight) * global_median
    ).astype(np.float32)
    denominator = np.where(denominator == 0, global_median, denominator).astype(np.float32)
    if not np.isfinite(denominator).all() or np.any(denominator <= 0):
        raise ValueError("invalid segment denominator")

    train_last_column = (pd.Timestamp(TRAIN_END) - pd.Timestamp(SOURCE_START)).days * 24 + 23
    train_ratio = (
        density_grid[:, :train_last_column + 1].astype(np.float64)
        / denominator[:, None].astype(np.float64)
    ).astype(np.float32)
    target_cap = float(np.quantile(train_ratio.ravel(), TARGET_CAP_QUANTILE))

    return {
        "dates": dates,
        "date_to_index": {date_text: i for i, date_text in enumerate(dates)},
        "day_of_weeks": day_of_weeks,
        "segment_ids": segment_ids,
        "density_grid": density_grid,
        "static": static,
        "segment_median": segment_median,
        "segment_average": segment_average,
        "global_median": global_median,
        "denominator": denominator,
        "target_cap": target_cap,
    }


def _features_for_timestamp(arrays: dict, date_text: str, hour: int) -> pd.DataFrame:
    day_index = arrays["date_to_index"][date_text]
    day_of_week = int(arrays["day_of_weeks"][day_index])
    temporal = temporal_features_for_origin(
        arrays["density_grid"], day_index, hour, day_of_week,
        arrays["day_of_weeks"], arrays["segment_median"],
    )
    segment_ids = arrays["segment_ids"]
    static = arrays["static"].loc[segment_ids]
    feature_values = {
        "distance": static["distance"].to_numpy(dtype=np.float32),
        "is_weekend": np.full(len(segment_ids), int(day_of_week >= 5), dtype=np.int8),
        "festival": np.full(len(segment_ids), int(date_text in {"2024-08-15", "2024-08-19", "2024-08-26"}), dtype=np.int8),
        "speedLimit": static["speedLimit"].to_numpy(dtype=np.float32),
        "hour": np.full(len(segment_ids), hour, dtype=np.int8),
        "segment_median_density": arrays["segment_median"],
        "hour_cos": np.full(len(segment_ids), np.cos(2 * np.pi * hour / 24), dtype=np.float32),
        "hour_sin": np.full(len(segment_ids), np.sin(2 * np.pi * hour / 24), dtype=np.float32),
        "frc": static["frc"].to_numpy(dtype=np.int8),
        "segment_avg_density": arrays["segment_average"],
        **temporal,
        "dayofweek": np.full(len(segment_ids), day_of_week, dtype=np.int8),
        "segmentId": segment_ids.astype(np.int64, copy=False),
    }
    frame = pd.DataFrame({name: feature_values[name] for name in FEATURE_ORDER})
    for name, dtype in FEATURE_DTYPES.items():
        frame[name] = frame[name].astype(dtype, copy=False)
    return frame


def _verify_against_replay(features: pd.DataFrame, date_text: str, hour: int) -> dict:
    replay = ds.dataset(str(REPLAY_PATH), format="parquet")
    table = replay.to_table(
        columns=list(dict.fromkeys(["segmentId", *FEATURE_ORDER])),
        filter=(ds.field("date") == date_text) & (ds.field("hour") == hour),
    )
    stored = table.to_pandas().sort_values("segmentId").reset_index(drop=True)
    built = features.sort_values("segmentId").reset_index(drop=True)
    if len(stored) != len(built):
        raise ValueError(f"replay row count mismatch for {date_text} {hour:02d}:00")
    comparison = {}
    for name in FEATURE_ORDER:
        if name == "segmentId" or not pd.api.types.is_numeric_dtype(built[name].dtype):
            equal = np.array_equal(stored[name].to_numpy(), built[name].to_numpy())
            comparison[name] = {"max_abs_diff": 0.0 if equal else None, "exact": bool(equal)}
            if not equal:
                raise ValueError(f"rebuilt {name} differs from stored replay values")
            continue
        left = stored[name].to_numpy(dtype=np.float64)
        right = built[name].to_numpy(dtype=np.float64)
        max_diff = float(np.max(np.abs(left - right)))
        comparison[name] = {"max_abs_diff": max_diff, "exact": bool(np.array_equal(left, right))}
        if not np.allclose(left, right, rtol=1e-6, atol=1e-5):
            raise ValueError(f"rebuilt {name} differs from stored replay values: max_abs_diff={max_diff}")
    return comparison


def _build_rolling_origin_outputs(model, arrays: dict) -> tuple[pd.DataFrame, dict]:
    rows = []
    feature_differences = {}
    for date_text in HOLDOUT_DATES:
        day_index = arrays["date_to_index"][date_text]
        for hour in range(24):
            features = _features_for_timestamp(arrays, date_text, hour)
            feature_differences[f"{date_text} {hour:02d}:00"] = _verify_against_replay(
                features, date_text, hour
            )
            prediction = np.asarray(model.predict(features), dtype=np.float64)
            if len(prediction) != len(features) or not np.isfinite(prediction).all():
                raise ValueError(f"invalid predictions at {date_text} {hour:02d}:00")

            time_column = day_index * 24 + hour
            observed_density = arrays["density_grid"][:, time_column].astype(np.float64)
            denominator = arrays["denominator"].astype(np.float64)
            true_ratio = observed_density / denominator
            cap = arrays["target_cap"]
            baseline_predictions = {
                "persistence": features["prev_day_density"].to_numpy(dtype=np.float64) / denominator,
                "same_weekday": features["prev_week_density"].to_numpy(dtype=np.float64) / denominator,
                "historical_climatology": features["clim_density"].to_numpy(dtype=np.float64) / denominator,
            }
            output = pd.DataFrame({
                "timestamp": f"{date_text} {hour:02d}:00",
                "date": date_text,
                "hour": hour,
                "forecast_horizon": "target hourly bucket at origin; features use timestamps strictly before origin",
                "segmentId": arrays["segment_ids"],
                "target_uncapped": true_ratio,
                "target_capped": np.minimum(true_ratio, cap),
                "catboost_uncapped_prediction": prediction,
                "catboost_capped_target_prediction": prediction,
                "catboost_target_cap_clipped_prediction": np.clip(prediction, 0.0, cap),
            })
            for baseline_name, baseline_prediction in baseline_predictions.items():
                output[f"{baseline_name}_uncapped_prediction"] = baseline_prediction
                output[f"{baseline_name}_capped_target_prediction"] = baseline_prediction
                output[f"{baseline_name}_target_cap_clipped_prediction"] = np.clip(
                    baseline_prediction, 0.0, cap
                )
            rows.append(output)
    return pd.concat(rows, ignore_index=True), feature_differences


def _summarize_outputs(output: pd.DataFrame, target_cap: float) -> dict:
    metrics = {}
    methods = ("catboost", "persistence", "same_weekday", "historical_climatology")
    for method in methods:
        metrics[method] = {
            "uncapped_proxy_target": _metrics(
                output["target_uncapped"].to_numpy(),
                output[f"{method}_uncapped_prediction"].to_numpy(),
            ),
            "capped_proxy_target": _metrics(
                output["target_capped"].to_numpy(),
                output[f"{method}_capped_target_prediction"].to_numpy(),
            ),
            "target_cap_clipped_output_diagnostic": _metrics(
                output["target_capped"].to_numpy(),
                output[f"{method}_target_cap_clipped_prediction"].to_numpy(),
            ),
        }
        metrics[method]["capped_proxy_target_clustered_ci"] = _clustered_metric_intervals(
            output,
            f"{method}_capped_target_prediction",
            "target_capped",
        )
    return {
        "metrics": metrics,
        "target_cap": target_cap,
        "capped_metric_definition": "target is upper-capped at train-only p99.5 and raw prediction is scored unchanged, matching notebook evaluation; output-clipped metrics are reported separately as a diagnostic; no MAPE",
        "uncapped_metric_definition": "raw proxy ratio and raw model/baseline prediction; no clipping",
        "calibration": "OLS target = intercept + slope * prediction; mean signed error is prediction minus target",
        "ci_note": "two-way date and segmentId bootstrap; only two date clusters, so CIs are diagnostic and not reliable generalization intervals",
    }


def _assert_new_output(path: Path) -> None:
    if path.exists():
        raise FileExistsError(f"refusing to overwrite existing evaluation artifact: {path}")


def run_evaluation() -> dict:
    for path in (DATA_PATH, MODEL_PATH, REPLAY_PATH):
        if not path.exists():
            raise FileNotFoundError(path)

    source = pd.read_parquet(DATA_PATH, columns=list(RAW_COLUMNS))
    arrays = _build_dataset_arrays(source)
    del source
    if abs(arrays["target_cap"] - 3.721) > 0.01:
        raise ValueError(f"recomputed train-only target cap differs from notebook: {arrays['target_cap']}")

    pipeline = joblib.load(MODEL_PATH)
    estimator = pipeline.steps[-1][1]
    model_feature_order = [str(name) for name in estimator.feature_names_]
    if model_feature_order != list(FEATURE_ORDER):
        raise ValueError(f"saved model feature order mismatch: {model_feature_order}")

    output, feature_differences = _build_rolling_origin_outputs(pipeline, arrays)
    summary = _summarize_outputs(output, arrays["target_cap"])
    train_hash = training_selection_sha256()
    summary.update({
        "runtime_versions": {
            "python": platform.python_version(),
            "scikit_learn": importlib.metadata.version("scikit-learn"),
            "catboost": importlib.metadata.version("catboost"),
            "joblib": importlib.metadata.version("joblib"),
            "numpy": importlib.metadata.version("numpy"),
            "pandas": importlib.metadata.version("pandas"),
            "pyarrow": importlib.metadata.version("pyarrow"),
        },
        "training_provenance_from_notebook": {
            "training_dates": [SOURCE_START, TRAIN_END],
            "training_rows": 8_379_168,
            "validation_dates": list(VALIDATION_DATES),
            "validation_rows": 2_394_048,
            "test_dates": list(HOLDOUT_DATES),
            "test_rows": 1_197_024,
            "feature_order": list(FEATURE_ORDER),
            "target_formula": "probe_density / (0.75 * segment_median_density + 0.25 * global_median)",
            "target_cap": "training rows only, uncapped target p99.5; notebook-printed rounded value 3.721",
            "training_row_selection": "all rows whose date is 2024-08-11 through 2024-08-24 inclusive",
            "fitting": "CatBoostRegressor inside passthrough sklearn Pipeline; 2000 iterations, learning_rate=0.1, depth=6, l2_leaf_reg=3, Plain boosting, max_ctr_complexity=2, RMSE, seed=42; validation eval_set with early_stopping_rounds=50 and use_best_model=True",
            "notebook_best_iteration": 1998,
            "saved_tree_count": int(estimator.tree_count_),
            "artifact_lineage_gap": "notebook has no model dump/save code; process log says the pipeline was saved but does not bind the saved file to this exact fit or training-row hash",
        },
        "training_runtime_versions_reported_in_process_log": {
            "python": "3.10.19",
            "pandas": "2.3.3",
            "pyarrow": "21.0.0",
            "joblib": "1.5.2",
            "catboost": "1.2.10",
            "scikit_learn": "1.7.1",
        },
        "evaluation_period": {
            "dates": list(HOLDOUT_DATES),
            "hours_per_date": list(range(24)),
            "n_timestamps": len(output["timestamp"].unique()),
            "n_segments_per_timestamp": len(arrays["segment_ids"]),
            "n_scored_rows": len(output),
            "forecast_horizon": "same hourly target bucket at each origin; all temporal features are strictly prior observations",
            "train_dates": [SOURCE_START, TRAIN_END],
            "validation_dates": list(VALIDATION_DATES),
            "static_baseline_dates": [SOURCE_START, BASELINE_END],
            "validation_or_test_outcomes_used_for_static_baseline_or_target_cap": False,
        },
        "feature_rebuild": {
            "method": "recomputed from probeCount/distance; per-segment baseline from Aug 11-17; lags/climatology use source timestamps strictly before each forecast origin",
            "max_replay_feature_differences": feature_differences,
            "all_rebuilt_features_match_stored_replay_within_tolerance": True,
            "later_holdout_history_rule": "Aug 29 observations can be used as prior history for Aug 30 origins; no current/future target observation is read by feature construction",
        },
        "training_selection_hash": train_hash,
        "source_data_sha256": _sha256_file(DATA_PATH),
        "model_sha256": _sha256_file(MODEL_PATH),
        "model_tree_count": int(estimator.tree_count_),
        "model_features": model_feature_order,
        "model_target": "probe_density / (0.75 * segment_median_density + 0.25 * global_median), with zero denominator replaced by global median",
        "model_best_iteration": int(estimator.get_best_iteration()),
        "target_cap_method": "p99.5 of uncapped target over Aug 11-24 training dates only",
    })

    predictions_path = OUTPUT_DIR / "catboost_rolling_origin_predictions_revised.parquet"
    summary_path = OUTPUT_DIR / "catboost_rolling_origin_summary_revised.json"
    _assert_new_output(predictions_path)
    _assert_new_output(summary_path)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output.to_parquet(predictions_path, index=False)
    summary["prediction_output"] = str(predictions_path.relative_to(PROJECT_ROOT))
    with summary_path.open("w", encoding="utf-8") as file:
        json.dump(summary, file, indent=2)

    print(json.dumps({"summary": str(summary_path), "rows": len(output), "metrics": summary["metrics"]}, indent=2))
    return summary


if __name__ == "__main__":
    run_evaluation()
