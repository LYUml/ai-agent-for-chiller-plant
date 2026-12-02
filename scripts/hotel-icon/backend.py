"""Use the supplied Hotel ICON analytics with a local, read-only plant connection."""
import argparse
import contextlib
import datetime as dt
import fcntl
import functools
import json
import os
from dataclasses import asdict
from types import SimpleNamespace
from pathlib import Path
import sys
import tempfile


def save(path, value):
    # The donor emits float NaN for missing sensors. Emit interoperable JSON.
    value = json.loads(json.dumps(value, default=str), parse_constant=lambda _: None)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
        json.dump(value, temp, ensure_ascii=False, allow_nan=False)
    os.replace(temp.name, path)


def calculate(runtime, options, assets):
    import run_online as online

    def disabled(*args, **kwargs):
        raise RuntimeError("This adapter has no plant write interface")

    online.InfluxFetcher.write_line_protocol = disabled
    online.record_shadow_capacity_for_online = functools.partial(
        online.record_shadow_capacity_for_online, runtime_dir=runtime / "capacity_shadow"
    )
    args = ["hotel-icon", "--required-points-xlsx", str(assets/"required_point.xlsx"),
            "--model-path", str(assets/"XGB_1h_4pts_Load_Forecast_HK.pkl"),
            "--model-24h-path", str(assets/"XGB_24h_96pts_Load_Forecast_HK.pkl"), "--disable-publish", "--disable-prediction-publish",
            "--disable-sequence-recommendation-publish", "--disable-chws-sp-publish",
            "--disable-simulate-test-publish", "--org", options["org"], "--bucket", options["bucket"],
            "--url", options["url"], "--measurement", options["measurement"]]
    # Keep the token out of process arguments and avoid the donor's legacy defaults.
    os.environ["HOTELICON_INFLUX_TOKEN"] = options["token"]
    for flag, name in [("state-path", "supervisor_state.json"),
                       ("online-config-json", "online_config.json"),
                       ("pump-rotation-state-path", "pump_rotation_state.json"),
                       ("cwp-rotation-state-path", "cwp_rotation_state.json"),
                       ("last-success-weather-json", "last_success_weather.json")]:
        args.extend(["--"+flag, str(runtime/name)])
    with tempfile.TemporaryDirectory(dir=runtime) as work:
        result, history = Path(work)/"output.json", Path(work)/"history.jsonl"
        sys.argv = args + ["--output-json", str(result), "--recommendation-history-path", str(history)]
        with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink):
            online.main()
        record = json.loads(result.read_text(), parse_constant=lambda _: None)
        row = json.loads(history.read_text(), parse_constant=lambda _: None)
        sample = dt.datetime.fromisoformat(row["data_time_utc"].replace("Z", "+00:00"))
        if sample.tzinfo is None or abs(row["ts"] - sample.timestamp()) >= 1:
            raise ValueError("Sample timestamp disagrees with data_time_utc")
        policy = record.get("chiller_staging_policy") or {}
        notes = (record.get("command") or {}).get("notes") or []
        row["decision_kind"] = ("hold" if any(n.startswith("Hourly: hold") for n in notes)
                                else "hourly" if any(n.startswith("Hourly: decision") for n in notes)
                                else "unknown")
        row["command_notes"] = notes
        for key in ("chwst_action_deferred_for_chiller", "prediction_source", "prediction_24h_source", "weather_source"):
            row[key] = record.get(key)
        row["chiller_fault"] = record.get("chiller_fault")
        row["chiller_available"] = record.get("chiller_available")
        row["staging_reason"] = policy.get("reason")
        row["forecast_2h_peak_kw"] = policy.get("forecast_2h_peak_kw")
        row["field_chws_sp_source"] = record.get("field_chws_sp_source")
        save(runtime/"last_command.json", record)
        with (runtime/"recommendation_history.jsonl").open("a") as dest:
            dest.write(json.dumps(row, ensure_ascii=False, allow_nan=False)+"\n")
        print("Recommendation saved:", record["data_time_utc"])
        return record


def accuracy(runtime, record):
    from load_forecast_accuracy import (append_forecast_history, compute_accuracy_summary,
                                        load_actual_history, load_forecast_history)
    history = runtime/"forecast_history.jsonl"
    if record.get("load_pred_24h_seq_kw") and record.get("load_pred_24h_times_utc"):
        append_forecast_history(history, record)
    summary = compute_accuracy_summary(load_forecast_history(history),
                                       load_actual_history(runtime/"recommendation_history.jsonl"),
                                       record["data_time_utc"])
    summary.pop("forecast_actual_frame", None)
    save(runtime/"forecast_accuracy.json", summary)


def towers(runtime, options):
    from cooling_tower_monitor.monitor import fetch_latest_row, _validated_state, evaluate_sequence, _timestamp
    from cooling_tower_monitor import build_observation
    from cooling_tower_monitor.decision import evaluate_status_alert
    row = fetch_latest_row(SimpleNamespace(**options))
    if row is None:
        raise ValueError("No tower observations returned")
    file = runtime/"cooling_tower_monitor_state.json"
    previous = json.loads(file.read_text()) if file.exists() else {}
    observed = _timestamp(row["_time"]).isoformat()
    observation = build_observation(observed, row)
    state, advice = evaluate_sequence(_validated_state(previous), observation, previous.get("_last_observed_at_hkt"))
    if advice.kind != "duplicate_observation":
        state, alert = evaluate_status_alert(state, observation.open_fan_status_issues, observed)
        save(file, {**asdict(state), "_last_observed_at_hkt": observed})
    print("Tower observation:", observed, advice.kind)


def warnings(source, runtime, options):
    # Use the handoff's current CE-based rules for the group and the standalone runner.
    root = source.parent/"hotel_icon_warning"
    sys.path.insert(0, str(root))
    from warning_engine.config import load_warning_engine_config
    from warning_engine.mapper import map_raw_history_to_canonical
    from warning_engine.rule_engine import evaluate_rules
    from warning_engine.run_check import load_raw_history_for_cli, load_expected_context_for_cli
    from warning_engine.state import load_state, update_state

    for key, value in options.items():
        os.environ["HOTELICON_INFLUX_"+key.upper()] = value
    path = root/"warning_config.json"
    config = load_warning_engine_config(path)
    end = dt.datetime.now(dt.timezone.utc)
    args = dict(config_json=path, now_utc=end, influx_token=options["token"])
    raw = load_raw_history_for_cli(point_history_csv=None,from_influx=True,history_minutes=None,**args)
    expected = load_expected_context_for_cli(**args)
    events = evaluate_rules(map_raw_history_to_canonical(raw,config),config.rules,now_utc=end,expected_context=expected)
    file = runtime/"warning_state.json"
    state, _ = update_state(load_state(file),events,now_utc=end,repeat_interval_minutes=60,record_notification=False)
    state["checked_utc"] = end.isoformat()
    save(file, state)
    print("Warning check saved:", state["checked_utc"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task", choices=["recommend", "warnings", "towers", "savings"])
    parser.add_argument("--program", type=Path, required=True, help="control_online_recommend_email directory")
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--date", type=dt.date.fromisoformat)
    parser.add_argument("--report-dir", type=Path)
    args = parser.parse_args()
    source, runtime = args.program.resolve(), args.runtime.resolve()
    if not (source/"run_online.py").is_file():
        parser.error("Invalid Hotel ICON program directory")
    sys.path[:0] = [str(source), str(source.parent)]
    runtime.mkdir(parents=True, exist_ok=True)
    with (runtime/("."+args.task+".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        stamp = runtime/("."+args.task+"-cycle.json")
        cadence = 3600 if args.task == "recommend" else 600
        slot = int(dt.datetime.now().timestamp()) // cadence
        if (args.scheduled or args.task == "recommend") and stamp.exists() and json.loads(stamp.read_text()) == slot:
            return
        if args.task == "savings":
            from control_online_recommend_email.daily_savings.job import load_report_manifest
            if not args.date or not args.report_dir:
                parser.error("savings requires --date and --report-dir")
            day = args.date.isoformat()
            manifest = load_report_manifest(args.report_dir, day, calculation_started_at=0)
            save(runtime/("savings-"+day+".json"), vars(manifest))
            print(day, manifest.status)
            return
        options = {key: os.environ["INFLUX_"+key.upper()] for key in ("url","token","org","bucket","measurement")}
        if not all(options.values()):
            parser.error("Missing InfluxDB connection configuration")
        if args.task == "recommend":
            record = calculate(runtime, options, args.assets)
            # Commit the decision cycle before running the optional accuracy report.
            save(stamp, slot)
            try:
                accuracy(runtime, record)
            except Exception as error:
                save(runtime/"forecast_accuracy.json", {"available": False, "reason": "accuracy calculation failed"})
                print("Forecast evaluation failed:", type(error).__name__, file=sys.stderr)
            return
        elif args.task == "towers":
            towers(runtime, options)
        else:
            warnings(source, runtime, options)
        save(stamp, slot)


if __name__ == "__main__":
    main()
