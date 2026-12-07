"""Read account allowance without starting a model session."""

import json
import os
import select
import shutil
import subprocess
import sys
import time


DAY_MINUTES = 24 * 60


def codex_limits():
    if not shutil.which("codex"):
        return {}
    messages = (
        {"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "agent-harness", "version": "0.1.0"},
        }},
        {"method": "initialized"},
        {"id": 2, "method": "account/rateLimits/read"},
    )
    process = subprocess.Popen(
        ["codex", "app-server", "--listen", "stdio://"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    try:
        for message in messages:
            process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        deadline = time.monotonic() + 5
        buffer = b""
        while time.monotonic() < deadline:
            readable, _, _ = select.select(
                [process.stdout], [], [], max(0, deadline - time.monotonic())
            )
            if not readable:
                break
            chunk = os.read(process.stdout.fileno(), 8192)
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if not line.strip():
                    continue
                reply = json.loads(line)
                if reply.get("id") == 2:
                    result = reply.get("result", {})
                    buckets = result.get("rateLimitsByLimitId") or {}
                    limits = buckets.get("codex") or result.get("rateLimits") or {}
                    return normalize_codex(limits)
    except (OSError, ValueError):
        pass
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        process.stdin.close()
        process.stdout.close()
    return {}


def normalize_codex(limits):
    now = int(time.time())
    windows = {}
    for key in ("primary", "secondary"):
        window = limits.get(key) or {}
        duration = window.get("windowDurationMins")
        used = window.get("usedPercent")
        reset = window.get("resetsAt")
        if isinstance(duration, int) and isinstance(used, (float, int)):
            if reset is None or reset > now:
                windows[duration] = max(0, min(100, 100 - used))
    return windows


def collect(state):
    now = int(time.time())
    windows = {"claude": {}, "codex": {}}
    for agent, duration, remaining in state.execute(
        "SELECT agent, duration, remaining FROM usage WHERE valid_until > ?", (now,)
    ):
        windows[agent][duration] = remaining
    live = codex_limits()
    windows["codex"].update(live)
    return windows


def comparable_limits(eligible, allowances):
    active = [agent for agent in eligible if allowances[agent]
              and all(remaining > 0 for remaining in allowances[agent].values())]
    if not active:
        return {}, None
    reported = [set(allowances[agent]) for agent in active]
    common = set.intersection(*reported)
    if DAY_MINUTES in common:
        duration = DAY_MINUTES
    elif common:
        duration = min(common)
    else:
        # Expose the mismatch and use the next documented tie-breaker.
        return {}, None
    return {agent: allowances[agent][duration] for agent in active}, duration


def record(state, agent, duration, remaining, valid_minutes):
    expiry = int(time.time()) + valid_minutes * 60
    state.execute("INSERT OR REPLACE INTO usage VALUES (?, ?, ?, ?)",
                  (agent, duration, remaining, expiry))


def claude_statusline(state):
    data = json.load(sys.stdin)
    now = int(time.time())
    count = 0
    for label, duration in (("five_hour", 300), ("seven_day", 10080)):
        window = (data.get("rate_limits") or {}).get(label) or {}
        if not isinstance(window.get("used_percentage"), (float, int)):
            continue
        remaining = max(0, min(100, 100 - window["used_percentage"]))
        reset = int(window.get("resets_at") or now + 900)
        if reset > now:
            expiry = min(now + 900, reset)
            state.execute("INSERT OR REPLACE INTO usage VALUES (?, ?, ?, ?)",
                          ("claude", duration, remaining, expiry))
            count += 1
    if count:
        print("Claude usage updated")
