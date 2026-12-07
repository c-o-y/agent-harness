# Claude–Codex agent harness

Use one terminal command to send coding tasks to Claude Code or Codex from any project. Run either CLI directly for an interactive session.

## Install

You need Git, Python 3.6 or newer, and at least one signed-in CLI: Claude Code, Codex, or both. Team mode also needs the GitHub CLI (`brew install gh`, then `gh auth login`).

Clone the harness into your home folder and link `delegate` into a folder on your PATH. On an Apple Silicon Mac with Homebrew:

```sh
git clone https://github.com/c-o-y/agent-harness ~/agent-harness
chmod u+x ~/agent-harness/delegate
ln -sf ~/agent-harness/delegate /opt/homebrew/bin/delegate
delegate status
```

You never need to `cd` into `~/agent-harness` to use the tool. `delegate` works from any folder. To update it:

```sh
cd ~/agent-harness && git pull
```

## Use

`cd` into the project you want the agents to work on, then run:

```sh
delegate init
delegate status
delegate "Fix the mobile navigation and run the relevant checks"
delegate --to codex "Review the last commit for regressions"
delegate --to claude "Summarize how the existing tests are organized"
delegate team "Build a contact form and review it"
delegate pair "Build a contact form and review it"
```

The command runs from the root of the current Git repo, or from the current directory outside Git. `delegate init` creates missing `AGENTS.md`, `CLAUDE.md`, `TASKS.md`, and `DECISIONS.md`. If you already have a `CLAUDE.md`, add `@AGENTS.md` to share your existing Codex rules with Claude. You can run tasks without initializing those files.

## How it picks a lead

The dispatcher reads live usage for both agents before every task. For each agent it takes the window it shares with the other agent that has the least remaining, usually the 5-hour or weekly window, and the agent with more left on that window leads. An exhausted window makes the agent unavailable. If either agent's usage can't be read, it uses the last five hours of task counts, so it doesn't keep choosing the one agent it can see. `--to` chooses which agent to try first.

The Codex CLI supplies live usage through its App Server. On the same ChatGPT Plus, Pro, or Business account, ChatGPT and Codex share an allowance. The dispatcher uses Codex as the terminal runner for that allowance. See the [OpenAI usage guide](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-usage-limits).

For Claude, the dispatcher reads the same plan usage that `/usage` shows in Claude Code. It reads Claude Code's saved sign-in, from the macOS Keychain or `~/.claude/.credentials.json`, and sends it only to `api.anthropic.com`. It never refreshes or changes that sign-in. The first time it reads the Keychain, macOS may ask you to allow access. Choose **Always Allow**. This endpoint is undocumented and could change. If a reading fails, the dispatcher falls back to the sources below.

As a backup, the dispatcher also accepts Claude Code's [status line usage payload](https://code.claude.com/docs/en/statusline). If you don't have a custom status line, you can set `statusLine` in your Claude Code settings:

```json
{"statusLine":{"type":"command","command":"/opt/homebrew/bin/delegate claude-statusline"}}
```

If you already have a status line, forward a copy of its JSON input to the command above. Status line readings expire after 15 minutes or when the reported window resets, whichever comes first. You can also record a reading from `/usage` manually, for example `delegate record-usage claude 73 --window-minutes 300`. Manual readings are valid for an hour by default.

If the CLI reports an authentication or provider limit error, the harness tries the other eligible agent once. A provider limit triggers a two-hour cooldown, and an authentication error triggers a five-minute cooldown. Ordinary task errors return the failing CLI's exit code. Both agents use their normal local configuration. Codex runs with workspace-write sandboxing, and Claude uses its accept-edits permission mode.

The harness stores timestamps, agent names, and outcomes in `$XDG_STATE_HOME/agent-harness/usage.sqlite3` or `~/.local/state/agent-harness/usage.sqlite3`. Task prompts and output go directly to the selected CLI and terminal. Each CLI manages its own session history.

## Pair mode

Pair mode puts Claude and Codex to work on one goal at the same time. There's no lead and there are no rounds. From any Git project:

```sh
delegate pair "Redo the contact page and make sure it works on mobile"
delegate pair --minutes 30 "Find and fix the Making link 404"
```

- **They talk while they work.** Each agent gets a small chat tool, served over MCP, with `send_message`, `check_messages`, and `mark_done`. They agree on a split, say which files they're taking, ask each other questions, and review each other's work.
- **You see the conversation live** in the terminal, for example `[claude → codex] index.html is done, please review it`.
- **You can type at any time.** Press Return and your message goes to both agents as the owner's direction.
- **They decide when they're done.** The session ends when both agents have called `mark_done`. A new message to an agent that's done reopens its part.
- **Each agent keeps its context.** If an agent's process ends while its partner still needs it, `delegate` resumes the same Claude or Codex session instead of starting over.
- **Spending is covered.** If one agent is out of usage at the start, or hits its limit partway through, the other is told to finish alone.
- **Commits happen once, at the end.** `delegate` commits the work as `[pair] <goal>`, with the same secret checks as team mode, and never pushes. The full transcript is saved under `~/.local/state/agent-harness/pair/`.

Pair mode needs both CLIs installed and signed in. Unlike team mode, it doesn't use GitHub issues.

## Team mode

Team mode has Claude, Codex, and Grok Bot work on one goal together. From a project with a GitHub remote:

```sh
delegate team "Make the About page mobile friendly and tighten its copy"
delegate team --issue 12            # continue a team issue
delegate team --rounds 6 --no-grok "Refactor the build script"
```

The team uses a GitHub issue in that repo as its shared thread. Each turn posts a comment tagged with the speaker, such as `[claude]`, `[codex]`, `[grokbot]`, or `[codex · lead · round 1]`, so you can follow along on GitHub.

Each round works like this:

1. **The agent with more usage left leads.** The lead reads the thread in read-only mode, posts a plan, and assigns work with `ASSIGN claude: ...`, `ASSIGN codex: ...`, or `ASSIGN grokbot: ...` lines. The lead sees each agent's remaining usage and should give heavy work to whichever has more left.
2. **Members do their parts in turn.** Claude and Codex run on your machine, can edit the project, and post a report. After each turn, `delegate` commits that member's changes as `[claude] <task>` or `[codex] <task>`, so the agents never need permission to run git. Grok Bot gets the question through its webhook and replies on the issue.
3. **Spending stays balanced.** If an assigned agent is out of usage or cooling down, the other one takes the work, and the post says so, for example `codex (for claude)`.
4. **The lead reviews.** It assigns more work or ends the run with `DONE: <summary>`. A run stops after `--rounds` rounds, 4 by default.

Team mode needs the GitHub CLI: `brew install gh`, then `gh auth login`.

### Who the team listens to

Anyone can comment on an issue in a public repo, so team mode only reads comments from team logins. By default that's the GitHub account `gh` is signed in as, which is also the account `delegate` and, through your GitHub connection, Grok Bot post with. Agents never see comments from anyone else, so a stranger can't post an `ASSIGN` line or fake a teammate's reply. If Grok Bot posts from a separate bot account, add that login with `export DELEGATE_TEAM_MEMBERS="that-login"` in `~/.zshrc`. Untagged comments from you are shown to the agents as owner direction, so you can steer a run by commenting.

When `delegate` commits a member's work, it leaves out files that commonly hold secrets, such as `.env`, `*.pem`, `*.key`, and `credentials.json`. It also refuses to commit any change that contains something shaped like an API key or token. `delegate` never pushes. Review the commits, then push yourself.

### Connecting Grok Bot to the team

Grok Bot's webhook only sends requests one way, so Grok Bot answers on the GitHub issue. Set it up once:

1. In Grok Bot, connect GitHub through **Connect apps** with access to the repos you'll use team mode in.
2. Replace the instruction in your webhook routine with this:

   > You are grokbot on an AI team. Each request is JSON with `issue_url` and `ask`. Open the GitHub issue at `issue_url` and read the whole thread. Then answer `ask` as a teammate: research, advice, or review only. Don't edit code or open pull requests. Post your answer as one comment on that issue. The comment must start with the exact line `**[grokbot]**`. If a request has no `issue_url`, reply in this chat instead.

`delegate` waits up to 10 minutes for that comment. You can change that with `--grok-timeout`. If no reply arrives, the team continues without Grok Bot.

## Optional helpers

Grok Bot can take an advisory request. In your personal Bot, create a [webhook-triggered routine](https://docs.grok.com/grok-bot/routine-triggers) that returns suggestions in its chat. Use the routine's URL and key as `GROKBOT_WEBHOOK_URL` and `GROKBOT_WEBHOOK_KEY` for the command below. The request contains only the task text you enter and an advisory role label. The terminal confirms receipt and the result appears in the routine chat.

```sh
delegate helper grokbot "Give me three short labels for an About page link"
```

Instinct's documented interface is [text or phone](https://instinct.com/). A lead can draft a short question for an Instinct handoff and continue with the response you bring back. A Muse integration needs the exact product or account. Helpers stay outside lead selection.
