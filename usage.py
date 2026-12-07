"""Read account allowance without starting a model session."""

import json
import os
import select
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request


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


CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_WINDOWS = (("five_hour", 300), ("seven_day", 10080))


def claude_token():
    """Return Claude Code's OAuth access token if it is present and unexpired.

    Read only. The harness never refreshes the token; Claude Code does that
    itself the next time it runs.
    """
    blob = None
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    for name in (".credentials.json", "credentials.json"):
        path = os.path.join(config_dir, name)
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                blob = handle.read()
            break
    if blob is None and sys.platform == "darwin" and shutil.which("security"):
        account = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
        result = subprocess.run(
            ["security", "find-generic-password", "-s", "Claude Code-credentials",
             "-a", account, "-w"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10,
        )
        if result.returncode == 0:
            blob = result.stdout.decode("utf-8", "replace")
    if not blob:
        return None
    oauth = json.loads(blob).get("claudeAiOauth") or {}
    token = oauth.get("accessToken")
    expires = oauth.get("expiresAt") or 0
    if not token or (expires and expires / 1000 < time.time() + 60):
        return None
    return token


def parse_reset(value):
    if isinstance(value, (int, float)):
        return value / 1000 if value > 10_000_000_000 else value
    if isinstance(value, str):
        try:
            from datetime import datetime
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (ValueError, AttributeError):
            return None
    return None


def claude_limits():
    """Live Claude plan usage from the endpoint behind Claude Code's /usage.

    The endpoint is undocumented, so any failure returns {} and the
    dispatcher falls back to task counts.
    """
    if not shutil.which("claude"):
        return {}
    try:
        token = claude_token()
        if not token:
            return {}
        version = subprocess.run(
            ["claude", "--version"], stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=10,
        ).stdout.decode("utf-8", "replace").split()
        request = urllib.request.Request(CLAUDE_USAGE_URL, headers={
            "Authorization": "Bearer " + token,
            "anthropic-beta": "oauth-2025-04-20",
            "Accept": "application/json",
            "User-Agent": "claude-code/" + (version[0] if version else "0.0.0"),
        })
        with urllib.request.urlopen(request, timeout=10) as reply:
            data = json.loads(reply.read().decode("utf-8"))
    except (OSError, ValueError, subprocess.SubprocessError, urllib.error.URLError):
        return {}
    now = time.time()
    windows = {}
    for label, duration in CLAUDE_WINDOWS:
        window = data.get(label) or {}
        used = window.get("utilization")
        if not isinstance(used, (int, float)):
            continue
        reset = parse_reset(window.get("resets_at"))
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
    windows["codex"].update(codex_limits())
    live = claude_limits()
    if live:
        windows["claude"].update(live)
        for duration, remaining in live.items():
            state.execute("INSERT OR REPLACE INTO usage VALUES (?, ?, ?, ?)",
                          ("claude", duration, remaining, now + 900))
    return windows


def comparable_limits(eligible, allowances):
    """Compare agents on their tightest shared window.

    Every eligible agent must report usage. If one is blind, return nothing
    so the dispatcher uses task counts instead of always picking the agent
    it can see.
    """
    if not eligible or any(not allowances[agent] for agent in eligible):
        return {}, None
    common = set.intersection(*(set(allowances[agent]) for agent in eligible))
    if not common:
        return {}, None
    scores = {}
    for agent in eligible:
        duration = min(common, key=lambda d: allowances[agent][d])
        scores[agent] = (allowances[agent][duration], duration)
    leader = max(scores, key=lambda agent: scores[agent][0])
    return {agent: score for agent, (score, _) in scores.items()}, scores[leader][1]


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
