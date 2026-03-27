# Claude Daily Summary

Get a polished HTML email every day summarizing all your [Claude Code](https://docs.anthropic.com/en/docs/claude-code) conversations.

**Zero pip dependencies** — Python 3.9+ stdlib only. Uses the `claude` CLI for AI-powered summarization.

## What You Get

A daily email digest with:

- **TL;DR** — top highlights of the day in bullet points
- **Per-project sections** — grouped by workspace, with session count and repo links
- **Detailed summaries** — 2-line headline + extended paragraph per session
- **Clickable GitHub links** — issue and PR references link directly to GitHub
- **Files modified** and **key decisions** per session
- **Dark and light themes**
- **Secret scrubbing** — API keys, tokens, and credentials are stripped before leaving your machine

## How It Works

```
~/.claude/projects/*.jsonl  →  Extract sessions  →  claude -p (summarize)  →  HTML email  →  You
```

1. Reads today's JSONL conversation logs from `~/.claude/projects/`
2. Extracts user messages, assistant responses, GitHub refs, files modified
3. Scrubs secrets (API keys, JWTs, connection strings)
4. Sends the data to `claude -p --model haiku` for AI summarization
5. Builds a polished HTML email
6. Delivers via your chosen email provider

## Quick Start

### 1. Clone

```bash
git clone https://github.com/iba-1/claude-daily-summary.git
cd claude-daily-summary
```

### 2. Run the setup wizard

```bash
python3 claude_daily_summary.py --setup
```

This creates two files:
- `~/.claude/summary-config.json` — settings (email, provider, repos, theme)
- `~/.claude/summary.env` — secrets (API keys) with `0600` permissions

Or configure manually:

```bash
cp config.example.json ~/.claude/summary-config.json
cp summary.env.example ~/.claude/summary.env
chmod 600 ~/.claude/summary.env
# Edit both files with your values
```

### 4. Test

```bash
# Preview the email without sending
python3 claude_daily_summary.py --dry-run

# Send a real email
python3 claude_daily_summary.py
```

### 5. Schedule

Secrets are loaded from `~/.claude/summary.env` automatically — no need to put API keys in crontab or launchd.

**macOS (launchd):**

Create `~/Library/LaunchAgents/com.claude-daily-summary.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.claude-daily-summary</string>
    <key>ProgramArguments</key>
    <array>
        <string>/opt/homebrew/bin/python3</string>
        <string>/path/to/claude_daily_summary.py</string>
    </array>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>17</integer>
        <key>Minute</key>
        <integer>30</integer>
    </dict>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/Users/YOU/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
        <key>HOME</key>
        <string>/Users/YOU</string>
    </dict>
    <key>StandardOutPath</key>
    <string>/Users/YOU/.claude/logs/launchd-summary-stdout.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/YOU/.claude/logs/launchd-summary-stderr.log</string>
</dict>
</plist>
```

> **Important:** launchd does not source your shell profile, so `claude` CLI and environment variables won't be available by default. Make sure `~/.local/bin` (or wherever `claude` is installed) is in the PATH above. Secrets are loaded from `~/.claude/summary.env` automatically by the script.

```bash
launchctl load ~/Library/LaunchAgents/com.claude-daily-summary.plist
```

**Linux (crontab):**

```bash
crontab -e

# Add (17:30 local time):
30 17 * * * /usr/bin/python3 /path/to/claude_daily_summary.py
```

**Claude Code Remote Trigger:**

If you use Claude Code's Remote Triggers with a bridge environment:

```bash
# The trigger prompt is just:
python3 /path/to/claude_daily_summary.py
```

## Configuration

`~/.claude/summary-config.json`:

```json
{
  "email_to": "you@example.com",
  "email_from": "onboarding@resend.dev",
  "email_provider": "resend",
  "claude_model": "haiku",
  "github_repos": {
    "my-backend": "https://github.com/org/my-backend",
    "my-frontend": "https://github.com/org/my-frontend"
  },
  "theme": "dark"
}
```

| Field | Description | Default |
|-------|-------------|---------|
| `email_to` | Recipient email address | (required) |
| `email_from` | Sender email address | `onboarding@resend.dev` |
| `email_provider` | `resend`, `sendgrid`, or `smtp` | `resend` |
| `claude_model` | Model for summarization (`haiku`, `sonnet`, `opus`) | `haiku` |
| `github_repos` | Map of project keywords → GitHub repo URLs | `{}` |
| `theme` | `dark` or `light` | `dark` |
| `smtp_host` | SMTP server hostname (SMTP only) | |
| `smtp_port` | SMTP server port (SMTP only) | `587` |
| `smtp_user` | SMTP username (SMTP only) | |

### Secrets (`~/.claude/summary.env`)

Secrets are stored in a dedicated `.env` file, **not** in your shell profile. The file is created with `0600` permissions (owner-only) by `--setup`.

```bash
# ~/.claude/summary.env
RESEND_API_KEY=re_your_key_here
# or
SENDGRID_API_KEY=SG.your_key_here
# or
SMTP_PASSWORD=your_app_password
```

| Variable | Provider | Description |
|----------|----------|-------------|
| `RESEND_API_KEY` | Resend | API key from [resend.com](https://resend.com) |
| `SENDGRID_API_KEY` | SendGrid | API key from [sendgrid.com](https://sendgrid.com) |
| `SMTP_PASSWORD` | SMTP | Password or app password for SMTP auth |

**Load order:** `.env` file first, then environment variables. Env vars always take precedence (so you can override the file in CI/cron if needed).

> **Why not `.zshrc`?** Shell profiles are `644` by default (world-readable), loaded into every shell session, and easy to accidentally commit with dotfiles. A dedicated `.env` file with `0600` perms isolates secrets to where they're needed.

## CLI Flags

```
python3 claude_daily_summary.py [OPTIONS]

Options:
  --dry-run           Build email and print HTML to stdout (don't send)
  --date YYYY-MM-DD   Summarize a specific date instead of today
  --config PATH       Path to config JSON file
  --env PATH          Path to .env file with secrets
  --setup             Interactive first-time configuration
  --version           Show version
  -h, --help          Show help
```

## Security

- **Secrets in dedicated `.env` file** — not in `.zshrc` or shell profiles. Created with `0600` permissions (owner-only). Never committed to git.
- **Conversation data scrubbed** — API keys, JWTs, AWS credentials, connection strings, private keys are stripped before sending to AI or email
- **API keys stay in-process** — email is sent via Python `urllib`, not `curl`, so tokens never appear in `ps aux`
- **Logs restricted** — log files are created with `0600` permissions (owner-only)
- **Error emails are generic** — stack traces stay in local logs, never sent via email
- **No data leaves your machine unprocessed** — all conversation data passes through the secret scrubber first

## Tests

```bash
python3 -m unittest test_claude_daily_summary -v
```

58 tests covering secret scrubbing, `.env` file loading, GitHub reference extraction, HTML sanitization (XSS prevention), config loading, session extraction, and email provider selection.

## Requirements

- **Python 3.9+** (stdlib only — no pip install needed)
- **[Claude Code](https://docs.anthropic.com/en/docs/claude-code)** installed and used (creates `~/.claude/projects/`)
- **`claude` CLI** in PATH (for AI summarization)
- An email provider account (Resend free tier works)

## License

MIT
