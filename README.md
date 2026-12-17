# tracereplay-cli

Replay failed HTTP traces from a JSONL capture with a fixed retry budget.

```sh
git clone https://github.com/eerbeath/tracereplay-cli
cd tracereplay-cli
python src/tracereplay.py failures.jsonl --max-retries 2
```

```
trace-8f21	replayed	2
trace-1c04	exhausted	3
trace-77aa	abandoned	1
```

## Trace format

One JSON object per line; only `method` and `url` are required.

```json
{"id": "trace-8f21", "method": "POST", "url": "https://api.internal/orders", "headers": {"content-type": "application/json"}, "body": "id=7", "status": 503}
```

Blank lines and lines starting with `#` are skipped. `docs/trace-format.md` has the full field list.

## How it works

- Healthy records (`status` under 400, no `error`) are skipped and never sent.
- Retryable results are transport errors plus 408, 425, 429, 500, 502, 503 and 504.
- Backoff starts at 250 ms, doubles per retry, and caps at 8 s.
- Anything else stops the trace right away and is marked `abandoned`.
- Each attempt is written to sqlite so a run can be audited afterwards.

## Options

| flag | default | meaning |
| --- | --- | --- |
| `--max-retries` | `2` | retries after the first attempt |
| `--db` | `tracereplay.sqlite3` | sqlite file for run history |
| `--summary-csv` | unset | write per-trace results to CSV |
| `--timeout` | `5` | socket timeout in seconds |
| `--dry-run` | off | list failed traces without sending |

## Outcomes and exit codes

`replayed` means a later attempt succeeded, `exhausted` means the retry budget ran out,
`abandoned` means the failure was not retryable, `skipped` means the trace was healthy.

Exit code `0` means every replayed trace succeeded, `1` means at least one trace was
exhausted or abandoned, `2` means bad arguments or an unreadable log.

## Project layout

- `src/tracereplay.py` - argument parsing and the run loop
- `src/replay_engine.py` - trace parsing, retry policy, sqlite storage
- `tests/test_tracereplay.py` - offline coverage for parsing, retries and the CLI
- `docs/trace-format.md` - field reference for capture files

## Development and tests

```sh
python -m unittest discover -s tests -v
```

The engine takes an injected sender, so tests never touch the network.

## Limits

Requests are replayed one at a time; there is no concurrency, rate limiting or
response body capture. Only status codes and transport errors are recorded.
