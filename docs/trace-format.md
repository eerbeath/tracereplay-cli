# Trace format

Captured traces are newline-delimited JSON, one request per line.

## Required fields

| field | type | notes |
| --- | --- | --- |
| `method` | string | upper-cased on load |
| `url` | string | absolute URL including scheme |

## Optional fields

| field | type | default | notes |
| --- | --- | --- | --- |
| `id` | string | `line-N` | used in reports and sqlite rows |
| `headers` | object | `{}` | keys and values coerced to strings |
| `body` | string | null | sent verbatim as the request body |
| `status` | integer | null | recorded response code; null counts as failed |
| `error` | string | null | transport text; presence marks the trace failed |

## Loading rules

- Blank lines are skipped.
- Lines whose first non-space character is `#` are skipped.
- Invalid JSON aborts the run with exit code 2 and the line number.
- A record without `method` or `url` aborts the run as well.

## Storage

Each run gets one row in `runs` and one row per attempt in `attempts`, keyed by
`run_id`, so a replay can be diffed against the original capture.
