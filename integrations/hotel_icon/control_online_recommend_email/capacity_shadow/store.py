from __future__ import annotations

import json
import hashlib
import math
import os
import tempfile
from collections.abc import Mapping
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from .types import CapacityEstimate, CapacityShadowConfig, DailyCapacityRecord

try:  # pragma: no cover - available on the supported macOS/Linux runtime
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


HK_TZ = ZoneInfo("Asia/Hong_Kong")


class CapacityShadowIntegrityError(RuntimeError):
    """Raised when persisted safety evidence cannot be validated completely."""


def _system_today_hkt() -> date:
    return datetime.now(HK_TZ).date()


def _system_now_hkt() -> datetime:
    return datetime.now(HK_TZ)


def _fsync_directory(directory: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(directory, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _canonical_json(payload: Mapping[str, object]) -> str:
    try:
        return json.dumps(
            dict(payload),
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as error:
        raise ValueError("payload must be strictly JSON serializable") from error


def _iso_date(value: date | str) -> str:
    parsed = value if isinstance(value, date) else date.fromisoformat(value)
    return parsed.isoformat()


def _iso_datetime(value: datetime | str | None, effective_date: str) -> str:
    hkt = timezone(timedelta(hours=8))
    if value is None:
        value = datetime.combine(
            date.fromisoformat(effective_date),
            time.min,
            tzinfo=hkt,
        )
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("calculated_at_hkt must include a timezone offset")
    return parsed.astimezone(hkt).isoformat()


def _metadata_value(metadata: Mapping[str, object] | object | None, name: str, default: object) -> object:
    if metadata is None:
        return default
    if isinstance(metadata, Mapping):
        return metadata.get(name, default)
    return getattr(metadata, name, default)


def _estimate_reason(estimate: CapacityEstimate, kind: str) -> str:
    diagnostics = estimate.diagnostics
    raw = diagnostics.get(
        f"{kind}_blocking_reasons",
        diagnostics.get(f"{kind}_reasons", diagnostics.get("reasons", ())),
    )
    if isinstance(raw, str):
        reasons = [raw]
    elif isinstance(raw, (list, tuple)):
        reasons = [str(item) for item in raw]
    else:
        reasons = []
    suffix = ",".join(reasons) if reasons else "invalid_or_unavailable_estimate"
    return suffix


def _valid_capacity(value: object, bounds: tuple[float, float]) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and bounds[0] <= float(value) <= bounds[1]
    )


def resolve_daily_record(
    estimate: CapacityEstimate,
    previous: DailyCapacityRecord | None,
    effective_date_hkt: date | str,
    calculated_at_hkt: datetime | str | None = None,
    metadata: Mapping[str, object] | object | None = None,
    config: CapacityShadowConfig = CapacityShadowConfig(),
) -> DailyCapacityRecord:
    """Resolve each chiller type independently without touching live control state."""

    effective_date = _iso_date(effective_date_hkt)
    calculated_at = _iso_datetime(calculated_at_hkt, effective_date)
    previous_is_prior = False
    if isinstance(previous, DailyCapacityRecord):
        try:
            previous_is_prior = date.fromisoformat(previous.effective_date_hkt) < date.fromisoformat(
                effective_date
            )
        except (TypeError, ValueError):
            previous_is_prior = False

    resolved: dict[str, dict[str, object]] = {}
    for kind, bounds, fixed_value in (
        ("large", config.large_bounds_kw, config.fixed_large_fallback_kw),
        ("small", config.small_bounds_kw, config.fixed_small_fallback_kw),
    ):
        estimate_value = getattr(estimate, f"{kind}_capacity_kw")
        clipped = bool(getattr(estimate, f"{kind}_clipped"))
        if _valid_capacity(estimate_value, bounds):
            resolved[kind] = {
                "value": float(estimate_value),
                "source": "daily_model",
                "clipped": clipped,
                "reason": None,
                "source_date": None,
            }
            continue
        previous_value = getattr(previous, f"{kind}_capacity_kw", None)
        reason = _estimate_reason(estimate, kind)
        if previous_is_prior and _valid_capacity(previous_value, bounds):
            resolved[kind] = {
                "value": float(previous_value),
                "source": "prior_valid_daily",
                "clipped": False,
                "reason": reason,
                "source_date": previous.effective_date_hkt,
            }
        else:
            resolved[kind] = {
                "value": float(fixed_value),
                "source": "fixed_fallback",
                "clipped": False,
                "reason": f"{reason};no_prior_valid_daily",
                "source_date": None,
            }

    sources = {resolved[kind]["source"] for kind in ("large", "small")}
    any_clipped = any(bool(resolved[kind]["clipped"]) for kind in ("large", "small"))
    if any_clipped:
        status = "shadow_clipped"
    elif sources == {"daily_model"}:
        status = "shadow_valid"
    elif "daily_model" in sources:
        status = "shadow_partial_fallback"
    else:
        status = "shadow_fallback"
    confidence = str(estimate.confidence or "unavailable")
    if any_clipped or "fixed_fallback" in sources:
        confidence = "low"

    return DailyCapacityRecord(
        effective_date_hkt=effective_date,
        calculated_at_hkt=calculated_at,
        large_capacity_kw=float(resolved["large"]["value"]),
        small_capacity_kw=float(resolved["small"]["value"]),
        large_source=str(resolved["large"]["source"]),
        small_source=str(resolved["small"]["source"]),
        status=status,
        training_window_days=int(
            _metadata_value(metadata, "training_window_days", config.training_window_days)
        ),
        eligible_days=int(
            _metadata_value(metadata, "eligible_days", estimate.diagnostics.get("eligible_days", 0))
        ),
        sample_count=int(
            _metadata_value(
                metadata,
                "sample_count",
                _metadata_value(
                    metadata,
                    "retained_intervals",
                    estimate.diagnostics.get("retained_intervals", 0),
                ),
            )
        ),
        weather_reference_source=str(
            _metadata_value(
                metadata,
                "weather_reference_source",
                estimate.diagnostics.get("weather_source", "unavailable"),
            )
        ),
        confidence=confidence,
        large_clipped=bool(resolved["large"]["clipped"]),
        small_clipped=bool(resolved["small"]["clipped"]),
        large_fallback_reason=resolved["large"]["reason"],
        small_fallback_reason=resolved["small"]["reason"],
        large_fallback_source_date=resolved["large"]["source_date"],
        small_fallback_source_date=resolved["small"]["source_date"],
        control_applied=False,
    )


class CapacityShadowStore:
    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        today_hkt_provider: Callable[[], date] = _system_today_hkt,
        now_hkt_provider: Callable[[], datetime] = _system_now_hkt,
    ) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._today_hkt_provider = today_hkt_provider
        self._now_hkt_provider = now_hkt_provider
        self.lock_path = self.root / ".daily_capacity.lock"
        self.job_lock_path = self.root / ".capacity_shadow_job.lock"
        self.latest_path = self.root / "daily_capacity.json"
        self.history_path = self.root / "daily_capacity_history.jsonl"
        self.quarantine_path = self.root / "daily_capacity_quarantine.jsonl"
        self.audit_path = self.root / "training_sample_audit.csv"
        self.comparison_path = self.root / "shadow_decision_comparison.jsonl"
        self.diagnostics: list[str] = []

    def _diagnose(self, message: str) -> None:
        if message in self.diagnostics:
            return
        self.diagnostics.append(message)
        if len(self.diagnostics) > 200:
            del self.diagnostics[: len(self.diagnostics) - 200]

    def _today_hkt(self) -> date:
        value = self._today_hkt_provider()
        if not isinstance(value, date) or isinstance(value, datetime):
            raise TypeError("today_hkt_provider must return a date")
        return value

    def _now_hkt(self) -> datetime:
        value = self._now_hkt_provider()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise TypeError("now_hkt_provider must return an aware datetime")
        return value.astimezone(HK_TZ)

    @contextmanager
    def _locked(self, *, exclusive: bool):
        if fcntl is None:
            raise RuntimeError("safe file locking is unsupported because fcntl is unavailable")
        with self.lock_path.open("a+", encoding="utf-8") as handle:
            operation = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            fcntl.flock(handle.fileno(), operation)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def daily_job_lock(self):
        """Serialize the complete has/query/fit/commit daily job lifecycle."""

        if fcntl is None:
            raise RuntimeError("safe file locking is unsupported because fcntl is unavailable")
        with self.job_lock_path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _record_payload(record: DailyCapacityRecord) -> dict[str, object]:
        payload = asdict(record)
        _canonical_json(payload)
        return payload

    def _decode_record(self, payload: object, source: str) -> DailyCapacityRecord | None:
        if not isinstance(payload, dict):
            self._diagnose(f"invalid record object skipped: {source}")
            return None
        try:
            record = DailyCapacityRecord(**payload)
            _canonical_json(asdict(record))
            return record
        except (TypeError, ValueError) as error:
            self._diagnose(f"invalid record skipped: {source}: {type(error).__name__}")
            return None

    def _read_latest(self) -> DailyCapacityRecord | None:
        if not self.latest_path.exists():
            return None
        try:
            payload = json.loads(self.latest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            self._diagnose(f"corrupt latest skipped: {type(error).__name__}")
            return None
        return self._decode_record(payload, str(self.latest_path))

    def _history_records(self) -> list[DailyCapacityRecord]:
        if not self.history_path.exists():
            return []
        records: list[DailyCapacityRecord] = []
        try:
            lines = self.history_path.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            self._diagnose(f"history read failed: {type(error).__name__}")
            return []
        for line_number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                self._diagnose(f"corrupt history line skipped: {line_number}")
                continue
            record = self._decode_record(payload, f"history line {line_number}")
            if record is not None:
                records.append(record)
        return records

    @staticmethod
    def _payload_hash(record: DailyCapacityRecord) -> str:
        payload = _canonical_json(asdict(record)).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def _quarantined_hashes(self) -> set[str]:
        if not self.quarantine_path.exists():
            return set()
        try:
            lines = self.quarantine_path.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            raise CapacityShadowIntegrityError(
                f"quarantine ledger cannot be read: {type(error).__name__}"
            ) from error
        entries_by_hash: dict[str, str] = {}
        expected_fields = {
            "payload_sha256",
            "effective_date_hkt",
            "reason",
            "observed_at_hkt",
        }
        for line_number, line in enumerate(lines, start=1):
            try:
                payload = json.loads(line)
                if not isinstance(payload, dict) or set(payload) != expected_fields:
                    raise ValueError("invalid quarantine fields")
                payload_hash = payload["payload_sha256"]
                effective_date = payload["effective_date_hkt"]
                observed_at = datetime.fromisoformat(payload["observed_at_hkt"])
                if (
                    not isinstance(payload_hash, str)
                    or len(payload_hash) != 64
                    or any(character not in "0123456789abcdef" for character in payload_hash)
                    or payload.get("reason") != "observed_future_record"
                    or date.fromisoformat(effective_date).isoformat() != effective_date
                    or observed_at.utcoffset() is None
                    or observed_at.utcoffset().total_seconds() != 8 * 60 * 60
                ):
                    raise ValueError("invalid quarantine entry")
                canonical_entry = _canonical_json(payload)
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
                raise CapacityShadowIntegrityError(
                    f"invalid quarantine ledger line {line_number}"
                ) from error
            prior_entry = entries_by_hash.get(payload_hash)
            if prior_entry is not None and prior_entry != canonical_entry:
                raise CapacityShadowIntegrityError(
                    f"conflicting quarantine metadata for hash {payload_hash}"
                )
            entries_by_hash[payload_hash] = canonical_entry
        return set(entries_by_hash)

    def _quarantine_future_record(self, record: DailyCapacityRecord) -> None:
        payload_hash = self._payload_hash(record)
        if payload_hash in self._quarantined_hashes():
            self._fsync_file_and_parent(self.quarantine_path)
            return
        observed_at = self._now_hkt().isoformat()
        entry: dict[str, object] = {
            "payload_sha256": payload_hash,
            "effective_date_hkt": record.effective_date_hkt,
            "reason": "observed_future_record",
            "observed_at_hkt": observed_at,
        }
        self._append_unique_jsonl(self.quarantine_path, entry, "payload_sha256")
        self._diagnose(
            f"future record quarantined by persisted hash: {record.effective_date_hkt}"
        )

    def _observe_future_records(
        self,
        records: list[DailyCapacityRecord],
        latest: DailyCapacityRecord | None,
        today: date,
    ) -> None:
        observed: set[str] = set()
        for record in [*records, *([latest] if latest is not None else [])]:
            if date.fromisoformat(record.effective_date_hkt) <= today:
                continue
            payload_hash = self._payload_hash(record)
            if payload_hash in observed:
                continue
            observed.add(payload_hash)
            self._quarantine_future_record(record)

    def _authority_history(
        self,
        records: list[DailyCapacityRecord],
        today: date,
    ) -> tuple[list[DailyCapacityRecord], set[str]]:
        quarantined = self._quarantined_hashes()
        maximum_seen: date | None = None
        seen: list[DailyCapacityRecord] = []
        for record in records:
            record_date = date.fromisoformat(record.effective_date_hkt)
            if maximum_seen is not None and record_date < maximum_seen:
                prior_later = [
                    item
                    for item in seen
                    if date.fromisoformat(item.effective_date_hkt) > record_date
                ]
                if any(self._payload_hash(item) in quarantined for item in prior_later):
                    self._diagnose(
                        "stale backdated history tail follows persisted future quarantine; "
                        "max-date selection retained"
                    )
                else:
                    self._diagnose(
                        "stale backdated history tail observed without persisted future evidence; "
                        "ordinary max-date authority retained"
                    )
            maximum_seen = record_date if maximum_seen is None else max(maximum_seen, record_date)
            seen.append(record)

        grouped: dict[str, dict[str, DailyCapacityRecord]] = {}
        for record in records:
            record_date = date.fromisoformat(record.effective_date_hkt)
            payload_hash = self._payload_hash(record)
            if record_date > today:
                continue
            if payload_hash in quarantined:
                self._diagnose(
                    f"persisted quarantine excluded record: {record.effective_date_hkt}"
                )
                continue
            grouped.setdefault(record.effective_date_hkt, {})[payload_hash] = record

        conflicts = {
            effective_date for effective_date, payloads in grouped.items() if len(payloads) > 1
        }
        for effective_date in sorted(conflicts):
            self._diagnose(
                f"same-date conflict excluded from authority: {effective_date}"
            )
        authority = [
            next(iter(payloads.values()))
            for effective_date, payloads in grouped.items()
            if effective_date not in conflicts
        ]
        return authority, conflicts

    def load_latest_valid(self) -> DailyCapacityRecord | None:
        with self._locked(exclusive=True):
            today = self._today_hkt()
            raw_history = self._history_records()
            latest = self._read_latest()
            self._observe_future_records(raw_history, latest, today)
            history, _ = self._authority_history(raw_history, today)
            if not history:
                if latest is not None:
                    self._diagnose("uncommitted latest ignored: no history commit")
                return None
            committed = max(
                history, key=lambda item: date.fromisoformat(item.effective_date_hkt)
            )
            if latest == committed:
                return latest
            if latest is None:
                self._diagnose("latest unavailable; using committed history")
            elif latest.effective_date_hkt == committed.effective_date_hkt:
                self._diagnose("latest/history payload mismatch; using committed history")
            else:
                self._diagnose("latest is stale or uncommitted; using committed history")
            return committed

    def has_effective_date(self, effective_date_hkt: date | str) -> bool:
        target = _iso_date(effective_date_hkt)
        with self._locked(exclusive=True):
            today = self._today_hkt()
            raw_history = self._history_records()
            latest = self._read_latest()
            self._observe_future_records(raw_history, latest, today)
            history, conflicts = self._authority_history(raw_history, today)
            if date.fromisoformat(target) > today:
                self._diagnose(f"future effective date rejected: {target}")
                return False
            if target in conflicts:
                return False
            if any(item.effective_date_hkt == target for item in history):
                return True
            if latest is None or latest.effective_date_hkt != target:
                return False
            if self._payload_hash(latest) in self._quarantined_hashes():
                self._diagnose(f"quarantined latest ignored: {target}")
                return False
            # Complete a prior replace-then-append crash before reporting the date done.
            try:
                self._write_daily_record_locked(latest)
            except OSError as error:
                self._diagnose(f"history repair failed: {type(error).__name__}")
                return False
            return True

    def write_daily_record(self, record: DailyCapacityRecord) -> None:
        with self._locked(exclusive=True):
            self._write_daily_record_locked(record)

    def _write_daily_record_locked(self, record: DailyCapacityRecord) -> None:
        payload = self._record_payload(record)
        record_date = date.fromisoformat(record.effective_date_hkt)
        today = self._today_hkt()
        quarantined_hashes = self._quarantined_hashes()
        if record_date > today:
            raise ValueError(
                f"future daily capacity record rejected: {record.effective_date_hkt}"
            )
        raw_history = self._history_records()
        history, conflicts = self._authority_history(raw_history, today)
        same_date_raw = [
            item for item in raw_history if item.effective_date_hkt == record.effective_date_hkt
        ]
        same_date_hashes = {
            self._payload_hash(item)
            for item in same_date_raw
            if self._payload_hash(item) not in quarantined_hashes
        }
        record_hash = self._payload_hash(record)
        if (
            record.effective_date_hkt in conflicts
            or len(same_date_hashes) > 1
            or (same_date_hashes and record_hash not in same_date_hashes)
        ):
            raise ValueError(f"daily capacity conflict for {record.effective_date_hkt}")
        if record_hash in quarantined_hashes:
            raise ValueError(f"daily capacity record is quarantined: {record.effective_date_hkt}")
        if history:
            maximum_date = max(date.fromisoformat(item.effective_date_hkt) for item in history)
            if record_date < maximum_date:
                raise ValueError(
                    "backdated daily capacity record rejected: "
                    f"{record.effective_date_hkt} < {maximum_date.isoformat()}"
                )
        for existing in history:
            if existing.effective_date_hkt != record.effective_date_hkt:
                continue
            if self._record_payload(existing) != payload:
                raise ValueError(f"daily capacity conflict for {record.effective_date_hkt}")
            if self._read_latest() != existing:
                self._atomic_json_write(self.latest_path, payload)
            self._fsync_file_and_parent(self.latest_path)
            self._fsync_file_and_parent(self.history_path)
            return
        latest = self._read_latest()
        if latest is not None and latest.effective_date_hkt == record.effective_date_hkt:
            latest_hash = self._payload_hash(latest)
            if latest_hash in quarantined_hashes:
                latest = None
            elif self._record_payload(latest) != payload:
                raise ValueError(f"daily capacity conflict for {record.effective_date_hkt}")
            else:
                self._append_unique_jsonl(
                    self.history_path,
                    payload,
                    "effective_date_hkt",
                    ignore_payload_hashes=quarantined_hashes,
                    existing_payload_validator=self._valid_daily_history_payload,
                )
                self._fsync_file_and_parent(self.latest_path)
                self._fsync_file_and_parent(self.history_path)
                return
        self._atomic_json_write(self.latest_path, payload)
        self._append_unique_jsonl(
            self.history_path,
            payload,
            "effective_date_hkt",
            ignore_payload_hashes=quarantined_hashes,
            existing_payload_validator=self._valid_daily_history_payload,
        )

    def _valid_daily_history_payload(self, payload: object) -> bool:
        return self._decode_record(payload, "history append scan") is not None

    def _fsync_file_and_parent(self, path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        _fsync_directory(path.parent)

    def write_training_audit(self, audit: pd.DataFrame) -> None:
        if not isinstance(audit, pd.DataFrame):
            raise TypeError("audit must be a pandas DataFrame")
        with self._locked(exclusive=True):
            self._atomic_csv_write(self.audit_path, audit)

    def write_daily_bundle(
        self,
        record: DailyCapacityRecord,
        audit: pd.DataFrame,
    ) -> DailyCapacityRecord:
        """Commit immutable audit evidence, daily record, then the convenience pointer."""

        if not isinstance(audit, pd.DataFrame):
            raise TypeError("audit must be a pandas DataFrame")
        audit_text = audit.to_csv(index=False, lineterminator="\n")
        audit_bytes = audit_text.encode("utf-8")
        audit_sha256 = hashlib.sha256(audit_bytes).hexdigest()
        audit_relative = (
            "training_audits/"
            f"training_sample_audit_{record.effective_date_hkt}.csv"
        )
        immutable_path = self.root / audit_relative
        audit_directory_existed = immutable_path.parent.exists()
        immutable_path.parent.mkdir(parents=True, exist_ok=True)
        if not audit_directory_existed:
            _fsync_directory(self.root)
        if immutable_path.exists():
            existing_bytes = immutable_path.read_bytes()
            existing_sha256 = hashlib.sha256(existing_bytes).hexdigest()
            if existing_sha256 != audit_sha256 or existing_bytes != audit_bytes:
                raise ValueError(
                    f"immutable training audit conflict for {record.effective_date_hkt}"
                )
            self._fsync_file_and_parent(immutable_path)
        else:
            self._atomic_text_write(immutable_path, audit_text)
            self._fsync_file_and_parent(immutable_path)

        if record.training_audit_file not in (None, audit_relative):
            raise ValueError("record training_audit_file conflicts with bundle audit")
        if record.training_audit_sha256 not in (None, audit_sha256):
            raise ValueError("record training_audit_sha256 conflicts with bundle audit")
        committed = replace(
            record,
            training_audit_file=audit_relative,
            training_audit_sha256=audit_sha256,
        )
        with self._locked(exclusive=True):
            self._write_daily_record_locked(committed)
            self._atomic_text_write(self.audit_path, audit_text)
        return committed

    def append_comparison(self, payload: Mapping[str, object]) -> None:
        with self._locked(exclusive=True):
            self._append_jsonl(self.comparison_path, payload)

    def _atomic_json_write(self, path: Path, payload: Mapping[str, object]) -> None:
        serialized = _canonical_json(payload) + "\n"
        self._atomic_text_write(path, serialized)

    def _atomic_csv_write(self, path: Path, audit: pd.DataFrame) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                audit.to_csv(handle, index=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, path)
            _fsync_directory(path.parent)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()

    def _atomic_text_write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, path)
            _fsync_directory(path.parent)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()

    def _append_unique_jsonl(
        self,
        path: Path,
        payload: Mapping[str, object],
        unique_key: str,
        *,
        ignore_payload_hashes: set[str] | None = None,
        existing_payload_validator: Callable[[object], bool] | None = None,
    ) -> None:
        serialized = _canonical_json(payload)
        key_value = payload.get(unique_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path_existed = path.exists()
        with path.open("a+", encoding="utf-8") as handle:
            handle.seek(0)
            last_line_terminated = True
            for line_number, line in enumerate(handle, start=1):
                last_line_terminated = line.endswith("\n")
                try:
                    existing = json.loads(line)
                except json.JSONDecodeError:
                    self._diagnose(f"corrupt JSONL line skipped: {path.name}:{line_number}")
                    continue
                if (
                    existing_payload_validator is not None
                    and not existing_payload_validator(existing)
                ):
                    continue
                existing_hash = hashlib.sha256(
                    _canonical_json(existing).encode("utf-8")
                ).hexdigest()
                if ignore_payload_hashes and existing_hash in ignore_payload_hashes:
                    continue
                if isinstance(existing, dict) and existing.get(unique_key) == key_value:
                    if _canonical_json(existing) == serialized:
                        return
                    raise ValueError(f"{path.name} conflict for {unique_key}={key_value}")
            handle.seek(0, os.SEEK_END)
            if not last_line_terminated:
                handle.write("\n")
            handle.write(serialized + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        if not path_existed:
            _fsync_directory(path.parent)

    def _append_jsonl(self, path: Path, payload: Mapping[str, object]) -> None:
        serialized = _canonical_json(payload)
        path.parent.mkdir(parents=True, exist_ok=True)
        path_existed = path.exists()
        with path.open("a", encoding="utf-8") as handle:
            handle.write(serialized + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        if not path_existed:
            _fsync_directory(path.parent)
