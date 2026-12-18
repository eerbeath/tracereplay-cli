'''Command line entry point for the HTTP trace replayer.'''

from __future__ import annotations

import argparse
import time
from pathlib import Path

from replay_engine import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT,
    Store,
    TraceError,
    read_traces,
    replay,
    urllib_sender,
    write_summary_csv,
)


def build_parser():
    parser = argparse.ArgumentParser(
        prog='tracereplay',
        description='Replay failed HTTP traces from a JSONL capture with capped retries.',
    )
    parser.add_argument('log', type=Path, help='JSONL file holding captured traces')
    parser.add_argument(
        '--max-retries',
        type=int,
        default=DEFAULT_MAX_RETRIES,
        help='retries after the first attempt (default: 2)',
    )
    parser.add_argument(
        '--db',
        type=Path,
        default=Path('tracereplay.sqlite3'),
        help='sqlite file for run history (default: tracereplay.sqlite3)',
    )
    parser.add_argument('--summary-csv', type=Path, help='write per-trace results to this CSV')
    parser.add_argument(
        '--timeout',
        type=float,
        default=DEFAULT_TIMEOUT,
        help='socket timeout in seconds (default: 5)',
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='list failed traces without sending anything',
    )
    return parser


def main(argv=None, send=None, sleep=time.sleep):
    args = build_parser().parse_args(argv)
    if args.max_retries < 0:
        print('tracereplay: --max-retries must be zero or greater')
        return 2
    try:
        traces = read_traces(args.log)
    except (OSError, TraceError) as exc:
        print(f'tracereplay: {exc}')
        return 2
    pending = [trace for trace in traces if trace.failed]
    if args.dry_run:
        for trace in pending:
            print(f'{trace.trace_id}\t{trace.method}\t{trace.url}')
        return 0
    sender = send or urllib_sender(args.timeout)
    results = []
    store = Store(args.db)
    run_id = store.start_run(len(traces), args.max_retries)
    try:
        for trace in pending:
            result = replay(trace, sender, max_retries=args.max_retries, sleep=sleep)
            results.append(result)
            store.record(run_id, result)
            print(f'{result.trace_id}\t{result.outcome}\t{len(result.attempts)}')
    finally:
        store.close()
    if args.summary_csv:
        write_summary_csv(args.summary_csv, results)
    if not results:
        return 0
    return 0 if all(result.outcome == 'replayed' for result in results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
