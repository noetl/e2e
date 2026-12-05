# Multi-Playbook Batch Execution Example

This playbook demonstrates orchestrating multiple child playbooks in sequence, aggregating their results, and storing them in PostgreSQL using DuckDB.

## Overview

The workflow executes three different playbooks in sequence:
1. HTTP API test (httpbin.org)
2. Weather data processing with control flow
3. DuckDB GCS data transformation

Results from all three playbooks are collected and stored in a PostgreSQL table using DuckDB's postgres extension.

## Architecture

### Workflow Steps (7 total)

1. **start** - Initialize batch workflow (Python tool)
2. **run_http_test** - Execute HTTP API test playbook
3. **run_weather_processing** - Execute weather processing playbook with workbook control flow
4. **run_data_transformation** - Execute DuckDB GCS transformation playbook
5. **store_results** - Aggregate and store all results in PostgreSQL (Python tool with DuckDB)
6. **end** - Complete workflow (Python tool)

### Key Features

**Playbook Composition**: Uses `tool.kind: playbook` to orchestrate child playbooks:
```yaml
tool:
  kind: playbook
  path: fixtures/playbooks/data_transfer/http_to_postgres_simple
  payload:
    url: https://httpbin.org/get
    method: GET
```

**Result Aggregation**: Collects outputs from all child playbooks and passes them to storage step:
```yaml
args:
  http_result: '{{ run_http_test }}'
  weather_result: '{{ run_weather_processing }}'
  data_result: '{{ run_data_transformation }}'
```

**DuckDB Postgres Integration**: Uses DuckDB's postgres extension to write results directly to PostgreSQL:
- Installs postgres and json extensions
- Attaches remote Postgres database
- Creates tables and inserts results in both DuckDB and Postgres
- Verifies successful insertion

**Python Tool Structure (v2)**: All python steps use standardized v2 format:
```yaml
tool:
  kind: python
  auth: {}
  libs:
    duckdb: duckdb
    json: json
    time: time
  args:
    execution_id: '{{ job.uuid }}'
  code: |
    # Direct code execution (no def main wrapper)
    result = {"status": "success"}
```

## Prerequisites

1. **NoETL Cluster Running**:
   - Kubernetes cluster with NoETL server and workers deployed
   - PostgreSQL database accessible

2. **Child Playbooks Registered**:
   ```bash
   noetl catalog register fixtures/playbooks/data_transfer/http_to_postgres_simple/http_to_postgres_simple.yaml
   noetl catalog register fixtures/playbooks/control_flow_workbook/control_flow_workbook.yaml
   noetl catalog register fixtures/playbooks/duckdb_gcs_workload_identity/workload_identity.yaml
   ```

3. **PostgreSQL Connection**:
   - Host: `postgres.postgres.svc.cluster.local` (or configure in workload)
   - Database: `demo_noetl`
   - User/Password: `demo/demo`

4. **DuckDB Extensions**:
   - postgres extension (auto-installed in code)
   - json extension (auto-installed in code)

## Configuration

Update the `workload` section in `multi_playbook_batch.yaml`:

```yaml
workload:
  cities:
    - name: London
      lat: 51.51
      lon: -0.13
  base_url: https://api.open-meteo.com/v1
  temperature_threshold: 26
  baseFilePath: /opt/noetl/data/test
  bucket: test-bucket
  pg_host: postgres.postgres.svc.cluster.local
  pg_port: '5432'
  pg_user: demo
  pg_password: demo
  pg_db: demo_noetl
```

## Execution

### Using noetl (Recommended)

```bash
# Register the playbook
noetl catalog register fixtures/playbooks/batch_execution/multi_playbook_batch/multi_playbook_batch.yaml

# Execute the playbook
noetl execute playbook batch_execution/multi_playbook_batch --json

# Get execution status (replace <EXECUTION_ID> with returned id)
noetl execute status <EXECUTION_ID> --json

# Alternative: Direct execution using path
noetl run playbook batch_execution/multi_playbook_batch
```

### Using REST API (Alternative)

```bash
# Execute via REST API
curl -X POST http://localhost:8082/api/run/playbook \
  -H "Content-Type: application/json" \
  -d '{"path": "batch_execution/multi_playbook_batch"}'

# Poll execution status
curl -s http://localhost:8082/api/executions/<EXECUTION_ID> | jq .
```

## Validating Results

### Check Execution Status

```bash
# Get execution details
noetl execute status <EXECUTION_ID> --json

# Check for completion
curl -s http://localhost:8082/api/executions/<EXECUTION_ID> | jq '.status'
```

### Query PostgreSQL Results Table

`playbook_batch_results` is written through the `pg_auth` credential
(`pg_k8s`), not the NoETL server's own database. Don't use
`POST /api/postgres/execute` here. That endpoint only queries the server's own
database and returns 400 if the body has `database`, `credential` or
`connection_string`. Read the table back with a `kind: postgres` step that uses
the same credential. That playbook is
[`query_results.yaml`](query_results.yaml), next to this README. It runs three
single-statement steps: `start` (latest 5 rows), `by_execution` (rows for one
execution) and `count_results` (total). `by_execution` sends `execution_id` as a
bound parameter (`$1`), so the value is never spliced into the SQL.

```bash
# Register the query playbook
noetl catalog register fixtures/playbooks/batch_execution/multi_playbook_batch/query_results.yaml

# Run it for one batch execution (the --input JSON is the workload override)
echo '{"execution_id": "<BATCH_EXECUTION_ID>"}' > batch_query_input.json
noetl execute playbook batch_execution/multi_playbook_batch_query_results \
  --input batch_query_input.json --json

# Wait for it to finish
noetl execute status <QUERY_EXECUTION_ID> --json
```

`noetl execute` only starts the run, and `execute status` only reports progress.
Neither returns step output. Each step's rows are in the server's event log, on
that step's `call.done` event. The other events for the step (claimed, started,
completed) carry only lifecycle status. The event `result` column is an
envelope: the postgres tool's output (`{"columns": [...], "rows": [...],
"row_count": N}`) sits at `result -> 'context' -> 'result' -> 'context' -> 'data'`.
Read it with `noetl query`. It queries the server's own database (the `noetl`
schema), which is the valid use of `/api/postgres/execute`:

```bash
noetl query "SELECT node_name,
    result -> 'context' -> 'result' -> 'context' -> 'data' AS rowset,
    result -> 'context' -> 'result' -> 'reference' AS reference
  FROM noetl.event
  WHERE execution_id = <QUERY_EXECUTION_ID>
    AND event_type = 'call.done'
    AND node_name IN ('start', 'by_execution', 'count_results')
  ORDER BY event_id" --format json
```

A result over the worker's inline size budget is stored in the result store
instead: `rowset` is then null and `reference` holds its locator. To get the
rows directly in that case, use the SQL client queries below.

### Using SQL Client (DBeaver, psql, etc.)

The table has no timestamp column. `id` is the batch execution ID, a
time-ordered snowflake, so `ORDER BY id DESC` lists the newest runs first.

```sql
-- View all batch results
SELECT 
    id,
    execution_id,
    http_result::jsonb->>'status' as http_status,
    weather_result::jsonb->>'status' as weather_status,
    data_result::jsonb->>'status' as data_status
FROM playbook_batch_results
ORDER BY id DESC
LIMIT 10;

-- Get detailed results for specific execution
SELECT 
    execution_id,
    http_result::jsonb,
    weather_result::jsonb,
    data_result::jsonb
FROM playbook_batch_results
WHERE execution_id = 'YOUR-EXECUTION-ID';

-- Verify data integrity
SELECT 
    COUNT(*) as total_records,
    COUNT(DISTINCT execution_id) as unique_executions,
    MIN(id) as first_run_id,
    MAX(id) as last_run_id
FROM playbook_batch_results;

-- Check for errors in child playbook results
SELECT 
    execution_id,
    CASE 
        WHEN http_result::jsonb->>'status' != 'success' THEN 'HTTP Error'
        WHEN weather_result::jsonb->>'status' != 'success' THEN 'Weather Error'
        WHEN data_result::jsonb->>'status' != 'success' THEN 'Data Error'
        ELSE 'All Success'
    END as error_status
FROM playbook_batch_results
ORDER BY id DESC;
```

### Check NoETL Event Log

```bash
# Query execution events via REST API
curl -X POST http://localhost:8082/api/postgres/execute \
  -H "Content-Type: application/json" \
  -d '{
    "query": "SELECT execution_id, node_name, status, error FROM noetl.event WHERE execution_id = YOUR_EXECUTION_ID ORDER BY created_at DESC",
    "schema": "noetl"
  }' | jq .
```

Or using SQL:

```sql
-- View execution flow
SELECT 
    id,
    node_name,
    status,
    data,
    error,
    created_at
FROM noetl.event
WHERE execution_id = YOUR_EXECUTION_ID
ORDER BY created_at ASC;

-- Check for failures
SELECT 
    node_name,
    status,
    error,
    created_at
FROM noetl.event
WHERE execution_id = YOUR_EXECUTION_ID
  AND status = 'failed'
ORDER BY created_at DESC;
```

### Verify Child Playbook Executions

```bash
# List all executions related to batch workflow
curl -s http://localhost:8082/api/executions | jq '.[] | select(.playbook_path | contains("batch_execution") or contains("http_to_postgres") or contains("control_flow") or contains("duckdb_gcs"))'
```

### Expected Output Structure

The `store_results` step should return:

```json
{
  "status": "success",
  "message": "Batch results stored successfully",
  "total_records": 2,
  "execution_id": "522107710393811426"
}
```

Each result field (http_result, weather_result, data_result) contains the output from the respective child playbook execution.

## Python Tool Pattern (v2)

This playbook demonstrates NoETL v2's standardized python tool structure:

### Structure
```yaml
tool:
  kind: python
  auth: {}      # Optional: authentication references
  libs:         # Required: library imports
    duckdb: duckdb
    json: json
    time: time
  args:         # Required: input arguments from workflow context
    execution_id: '{{ job.uuid }}'
    pg_host: '{{ workload.pg_host }}'
  code: |
    # Direct code execution - no def main() wrapper
    # Access inputs via variable names from args section
    conn = duckdb.connect()
    
    # Assign result to 'result' variable (not return statement)
    result = {
        "status": "success",
        "execution_id": execution_id
    }
```

### Key Principles
- **No Function Wrappers**: Code executes directly without `def main()` functions
- **Result Assignment**: Use `result = {...}` instead of `return {...}`
- **Library Imports**: Declare all imports in `libs` section
- **Input Arguments**: All inputs passed via `args` section, accessible as variables

### Example: store_results Step

```yaml
tool:
  kind: python
  libs:
    duckdb: duckdb
    json: json
    time: time
  args:
    http_result: '{{ run_http_test }}'
    weather_result: '{{ run_weather_processing }}'
    data_result: '{{ run_data_transformation }}'
    execution_id: '{{ job.uuid }}'
  code: |
    # Direct variable access from args
    http_json = json.dumps(http_result)
    
    # Create connection and process
    conn = duckdb.connect()
    conn.execute("CREATE TABLE IF NOT EXISTS results ...")
    
    # Assign result (not return)
    result = {
        "status": "success",
        "execution_id": execution_id
    }
```

## Error Handling

The workflow includes error handling at multiple levels:

### Child Playbook Failures
If any child playbook fails, the batch workflow will:
- Capture the error in the result variable
- Continue to the next step (depending on error handling configuration)
- Store the error status in the results table

### DuckDB/Postgres Errors
The `store_results` step includes try-catch error handling:
```python
try:
    # Database operations
    result = {"status": "success"}
except Exception as e:
    result = {
        "status": "error",
        "message": f"Failed to store batch results: {str(e)}"
    }
finally:
    conn.close()
```

### Monitor Execution Errors

```sql
-- Check for batch workflow errors
SELECT 
    execution_id,
    node_name,
    status,
    error,
    created_at
FROM noetl.event
WHERE playbook_name = 'multi_playbook_batch'
  AND status = 'failed'
ORDER BY created_at DESC;
```

## Troubleshooting

### Child Playbook Not Found
Ensure all child playbooks are registered:
```bash
noetl catalog list Playbook | grep -E "(http_to_postgres|control_flow|duckdb_gcs)"
```

### Database Connection Failed
Check that the `pg_k8s` credential can reach its database. Run a single
`kind: postgres` step with `auth: pg_k8s` and `command: SELECT 1;`. That is the
results-query playbook under [Query PostgreSQL Results Table](#query-postgresql-results-table)
with the command swapped. `POST /api/postgres/execute` can't test this: it only
runs against the NoETL server's own database and returns 400 for `database`,
`credential` or `connection_string`.

```bash
# The NoETL server's own database (no connection fields allowed):
curl -X POST http://localhost:8082/api/postgres/execute \
  -H "Content-Type: application/json" \
  -d '{"query": "SELECT 1"}' | jq .
```

### DuckDB Extension Errors
DuckDB extensions are installed automatically in the code. If errors occur:
- Check DuckDB version compatibility
- Verify postgres extension availability
- Review execution logs for installation errors

### Python Tool Errors
Verify python tools follow v2 structure:
```yaml
# ❌ Bad (v1 style with def main)
code: |
  def main(arg1, arg2):
      return {"result": arg1}

# ✅ Good (v2 style)
tool:
  kind: python
  libs: {}
  args:
    arg1: '{{ step.data }}'
    arg2: '{{ workload.value }}'
  code: |
    result = {"result": arg1}
```

### Results Table Not Created
Check table creation permissions:
```sql
-- Verify table exists
SELECT table_name 
FROM information_schema.tables 
WHERE table_schema = 'public' 
  AND table_name = 'playbook_batch_results';

-- Check table schema
\d playbook_batch_results
```

## Use Cases

This batch execution pattern is useful for:

1. **Data Pipeline Orchestration**: Sequential execution of ETL jobs with dependency management
2. **Integration Testing**: Running multiple test scenarios and aggregating results
3. **Multi-Source Data Collection**: Gathering data from different sources and consolidating
4. **Workflow Composition**: Building complex workflows from reusable playbook components
5. **Result Aggregation**: Collecting and storing outputs from multiple operations

## References

- [NoETL Playbook Composition](../../../../documentation/docs/features/playbook-composition.md)
- [NoETL DSL Specification](../../../../documentation/docs/reference/dsl-spec.md)
- [DuckDB Postgres Extension](https://duckdb.org/docs/extensions/postgres.html)
- [Python Tool Pattern v2](../../../postgres_excel_gcs_test/README.md#python-tool-pattern-v2)
