"""Shared four-line header for standalone Hotel ICON mail renderers."""
import datetime as dt
import html
import os
from pathlib import Path
import re
import sqlite3
from contextlib import closing
from zoneinfo import ZoneInfo

HKT = ZoneInfo("Asia/Hong_Kong")


def number(code):
    base = code + dt.datetime.now(HKT).strftime("-%y%m%d-%H%M")
    data = Path(os.environ.get("HOTELICON_TOOL_STATE", Path(__file__).parent/"runtime"))
    data.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(data/"mail-numbers.sqlite")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS sequence(id TEXT PRIMARY KEY,n INTEGER)")
        db.execute("INSERT INTO sequence VALUES(?,1) ON CONFLICT(id) DO UPDATE SET n=n+1", (base,))
        n = db.execute("SELECT n FROM sequence WHERE id=?", (base,)).fetchone()[0]
    return base if n == 1 else f"{base}-{n:02}"


def human(text):
    return re.sub(r"\bXG(?:Boost|B)(?:[\w.\-]*)", "负荷预测", str(text), flags=re.I)


def format_mail(message, code, conclusion, basis, source):
    fields = [("编号", number(code)), ("结论", conclusion), ("依据", basis), ("来源", source)]
    card = "\n".join(f"[{key}] {' '.join(human(value).split())}" for key, value in fields)
    for part in message.walk():
        if part.get_content_disposition() == "attachment" or part.get_content_type() not in {"text/plain","text/html"}:
            continue
        content = human(part.get_content())
        if part.get_content_type() == "text/html":
            header = "<p>" + html.escape(card).replace("\n","<br>") + "</p><hr>"
            start = re.search(r"<body\b[^>]*>", content, re.I)
            index = start.end() if start else 0
            content = content[:index] + header + content[index:]
        else:
            content = card + "\n\n" + content
        part.set_content(content, subtype=part.get_content_subtype())
    preview = os.environ.get("HOTELICON_PREVIEW_DIR")
    if preview:
        directory = Path(preview)
        directory.mkdir(parents=True,exist_ok=True)
        (directory/(fields[0][1]+".eml")).write_bytes(message.as_bytes())
    return message


def local_time(payload):
    if isinstance(payload.get("ts"), (int,float)):
        return dt.datetime.fromtimestamp(payload["ts"],HKT).strftime("%Y-%m-%d %H:%M:%S HKT")
    return payload.get("data_time_utc") or "数据时间缺失"


def recommendation(message, payload):
    actual = "＋".join(payload.get("actual_on") or []) or "缺测"
    target = "＋".join(payload.get("recommended_on") or []) or "缺测"
    value = payload.get("recommended_chws_sp_c")
    water = f"供水设定建议 {value}°C" if value is not None else "设定值缺测"
    if payload.get("chwst_action_deferred_for_chiller"):
        water = "转机期间暂缓调温"
    load = payload.get("load_kw")
    basis = f"现场 {actual} · 冷负荷 {load:,.0f} kW" if load is not None else f"现场 {actual} · 冷负荷缺测"
    return format_mail(message,"WCC-REPORT",f"建议 {target} · {water}",basis,"Hotel ICON · "+local_time(payload))


def savings(message, manifest):
    conclusion = "资料或自检不完整，节能结果待复核"
    if manifest.status == "valid":
        conclusion = f"节能 {manifest.saving_kwh:,.2f} kWh（{manifest.saving_pct:.2f}%）"
    return format_mail(message,"ENERGY-DAY",conclusion,manifest.energy_basis or "核算口径缺失",
                       "Hotel ICON 节能核算 · "+manifest.date_key+" HKT")
