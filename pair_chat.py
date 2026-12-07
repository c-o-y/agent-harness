#!/usr/bin/env python3
"""Chat tools that let Claude and Codex talk to each other while they work.

delegate starts one copy of this MCP server inside each agent. Both copies
share one SQLite file, so a message one agent sends shows up for the other.

Environment:
  DELEGATE_PAIR_DB     path to the shared SQLite file
  DELEGATE_PAIR_AGENT  this agent's name, "claude" or "codex"
  DELEGATE_PAIR_PEER   the other agent's name
"""

import json
import os
import sqlite3
import sys
import time

AGENT = os.environ.get("DELEGATE_PAIR_AGENT", "agent")
PEER = os.environ.get("DELEGATE_PAIR_PEER", "partner")
DB = os.environ.get("DELEGATE_PAIR_DB", "")
MAX_WAIT = 45  # stays under the CLIs' tool timeouts

TOOLS = [
    {
        "name": "send_message",
        "description": "Send a message to {peer}, your pair partner. Use it to agree on who "
                       "does what, say which files you're editing, ask questions, share "
                       "findings, and ask for review. The owner can read it too.".format(peer=PEER),
        "inputSchema": {"type": "object", "properties": {
            "text": {"type": "string", "description": "The message."}},
            "required": ["text"]},
    },
    {
        "name": "check_messages",
        "description": "Read new messages from {peer} or the owner. Call it often, at least "
                       "between steps. Set wait_seconds (up to {w}) to wait for a reply when "
                       "you have nothing else to do.".format(peer=PEER, w=MAX_WAIT),
        "inputSchema": {"type": "object", "properties": {
            "wait_seconds": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT,
                             "description": "Seconds to wait if nothing is new yet."}}},
    },
    {
        "name": "mark_done",
        "description": "Say you believe the goal is met. The session ends once both of you "
                       "are done. A new message from {peer} or the owner reopens your part.".format(peer=PEER),
        "inputSchema": {"type": "object", "properties": {
            "summary": {"type": "string", "description": "What you did and how you checked it."}},
            "required": ["summary"]},
    },
]


def connect():
    db = sqlite3.connect(DB, timeout=30, isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("""CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY, at REAL, sender TEXT, recipient TEXT, text TEXT,
        seen INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS agents (
        name TEXT PRIMARY KEY, done INTEGER DEFAULT 0, summary TEXT, seen_at REAL)""")
    return db


def touch(db):
    db.execute("INSERT INTO agents (name, seen_at) VALUES (?, ?) "
               "ON CONFLICT(name) DO UPDATE SET seen_at = excluded.seen_at", (AGENT, time.time()))


def unread(db):
    rows = db.execute("SELECT id, sender, text FROM messages WHERE recipient = ? AND seen = 0 "
                      "ORDER BY id", (AGENT,)).fetchall()
    if rows:
        db.execute("UPDATE messages SET seen = 1 WHERE id IN ({})".format(
            ",".join(str(row[0]) for row in rows)))
    return rows


def status(db):
    row = db.execute("SELECT done, summary FROM agents WHERE name = ?", (PEER,)).fetchone()
    if row and row[0]:
        return "{} has marked done: {}".format(PEER, row[1])
    return "{} is still working.".format(PEER)


def call(name, args):
    db = connect()
    try:
        touch(db)
        if name == "send_message":
            text = str(args.get("text", "")).strip()
            if not text:
                return "Nothing sent: the message was empty.", True
            db.execute("INSERT INTO messages (at, sender, recipient, text) VALUES (?, ?, ?, ?)",
                       (time.time(), AGENT, PEER, text))
            return "Sent to {}. {}".format(PEER, status(db)), False
        if name == "check_messages":
            wait = max(0, min(MAX_WAIT, int(args.get("wait_seconds") or 0)))
            deadline = time.time() + wait
            rows = unread(db)
            while not rows and time.time() < deadline:
                time.sleep(1.5)
                rows = unread(db)
            if rows:
                db.execute("UPDATE agents SET done = 0 WHERE name = ?", (AGENT,))
                lines = ["[{}] {}".format(sender, text) for _, sender, text in rows]
                return "\n\n".join(lines) + "\n\n(" + status(db) + ")", False
            return "No new messages. " + status(db), False
        if name == "mark_done":
            summary = str(args.get("summary", "")).strip() or "Done."
            if db.execute("SELECT 1 FROM messages WHERE recipient = ? AND seen = 0",
                          (AGENT,)).fetchone():
                return ("Not marked done: you have unread messages. Call check_messages "
                        "first."), True
            db.execute("UPDATE agents SET done = 1, summary = ? WHERE name = ?", (summary, AGENT))
            db.execute("INSERT INTO messages (at, sender, recipient, text) VALUES (?, ?, ?, ?)",
                       (time.time(), AGENT, "log", "DONE: " + summary))
            peer = status(db)
            if peer.startswith(PEER + " has marked done"):
                return "Marked done. Both of you are done, so you can stop now.", False
            return ("Marked done. {} You can stop now. If {} sends a message, you'll be "
                    "brought back to answer it.".format(peer, PEER)), False
        return "Unknown tool: " + name, True
    finally:
        db.close()


def reply(message_id, result=None, error=None):
    message = {"jsonrpc": "2.0", "id": message_id}
    if error:
        message["error"] = {"code": -32601, "message": error}
    else:
        message["result"] = result
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            continue
        method, message_id = request.get("method"), request.get("id")
        if message_id is None:
            continue  # notifications need no reply
        params = request.get("params") or {}
        if method == "initialize":
            reply(message_id, {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "pair", "version": "1.0"},
            })
        elif method == "tools/list":
            reply(message_id, {"tools": TOOLS})
        elif method == "tools/call":
            try:
                text, failed = call(params.get("name"), params.get("arguments") or {})
            except Exception as error:  # keep the agent running
                text, failed = "pair chat error: {}".format(error), True
            reply(message_id, {"content": [{"type": "text", "text": text}], "isError": failed})
        elif method == "ping":
            reply(message_id, {})
        else:
            reply(message_id, error="Method not found: {}".format(method))


if __name__ == "__main__":
    main()
