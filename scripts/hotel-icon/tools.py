"""Run the independent Hotel ICON jobs in a private, writable workspace."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT/"data/hotel-tools"
PACKAGE = "control_online_recommend_email"
JOBS = {
    "recommendation-mail": "email_recommendation",
    "forecast-mail": "email_24h_load_forecast",
    "savings-mail": "run_daily_savings_report",
    "alarms": "warning_engine.run_check",
    "alarm-runner": "warning_engine.periodic_runner",
    "tower-monitor": "cooling_tower_monitor.runner",
    "hourly": "run_hourly_recommendation",
    "periodic": "periodic_runner",
    "legacy-alarms": "warning.run_warning_check",
    "legacy-alarm-runner": "warning_periodic_runner",
    "zones": "plot_zone_temperatures",
    "return-temperature": "write_calculated_chwr_point",
    "simulate-preview": "publish_simulate_test",
    "train": "train_load_models",
    "load-history": "acl.cooling_load_history",
    "acl": "acl.acl_runner",
    "acl-online": "acl.o_acl_trainer",
    "acl-hybrid": "acl.hybrid_acl_trainer",
    "acl-history": "acl.all_history_trainer",
    "acl-update": "acl.online_candidate_update",
    "benchmark": "acl.model_benchmark",
    "acl-scheduler": "run_acl_shadow_scheduler",
    "capacity": "run_daily_capacity_shadow",
    "capacity-report": "generate_capacity_shadow_report",
    "acl-agent": "install_acl_shadow_launch_agent",
    "capacity-agent": "install_capacity_shadow_launch_agent",
    "savings-agent": "install_daily_savings_launch_agent",
}


def install_file(source, target, update=False):
    if not source.is_file() or (target.exists() and
        (not update or source.read_bytes() == target.read_bytes())):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as directory:
        temporary = Path(directory)/"file"
        shutil.copyfile(source, temporary)
        if update:
            temporary.replace(target)
        else:
            try:
                os.link(temporary, target)
            except FileExistsError:
                pass


def prepare():
    source = ROOT/"integrations/hotel_icon"
    for path in source.rglob("*"):
        if path.suffix in {".py",".mjs",".json"} and "runtime" not in path.relative_to(source).parts:
            install_file(path, TOOLS/path.relative_to(source), update=True)
    assets = ROOT/"data/hotel-icon-assets"
    package = TOOLS/PACKAGE
    for path in assets.glob("*.pkl"):
        install_file(path, package/"models"/path.name)
    install_file(assets/"required_point.xlsx", package/"required_point.xlsx")
    install_file(assets/"control_period_log.xlsx", TOOLS/"control_effect_analysis/control_period_log.xlsx")
    install_file(assets/"online_config.json", package/"runtime/online_config.json")
    (package/"runtime").mkdir(exist_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("job",choices=[*JOBS,"list","prepare","water-log"])
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    opts = parser.parse_args()
    if opts.job=="list":
        print("\n".join([*JOBS,"water-log"]))
        return
    os.umask(0o077)
    prepare()
    if opts.job=="prepare":
        print(TOOLS)
        return
    job, arguments = opts.job, opts.arguments
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(map(str,[TOOLS,TOOLS/PACKAGE,TOOLS/"hotel_icon_warning"]))
    env["HOTELICON_TOOL_STATE"] = str(TOOLS)
    for key in ("URL","TOKEN","ORG","BUCKET","MEASUREMENT"):
        if env.get("INFLUX_"+key):
            env["HOTELICON_INFLUX_"+key] = env["INFLUX_"+key]
    runtime = Path(env.get("HOTEL_ICON_RUNTIME") or ROOT/"data/hotel-icon").resolve()
    defaults = []
    if job=="water-log" or (job=="capacity" and "--field-log" not in arguments and env.get("TEST_GROUP_ID")):
        from water_log import sync
        if job=="water-log" and "--help" in arguments:
            print("Export confirmed field reports for TEST_GROUP_ID to a private versioned workbook.")
            return
        version = sync(ROOT,TOOLS,env.get("TEST_GROUP_ID"))
        if job=="water-log":
            print(version or "No new complete field reports.")
            return
        if version:
            defaults += ["--field-log",str(version/"control_period_log.xlsx"),"--online-config",str(version/"online_config.json")]
    if job in {"acl-update","acl-online"}:
        defaults += ["--recommendation-history",str(runtime/"recommendation_history.jsonl")]
    if job=="benchmark":
        defaults += ["--forecast-history",str(runtime/"forecast_history.jsonl"),"--actual-history",str(runtime/"recommendation_history.jsonl")]
    send = "--send" in arguments
    if job in {"recommendation-mail","forecast-mail","hourly","periodic"}:
        if send:
            arguments.remove("--send")
        else:
            defaults += ["--email-dry-run" if job in {"hourly","periodic"} else "--dry-run"]
    if not send:
        env["HOTELICON_PREVIEW_DIR"] = str(TOOLS/"previews")
        for key in ("EMAIL_FROM","EMAIL_TO","24H_EMAIL_TO","CT_EMAIL_TO"):
            env.setdefault("HOTELICON_"+key,"preview@localhost")
        if job=="savings-mail" and not any(a in arguments for a in ("--to-email","--other-emails","--personal-email")):
            defaults += ["--to-email","preview@localhost"]
        if job in {"alarms","alarm-runner"}:
            defaults += ["--dry-run"]
    if job in {"recommendation-mail","forecast-mail","simulate-preview"}:
        defaults += ["--input-json",str(runtime/"last_command.json")]
    if job=="recommendation-mail":
        defaults += ["--history-jsonl",str(runtime/"recommendation_history.jsonl")]
    if job=="forecast-mail":
        defaults += ["--actual-history-jsonl",str(runtime/"recommendation_history.jsonl")]
    if job=="simulate-preview":
        defaults += ["--dry-run"]
    if job in {"acl","acl-scheduler"}:
        defaults += ["--recommendation-history",str(runtime/"recommendation_history.jsonl"),
                     "--forecast-history",str(runtime/"forecast_history.jsonl")]
    if job=="acl-scheduler" and "--conda-env" not in arguments:
        env["HOTELICON_ACL_LOCAL_PYTHON"] = sys.executable
    if job=="train":
        output=TOOLS/"candidates"
        output.mkdir(exist_ok=True)
        defaults += ["--no-activate","--model-1h-output",str(output/"1h.pkl"),
                     "--model-24h-output",str(output/"24h.pkl"),"--report-output",str(output/"training.json")]
    if job=="zones":
        defaults += ["--output-dir",str(TOOLS/"zones")]
    if job=="capacity-agent" and "--install" not in arguments:
        defaults += ["--print-only"]
    module=JOBS[job]
    if not module.startswith("warning_engine."):
        module=PACKAGE+"."+module
    result=subprocess.run([sys.executable,"-m",module,*defaults,*arguments],cwd=TOOLS,env=env)
    raise SystemExit(result.returncode)


if __name__=="__main__":
    main()
