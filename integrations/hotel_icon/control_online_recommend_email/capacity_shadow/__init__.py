"""Pure, read-only building blocks for the Hotel ICON capacity shadow model."""

from importlib import import_module

from .dataset import prepare_capacity_samples
from .model import evaluate_daily_capacity, fit_capacity_model
from .types import (
    BlockingReference,
    CapacityEstimate,
    CapacityModel,
    CapacityReferenceConditions,
    CapacityShadowConfig,
    DailyJobOutcome,
    DailyCapacityRecord,
    PreparedCapacitySamples,
    QueryWindow,
)

__all__ = [
    "BlockingReference",
    "CapacityEstimate",
    "CapacityModel",
    "CapacityReferenceConditions",
    "CapacityShadowConfig",
    "DailyJobOutcome",
    "DailyCapacityRecord",
    "PreparedCapacitySamples",
    "QueryWindow",
    "build_reference_conditions",
    "capacity_model_object_groups",
    "evaluate_daily_capacity",
    "fit_capacity_model",
    "load_capacity_training_frame",
    "merge_historical_weather",
    "prepare_capacity_samples",
    "run_daily_capacity_job",
    "training_window_for_effective_date",
]


_LAZY_DATA_SOURCE_EXPORTS = {
    "build_reference_conditions",
    "capacity_model_object_groups",
    "load_capacity_training_frame",
    "merge_historical_weather",
    "training_window_for_effective_date",
}


def __getattr__(name: str):
    if name == "run_daily_capacity_job":
        value = getattr(import_module(".job", __name__), name)
        globals()[name] = value
        return value
    if name not in _LAZY_DATA_SOURCE_EXPORTS:
        raise AttributeError(name)
    module = import_module(".data_source", __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value
