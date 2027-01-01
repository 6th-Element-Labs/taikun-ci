"""Subscription-only advisory admission. One private counter object per subscription."""
from datetime import datetime, timedelta, timezone
import json
import math
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlencode


class Held(Exception):
    pass


def cloud_store(api, bucket, name, token):
    """Compare and swap using the generation of the exact object read."""
    def update(change):
        root = f'https://storage.googleapis.com/storage/v1/b/{bucket}/o/{quote(name, safe="")}'
        for _ in range(16):
            try:
                try:
                    version = api(root + '?fields=generation', token)['generation']
                except HTTPError as exc:
                    if exc.code != 404:
                        raise
                    version = 0
                state = api(root + '?alt=media&ifGenerationMatch=' + str(version), token) if version else {}
                result = change(state)
                query = urlencode(dict(uploadType='media', name=name, ifGenerationMatch=version))
                api(f'https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o?{query}', token, state)
                return result
            except HTTPError as exc:
                if exc.code != 412:
                    raise
        raise Held('Busy ledger')
    return update


def windows(read, clock):
    start = clock()
    data = read('account/rateLimits/read')
    now = clock()
    if now - start > 10 or now < start:
        raise Held('Stale window reading')
    buckets = data.get('rateLimitsByLimitId') or {'codex': data.get('rateLimits')}
    if 'codex' not in buckets:
        raise Held('Missing Codex quota')
    readings = {}
    for key, bucket in buckets.items():
        if not bucket or not bucket.get('primary') or bucket.get('rateLimitReachedType'):
            raise Held('Unavailable window')
        for period in ('primary', 'secondary'):
            window = bucket.get(period)
            if window is None:
                continue
            used, reset = window.get('usedPercent'), window.get('resetsAt')
            if (type(used) not in (float, int) or not 0 <= used <= 100
                    or type(reset) is not int or reset <= now):
                raise Held('Invalid quota')
            readings[f'{key}/{period}'] = dict(used=used, reset=reset)
    return now, readings


def run(policy, update, read, request_id, bound, window_bounds, invoke, notify, clock=time.time):
    """Trusted transport supplies hard upper bounds and makes one attempt, without retries."""
    if policy.get('enabled') is not True:
        raise Held('Disabled')
    observed, snapshot = windows(read, clock)
    if type(bound) is not int or bound <= 0:
        raise Held('Unknown token bound')
    reserve = policy.get('reserve_percent', 50)
    if not 0 <= reserve <= 100:
        raise Held('Invalid reserve')
    if not window_bounds or set(window_bounds) != set(snapshot):
        raise Held('No verified per-window upper bound')
    for amount in window_bounds.values():
        if type(amount) not in (int, float) or not 0 < amount <= 100:
            raise Held('Invalid window bound')

    def admit(state):
        now = clock()
        if now - observed > 10 or observed < state.get('last_settlement', 0):
            raise Held('Refresh quota')
        calls = state.setdefault('calls', {})
        if request_id in calls:
            raise Held('Duplicate request')
        if any(c.get('unknown') for c in calls.values()):
            raise Held('Reconcile missing usage')
        utc = datetime.fromtimestamp(now, timezone.utc)
        day = utc.replace(hour=0, minute=0, second=0, microsecond=0)
        month = day.replace(day=1)
        limits = [('day', day, day + timedelta(days=1), policy.get('daily', 500000)),
                  ('month', month, (month + timedelta(days=32)).replace(day=1), policy.get('monthly', 10000000))]
        shortages = {}
        for label, start, end, limit in limits:
            used = sum(c['tokens'] for c in calls.values()
                       if c['start'] >= start.timestamp() or 'end' not in c or c['end'] >= start.timestamp())
            approval = policy.get('approved', {}).get(label, {})
            if (approval.get('owner_approved') is True and approval.get('period') == start.isoformat()
                    and now < approval.get('expires', 0) <= end.timestamp()):
                limit = max(limit, approval['total'])
            if used + bound > limit:
                shortages[label] = dict(used=used, remaining=max(0,limit-used), proposed_total=used+bound,
                                        expires=end.isoformat(), reset=end.isoformat())
        # A completed call can take time to show up in the provider's meter.
        # Keep its upper bound until the window actually resets.
        floors = state.setdefault('floors', {})
        next_floors = {}
        for key, w in snapshot.items():
            if w['reset'] <= now:
                raise Held('Refresh quota')
            prior = floors.get(key)
            if prior and prior['reset'] > now:
                if prior['reset'] != w['reset']:
                    raise Held('Inconsistent window reset')
                floor = max(prior['used'], w['used'])
            else:
                floor = w['used'] + sum(c['windows'].get(key, 100)
                                        for c in calls.values() if 'end' not in c)
            next_floors[key] = dict(used=floor + window_bounds[key], reset=w['reset'])
            pending = floor - w['used']
            remaining = 100 - reserve - floor
            if window_bounds[key] > remaining:
                reset = datetime.fromtimestamp(w['reset'], timezone.utc).isoformat()
                shortages[key] = dict(used=w['used'], pending=pending, remaining=max(0,remaining),
                                      proposed_increase=window_bounds[key]-remaining, expires=reset, reset=reset)
        if shortages:
            notice = json.dumps({k:v['reset'] for k,v in shortages.items()},sort_keys=True)
            alerts = state.setdefault('alerts', {})
            fresh = notice not in alerts
            alerts[notice] = shortages
            return shortages, fresh
        floors.update(next_floors)
        calls[request_id] = dict(start=now, tokens=bound, windows=window_bounds)
        return None, False

    shortage, fresh = update(admit)
    if shortage:
        if fresh:
            notify(shortage)
        raise Held('Owner approval required')
    try:
        result = invoke()
        usage = result['usage']
        counts = [usage[k] for k in ('prompt_tokens', 'completion_tokens')]
        if any(type(n) is not int or n < 0 for n in counts) or not sum(counts):
            raise Held('Missing usage')
    except BaseException:
        update(lambda state: state['calls'][request_id].update(unknown=True))
        raise
    settle(update, request_id, sum(counts), clock)
    return result


def settle(update, request_id, tokens, clock=time.time):
    def finish(state):
        call = state['calls'][request_id]
        if type(tokens) is not int or tokens < 0:
            raise Held('Invalid usage')
        if 'end' in call:
            if tokens != call['tokens']:
                raise Held('Conflicting receipt')
            return
        call.pop('unknown', None)
        state['last_settlement'] = clock()
        call.update(tokens=tokens, end=state['last_settlement'])
    update(finish)


def unmetered(update, request_id, invoke):
    """Account for a single subscription attempt without applying local token limits."""
    def claim(state):
        calls = state.setdefault('calls', {})
        if request_id in calls:
            raise Held('Duplicate request')
        calls[request_id] = dict(start=time.time(), tokens=0, windows={}, unknown=True)

    update(claim)
    result = invoke()
    usage = result['usage']
    counts = [usage[k] for k in ('prompt_tokens', 'completion_tokens')]
    if any(type(n) is not int or n < 0 for n in counts) or not sum(counts):
        raise Held('Missing usage')
    settle(update, request_id, sum(counts))
    return result
