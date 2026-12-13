"""Pair mode: Claude and Codex work one goal at the same time and talk as they go.

There is no lead and there are no rounds. Both agents start together with the
same goal and a small chat tool (pair_chat.py, served over MCP). They agree on
a split, message each other whenever they need to, review each other's work,
and each calls mark_done when it believes the goal is met. The session ends
when both are done.

You watch the conversation live in the terminal and can type a message at any
time. It goes to both agents as direction from the owner.

When an agent's process ends but its partner or you send it a new message,
delegate resumes that agent's session so it keeps its full context.
"""

import json
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

import usage
from team import commit_changes

HERE = os.path.dirname(os.path.abspath(__file__))
AGENTS = ("claude", "codex")
DESCRIBE = {
    "claude": "Claude Code (Anthropic)",
    "codex": "Codex (OpenAI)",
}

PROMPT = """You are {me}, pairing with {peer} ({peer_desc}) in this repository.
You are equals. There is no lead. You both start now and work at the same time.

Goal:
{goal}

How to work together:
- You have pair tools: send_message talks to {peer}, check_messages reads what
  {peer} or the owner said, and mark_done says you believe the goal is met.
- Start by calling check_messages, then agree on a split with {peer} before you
  edit anything. Say which files you are taking so you never edit the same file
  at the same time.
- Call check_messages often, at least between steps, and answer questions fast.
- Ask {peer} to review your work, and review theirs. Check results for real:
  run the code, the tests, or the page, where you can.
- Messages from "owner" come from the person who owns this project. Their
  direction overrides your plan.
- Don't stage or commit. delegate commits the work when you are both done.
- When the goal is met and {peer} agrees, call mark_done with a summary of
  what you did and how you checked it. If {peer} still needs you, keep helping,
  or wait with check_messages(wait_seconds=45). Don't stop while {peer} is
  still waiting on you.
"""

RESUME = ("New messages are waiting for you in the pair chat. Call check_messages, "
          "respond, and keep working with {peer} until you both mark done.")


class PairError(Exception):
    pass


class Seat:
    def __init__(self, name, peer):
        self.name = name
        self.peer = peer
        self.session = str(uuid.uuid4()) if name == "claude" else None
        self.process = None
        self.launches = 0
        self.out_of_usage = False
        self.failed = False
        self.attempt = None
        self.limit_hit = False
        self.auth_hit = False


class Pair:
    def __init__(self, project, goal, harness, minutes=60, max_launches=8):
        self.project = project
        self.goal = goal
        self.h = harness
        self.deadline = time.time() + minutes * 60
        self.max_launches = max_launches
        missing = [agent for agent in AGENTS if not shutil.which(agent)]
        if missing:
            raise PairError("Pair mode needs both CLIs. Missing: {}".format(", ".join(missing)))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.dir = os.path.join(self.h.state_dir(), "pair", stamp)
        os.makedirs(self.dir, exist_ok=True)
        self.db_path = os.path.join(self.dir, "chat.db")
        self.transcript = os.path.join(self.dir, "transcript.md")
        self.seats = {"claude": Seat("claude", "codex"), "codex": Seat("codex", "claude")}
        self.inbox = queue.Queue()

    # Shared chat store ------------------------------------------------------

    def db(self):
        db = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY, at REAL, sender TEXT, recipient TEXT, text TEXT,
            seen INTEGER DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS agents (
            name TEXT PRIMARY KEY, done INTEGER DEFAULT 0, summary TEXT, seen_at REAL)""")
        return db

    def say(self, db, sender, recipients, text):
        for recipient in recipients:
            db.execute("INSERT INTO messages (at, sender, recipient, text) VALUES (?, ?, ?, ?)",
                       (time.time(), sender, recipient, text))
            if sender in ("owner", "delegate"):
                db.execute("UPDATE agents SET done = 0 WHERE name = ?", (recipient,))

    def done(self, db, name):
        row = db.execute("SELECT done FROM agents WHERE name = ?", (name,)).fetchone()
        return bool(row and row[0])

    def has_unread(self, db, name):
        return db.execute("SELECT 1 FROM messages WHERE recipient = ? AND seen = 0",
                          (name,)).fetchone() is not None

    # Launching agents -------------------------------------------------------

    def mcp_env(self, seat):
        return {"DELEGATE_PAIR_DB": self.db_path, "DELEGATE_PAIR_AGENT": seat.name,
                "DELEGATE_PAIR_PEER": seat.peer}

    def command(self, seat, prompt):
        chat = os.path.join(HERE, "pair_chat.py")
        if seat.name == "claude":
            config = os.path.join(self.dir, "claude-mcp.json")
            with open(config, "w", encoding="utf-8") as handle:
                json.dump({"mcpServers": {"pair": {
                    "command": sys.executable, "args": [chat], "env": self.mcp_env(seat)}}}, handle)
            session = ["--session-id", seat.session] if seat.launches == 0 else ["--resume", seat.session]
            return (["claude", "-p", "--permission-mode", "acceptEdits"] + session +
                    ["--mcp-config", config, "--strict-mcp-config",
                     "--allowedTools", "mcp__pair", "--", prompt])
        env = ", ".join('{}="{}"'.format(key, value.replace("\\", "\\\\").replace('"', '\\"'))
                        for key, value in self.mcp_env(seat).items())
        overrides = [
            "-c", 'sandbox_mode="workspace-write"',
            "-c", "mcp_servers.pair.command={}".format(json.dumps(sys.executable)),
            "-c", "mcp_servers.pair.args=[{}]".format(json.dumps(chat)),
            "-c", "mcp_servers.pair.env={{{}}}".format(env),
            "-c", "mcp_servers.pair.tool_timeout_sec=120",
            "-c", 'mcp_servers.pair.default_tools_approval_mode="approve"',
        ]
        if seat.launches == 0 or not seat.session:
            return ["codex", "-a", "never", "exec", "--json", "--skip-git-repo-check"] + \
                overrides + ["--", prompt]
        return ["codex", "-a", "never", "exec", "resume", "--json", "--skip-git-repo-check"] + \
            overrides + [seat.session, prompt]

    def launch(self, seat, prompt):
        command = self.command(seat, prompt)
        seat.launches += 1
        seat.limit_hit = seat.auth_hit = False
        seat.attempt = self.h.start_attempt(self.state, seat.name)
        log = open(os.path.join(self.dir, seat.name + ".log"), "ab")
        log.write("\n===== launch {} at {}\n".format(seat.launches, time.ctime()).encode())
        try:
            seat.process = subprocess.Popen(
                command, cwd=str(self.project), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except FileNotFoundError:
            seat.failed = True
            return
        threading.Thread(target=self.read_output, args=(seat, log), daemon=True).start()
        verb = "starts" if seat.launches == 1 else "resumes"
        self.inbox.put(("status", "{} {}".format(seat.name, verb)))

    def read_output(self, seat, log):
        for line in seat.process.stdout:
            log.write(line)
            log.flush()
            if self.h.LIMIT_ERROR.search(line):
                seat.limit_hit = True
            if self.h.AUTH_ERROR.search(line):
                seat.auth_hit = True
            if seat.name == "codex" and not seat.session and b"thread_id" in line:
                match = re.search(rb'"thread_id"\s*:\s*"([^"]+)"', line)
                if match:
                    seat.session = match.group(1).decode()
        log.close()

    def finished(self, seat):
        code = seat.process.wait()
        status = "ok" if code == 0 else "limit" if seat.limit_hit else \
            "auth" if seat.auth_hit else "error"
        self.h.finish_attempt(self.state, seat.attempt, seat.name, status)
        seat.process = None
        return status

    # Owner input and live view ----------------------------------------------

    def read_owner(self):
        for line in sys.stdin:
            text = line.strip()
            if text:
                self.inbox.put(("owner", text))

    def show(self, db, last_id):
        rows = db.execute("SELECT id, sender, recipient, text FROM messages WHERE id > ? "
                          "ORDER BY id", (last_id,)).fetchall()
        with open(self.transcript, "a", encoding="utf-8") as handle:
            for message_id, sender, recipient, text in rows:
                last_id = message_id
                if sender in ("owner", "delegate") and recipient == "codex":
                    continue  # already shown once for claude
                if recipient == "log":
                    line = "[{}] {}".format(sender, text)
                elif sender in ("owner", "delegate"):
                    line = "[{} → both] {}".format(sender, text)
                else:
                    line = "[{} → {}] {}".format(sender, recipient, text)
                print(line + "\n", flush=True)
                handle.write(line + "\n\n")
        return last_id

    # Main loop ----------------------------------------------------------------

    def run(self, state):
        self.state = state
        db = self.db()
        for name in AGENTS:
            db.execute("INSERT OR IGNORE INTO agents (name) VALUES (?)", (name,))
        allowances = usage.collect(state)
        now = int(time.time())
        cooldowns = dict(state.execute("SELECT agent, until_at FROM cooldowns"))
        ready = [a for a in AGENTS if cooldowns.get(a, 0) <= now and
                 all(v > 0 for v in allowances[a].values())]
        if not ready:
            raise PairError("Both agents are out of usage or cooling down.")
        with open(self.transcript, "w", encoding="utf-8") as handle:
            handle.write("# Pair session\n\nGoal: {}\n\n".format(self.goal))
        print("[pair] Goal: {}".format(self.goal), file=sys.stderr)
        print("[pair] Type a message and press Return to talk to both agents. "
              "Ctrl-C stops the session.\n", file=sys.stderr)
        for name in AGENTS:
            seat = self.seats[name]
            if name not in ready:
                seat.out_of_usage = True
                self.say(db, "delegate", [seat.peer],
                         "{} is out of usage, so you're working solo. Ignore pair steps "
                         "that need it, and call mark_done when the goal is met.".format(name))
                db.execute("UPDATE agents SET done = 1, summary = 'out of usage' WHERE name = ?",
                           (name,))
                continue
            self.launch(seat, PROMPT.format(me=name, peer=seat.peer,
                                            peer_desc=DESCRIBE[seat.peer], goal=self.goal))
        threading.Thread(target=self.read_owner, daemon=True).start()

        last_id = 0
        try:
            while True:
                while not self.inbox.empty():
                    kind, text = self.inbox.get()
                    if kind == "owner":
                        self.say(db, "owner", AGENTS, text)
                    else:
                        print("[pair] " + text, file=sys.stderr, flush=True)
                last_id = self.show(db, last_id)

                for seat in self.seats.values():
                    if seat.process is not None and seat.process.poll() is not None:
                        status = self.finished(seat)
                        if status in ("limit", "auth"):
                            seat.out_of_usage = True
                            db.execute("UPDATE agents SET done = 1, summary = ? WHERE name = ?",
                                       ("stopped: " + status, seat.name))
                            self.say(db, "delegate", [seat.peer],
                                     "{} hit its {} and stopped. Finish the goal solo, then "
                                     "call mark_done.".format(seat.name, "usage limit"
                                                              if status == "limit" else
                                                              "sign-in problem"))
                        elif status == "error":
                            print("[pair] {} exited with an error. Log: {}".format(
                                seat.name, os.path.join(self.dir, seat.name + ".log")),
                                file=sys.stderr, flush=True)

                active = [s for s in self.seats.values() if not s.out_of_usage and not s.failed]
                all_done = bool(active) and all(self.done(db, s.name) for s in active)
                unread = any(self.has_unread(db, s.name) for s in active)
                running = any(s.process is not None for s in active)
                if all_done and not unread:
                    for seat in active:
                        if seat.process is not None:
                            seat.process.terminate()
                            self.finished(seat)
                    self.show(db, last_id)
                    who = "Both agents" if len(active) == 2 else active[0].name
                    return self.wrap_up(db, who + " marked done.")

                for seat in active:
                    if seat.process is None and (self.has_unread(db, seat.name) or
                                                 not self.done(db, seat.name)):
                        if seat.launches >= self.max_launches:
                            seat.failed = True
                            self.say(db, "delegate", [seat.peer],
                                     "{} reached its relaunch limit and is out. Finish solo."
                                     .format(seat.name))
                            continue
                        prompt = RESUME.format(peer=seat.peer)
                        if not self.has_unread(db, seat.name):
                            prompt = ("You stopped before calling mark_done. Check messages, "
                                      "finish your part with {}, then call mark_done."
                                      .format(seat.peer))
                        self.launch(seat, prompt)

                if not active:
                    return self.wrap_up(db, "No agent can continue.")
                if time.time() > self.deadline:
                    for seat in active:
                        if seat.process is not None:
                            seat.process.terminate()
                            self.finished(seat)
                    return self.wrap_up(db, "Stopped at the time limit.")
                time.sleep(1)
        except KeyboardInterrupt:
            for seat in self.seats.values():
                if seat.process is not None:
                    seat.process.terminate()
            self.show(db, last_id)
            return self.wrap_up(db, "Stopped by you.", code=130)

    def wrap_up(self, db, reason, code=0):
        summaries = db.execute("SELECT name, summary FROM agents").fetchall()
        print("[pair] {}".format(reason), file=sys.stderr)
        for name, summary in summaries:
            if summary:
                print("[pair] {}: {}".format(name, summary), file=sys.stderr)
        commit = commit_changes(self.project, "pair", self.goal, how="pair mode")
        if commit:
            print("[pair] {}".format(commit if commit.startswith("NOT")
                                     else "Committed: " + commit), file=sys.stderr)
        print("[pair] Transcript: {}".format(self.transcript), file=sys.stderr)
        db.close()
        return code
