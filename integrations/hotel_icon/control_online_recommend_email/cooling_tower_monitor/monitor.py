"""Read and evaluate Hotel ICON tower observations without email delivery."""
import csv
import io
import json
import re
from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
import requests
from .decision import Advice, MonitorState, evaluate

HKT = timezone(timedelta(hours=8))

MAX_CONSECUTIVE_GAP = timedelta(minutes=15)

QUERY_FIELDS = tuple(
    f'RF-CT{n}-{suffix}' for n in range(1, 5)
    for suffix in (('RWVLVS', 'SWVLVS', 'SWT', 'RWT', 'CE', 'AMS', 'F1S', 'F2S')
                   if n < 4 else ('RWVLVS', 'SWVLVS', 'SWT', 'RWT', 'CE', 'AMS', 'HSPDS', 'LSPDS'))
)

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
