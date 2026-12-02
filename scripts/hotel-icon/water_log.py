"""Export explicit whole-plant field reports to a versioned, group-local workbook."""
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path
from zoneinfo import ZoneInfo


def sync(root, tools, group):
    if not group or not group.endswith("@g.us"):
        raise ValueError("Set TEST_GROUP_ID for the reporting group.")
    key = re.sub(r"[^a-zA-Z0-9_-]", "_", group)
    database = root/"data"/(key+".sqlite")
    base = tools/"water"/key
    base.mkdir(parents=True,exist_ok=True)
    pointer = base/"current"
    with (base/".lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        with closing(sqlite3.connect(database.as_uri()+"?mode=ro",uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='water_reports'").fetchone():
                return None
            source = pointer.resolve() if pointer.exists() else root/"data/hotel-icon-assets"
            cursor = int((source/"cursor").read_text()) if pointer.exists() else 0
            rows = db.execute("SELECT rowid,plan,ts,value FROM water_reports WHERE rowid>? ORDER BY rowid",
                              (cursor,)).fetchall()
        if not rows:
            return pointer if pointer.exists() else None

        env = os.environ.copy()
        bundled = Path.home()/".cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules"
        if bundled.is_dir():
            env.setdefault("HOTELICON_ARTIFACT_TOOL_MODULE_PATH",str(bundled))
        helper = tools/"control_effect_analysis/update_control_period_from_whatsapp.mjs"
        config = json.loads((source/"online_config.json").read_text())
        with tempfile.TemporaryDirectory(dir=base) as work:
            stage = Path(work)/"snapshot"
            stage.mkdir()
            workbook = stage/"control_period_log.xlsx"
            shutil.copyfile(source/workbook.name,workbook)
            for seq, plan, ts, value in rows:
                received = dt.datetime.fromtimestamp(ts,ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M")
                payload = {"previous_value":config["manual_field_chws_sp_c"],"recommended":value,
                           "received_at":received,"source":"WhatsApp field report "+plan}
                result = Path(work)/"updated.xlsx"
                subprocess.run(["node",str(helper),"--input",str(workbook),"--output",str(result),
                                "--payload-json",json.dumps(payload)],check=True,env=env)
                result.replace(workbook)
                config.update(manual_field_chws_sp_c=value,manual_field_chws_sp_last_reported_hkt=received)
            (stage/"online_config.json").write_text(json.dumps(config,ensure_ascii=False,indent=2))
            (stage/"cursor").write_text(str(seq))
            version = base/("v"+str(seq)+"-"+Path(work).name)
            stage.rename(version)
            link = Path(work)/"current"
            link.symlink_to(version.name)
            link.replace(pointer)
    return pointer
