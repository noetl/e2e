# Retry Test Playbooks

This directory contains test playbooks demonstrating retry functionality for different task types.

## Overview

The playbooks in this directory retry through **policy rules** on the tool (`tool.spec.policy.rules` with `then: { do: retry, attempts, delay }`). The server evaluates these rules after each attempt.

The old Python engine (`noetl/tools/tool/execution.py`) is gone. Its `retry: true`, `retry: <int>`, `jitter`, `retry_when` and `stop_when` forms are **not supported**.

## Tool-level `retry:` block

A tool can also carry a `retry:` mapping, which the worker's tools registry applies (noetl/tools#127). Registration validates it (noetl/server#611). Only the mapping form is accepted:

```yaml
retry:
  max_attempts: 3              # total runs (or max_retries: re-runs after the first; not both)
  backoff_seconds: 1           # or initial_delay_ms / initial_delay; backoff: fixed|linear|exponential
  max_delay_ms: 10000          # or max_delay (seconds)
  backoff_multiplier: 2
  retry_on_status: [429, 502, 503, 504]   # HTTP results
  retry_on: [timeout, http]               # error categories
```

The following are all rejected at registration:
- unknown keys;
- `retry: true` or an integer;
- `jitter`;
- `retry_when` / `stop_when` (use policy rules instead);
- `retry:` on `kind: playbook` or `agent`, because a retry would start a second child execution.

## Retry Conditions

Retry conditions are Jinja2 expressions with access to:
- `result`: Complete task result
- `status_code`: HTTP status code (for HTTP tasks)
- `error`: Error message if task failed
- `success`: Boolean success flag
- `data`: Task result data
- `attempt`: Current attempt number

## Test Playbooks

### 1. HTTP Retry on Status Code
**File**: `http_retry_status_code.yaml`
- Tests retry based on HTTP status codes
- Retries on 5xx server errors
- Demonstrates exponential backoff

### 2. HTTP Retry with Stop Condition
**File**: `http_retry_with_stop.yaml`
- Tests stop condition that overrides retry
- Stops when receiving 200 status
- Shows retry_when and stop_when interaction

### 3. Python Exception Retry
**File**: `python_retry_exception.yaml`
- Tests retry on Python exceptions
- Simulates random failures
- Demonstrates error-based retry condition

### 4. Postgres Connection Retry
**File**: `postgres_retry_connection.yaml`
- Tests database connection retry
- Retries on connection or query errors
- Uses credential-based authentication

### 5. DuckDB Query Retry
**File**: `duckdb_retry_query.yaml`
- Tests DuckDB query retry
- Retries on query errors
- Simple error detection pattern

### 6. Simple Config Examples
**File**: `retry_simple_config.yaml`
- Demonstrates policy-rule retries with different attempt counts
- Single playbook with multiple retry patterns

## Running Tests

Register all retry test playbooks:
```bash
noetl run automation/test/register-retry-tests.yaml
```

Execute specific retry test:
```bash
noetl run fixtures/playbooks/retry_test/http_retry_status_code.yaml
```

## Implementation Details

- Retry logic is in `noetl/tools/tool/retry.py`
- Execution wrapper is in `noetl/tools/tool/execution.py`
- Individual action plugins (http, python, postgres, etc.) are unaware of retry
- Retry evaluation uses Jinja2 template engine for flexible conditions
- Exponential backoff with optional jitter prevents thundering herd

## Best Practices

1. **Set Reasonable Max Attempts**: Start with 3-5 attempts to avoid long delays
2. **Use Specific Conditions**: Target specific errors/status codes instead of retrying everything
3. **Configure Delays Properly**: Balance between quick retry and server load
4. **Add Jitter**: For distributed systems, enable jitter to prevent synchronized retries
5. **Use Stop Conditions**: Define success criteria to stop retrying early
6. **Monitor Attempt Counts**: Check logs to tune retry parameters

## Example Patterns

### Retry on Specific HTTP Status Codes
```yaml
retry_when: "{{ status_code in [500, 502, 503, 504] }}"
```

### Retry on Database Deadlock
```yaml
retry_when: "{{ 'deadlock' in (error|lower) }}"
```

### Retry with Timeout
```yaml
retry_when: "{{ 'timeout' in (error|lower) or status_code == 408 }}"
```

### Stop on Success
```yaml
retry_when: "{{ success == False }}"
stop_when: "{{ success == True }}"
```

### Limit Attempts on Specific Errors
```yaml
retry_when: "{{ attempt <= 2 and 'rate limit' in (error|lower) }}"
```
