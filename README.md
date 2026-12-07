# Claude–Codex agent harness

Use one terminal command to send coding tasks to Claude Code or Codex from any project. Run either CLI directly for an interactive session.

## Install

You need Git, Python 3.6 or newer, and at least one signed-in CLI. Keep this repository checked out and symlink its executable into a directory on your PATH. For example, on an Apple Silicon Mac with Homebrew:

```sh
chmod u+x delegate
ln -s "$(pwd)/delegate" /opt/homebrew/bin/delegate
```

Run that command from the harness checkout. To update the tool, pull the latest changes into that checkout.

## Use

From the project you want to work on:

```sh
delegate init
delegate status
delegate "Fix the mobile navigation and run the relevant checks"
delegate --to codex "Review the last commit for regressions"
delegate --to claude "Summarize how the existing tests are organized"
```

The command runs from the root of the current Git repo, or from the current directory outside Git. `delegate init` creates missing `AGENTS.md`, `CLAUDE.md`, `TASKS.md`, and `DECISIONS.md`. If you already have a `CLAUDE.md`, add `@AGENTS.md` to share your existing Codex rules with Claude. You can run tasks without initializing those files.

## How it picks a lead

The dispatcher compares percentages remaining, using a 24-hour window when the eligible agents report one. Otherwise it uses their shortest common reported window. An exhausted window makes the agent unavailable. When usage is available for only one agent, it uses that agent's reported headroom. With no comparable data, or to break a tie, it uses the last five hours of task counts. `--to` chooses which agent to try first.

The Codex CLI supplies live usage through its App Server. On the same ChatGPT Plus, Pro, or Business account, ChatGPT and Codex share an allowance. The dispatcher uses Codex as the terminal runner for that allowance. See the [OpenAI usage guide](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-usage-limits).

For Claude, the dispatcher accepts Claude Code's [status line usage payload](https://code.claude.com/docs/en/statusline). If you don't have a custom status line, you can set `statusLine` in your Claude Code settings:

```json
{"statusLine":{"type":"command","command":"/opt/homebrew/bin/delegate claude-statusline"}}
```

If you already have a status line, forward a copy of its JSON input to the command above. Status line readings expire after 15 minutes or when the reported window resets, whichever comes first. You can also record a reading from `/usage` manually, for example `delegate record-usage claude 73 --window-minutes 300`. Manual readings are valid for an hour by default.

If the CLI reports an authentication or provider limit error, the harness tries the other eligible agent once. A provider limit triggers a two-hour cooldown, and an authentication error triggers a five-minute cooldown. Ordinary task errors return the failing CLI's exit code. Both agents use their normal local configuration. Codex runs with workspace-write sandboxing, and Claude uses its accept-edits permission mode.

The harness stores timestamps, agent names, and outcomes in `$XDG_STATE_HOME/agent-harness/usage.sqlite3` or `~/.local/state/agent-harness/usage.sqlite3`. Task prompts and output go directly to the selected CLI and terminal. Each CLI manages its own session history.

## Optional helpers

Grok Bot can take an advisory request. In your personal Bot, create a [webhook-triggered routine](https://docs.grok.com/grok-bot/routine-triggers) that returns suggestions in its chat. Use the routine's URL and key as `GROKBOT_WEBHOOK_URL` and `GROKBOT_WEBHOOK_KEY` for the command below. The request contains only the task text you enter and an advisory role label. The terminal confirms receipt and the result appears in the routine chat.

```sh
delegate helper grokbot "Give me three short labels for an About page link"
```

Instinct's documented interface is [text or phone](https://instinct.com/). A lead can draft a short question for an Instinct handoff and continue with the response you bring back. A Muse integration needs the exact product or account. Helpers stay outside lead selection.
