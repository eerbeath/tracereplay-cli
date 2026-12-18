'''Trace parsing, capped retry replay, and sqlite run storage.'''

from __future__ import annotations

import csv
import json
import sqlite3
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

RETRY_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
DEFAULT_MAX_RETRIES = 2
DEFAULT_TIMEOUT = 5.0
SUMMARY_FIELDS = ('trace_id', 'outcome', 'attempts', 'last_status')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    trace_count INTEGER NOT NULL,
    max_retries INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    trace_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    status INTEGER,
    error TEXT,
    duration_ms INTEGER NOT NULL
);
'''


class TraceError(ValueError):
    '''Raised when a JSONL record cannot be read as an HTTP trace.'''


@dataclass
class Trace:
    trace_id: str
    method: str
    url: str
    headers: dict = field(default_factory=dict)
    body: str | None = None
    status: int | None = None
    error: str | None = None

    @property
    def failed(self) -> bool:
        if self.error:
            return True
        return self.status is None or self.status >= 400


@dataclass
class Attempt:
    number: int
    status: int | None
    error: str | None
    duration_ms: int

    @property
    def ok(self) -> bool:
        return self.error is None and self.status is not None and self.status < 400

    @property
    def retryable(self) -> bool:
        if self.error is not None:
            return True
        return self.status in RETRY_STATUS


@dataclass
class Result:
    trace_id: str
    outcome: str = 'skipped'
    attempts: list = field(default_factory=list)

    @property
    def last_status(self) -> str:
        for attempt in reversed(self.attempts):
            if attempt.status is not None:
                return str(attempt.status)
        return ''


def parse_trace(record, index):
    if not isinstance(record, dict):
        raise TraceError(f'record {index} is not a JSON object')
    method = record.get('method')
    url = record.get('url')
    if not method or not url:
        raise TraceError(f'record {index} needs method and url')
    headers = record.get('headers') or {}
    if not isinstance(headers, dict):
        raise TraceError(f'record {index} headers must be an object')
    status = record.get('status')
    if status is not None and not isinstance(status, int):
        raise TraceError(f'record {index} status must be an integer')
    return Trace(
        trace_id=str(record.get('id') or f'line-{index}'),
        method=str(method).upper(),
        url=str(url),
        headers={str(key): str(value) for key, value in headers.items()},
        body=record.get('body'),
        status=status,
        error=record.get('error'),
    )


def read_traces(path):
    traces = []
    with Path(path).open('r', encoding='utf-8') as handle:
        for index, line in enumerate(handle, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith('#'):
                continue
            try:
                record = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise TraceError(f'line {index}: {exc.msg}') from exc
            traces.append(parse_trace(record, index))
    return traces


def backoff_delay(retry, base=0.25, cap=8.0):
    return min(cap, base * (2 ** (retry - 1)))


def replay(trace, send, max_retries=DEFAULT_MAX_RETRIES, sleep=time.sleep, base_delay=0.25):
    result = Result(trace_id=trace.trace_id)
    if not trace.failed:
        return result
    for retry in range(max_retries + 1):
        started = time.monotonic()
        try:
            status = send(trace)
            error = None
        except (urllib.error.URLError, OSError) as exc:
            status = None
            error = str(exc)
        duration_ms = int((time.monotonic() - started) * 1000)
        attempt = Attempt(number=retry + 1, status=status, error=error, duration_ms=duration_ms)
        result.attempts.append(attempt)
        if attempt.ok:
            result.outcome = 'replayed'
            return result
        if not attempt.retryable:
            result.outcome = 'abandoned'
            return result
        if retry < max_retries:
            sleep(backoff_delay(retry + 1, base=base_delay))
    result.outcome = 'exhausted'
    return result


def urllib_sender(timeout=DEFAULT_TIMEOUT):
    def send(trace):
        data = trace.body.encode('utf-8') if trace.body else None
        request = urllib.request.Request(
            trace.url, data=data, method=trace.method, headers=trace.headers
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code

    return send


class Store:
    def __init__(self, path):
        self.connection = sqlite3.connect(str(path))
        self.connection.executescript(SCHEMA)

    def start_run(self, trace_count, max_retries):
        started_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
        cursor = self.connection.execute(
            'INSERT INTO runs (started_at, trace_count, max_retries) VALUES (?, ?, ?)',
            (started_at, trace_count, max_retries),
        )
        self.connection.commit()
        return cursor.lastrowid

    def record(self, run_id, result):
        rows = [
            (run_id, result.trace_id, attempt.number, attempt.status, attempt.error, attempt.duration_ms)
            for attempt in result.attempts
        ]
        self.connection.executemany(
            'INSERT INTO attempts (run_id, trace_id, attempt, status, error, duration_ms) VALUES (?, ?, ?, ?, ?, ?)',
            rows,
        )
        self.connection.commit()

    def close(self):
        self.connection.close()


def write_summary_csv(path, results):
    with Path(path).open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=SUMMARY_FIELDS)
        writer.writeheader()
        for result in results:
            writer.writerow(
                {
                    'trace_id': result.trace_id,
                    'outcome': result.outcome,
                    'attempts': len(result.attempts),
                    'last_status': result.last_status,
                }
            )
