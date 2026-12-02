"""One read-only observation cycle. Dry-run unless explicitly passed --send.

No scheduler or equipment transport is started here. SMTP acceptance is the
strongest delivery assertion made; it does not establish mailbox visibility.

Each mode has an isolated state file and a nonblocking adjacent flock lock;
all invocations for that mode must use the same canonical state path. SMTP,
state persistence and audit append form an at-least-once retry boundary, not
an exactly-once transaction. A crash or partial refusal may duplicate delivery.
"""

import argparse
import csv
from collections import Counter
import fcntl
import io
import hashlib
import json
import os
import re
from dataclasses import asdict, fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import smtplib
import ssl

import requests

from .decision import Advice, MonitorState, evaluate, evaluate_status_alert
from .email_renderer import APPROVED_RECIPIENTS, build_message
from .snapshot import build_observation

HKT = timezone(timedelta(hours=8))
EXPECTED_OBSERVATION_INTERVAL = timedelta(minutes=10)
MAX_CONSECUTIVE_GAP = timedelta(minutes=15)
QUERY_FIELDS = tuple(
    f'RF-CT{n}-{suffix}' for n in range(1, 5)
    for suffix in (('RWVLVS', 'SWVLVS', 'SWT', 'RWT', 'CE', 'AMS', 'F1S', 'F2S')
                   if n < 4 else ('RWVLVS', 'SWVLVS', 'SWT', 'RWT', 'CE', 'AMS', 'HSPDS', 'LSPDS'))
)
EMAIL_KINDS = frozenset({'recommend_reduce', 'recommend_increase', 'open_extra_tower',
                         'retain_last_fan', 'remind_same_action', 'recovery', 'return_unavailable'})
STATUS_EMAIL_KINDS = frozenset({
    'fan_status_fault', 'remind_fan_status_fault', 'fan_status_recovery',
})


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for flag, env in [('url', 'INFLUX_URL'), ('token', 'INFLUX_TOKEN'),
                      ('org', 'INFLUX_ORG'), ('bucket', 'INFLUX_BUCKET'),
                      ('smtp-host', 'SMTP_HOST'), ('smtp-user', 'SMTP_USER'),
                      ('smtp-password', 'SMTP_PASSWORD'), ('from-email', 'EMAIL_FROM')]:
        parser.add_argument('--' + flag, default=os.environ.get('HOTELICON_' + env))
    parser.add_argument('--smtp-port', type=int, default=os.environ.get('HOTELICON_SMTP_PORT'))
    parser.add_argument('--measurement', default='bacnet_points')
    parser.add_argument('--state-json', default='runtime/cooling_tower_monitor_state.json')
    parser.add_argument('--dry-run-state-json',
                        default=os.environ.get('HOTELICON_CT_MONITOR_DRY_RUN_STATE_JSON',
                                               'runtime/cooling_tower_monitor_dry_run_state.json'))
    parser.add_argument('--audit-jsonl', default='runtime/cooling_tower_monitor_history.jsonl')
    parser.add_argument('--send', action='store_true', default=False)
    parser.add_argument('--replay-csv', type=Path,
                        help='Replay local observations only; no network or persistent state')
    return parser


def build_flux_query(bucket, measurement):
    # The deployed Flux server does not support params bindings. Reject all
    # interpolation/escape syntax before encoding a plain ASCII string literal.
    for value in (bucket, measurement):
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_. /:\-]+', value):
            raise ValueError('Unsupported Influx identifier')
    names = ', '.join(json.dumps(field) for field in QUERY_FIELDS)
    return ('import "date"\n'
            f'from(bucket: {json.dumps(bucket)})\n'
            '|> range(start: -30m, stop: date.truncate(t: now(), unit: 10m))\n'
            f'|> filter(fn: (r) => r._measurement == {json.dumps(measurement)})\n'
            f'|> filter(fn: (r) => contains(value: r._field, set: [{names}]))\n'
            '|> aggregateWindow(every: 10m, fn: last, createEmpty: false)\n'
            '|> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")')


def _timestamp(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Timestamp requires a nonempty string')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Timestamp requires timezone')
    return parsed.astimezone(HKT)


def parse_latest_row(text):
    """Handle repeated annotated-CSV headers/tables; never print raw responses.

    Pivoted Influx tables can contain different field subsets at the same time.
    Merge only equal-time rows, rejecting conflicting nonempty field values.
    """
    header = None
    rows = {}
    for cells in csv.reader(io.StringIO(text)):
        if not cells or cells[0].startswith('#'):
            continue
        if set(filter(None, cells)) == {'error', 'reference'}:
            header = cells
            continue
        if header is not None and 'error' in header:
            # Influx can append an error table after apparently valid results.
            # Reject the whole response, never expose the server's error text.
            error_index = header.index('error')
            if len(cells) > error_index and cells[error_index].strip():
                raise ValueError('Influx query error table')
            continue
        if '_time' in cells:
            header = cells
            continue
        if header is None or len(cells) != len(header):
            continue
        row = dict(zip(header, cells))
        try:
            timestamp = _timestamp(row['_time'])
        except (ValueError, KeyError, TypeError):
            continue
        values = {key: row[key] for key in QUERY_FIELDS if row.get(key) != '' and key in row}
        if not values:
            continue
        merged = rows.setdefault(timestamp, {'_time': row['_time']})
        for key, value in values.items():
            if key in merged and merged[key] != value:
                raise ValueError('Conflicting field samples')
            merged[key] = value
    return rows[max(rows)] if rows else None


def fetch_latest_row(args, http_post=requests.post):
    if not all(getattr(args, name, None) for name in ('url', 'token', 'org', 'bucket')):
        raise ValueError('Missing Influx configuration')
    query = build_flux_query(args.bucket, args.measurement)
    response = http_post(args.url.rstrip('/') + '/api/v2/query',
                         params={'org': args.org},
                         headers={'Authorization': 'Token ' + args.token,
                                  'Accept': 'application/csv', 'Content-Type': 'application/json'},
                         json={'query': query, 'type': 'flux',
                               'dialect': {'header': True, 'delimiter': ',',
                                           'annotations': ['datatype', 'group', 'default']}}, timeout=30)
    response.raise_for_status()
    return parse_latest_row(response.text)


def _read_replay_rows(path):
    """Validate structural CSV errors without treating empty points as zero."""
    try:
        with Path(path).open(encoding='utf-8', newline='') as source:
            reader = csv.reader(source, strict=True)
            header = next(reader, None)
            if not header or '_time' not in header:
                raise ValueError('Replay requires _time')
            if len(set(header)) != len(header):
                raise ValueError('Replay headers must be unique')
            rows = []
            for cells in reader:
                if len(cells) != len(header):
                    raise ValueError('Replay row width does not match header')
                row = dict(zip(header, cells))
                rows.append((_timestamp(row['_time']), row))
    except csv.Error:
        raise ValueError('Replay CSV syntax invalid') from None
    if not rows:
        raise ValueError('Replay requires at least one observation')
    rows.sort(key=lambda entry: entry[0])
    if len({at for at, _ in rows}) != len(rows):
        raise ValueError('Replay timestamps must be unique')
    return rows


def _replay_timing(at):
    end = (at + timedelta(minutes=10)).isoformat()
    return {'timestamp_convention': 'interval_start',
            'observed_at_hkt': at.isoformat(), 'interval_start_hkt': at.isoformat(),
            'interval_end_hkt': end, 'available_at_hkt': end}


def _reset_confirmation_votes(state):
    """Break a confirmation chain without altering any execution/event lock."""
    return replace(state, low_votes=0, high_votes=0, release_votes=0)


def evaluate_sequence(state, observation, previous_observed_at_hkt=None):
    """Apply the shared operational cadence policy before/after pure evaluate.

    Expected observations are 10m apart, with a fail-safe maximum gap of 15m.
    Missing cursors cannot establish consecutiveness after a restart. Duplicate
    or older observations are strict state no-ops, and unavailable bins break all chains.
    Pending advice and its execution/reminder lock survive every vote reset.
    """
    prepared = state
    if previous_observed_at_hkt is None:
        prepared = _reset_confirmation_votes(state)
    else:
        gap = _timestamp(observation.observed_at_hkt) - _timestamp(previous_observed_at_hkt)
        if gap <= timedelta(0):
            return replace(state), Advice('duplicate_observation')
        if gap > MAX_CONSECUTIVE_GAP:
            prepared = _reset_confirmation_votes(state)
    new, advice = evaluate(prepared, observation)
    if advice.kind == 'data_unavailable':
        new = _reset_confirmation_votes(new)
    return new, advice


def replay_fixture(path):
    """Replay local rows through production normalization/decision only.

    Each invocation starts fresh. Empty point cells stay unknown; timestamps
    must be timezone-aware and unique. No delivery or persistence is called.
    """
    rows = _read_replay_rows(path)
    state = MonitorState()
    previous = None
    events = []
    for at, row in rows:
        observation = build_observation(at.isoformat(), row)
        state, advice = evaluate_sequence(state, observation, previous)
        previous = at.isoformat()
        payload = {field.name: getattr(observation, field.name)
                   for field in fields(observation) if field.name != 'towers'}
        payload['open_tower_ids'] = list(observation.open_tower_ids)
        payload['open_return_temp_c'] = observation.open_return_temp_c
        payload['towers'] = {key: asdict(tower) for key, tower in observation.towers.items()}
        events.append({**_replay_timing(at), 'observation': payload,
                       'advice': asdict(advice), 'state': asdict(state)})
    return events


REPLAY_TIME_NOTE = ('ISO8601 HKT; observed_at_hkt and threshold timestamps are '
                    'interval-start bin labels; last actual point within '
                    '[interval_start_hkt,interval_end_hkt); earliest retrospective '
                    'availability is available_at_hkt=interval_end_hkt=start+10m; no filling')


def replay_fixture_metrics(path, start_hkt, stop_hkt, point_contract=QUERY_FIELDS):
    """Recompute source-derived facts locally, including byte-level identity."""
    path = Path(path)
    rows = _read_replay_rows(path)
    start, stop = _timestamp(start_hkt), _timestamp(stop_hkt)
    expected = int((stop - start).total_seconds() / 600)
    if expected <= 0:
        raise ValueError('Replay source window invalid')
    cadence = sorted({int((b[0] - a[0]).total_seconds()) for a, b in zip(rows, rows[1:])})
    populated = sum(bool(row.get(point, '')) for _, row in rows for point in point_contract)
    expected_cells = expected * len(point_contract)
    expected_times = [start + timedelta(minutes=10 * i) for i in range(expected)]
    return {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'row_count': len(rows), 'expected_10m_rows': expected,
            'completeness': len(rows) / expected,
            'cadence_seconds': cadence, 'cadence_valid': cadence == [600],
            'window_grid_complete': [at for at, _ in rows] == expected_times,
            'nonmissing_point_cells': populated, 'expected_point_cells': expected_cells,
            'point_cell_completeness': populated / expected_cells,
            'entirely_missing_points': [point for point in point_contract
                                        if not any(row.get(point, '') for _, row in rows)]}


def summarize_replay(path, date):
    """Deterministic audit output derived only from production replay events."""
    events = replay_fixture(path)
    values = [e['observation']['estimated_cw_supply_temp_c'] for e in events
              if e['observation']['estimated_cw_supply_temp_c'] is not None]
    key_events = []
    for event in events:
        if event['advice']['kind'] in ('hold', 'hold_pending_action', 'confirm_reduce', 'confirm_increase'):
            continue
        observation = event['observation']
        key_events.append({**_replay_timing(_timestamp(event['observed_at_hkt'])),
                           'estimated_swt_c': observation['estimated_cw_supply_temp_c'],
                           'open_towers': observation['open_tower_ids'],
                           'fan_states': {key: {name: tower[name] for name in
                                                ('fan_count', 'ct4_mode', 'fan_status_complete')}
                                          for key, tower in observation['towers'].items()},
                           'advice': event['advice']})
    return {'date': date, 'min_estimated_swt_c': min(values) if values else None,
            'max_estimated_swt_c': max(values) if values else None,
            'low_threshold_at_hkt': [e['observed_at_hkt'] for e in events
                                    if e['observation']['open_return_temp_c'] is not None
                                    and e['observation']['open_return_temp_c'] < 25],
            'high_threshold_at_hkt': [e['observed_at_hkt'] for e in events
                                     if e['observation']['estimated_cw_supply_temp_c'] is not None
                                     and e['observation']['estimated_cw_supply_temp_c'] >= 29],
            'advice_counts': dict(Counter(e['advice']['kind'] for e in events)),
            'data_unavailable_count': sum(e['advice']['kind'] == 'data_unavailable' for e in events),
            'key_events': key_events}


def build_replay_artifacts(directory):
    """Return refreshed provenance/summary objects; never write or query.

    Fetch metadata remains immutable source context; hashes, completeness,
    cadence, acceptance events and all decision summaries are recomputed.
    """
    directory = Path(directory)
    sources = json.loads((directory / 'cooling_tower_monitor_replay_sources.json').read_text())
    sources['timestamp_convention'] = 'interval_start'
    sources['timestamp_details'] = REPLAY_TIME_NOTE
    summary = {'timestamp_convention': 'interval_start', 'timestamp_details': REPLAY_TIME_NOTE, 'days': []}
    for window in sources['windows']:
        path = directory / f"cooling_tower_monitor_{window['date']}_10.csv"
        window.update(replay_fixture_metrics(
            path, window['start_hkt'], window['stop_hkt'], sources['point_contract']))
        summary['days'].append(summarize_replay(path, window['date']))
        if window['date'] == '2026-11-09':
            sources['nov09_0300_0320_acceptance'] = [
                {**_replay_timing(_timestamp(e['observed_at_hkt'])),
                 'estimated_swt_c': e['observation']['estimated_cw_supply_temp_c'],
                 'advice': e['advice']['kind']}
                for e in replay_fixture(path)
                if '2026-11-09T03:00' <= e['observed_at_hkt'] <= '2026-11-09T03:20:00+08:00']
    return sources, summary


def verify_replay_artifacts(directory):
    """Fail when checked-in audit artifacts differ from local recomputation."""
    directory = Path(directory)
    sources, summary = build_replay_artifacts(directory)
    for name, expected in [('sources', sources), ('summary', summary)]:
        actual = json.loads((directory / f'cooling_tower_monitor_replay_{name}.json').read_text())
        if actual != expected:
            raise ValueError('Replay artifacts stale')
    return True


def _read_state_payload(path):
    path = Path(path)
    if not path.exists():
        return {}
    with path.open(encoding='utf-8') as source:
        payload = json.load(source)
    if not isinstance(payload, dict):
        raise ValueError('Invalid monitor state object')
    return payload


def _validated_state(payload):
    names = {field.name for field in fields(MonitorState)}
    state = MonitorState(**{name: value for name, value in payload.items() if name in names})
    for name in ('low_votes', 'high_votes', 'release_votes'):
        if type(getattr(state, name)) is not int or not 0 <= getattr(state, name) <= 2:
            raise ValueError('Invalid monitor vote')
    if any(type(getattr(state, name)) is not bool for name in (
            'reminder_sent', 'status_fault_reminder_sent', 'return_unavailable_notified')):
        raise ValueError('Invalid reminder status')
    non_string_names = {
        'low_votes', 'high_votes', 'release_votes',
        'reminder_sent', 'status_fault_reminder_sent', 'return_unavailable_notified',
    }
    for name in names - non_string_names:
        value = getattr(state, name)
        if value is not None and not isinstance(value, str):
            raise ValueError('Invalid monitor state type')
    if state.active_direction not in (None, 'low', 'high'):
        raise ValueError('Invalid event direction')
    if state.pending_action_signature:
        expected = f'{state.active_direction}:{state.pending_kind}:{state.pending_target_tower}:{state.pending_target_state}'
        expected_direction = 'low' if state.pending_kind == 'recommend_reduce' else 'high'
        expected_target = (
            ('low' if state.pending_kind in ('recommend_reduce', 'open_extra_tower') else 'high')
            if state.pending_target_tower == 'CT4' else
            ('one_fan' if state.pending_kind in ('recommend_reduce', 'open_extra_tower') else 'two_fans'))
        if (state.pending_action_signature != expected
                or state.active_direction != expected_direction
                or state.pending_target_state != expected_target
                or state.pending_kind not in ('recommend_reduce', 'recommend_increase', 'open_extra_tower')
                or state.pending_target_tower not in ('CT1', 'CT2', 'CT3', 'CT4')
                or state.pending_target_state not in ('one_fan', 'two_fans', 'low', 'high')
                or state.pending_since_hkt is None):
            raise ValueError('Invalid pending advice')
        _timestamp(state.pending_since_hkt)
    elif any(getattr(state, key) is not None for key in (
            'pending_since_hkt', 'pending_target_tower', 'pending_target_state', 'pending_kind')):
        raise ValueError('Incomplete pending advice')
    if state.status_fault_signature:
        if state.status_fault_since_hkt is None:
            raise ValueError('Incomplete status fault state')
        _timestamp(state.status_fault_since_hkt)
        try:
            issues = json.loads(state.status_fault_signature)
        except (TypeError, ValueError, json.JSONDecodeError):
            raise ValueError('Invalid status fault signature') from None
        if not isinstance(issues, list) or not issues:
            raise ValueError('Invalid status fault signature')
    elif state.status_fault_since_hkt is not None or state.status_fault_reminder_sent:
        raise ValueError('Incomplete status fault state')
    if payload.get('_last_observed_at_hkt') is not None:
        _timestamp(payload['_last_observed_at_hkt'])
    return state


def load_state(path):
    return _validated_state(_read_state_payload(path))


def save_state(path, state, last_observed_at_hkt=None):
    payload = asdict(state)
    payload['return_temperature_basis'] = 'open_tower_rwt'
    if last_observed_at_hkt is not None:
        payload['_last_observed_at_hkt'] = last_observed_at_hkt
    _validated_state(payload)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w', encoding='utf-8') as target:
        json.dump(payload, target, ensure_ascii=False, allow_nan=False)
        target.write('\n')
        target.flush()
        os.fsync(target.fileno())
    os.replace(temporary, path)


def append_audit(path, record):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as target:
        target.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')
        target.flush()


def email_signature(advice):
    """Reminder has its own envelope identity, keeping its underlying action."""
    return ('reminder:' if advice.kind == 'remind_same_action' else '') + (advice.action_signature or advice.kind)


def status_email_signature(alert):
    return f'{alert.kind}:{alert.signature or "none"}'


def _base_record(args, status='internal_error'):
    return {'cycle_at_hkt': datetime.now(HKT).isoformat(),
              'mode': 'send' if args.send else 'dry_run', 'command_published': False,
              'email_signature': None, 'delivery_status': status,
              'delivery_semantics': 'at_least_once', 'exactly_once_guaranteed': False}


def run_cycle(args, http_post=requests.post, smtp_factory=smtplib.SMTP_SSL):
    """Run under a nonblocking OS lock adjacent to the mode's state file."""
    live_path = Path(args.state_json).resolve()
    dry_path = Path(args.dry_run_state_json).resolve()
    aliased = live_path == dry_path
    if live_path.exists() and dry_path.exists():
        aliased = aliased or os.path.samefile(live_path, dry_path)
    if aliased:
        record = _base_record(args, 'config_error')
        append_audit(args.audit_jsonl, record)
        return record
    state_path = live_path if args.send else dry_path
    state_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = state_path.with_suffix(state_path.suffix + '.lock')
    # Keep the lock file after closing: unlinking it could let another caller
    # lock a different inode while a previous caller still holds this one.
    with lock_path.open('a', encoding='utf-8') as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            record = _base_record(args, 'cycle_locked')
            append_audit(args.audit_jsonl, record)
            return record
        try:
            return _run_cycle_locked(args, state_path, http_post, smtp_factory)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _run_cycle_locked(args, state_path, http_post, smtp_factory):
    record = _base_record(args)

    def finish(status):
        record['delivery_status'] = status
        append_audit(args.audit_jsonl, record)
        return record

    try:
        payload = _read_state_payload(state_path)
        old = _validated_state(payload)
        if payload.get('return_temperature_basis') != 'open_tower_rwt':
            old.low_votes = 0
            if old.active_direction == 'low':
                old = replace(old, active_direction=None, release_votes=0,
                              pending_action_signature=None, pending_since_hkt=None,
                              pending_target_tower=None, pending_target_state=None,
                              pending_kind=None, reminder_sent=False, last_sent_signature=None)
    except Exception:
        return finish('state_error')
    if not all(getattr(args, name, None) for name in ('url', 'token', 'org', 'bucket')):
        return finish('config_error')
    if args.send and (not all(getattr(args, name, None) for name in (
            'smtp_host', 'smtp_port', 'smtp_user', 'smtp_password', 'from_email'))
            or type(args.smtp_port) is not int or not 1 <= args.smtp_port <= 65535):
        return finish('config_error')
    try:
        row = fetch_latest_row(args, http_post)
    except Exception:
        # Deliberately omit arbitrary exception text: HTTP/SMTP exceptions can
        # contain credential values, server responses or request headers.
        return finish('query_error')
    if row is None:
        return finish('data_unavailable')
    try:
        observed = _timestamp(row['_time']).isoformat()
        observation = build_observation(observed, row)
        record['observation'] = {
            'observed_at_hkt': observed,
            'estimated_cw_supply_temp_c': observation.estimated_cw_supply_temp_c,
            'open_return_temp_c': observation.open_return_temp_c,
            'other_return_temperatures': observation.other_return_temperatures,
            'open_tower_ids': list(observation.open_tower_ids),
            'actionable': observation.actionable,
            'open_fan_status_issues': [
                {'tower_id': tower, 'points': list(points)}
                for tower, points in observation.open_fan_status_issues
            ],
            'towers': {key: asdict(value) for key, value in observation.towers.items()},
        }
        previous = payload.get('_last_observed_at_hkt')
        new, advice = evaluate_sequence(old, observation, previous)
        if advice.kind == 'duplicate_observation':
            return finish('duplicate_observation')
        record['decision'] = asdict(advice)
        new, status_alert = evaluate_status_alert(
            new, observation.open_fan_status_issues, observed
        )
        record['status_alert'] = asdict(status_alert)
    except Exception:
        return finish('data_error')

    status = 'not_email_worthy'
    action_due = advice.kind in EMAIL_KINDS
    status_due = status_alert.kind in STATUS_EMAIL_KINDS
    action_signature = email_signature(advice) if action_due else None
    fault_signature = status_email_signature(status_alert) if status_due else None
    return_notice = advice.kind == 'return_unavailable'
    send_action = action_due and (return_notice or action_signature != old.last_sent_signature)
    send_status = status_due and fault_signature != old.last_status_email_signature
    signatures = [value for value, due in (
        (action_signature, send_action), (fault_signature, send_status)
    ) if due]
    if signatures:
        record['email_signature'] = '|'.join(signatures)
        state_text = '；'.join(
            f'{tower.tower_id}: {tower.ct4_mode if tower.tower_id == "CT4" else str(tower.fan_count) + "台风扇"}'
            for tower in observation.towers.values() if tower.water_path_open)
        try:
            message = build_message(
                advice if send_action else None,
                observed,
                observation.estimated_cw_supply_temp_c,
                observation.open_tower_ids,
                state_text,
                args.from_email,
                status_alert=status_alert if send_status else None,
                open_return_temp_c=observation.open_return_temp_c,
                other_return_temperatures=observation.other_return_temperatures,
            )
            if args.send:
                with smtp_factory(args.smtp_host, args.smtp_port, timeout=30,
                                  context=ssl.create_default_context()) as smtp:
                    smtp.login(args.smtp_user, args.smtp_password)
                    refused = smtp.send_message(message, to_addrs=list(APPROVED_RECIPIENTS))
                    if refused:
                        record['refused_recipients'] = [
                            address for address in APPROVED_RECIPIENTS if address in refused]
                        record['refused_recipient_count'] = len(record['refused_recipients'])
                        record['duplicate_delivery_possible'] = True
                        record['retry_may_duplicate_previously_accepted_recipients'] = True
                        return finish('smtp_partial_refusal')
                status = 'smtp_accepted'
            else:
                print('Subject: ' + str(message['Subject']))
                print(message.get_content())
                status = 'dry_run'
        except Exception:
            # Keep the entire pre-cycle state and observation cursor so every
            # due component remains retryable after render or SMTP failure.
            return finish('smtp_error' if args.send else 'render_error')
        if send_action and not return_notice:
            new.last_sent_signature = action_signature
        if send_status:
            new.last_status_email_signature = fault_signature
    elif action_due or status_due:
        status = 'duplicate_suppressed'
    # Decision functions select candidates; delivery markers advance only after
    # a successful render/dry-run or accepted SMTP transaction.
    if not send_action or return_notice:
        new.last_sent_signature = old.last_sent_signature
    if not send_status:
        new.last_status_email_signature = old.last_status_email_signature
    try:
        save_state(state_path, new, observed)
    except Exception:
        record['email_delivery_status'] = status
        return finish('state_save_error')
    return finish(status)


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.replay_csv is not None:
        if args.send:
            print('Cooling-tower monitor: replay_conflicts_with_send')
            return 2
        try:
            events = replay_fixture(args.replay_csv)
        except (OSError, ValueError, TypeError, KeyError):
            print('Cooling-tower monitor: invalid_replay_fixture')
            return 1
        for event in events:
            observation = event['observation']
            print(json.dumps({**_replay_timing(_timestamp(event['observed_at_hkt'])),
                              'estimated_swt_c': observation['estimated_cw_supply_temp_c'],
                              'open_towers': observation['open_tower_ids'],
                              'fan_states': {key: {'fan_count': value['fan_count'],
                                                   'ct4_mode': value['ct4_mode']}
                                             for key, value in observation['towers'].items()},
                              'advice': event['advice']['kind'],
                              'target_tower': event['advice']['target_tower'],
                              'target_state': event['advice']['target_state']}, allow_nan=False))
        return 0
    try:
        result = run_cycle(args)
    except OSError:
        # Audit path failure is also deliberately free of supplied values.
        print('Cooling-tower monitor: persistence_error')
        return 1
    print('Cooling-tower monitor: ' + result['delivery_status'])
    nonfatal = {'smtp_accepted', 'dry_run', 'data_unavailable', 'not_email_worthy',
                'duplicate_suppressed', 'duplicate_observation'}
    return 0 if result['delivery_status'] in nonfatal else 1


if __name__ == '__main__':
    raise SystemExit(main())
