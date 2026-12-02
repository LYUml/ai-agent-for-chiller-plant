#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import smtplib
from email.message import EmailMessage
from io import BytesIO
from pathlib import Path
from typing import Any, Dict
from uuid import uuid4
from zoneinfo import ZoneInfo

import matplotlib
import matplotlib.dates as mdates
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt

import email_threading
from load_forecast_accuracy import (
    append_forecast_history,
    compute_accuracy_summary,
    load_actual_history,
    load_forecast_history,
)


CURRENT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_JSON = CURRENT_DIR / "runtime" / "last_command.json"
DEFAULT_PLOT_OUTPUT = CURRENT_DIR / "runtime" / "load_forecast_24h.png"
DEFAULT_FORECAST_HISTORY_JSONL = CURRENT_DIR / "runtime" / "load_forecast_24h_history.jsonl"
DEFAULT_ACTUAL_HISTORY_JSONL = CURRENT_DIR / "runtime" / "recommendation_history.jsonl"
DEFAULT_THREAD_STATE_JSON = CURRENT_DIR / "runtime" / "email_24h_thread_state.json"
HK_TZ = ZoneInfo("Asia/Hong_Kong")
FORECAST_Y_LIMITS_KW = (0, 5000)
CHILLER_CAPACITY_REFERENCE_LINES = [
    ("1L", 2000, "#94a3b8"),
    ("1L+1S", 2800, "#b9a58f"),
    ("2L", 4200, "#b58f8f"),
]


def _add_capacity_reference_lines(ax) -> None:
    for capacity_label, capacity_kw, color in CHILLER_CAPACITY_REFERENCE_LINES:
        ax.axhline(
            capacity_kw,
            color=color,
            linestyle="--",
            linewidth=1.2,
            alpha=0.48,
            label="_nolegend_",
        )
        ax.text(
            0.985,
            capacity_kw,
            capacity_label,
            color=color,
            fontsize=10,
            fontweight="bold",
            ha="right",
            va="bottom",
            transform=ax.get_yaxis_transform(),
        )

DEFAULT_SMTP_HOST = ""
DEFAULT_SMTP_PORT = "465"
DEFAULT_SMTP_USER = ""
DEFAULT_SMTP_PASSWORD = ""
DEFAULT_FROM_EMAIL = ""
DEFAULT_TO_EMAIL = ""


def _env(*names: str) -> str | None:
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Send Hotel Icon 24h load forecast plot email.")
    parser.add_argument("--input-json", default=str(DEFAULT_OUTPUT_JSON))
    parser.add_argument("--plot-output", default=str(DEFAULT_PLOT_OUTPUT))
    parser.add_argument("--forecast-history-jsonl", default=str(DEFAULT_FORECAST_HISTORY_JSONL))
    parser.add_argument("--actual-history-jsonl", default=str(DEFAULT_ACTUAL_HISTORY_JSONL))
    parser.add_argument("--thread-state-json", default=str(DEFAULT_THREAD_STATE_JSON))
    parser.add_argument("--smtp-host", default=_env("HOTELICON_SMTP_HOST", "QGO_SMTP_HOST") or DEFAULT_SMTP_HOST)
    parser.add_argument("--smtp-port", type=int, default=int(_env("HOTELICON_SMTP_PORT", "QGO_SMTP_PORT") or DEFAULT_SMTP_PORT))
    parser.add_argument("--smtp-user", default=_env("HOTELICON_SMTP_USER", "QGO_SMTP_USER", "QGO_SMTP_SENDER") or DEFAULT_SMTP_USER)
    parser.add_argument("--smtp-password", default=_env("HOTELICON_SMTP_PASSWORD", "QGO_SMTP_PASSWORD") or DEFAULT_SMTP_PASSWORD)
    parser.add_argument("--from-email", default=_env("HOTELICON_EMAIL_FROM", "QGO_SMTP_SENDER") or DEFAULT_FROM_EMAIL)
    parser.add_argument("--to-email", default=_env("HOTELICON_24H_EMAIL_TO") or DEFAULT_TO_EMAIL)
    parser.add_argument("--subject", default="Hotel Icon 24h Load Forecast")
    parser.add_argument("--use-ssl", action="store_true", default=(_env("HOTELICON_SMTP_SSL", "QGO_SMTP_SSL") or "true").lower() in {"1", "true", "yes"})
    parser.add_argument("--dry-run", action="store_true")
    return parser


def load_payload(path: str | Path) -> Dict[str, Any]:
    payload_path = Path(path)
    if not payload_path.exists():
        raise FileNotFoundError(f"Prediction JSON not found: {payload_path}")
    return json.loads(payload_path.read_text())


def _fmt_kw(value: Any) -> str:
    try:
        if value is None or pd.isna(value):
            return "N/A"
        return f"{float(value):.0f}"
    except Exception:
        return "N/A"


def _fmt_temp_c(value: Any) -> str:
    try:
        if value is None or pd.isna(value):
            return "N/A"
        return f"{float(value):.1f} °C"
    except Exception:
        return "N/A"


def _fmt_time(value: Any) -> str:
    ts = pd.to_datetime(value, utc=True, errors="coerce")
    if pd.isna(ts):
        return "N/A"
    return ts.tz_convert(HK_TZ).strftime("%Y-%m-%d %H:%M")


def _fmt_pct(value: Any) -> str:
    try:
        if value is None or pd.isna(value):
            return "N/A"
        return f"{float(value):.1f}%"
    except Exception:
        return "N/A"


def _fmt_signed_kw(value: Any) -> str:
    try:
        if value is None or pd.isna(value):
            return "N/A"
        return f"{float(value):+.0f} kW"
    except Exception:
        return "N/A"


def _fmt_signed_min(value: Any) -> str:
    try:
        if value is None or pd.isna(value):
            return "N/A"
        return f"{float(value):+.0f} min"
    except Exception:
        return "N/A"


def _horizon_mape_line(accuracy_summary: Dict[str, Any] | None) -> str:
    horizons = (accuracy_summary or {}).get("horizon_mape_pct") or {}
    return " / ".join(
        [
            _fmt_pct(horizons.get("1h")),
            _fmt_pct(horizons.get("6h")),
            _fmt_pct(horizons.get("12h")),
            _fmt_pct(horizons.get("24h")),
        ]
    )


def _accuracy_plain_lines(accuracy_summary: Dict[str, Any] | None) -> list[str]:
    if not accuracy_summary:
        return ["Previous forecast accuracy: unavailable - no accuracy summary was calculated"]
    if not accuracy_summary.get("available"):
        reason = accuracy_summary.get("reason") or "unknown reason"
        lines = [f"Previous forecast accuracy: unavailable - {reason}"]
        horizons = accuracy_summary.get("horizon_mape_pct") or {}
        if any(horizons.get(label) is not None for label in ("1h", "6h", "12h", "24h")):
            lines.append(f"1h/6h/12h/24h MAPE: {_horizon_mape_line(accuracy_summary)}")
        return lines

    return [
        f"Previous forecast MAPE: {_fmt_pct(accuracy_summary.get('mape_pct'))}",
        f"Peak error: {_fmt_signed_kw(accuracy_summary.get('peak_error_kw'))}",
        f"Peak time error: {_fmt_signed_min(accuracy_summary.get('peak_time_error_min'))}",
        f"Forecast bias: {accuracy_summary.get('bias_label') or 'N/A'} ({_fmt_signed_kw(accuracy_summary.get('bias_kw'))})",
        f"Matched actual points: {accuracy_summary.get('matched_points', 0)}/{accuracy_summary.get('expected_points', 0)} ({_fmt_pct(accuracy_summary.get('coverage_pct'))})",
        f"1h/6h/12h/24h MAPE: {_horizon_mape_line(accuracy_summary)}",
    ]


def _accuracy_html(accuracy_summary: Dict[str, Any] | None) -> str:
    return "<br>".join(_accuracy_plain_lines(accuracy_summary))


def build_forecast_frame(payload: Dict[str, Any]) -> pd.DataFrame:
    seq = payload.get("load_pred_24h_seq_kw") or []
    times = payload.get("load_pred_24h_times_utc") or []
    if not seq or not times or len(seq) != len(times):
        return pd.DataFrame()

    df = pd.DataFrame(
        {
            "datetime_utc": pd.to_datetime(times, utc=True, errors="coerce"),
            "load_kw": pd.to_numeric(seq, errors="coerce"),
        }
    )
    return df.dropna(subset=["datetime_utc", "load_kw"]).reset_index(drop=True)


def _current_load_value(payload: Dict[str, Any]) -> Any:
    value = payload.get("load_display_kw")
    if value is None:
        value = payload.get("load_kw")
    return value


def _current_load_time(payload: Dict[str, Any]) -> Any:
    value = payload.get("load_display_time_utc")
    if value is None:
        value = payload.get("data_time_utc")
    return value


def _raw_current_line(payload: Dict[str, Any]) -> str:
    display_load = _current_load_value(payload)
    raw_load = payload.get("load_raw_kw")
    if raw_load is None:
        raw_load = payload.get("load_kw")
    try:
        if display_load is None or raw_load is None or abs(float(display_load) - float(raw_load)) < 0.5:
            return ""
    except (TypeError, ValueError):
        return ""
    return f"Raw current load: {_fmt_kw(raw_load)} kW\n"


def _raw_current_html(payload: Dict[str, Any]) -> str:
    line = _raw_current_line(payload).strip()
    return f"{line}<br>" if line else ""


def build_plot(
    payload: Dict[str, Any],
    plot_output: str | Path | None = None,
    accuracy_summary: Dict[str, Any] | None = None,
) -> bytes | None:
    forecast = build_forecast_frame(payload)
    if forecast.empty:
        return None

    forecast["time_hkt"] = forecast["datetime_utc"].dt.tz_convert(HK_TZ)
    current_time = pd.to_datetime(_current_load_time(payload), utc=True, errors="coerce")
    current_load = _current_load_value(payload)
    peak_idx = int(forecast["load_kw"].idxmax())
    peak_row = forecast.loc[peak_idx]

    fig = plt.figure(figsize=(14, 9), constrained_layout=True)
    gs = fig.add_gridspec(3, 2, height_ratios=[0.8, 2.3, 0.8])
    ax_metrics = fig.add_subplot(gs[0, :])
    ax_forecast = fig.add_subplot(gs[1, 0])
    ax_accuracy = fig.add_subplot(gs[1, 1])
    ax_horizon = fig.add_subplot(gs[2, :])

    fig.suptitle("Hotel Icon 24-hour Cooling Load Forecast", fontsize=16, fontweight="bold")

    ax_metrics.axis("off")
    metric_items = [
        ("Forecast Peak", f"{_fmt_kw(peak_row['load_kw'])} kW", peak_row["time_hkt"].strftime("%m-%d %H:%M")),
        (
            "Current CHWR",
            _fmt_temp_c(payload.get("chwr_c")),
            payload.get("chwr_control_source") or "measured return water",
        ),
    ]
    if accuracy_summary and accuracy_summary.get("available"):
        metric_items.extend(
            [
                ("Previous MAPE", _fmt_pct(accuracy_summary.get("mape_pct")), "completed window"),
                ("Peak Error", _fmt_signed_kw(accuracy_summary.get("peak_error_kw")), "forecast - actual"),
                ("Peak Time Error", _fmt_signed_min(accuracy_summary.get("peak_time_error_min")), "forecast - actual"),
            ]
        )
    else:
        reason = (accuracy_summary or {}).get("reason") or "not available yet"
        metric_items.extend(
            [
                ("Previous MAPE", "N/A", reason),
                ("Peak Error", "N/A", "pending actual data"),
                ("Peak Time Error", "N/A", "pending actual data"),
            ]
        )

    card_gap = 0.012
    card_width = (0.98 - card_gap * (len(metric_items) - 1)) / len(metric_items)
    for idx, (label, value, note) in enumerate(metric_items):
        left = 0.01 + idx * (card_width + card_gap)
        ax_metrics.text(
            left,
            0.70,
            label,
            transform=ax_metrics.transAxes,
            fontsize=10,
            color="#64748b",
            fontweight="bold",
        )
        ax_metrics.text(
            left,
            0.38,
            value,
            transform=ax_metrics.transAxes,
            fontsize=17,
            color="#14532d" if value != "N/A" else "#64748b",
            fontweight="bold",
        )
        ax_metrics.text(left, 0.13, str(note), transform=ax_metrics.transAxes, fontsize=9, color="#64748b")
        ax_metrics.add_patch(
            plt.Rectangle(
                (left - 0.006, 0.03),
                card_width,
                0.86,
                transform=ax_metrics.transAxes,
                fill=False,
                edgecolor="#dbe3ea",
                linewidth=1,
            )
        )

    ax_forecast.plot(
        forecast["time_hkt"],
        forecast["load_kw"],
        color="#14532d",
        linewidth=2.5,
        marker="o",
        markersize=3.5,
        label="24h forecast load",
    )
    _add_capacity_reference_lines(ax_forecast)
    ax_forecast.scatter(
        [peak_row["time_hkt"]],
        [peak_row["load_kw"]],
        color="#dc2626",
        s=60,
        zorder=5,
        label=f"Peak {_fmt_kw(peak_row['load_kw'])} kW",
    )
    ax_forecast.annotate(
        f"Peak {_fmt_kw(peak_row['load_kw'])} kW\n{peak_row['time_hkt'].strftime('%H:%M')}",
        xy=(peak_row["time_hkt"], peak_row["load_kw"]),
        xytext=(12, 18),
        textcoords="offset points",
        arrowprops={"arrowstyle": "->", "color": "#dc2626"},
        fontsize=10,
    )
    if not pd.isna(current_time) and current_load is not None:
        current_hkt = current_time.tz_convert(HK_TZ)
        ax_forecast.scatter(
            [current_hkt],
            [float(current_load)],
            color="#2563eb",
            s=55,
            zorder=5,
            label=f"Current {_fmt_kw(current_load)} kW",
        )

    ax_forecast.set_title("Next 24h forecast")
    ax_forecast.set_xlabel("Time (Hong Kong)")
    ax_forecast.set_ylabel("Cooling Load (kW)")
    ax_forecast.set_ylim(*FORECAST_Y_LIMITS_KW)
    ax_forecast.grid(True, alpha=0.3)
    ax_forecast.legend(loc="best")
    ax_forecast.xaxis.set_major_locator(mdates.HourLocator(interval=3, tz=HK_TZ))
    ax_forecast.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M", tz=HK_TZ))
    plt.setp(ax_forecast.get_xticklabels(), rotation=30, ha="right")

    ax_accuracy.set_title("Previous forecast vs actual")
    previous = None
    if accuracy_summary and accuracy_summary.get("available"):
        previous = accuracy_summary.get("forecast_actual_frame")
    if isinstance(previous, pd.DataFrame) and not previous.empty:
        previous = previous.copy()
        previous["time_hkt"] = pd.to_datetime(previous["target_time_utc"], utc=True).dt.tz_convert(HK_TZ)
        ax_accuracy.plot(
            previous["time_hkt"],
            previous["forecast_kw"],
            color="#2563eb",
            linewidth=2.2,
            linestyle="--",
            marker="o",
            markersize=3,
            label="Forecast",
        )
        ax_accuracy.plot(
            previous["time_hkt"],
            previous["actual_kw"],
            color="#14532d",
            linewidth=2.2,
            marker="o",
            markersize=3,
            label="Actual",
        )
        ax_accuracy.set_xlabel("Time (Hong Kong)")
        ax_accuracy.set_ylabel("Cooling Load (kW)")
        ax_accuracy.set_ylim(*FORECAST_Y_LIMITS_KW)
        _add_capacity_reference_lines(ax_accuracy)
        ax_accuracy.grid(True, alpha=0.3)
        ax_accuracy.legend(loc="best")
        ax_accuracy.xaxis.set_major_locator(mdates.HourLocator(interval=3, tz=HK_TZ))
        ax_accuracy.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M", tz=HK_TZ))
        plt.setp(ax_accuracy.get_xticklabels(), rotation=30, ha="right")
    else:
        ax_accuracy.axis("off")
        reason = (accuracy_summary or {}).get("reason") or "not available yet"
        ax_accuracy.text(
            0.5,
            0.5,
            f"Previous accuracy unavailable\n{reason}",
            ha="center",
            va="center",
            fontsize=12,
            color="#64748b",
            transform=ax_accuracy.transAxes,
        )

    ax_horizon.axis("off")
    ax_horizon.set_title("Error by forecast horizon", loc="left", fontsize=12, fontweight="bold")
    horizons = (accuracy_summary or {}).get("horizon_mape_pct") or {}
    horizon_items = [
        ("1h ahead MAPE", _fmt_pct(horizons.get("1h"))),
        ("6h ahead MAPE", _fmt_pct(horizons.get("6h"))),
        ("12h ahead MAPE", _fmt_pct(horizons.get("12h"))),
        ("24h ahead MAPE", _fmt_pct(horizons.get("24h"))),
    ]
    for idx, (label, value) in enumerate(horizon_items):
        left = 0.01 + idx * 0.247
        ax_horizon.add_patch(
            plt.Rectangle(
                (left - 0.006, 0.08),
                0.232,
                0.68,
                transform=ax_horizon.transAxes,
                fill=False,
                edgecolor="#dbe3ea",
                linewidth=1,
            )
        )
        ax_horizon.text(left, 0.55, label, transform=ax_horizon.transAxes, fontsize=10, color="#64748b")
        ax_horizon.text(
            left,
            0.24,
            value,
            transform=ax_horizon.transAxes,
            fontsize=16,
            color="#14532d" if value != "N/A" else "#64748b",
            fontweight="bold",
        )

    buf = BytesIO()
    fig.savefig(buf, format="png", dpi=160, bbox_inches="tight")
    if plot_output:
        output_path = Path(plot_output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(output_path, format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


def build_message(
    payload: Dict[str, Any],
    plot_bytes: bytes,
    from_email: str,
    to_email: str,
    subject: str,
    thread_date_key: str,
    thread_info: Dict[str, Any] | None = None,
    accuracy_summary: Dict[str, Any] | None = None,
) -> EmailMessage:
    forecast = build_forecast_frame(payload)
    peak_row = forecast.loc[int(forecast["load_kw"].idxmax())]
    peak_time_hkt = peak_row["datetime_utc"].tz_convert(HK_TZ).strftime("%Y-%m-%d %H:%M")
    image_cid = uuid4().hex

    msg = EmailMessage()
    msg["From"] = from_email
    msg["To"] = to_email
    email_threading.apply_daily_thread_headers(
        msg,
        subject=subject,
        thread_info=thread_info,
        date_key=thread_date_key,
    )
    plain = (
        "Dear all,\n\n"
        "This is the latest Hotel Icon 24-hour cooling load forecast.\n\n"
        f"Data time: {_fmt_time(payload.get('data_time_utc'))}\n"
        f"Current load: {_fmt_kw(_current_load_value(payload))} kW\n"
        f"Current CHWR: {_fmt_temp_c(payload.get('chwr_c'))}\n"
        f"{_raw_current_line(payload)}"
        f"Forecast peak: {_fmt_kw(peak_row['load_kw'])} kW at {peak_time_hkt} HKT\n"
        + "\n".join(_accuracy_plain_lines(accuracy_summary))
        + "\n\nPlease see the attached inline forecast and accuracy figure.\n\n"
        "Best,\nHotel ICON"
    )
    msg.set_content(plain)
    html = (
        "<p>Dear all,</p>"
        "<p>This is the latest Hotel Icon 24-hour cooling load forecast.</p>"
        f"<p>Data time: {_fmt_time(payload.get('data_time_utc'))}<br>"
        f"Current load: {_fmt_kw(_current_load_value(payload))} kW<br>"
        f"Current CHWR: {_fmt_temp_c(payload.get('chwr_c'))}<br>"
        f"{_raw_current_html(payload)}"
        f"Forecast peak: {_fmt_kw(peak_row['load_kw'])} kW at {peak_time_hkt} HKT<br>"
        f"{_accuracy_html(accuracy_summary)}</p>"
        f"<p><img src=\"cid:{image_cid}\" style=\"max-width:100%; height:auto;\"></p>"
        "<p>Best,<br>Hotel ICON</p>"
    )
    msg.add_alternative(html, subtype="html")
    msg.get_payload()[-1].add_related(
        plot_bytes,
        maintype="image",
        subtype="png",
        cid=f"<{image_cid}>",
        disposition="inline",
    )
    from control_online_recommend_email import mail_cards
    return mail_cards.format_mail(msg,"LOAD-24H",f"24 小时预测峰值 {peak_row['load_kw']:,.0f} kW",
        "预计峰值时间 "+peak_time_hkt+" HKT","Hotel ICON 负荷预测 · "+mail_cards.local_time(payload))


def send_email_message(
    msg: EmailMessage,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str | None,
    smtp_password: str | None,
    use_ssl: bool,
) -> None:
    if use_ssl:
        with smtplib.SMTP_SSL(smtp_host, smtp_port) as server:
            if smtp_user:
                server.login(smtp_user, smtp_password or "")
            server.send_message(msg)
        return

    with smtplib.SMTP(smtp_host, smtp_port) as server:
        server.starttls()
        if smtp_user:
            server.login(smtp_user, smtp_password or "")
        server.send_message(msg)


def main() -> None:
    args = build_parser().parse_args()
    payload = load_payload(args.input_json)
    as_of_utc = pd.to_datetime(payload.get("data_time_utc"), utc=True, errors="coerce")
    if pd.isna(as_of_utc):
        as_of_utc = pd.Timestamp.now(tz="UTC")
    accuracy_summary = compute_accuracy_summary(
        load_forecast_history(args.forecast_history_jsonl),
        load_actual_history(args.actual_history_jsonl),
        as_of_utc=as_of_utc,
    )

    plot_bytes = build_plot(payload, args.plot_output, accuracy_summary=accuracy_summary)
    if not plot_bytes:
        print("No 24h load forecast is available; skipped 24h forecast email.")
        return

    from_email = args.from_email or args.smtp_user
    if not from_email:
        raise ValueError("Missing sender email. Use --from-email or HOTELICON_EMAIL_FROM.")
    if not args.to_email:
        raise ValueError("Missing recipient email. Use --to-email or HOTELICON_24H_EMAIL_TO.")

    thread_state = email_threading.load_thread_state(args.thread_state_json)
    thread_date_key = email_threading.current_hk_date_key()
    daily_thread_info = email_threading.thread_info_for_date(
        thread_state,
        thread_kind="load_forecast_24h",
        date_key=thread_date_key,
    )

    msg = build_message(
        payload=payload,
        plot_bytes=plot_bytes,
        from_email=from_email,
        to_email=args.to_email,
        subject=args.subject,
        thread_date_key=thread_date_key,
        thread_info=daily_thread_info,
        accuracy_summary=accuracy_summary,
    )
    if args.dry_run:
        added = append_forecast_history(args.forecast_history_jsonl, payload)
        if os.getenv("HOTELICON_PREVIEW_DIR"):
            print("\n".join(msg.get_body(preferencelist=("plain",)).get_content().splitlines()[:4]))
        else:
            print(msg)
        print(f"24h forecast plot saved to {args.plot_output}")
        print(f"24h forecast history {'updated' if added else 'already contained this forecast'}.")
        return

    send_email_message(
        msg=msg,
        smtp_host=args.smtp_host,
        smtp_port=args.smtp_port,
        smtp_user=args.smtp_user,
        smtp_password=args.smtp_password,
        use_ssl=args.use_ssl,
    )
    append_forecast_history(args.forecast_history_jsonl, payload)
    updated_thread_state = email_threading.record_sent_message(
        thread_state,
        thread_kind="load_forecast_24h",
        date_key=thread_date_key,
        msg=msg,
    )
    email_threading.save_thread_state(args.thread_state_json, updated_thread_state)
    print("24h load forecast email sent.")


if __name__ == "__main__":
    main()
