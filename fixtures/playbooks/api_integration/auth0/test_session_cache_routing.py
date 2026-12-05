#!/usr/bin/env python3
"""Offline regression tests for the auth0 success paths after the NATS KV
session-cache steps were removed (the gateway caches sessions in EHDB KV).

Covers auth0_login, auth0_login_optimized and auth0_validate_session:

  * structural: no `kind: nats` step, no `cache_session` step, no NATS
    workload keys, and every `next.arcs[].step` resolves to a real step;
  * routing: the shipped `when:` expressions are rendered with Jinja2
    against a simulated successful run (request_id set) and must route
    session-creation/validation -> prepare_session_cache (where present)
    -> send_success_callback -> end, and -> end when request_id is empty;
  * data flow: the shipped `prepare_session_cache` python is exec'd on a
    fake DB row and the shipped success-callback body is rendered from its
    output, so the gateway still receives the real session token, user,
    roles and expires_at it caches in EHDB KV.

Nothing is copied out of the playbooks: steps, conditions, code and
callback bodies are loaded from the YAML under test.

This does not replace a live kind login/cache-hit test (real Auth0 token,
gateway, NOETL_AUTH_SYNC=false); it pins the playbook side of that contract.

Run:  python3 test_session_cache_routing.py   (exit 0 = all pass)
Needs PyYAML and Jinja2 (e.g. `uv run --with pyyaml --with jinja2 ...`).
"""
import os
import sys

import yaml

try:
    import jinja2
except ImportError:  # routing/render checks need it; structural + exec checks do not
    jinja2 = None

HERE = os.path.dirname(os.path.abspath(__file__))
PLAYBOOKS = ["auth0_login.yaml", "auth0_login_optimized.yaml", "auth0_validate_session.yaml"]

ENV = jinja2.Environment(undefined=jinja2.ChainableUndefined) if jinja2 else None
FAILS = []
SKIPS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def load(name):
    with open(os.path.join(HERE, name)) as f:
        return yaml.safe_load(f)


def steps_of(doc):
    return {s["step"]: s for s in doc["workflow"]}


def arcs_of(step):
    nxt = step.get("next") or {}
    return nxt.get("arcs", []) if isinstance(nxt, dict) else (nxt or [])


def needs_jinja(name):
    if ENV is None:
        SKIPS.append(name)
        print(f"  SKIP {name}: routing + callback rendering (jinja2 not installed)")
        return True
    return False


def truthy(expr, ctx):
    if expr is None:
        return True
    out = ENV.from_string(expr).render(**ctx).strip()
    return out not in ("", "False", "false", "None", "0", "[]", "{}")


def route(steps, start, ctx_for):
    """Follow exclusive arcs from `start`, return the visited step names."""
    path, cur = [start], start
    while cur != "end" and len(path) < 20:
        ctx = ctx_for(cur)
        hits = [a["step"] for a in arcs_of(steps[cur]) if truthy(a.get("when"), ctx)]
        if not hits:
            break
        cur = hits[0]
        path.append(cur)
    return path


def render_tree(obj, ctx):
    if isinstance(obj, str):
        return ENV.from_string(obj).render(**ctx)
    if isinstance(obj, dict):
        return {k: render_tree(v, ctx) for k, v in obj.items()}
    if isinstance(obj, list):
        return [render_tree(v, ctx) for v in obj]
    return obj


def run_python_step(step, args):
    ns = {"args": args}
    exec(step["tool"]["code"], ns)
    return ns["result"]


TOKEN = "sess-abc123"
ROW = {
    "sess_ref": TOKEN,
    "session_token": TOKEN,
    "user_id": 42,
    "email": "user@example.com",
    "display_name": "Test User",
    "expires_at": "2026-12-31T00:00:00Z",
    "roles": '["admin"]',
}


def structural(name, doc):
    steps = steps_of(doc)
    check(not any((s.get("tool") or {}).get("kind") == "nats" for s in doc["workflow"]),
          f"{name}: no kind: nats steps")
    check("cache_session" not in steps, f"{name}: no cache_session step")
    wl = doc.get("workload") or {}
    check("nats_credential" not in wl and "session_bucket" not in wl,
          f"{name}: no NATS workload keys")
    dangling = [(s, a["step"]) for s, st in steps.items() for a in arcs_of(st) if a["step"] not in steps]
    check(not dangling, f"{name}: all arc targets resolve {dangling or ''}")
    return steps


def test_login():
    name = "auth0_login.yaml"
    doc = load(name)
    steps = structural(name, doc)
    created = {"rows": [ROW]}
    prepared = run_python_step(steps["prepare_session_cache"], {"create_user_session": created})
    check(prepared["session_cache"]["sess_ref"] == TOKEN and prepared["user"]["roles"] == ["admin"],
          f"{name}: prepare_session_cache yields real token + parsed roles")
    if needs_jinja(name):
        return

    def ctx(request_id):
        return lambda _cur: {"request_id": request_id, "start": {"sub": "auth0|1"},
                             "create_user_session": created, "prepare_session_cache": prepared}

    check(route(steps, "start", ctx("req-1")) ==
          ["start", "create_user_session", "prepare_session_cache", "send_success_callback", "end"],
          f"{name}: success with request_id -> prepare_session_cache -> send_success_callback -> end")
    check(route(steps, "start", ctx("")) ==
          ["start", "create_user_session", "prepare_session_cache", "end"],
          f"{name}: success without request_id -> end")

    tool = steps["send_success_callback"]["tool"]
    body = render_tree(tool["json"], {"request_id": "req-1", "prepare_session_cache": prepared})
    check(tool["url"].endswith("/api/internal/callback"), f"{name}: callback targets /api/internal/callback")
    check(body["status"] == "success" and body["data"]["status"] == "authenticated",
          f"{name}: callback status success/authenticated")
    check(body["data"]["session_token"] == TOKEN, f"{name}: callback carries the real session token")
    check(body["data"]["expires_at"] == ROW["expires_at"], f"{name}: callback carries expires_at")
    user = body["data"]["user"]
    check("user@example.com" in user and "admin" in user, f"{name}: callback user carries email + roles")


def test_login_optimized():
    name = "auth0_login_optimized.yaml"
    doc = load(name)
    steps = structural(name, doc)
    created = {"command_0": {"rows": [ROW]}}
    results = {"start": {}, "validate_token": {"sub": "auth0|1"}, "create_user_session": created}
    if needs_jinja(name):
        return

    def ctx(request_id):
        return lambda cur: {"request_id": request_id, "result": results.get(cur, {}),
                            "create_user_session": created}

    check(route(steps, "start", ctx("req-1")) ==
          ["start", "validate_token", "create_user_session", "send_success_callback", "end"],
          f"{name}: success with request_id -> send_success_callback -> end")
    check(route(steps, "start", ctx("")) == ["start", "validate_token", "create_user_session", "end"],
          f"{name}: success without request_id -> end")

    tool = steps["send_success_callback"]["tool"]
    body = render_tree(tool["data"], {"request_id": "req-1", "create_user_session": created})
    check(tool["url"].endswith("/api/internal/callback"), f"{name}: callback targets /api/internal/callback")
    check(body["data"]["session_token"] == TOKEN, f"{name}: callback carries the real session token")
    check(body["data"]["user"]["email"] == ROW["email"], f"{name}: callback carries user email")
    check(body["data"]["expires_at"] == ROW["expires_at"], f"{name}: callback carries expires_at")


def test_validate_session():
    name = "auth0_validate_session.yaml"
    doc = load(name)
    steps = structural(name, doc)
    start = {"rows": [dict(ROW, session_valid=True)]}
    roles = {"rows": [{"roles": '["admin"]'}]}
    prepared = run_python_step(steps["prepare_session_cache"], {"start": start, "get_user_roles": roles})
    check(prepared["session_cache"]["sess_ref"] == TOKEN and prepared["user"]["roles"] == ["admin"],
          f"{name}: prepare_session_cache yields real token + parsed roles")
    if needs_jinja(name):
        return

    def ctx(request_id, start_res=start):
        return lambda _cur: {"request_id": request_id, "start": start_res,
                             "get_user_roles": roles, "prepare_session_cache": prepared}

    check(route(steps, "start", ctx("req-1")) ==
          ["start", "get_user_roles", "prepare_session_cache", "send_success_callback", "end"],
          f"{name}: valid with request_id -> prepare_session_cache -> send_success_callback -> end")
    check(route(steps, "start", ctx("")) == ["start", "get_user_roles", "prepare_session_cache", "end"],
          f"{name}: valid without request_id -> end")
    check(route(steps, "start", ctx("req-1", {"rows": []})) == ["start", "send_invalid_callback", "end"],
          f"{name}: invalid with request_id -> send_invalid_callback -> end")

    tool = steps["send_success_callback"]["tool"]
    body = render_tree(tool["json"], {"request_id": "req-1", "prepare_session_cache": prepared})
    check(tool["url"].endswith("/api/internal/callback"), f"{name}: callback targets /api/internal/callback")
    check(body["data"]["valid"] is True, f"{name}: callback valid=true")
    check(body["data"]["expires_at"] == ROW["expires_at"], f"{name}: callback carries expires_at")
    check("user@example.com" in body["data"]["user"] and "admin" in body["data"]["user"],
          f"{name}: callback user carries email + roles")


if __name__ == "__main__":
    for t in (test_login, test_login_optimized, test_validate_session):
        print(t.__name__)
        t()
    print(f"\n{'FAILED' if FAILS else 'PASSED'}: {len(FAILS)} failure(s), {len(SKIPS)} skipped section(s)")
    sys.exit(1 if FAILS else 0)
