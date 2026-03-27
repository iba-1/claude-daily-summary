#!/usr/bin/env python3
"""
Claude Daily Summary — Summarize your Claude Code conversations and email a daily digest.

Usage:
    python claude_daily_summary.py                        # Run normally
    python claude_daily_summary.py --dry-run              # Preview email without sending
    python claude_daily_summary.py --date 2026-03-25      # Summarize a specific date
    python claude_daily_summary.py --config ./my.json     # Use custom config file
    python claude_daily_summary.py --setup                # Interactive first-time setup

Requirements:
    - Claude Code installed (creates ~/.claude/projects/ with conversation logs)
    - claude CLI accessible in PATH (for AI summarization)
    - Python 3.9+ (stdlib only, no pip dependencies)

Configuration:
    Config: ~/.claude/summary-config.json  (settings, repos, theme)
    Secrets: ~/.claude/summary.env          (API keys — chmod 600)

    Secrets are loaded from the .env file first, then fall back to
    environment variables. The .env file is never committed to git.

Secrets (in .env file or environment):
    RESEND_API_KEY    — Required if using Resend provider
    SENDGRID_API_KEY  — Required if using SendGrid provider
    SMTP_PASSWORD     — Required if using SMTP provider
"""

import argparse
import json
import os
import glob
import re
import smtplib
import subprocess
import sys
import traceback
import urllib.request
import urllib.error
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from pathlib import Path

__version__ = "0.2.0"

# ── Defaults ─────────────────────────────────────────────────

DEFAULT_CONFIG_PATH = Path.home() / ".claude" / "summary-config.json"
DEFAULT_ENV_PATH = Path.home() / ".claude" / "summary.env"
CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"
LOG_DIR = Path.home() / ".claude" / "logs"
USERNAME = Path.home().name

# ── Secret Scrubbing ─────────────────────────────────────────

SECRET_PATTERNS = [
    re.compile(r"(?:api[_-]?key|token|secret|password|passwd|credential|auth)\s*[:=]\s*['\"]?[\w\-./+=]{8,}['\"]?", re.IGNORECASE),
    re.compile(r"(?:sk|pk|re|ghp|gho|ghs|github_pat)[-_][A-Za-z0-9_\-]{20,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9_\-./+=]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"-----BEGIN\s+(?:RSA\s+)?PRIVATE\s+KEY-----"),
    re.compile(r"(?:mongodb|postgres|mysql|redis)://[^\s]{10,}"),
]


def scrub_secrets(text):
    """Remove API keys, tokens, credentials from text before it leaves the machine."""
    for pattern in SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text


# ── Environment File ─────────────────────────────────────────

def load_env(env_path=None):
    """Load secrets from a .env file into os.environ.

    Only sets variables that are not already set in the environment,
    so real env vars always take precedence.

    File format: KEY=VALUE (one per line, # comments, empty lines ignored).
    Quotes around values are stripped.
    """
    path = Path(env_path) if env_path else DEFAULT_ENV_PATH
    if not path.exists():
        return

    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip("'\"")
                # Don't override existing env vars
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        pass


def write_env_file(entries, env_path=None):
    """Write secrets to a .env file with restricted permissions (0600)."""
    path = Path(env_path) if env_path else DEFAULT_ENV_PATH
    path.parent.mkdir(parents=True, exist_ok=True)

    lines = ["# Claude Daily Summary — secrets", f"# Generated {datetime.now().strftime('%Y-%m-%d')}", ""]
    for key, value in entries.items():
        lines.append(f"{key}={value}")
    lines.append("")

    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines))

    return path


# ── Configuration ────────────────────────────────────────────

def load_config(config_path=None):
    """Load config from JSON file with defaults."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    config = {
        "email_to": "",
        "email_from": "onboarding@resend.dev",
        "email_provider": "resend",
        "claude_model": "haiku",
        "github_repos": {},
        "theme": "dark",
        # SMTP-specific
        "smtp_host": "",
        "smtp_port": 587,
        "smtp_user": "",
    }
    if path.exists():
        try:
            with open(path) as f:
                config.update(json.load(f))
        except (json.JSONDecodeError, OSError) as e:
            log(f"WARN: Config load failed: {e}")
    return config


def interactive_setup():
    """Interactive first-time configuration wizard."""
    print("Claude Daily Summary — Setup\n")

    config = {}
    env_secrets = {}

    config["email_to"] = input("Recipient email address: ").strip()

    print("\nEmail provider options:")
    print("  1. Resend (recommended — free tier, simple API)")
    print("  2. SendGrid")
    print("  3. SMTP (Gmail, Outlook, etc.)")
    choice = input("Choose provider [1/2/3]: ").strip()

    if choice == "2":
        config["email_provider"] = "sendgrid"
        config["email_from"] = input("Sender email: ").strip()
        api_key = input("SendGrid API key (leave blank to set later): ").strip()
        if api_key:
            env_secrets["SENDGRID_API_KEY"] = api_key
    elif choice == "3":
        config["email_provider"] = "smtp"
        config["smtp_host"] = input("SMTP host (e.g. smtp.gmail.com): ").strip()
        config["smtp_port"] = int(input("SMTP port [587]: ").strip() or "587")
        config["smtp_user"] = input("SMTP username (your email): ").strip()
        config["email_from"] = config["smtp_user"]
        password = input("SMTP password / app password (leave blank to set later): ").strip()
        if password:
            env_secrets["SMTP_PASSWORD"] = password
    else:
        config["email_provider"] = "resend"
        config["email_from"] = "onboarding@resend.dev"
        api_key = input("Resend API key (leave blank to set later): ").strip()
        if api_key:
            env_secrets["RESEND_API_KEY"] = api_key

    print("\nGitHub repos (for clickable issue links in emails).")
    print("Enter project keyword and repo URL. Empty line to finish.")
    repos = {}
    while True:
        keyword = input("  Project keyword (e.g. my-backend): ").strip()
        if not keyword:
            break
        url = input(f"  GitHub URL for '{keyword}': ").strip()
        if url:
            repos[keyword] = url
    config["github_repos"] = repos

    config["claude_model"] = "haiku"
    config["theme"] = "dark"

    # Save config (no secrets)
    DEFAULT_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(DEFAULT_CONFIG_PATH, "w") as f:
        json.dump(config, f, indent=2)
    print(f"\nConfig saved to {DEFAULT_CONFIG_PATH}")

    # Save secrets to .env file
    if env_secrets:
        env_path = write_env_file(env_secrets)
        print(f"Secrets saved to {env_path} (permissions: 0600)")
    else:
        print(f"\nNo secrets provided. Add them later to {DEFAULT_ENV_PATH}")
        print(f"  Example: echo 'RESEND_API_KEY=re_your_key' > {DEFAULT_ENV_PATH}")
        print(f"  Then: chmod 600 {DEFAULT_ENV_PATH}")

    print("\nRun `python claude_daily_summary.py --dry-run` to test.")


# ── Logging ──────────────────────────────────────────────────

def setup_logging():
    LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)


def log(msg):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    log_file = LOG_DIR / f"daily-summary-{today}.log"
    timestamp = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
    line = f"[{timestamp}] {msg}"
    print(line)
    fd = os.open(str(log_file), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(line + "\n")


# ── Data Extraction ──────────────────────────────────────────

def get_gh_base_url(project_name, config):
    for key, url in config.get("github_repos", {}).items():
        if key in project_name.lower():
            return url
    return None


def extract_text_from_content(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


def clean_text(text):
    cleaned = re.sub(r"<[^>]+>", "", text).strip()
    cleaned = re.sub(r"Full transcript available at:.*", "", cleaned).strip()
    return cleaned


def extract_gh_references(text):
    refs = set()
    for m in re.findall(r"(?<!\w)#(\d{1,5})(?!\w)", text):
        if int(m) > 0:
            refs.add(m)
    for match in re.findall(r"github\.com/([^\s]+/(?:issues|pull)/\d+)", text):
        refs.add(match)
    for match in re.findall(r"gh (?:issue|pr) (?:close|create|view|merge)[^\n]{0,200}", text):
        refs.add(match)
    return refs


def get_sessions(target_date=None):
    """Extract sessions for a given date (default: today)."""
    if target_date is None:
        target_date = datetime.now().strftime("%Y-%m-%d")

    user_prefix = f"-Users-{USERNAME}-"
    project_dirs = glob.glob(str(CLAUDE_PROJECTS_DIR / "*/"))

    sessions = []
    for pdir in project_dirs:
        for jf in glob.glob(os.path.join(pdir, "*.jsonl")):
            # Quick pre-filter: skip files not modified recently (saves parsing old files)
            mtime = datetime.fromtimestamp(os.path.getmtime(jf))
            if abs((datetime.strptime(target_date, "%Y-%m-%d") - mtime).days) > 1:
                continue

            project = os.path.basename(pdir.rstrip("/"))
            if user_prefix in project:
                remainder = project.split(user_prefix)[-1]
            else:
                remainder = project
            parts = remainder.split("-")
            project = "-".join(parts[-3:]) if len(parts) > 3 else "-".join(parts) or project

            user_messages = []
            assistant_messages = []
            gh_references = set()
            files_modified = set()
            commands_run = []
            msg_count = 0
            first_ts_on_date = None
            last_ts_on_date = None

            try:
                with open(jf) as f:
                    for line in f:
                        try:
                            entry = json.loads(line)

                            ts = entry.get("timestamp", "")
                            # Only process messages whose timestamp falls on target_date
                            msg_date = ""
                            msg_time = ""
                            if ts:
                                try:
                                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                                    msg_date = dt.strftime("%Y-%m-%d")
                                    msg_time = dt.strftime("%H:%M")
                                except (ValueError, TypeError):
                                    pass
                            if msg_date and msg_date != target_date:
                                continue

                            msg_count += 1
                            if ts and msg_date == target_date:
                                if not first_ts_on_date:
                                    first_ts_on_date = ts
                                last_ts_on_date = ts

                            raw_content = entry.get("message", {}).get("content", "")
                            full_text = extract_text_from_content(raw_content)
                            gh_references.update(extract_gh_references(full_text))

                            if entry.get("type") == "user":
                                if entry.get("isMeta") or entry.get("toolUseResult"):
                                    continue
                                cleaned = clean_text(full_text)
                                if len(cleaned) > 5:
                                    prefix = f"[{msg_time}] " if msg_time else ""
                                    user_messages.append(prefix + scrub_secrets(cleaned[:500]))

                            elif entry.get("type") == "assistant":
                                cleaned = clean_text(full_text)
                                if len(cleaned) > 50:
                                    prefix = f"[{msg_time}] " if msg_time else ""
                                    assistant_messages.append(prefix + scrub_secrets(cleaned[:500]))

                            elif entry.get("type") == "tool_use":
                                tool_input = entry.get("data", {}).get("input", {})
                                for key in ("file_path", "path"):
                                    val = tool_input.get(key, "")
                                    if val and "/" in str(val) and not str(val).startswith("/tmp"):
                                        files_modified.add(str(val))
                                cmd = tool_input.get("command", "")
                                if cmd and any(
                                    kw in cmd
                                    for kw in ["git commit", "git push", "gh pr", "gh issue", "npm", "pytest"]
                                ):
                                    commands_run.append(scrub_secrets(cmd[:200]))

                        except (json.JSONDecodeError, KeyError):
                            pass
            except OSError:
                pass

            if msg_count > 2:
                duration = ""
                if first_ts_on_date and last_ts_on_date:
                    try:
                        t1 = datetime.fromisoformat(first_ts_on_date.replace("Z", "+00:00"))
                        t2 = datetime.fromisoformat(last_ts_on_date.replace("Z", "+00:00"))
                        mins = int((t2 - t1).total_seconds() / 60)
                        duration = f"{mins // 60}h {mins % 60}m" if mins >= 60 else f"{mins}m"
                    except (ValueError, TypeError):
                        pass

                sessions.append({
                    "project": project,
                    "messages": msg_count,
                    "duration": duration,
                    "user_messages": user_messages[:20],
                    "assistant_messages": assistant_messages[:20],
                    "gh_references": sorted(gh_references),
                    "files_modified": sorted(files_modified)[:15],
                    "commands_run": commands_run[:10],
                })

    return sessions


def build_extract_text(sessions):
    if not sessions:
        return None

    lines = []
    for i, s in enumerate(sessions, 1):
        lines.append(f"{'='*60}")
        lines.append(f"SESSION {i}: {s['project']} ({s['messages']} msgs, {s['duration']})")
        lines.append(f"{'='*60}")

        if s["gh_references"]:
            lines.append(f"\nGitHub refs: {', '.join(s['gh_references'][:30])}")
        if s["files_modified"]:
            lines.append(f"\nFiles modified: {', '.join(s['files_modified'][:10])}")
        if s["commands_run"]:
            lines.append("\nKey commands:")
            for cmd in s["commands_run"][:5]:
                lines.append(f"  $ {cmd}")

        lines.append("\nUser requests:")
        for j, msg in enumerate(s["user_messages"], 1):
            lines.append(f"  [{j}] {msg}")

        lines.append("\nAssistant responses (sampled):")
        msgs = s["assistant_messages"]
        if msgs:
            indices = sorted(set(
                [0]
                + ([len(msgs) // 4] if len(msgs) > 4 else [])
                + ([len(msgs) // 2] if len(msgs) > 2 else [])
                + ([3 * len(msgs) // 4] if len(msgs) > 4 else [])
                + ([len(msgs) - 1] if len(msgs) > 1 else [])
            ))
            for idx in indices:
                lines.append(f"  [{idx+1}/{len(msgs)}] {msgs[idx]}")
        lines.append("")

    return "\n".join(lines)


# ── AI Summarization ─────────────────────────────────────────

def summarize_with_claude(extract_text, config):
    model = config.get("claude_model", "haiku")

    prompt = f"""You are writing a detailed daily work digest for a developer.
Analyze these Claude Code sessions and produce a JSON object with two fields.

IMPORTANT: Messages include [HH:MM] timestamps. Use these to understand the chronological flow of work within each session. Only describe work that happened on the target date — ignore any references to prior days.

1. "tldr": an array of short bullet-point strings (1 line each) summarizing the entire day's highlights. Max 5-6 bullets. Focus on the most impactful outcomes.

2. "sessions": an array where each element represents one session with:
   - "project": project name (string)
   - "duration": session duration (string)
   - "time_range": start and end time of today's activity, e.g. "09:15 – 12:30" (string)
   - "headline": a 2-line summary — concise but informative (string)
   - "details": a detailed 4-8 sentence paragraph covering what was done, how, and why. Describe the work chronologically using the timestamps. Be specific — mention function names, file names, architectural decisions. (string)
   - "gh_issues": array of objects with "number" (string, just digits) and "action" (string: "closed", "created PR", "triaged", "worked on", "referenced", "reviewed")
   - "files": array of key files modified (strings, short relative paths)
   - "decisions": array of key decisions made (strings)
   - "status": "completed" or "in-progress" (string)

Output ONLY valid JSON, nothing else. No markdown fences. No commentary.

Session data:

{extract_text}"""

    try:
        result = subprocess.run(
            ["claude", "-p", "--model", model],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode == 0 and result.stdout.strip():
            output = result.stdout.strip()
            output = re.sub(r"^```(?:json)?\s*", "", output)
            output = re.sub(r"\s*```$", "", output)
            return json.loads(output)
        else:
            log(f"WARN: claude CLI code {result.returncode}")
            return None
    except json.JSONDecodeError as e:
        log(f"WARN: JSON parse failed: {e}")
        return None
    except subprocess.TimeoutExpired:
        log("WARN: claude CLI timed out")
        return None
    except FileNotFoundError:
        log("ERROR: claude CLI not found in PATH. Install Claude Code first.")
        return None


# ── Email Providers ──────────────────────────────────────────

def send_resend(subject, html_body, config):
    api_key = os.environ.get("RESEND_API_KEY")
    if not api_key:
        log("ERROR: RESEND_API_KEY not set")
        return False

    payload = json.dumps({
        "from": config.get("email_from", "onboarding@resend.dev"),
        "to": [config["email_to"]],
        "subject": subject,
        "html": html_body,
    }).encode()

    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": f"claude-daily-summary/{__version__}",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode())
            log(f"Resend OK: id={body.get('id', 'unknown')}")
            return True
    except urllib.error.HTTPError as e:
        log(f"Resend HTTP {e.code}: {e.read().decode()[:200]}")
        return False
    except (urllib.error.URLError, TimeoutError) as e:
        log(f"Resend error: {e}")
        return False


def send_sendgrid(subject, html_body, config):
    api_key = os.environ.get("SENDGRID_API_KEY")
    if not api_key:
        log("ERROR: SENDGRID_API_KEY not set")
        return False

    payload = json.dumps({
        "personalizations": [{"to": [{"email": config["email_to"]}]}],
        "from": {"email": config.get("email_from", "noreply@example.com")},
        "subject": subject,
        "content": [{"type": "text/html", "value": html_body}],
    }).encode()

    req = urllib.request.Request(
        "https://api.sendgrid.com/v3/mail/send",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": f"claude-daily-summary/{__version__}",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            log(f"SendGrid OK: status {resp.status}")
            return True
    except urllib.error.HTTPError as e:
        log(f"SendGrid HTTP {e.code}: {e.read().decode()[:200]}")
        return False
    except (urllib.error.URLError, TimeoutError) as e:
        log(f"SendGrid error: {e}")
        return False


def send_smtp(subject, html_body, config):
    password = os.environ.get("SMTP_PASSWORD")
    if not password:
        log("ERROR: SMTP_PASSWORD not set")
        return False

    host = config.get("smtp_host", "")
    port = config.get("smtp_port", 587)
    user = config.get("smtp_user", "")
    sender = config.get("email_from", user)

    if not host or not user:
        log("ERROR: smtp_host and smtp_user required in config")
        return False

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = config["email_to"]
    msg.attach(MIMEText(html_body, "html"))

    try:
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.starttls()
            server.login(user, password)
            server.sendmail(sender, [config["email_to"]], msg.as_string())
        log("SMTP OK: email sent")
        return True
    except smtplib.SMTPException as e:
        log(f"SMTP error: {e}")
        return False
    except (OSError, TimeoutError) as e:
        log(f"SMTP connection error: {e}")
        return False


EMAIL_PROVIDERS = {
    "resend": send_resend,
    "sendgrid": send_sendgrid,
    "smtp": send_smtp,
}


def send_email(subject, html_body, config):
    provider = config.get("email_provider", "resend")
    sender = EMAIL_PROVIDERS.get(provider)
    if not sender:
        log(f"ERROR: Unknown email provider '{provider}'. Options: {', '.join(EMAIL_PROVIDERS)}")
        return False
    if not config.get("email_to"):
        log("ERROR: No email_to in config. Run --setup or edit config.")
        return False
    return sender(subject, html_body, config)


# ── HTML Builder ─────────────────────────────────────────────

THEMES = {
    "dark": {
        "bg": "#0d1117", "card": "#161b22", "card_inner": "#1c2128",
        "border": "#30363d", "border_light": "#3d444d",
        "text": "#e6edf3", "text_mid": "#c9d1d9", "text_secondary": "#8b949e",
        "accent": "#58a6ff", "green": "#3fb950", "orange": "#d29922",
        "purple": "#bc8cff", "tag_bg": "#1f2937",
        "issue_bg": "#122d42", "tldr_bg": "#0f1d2e", "tldr_border": "#1f3d5c",
    },
    "light": {
        "bg": "#ffffff", "card": "#f6f8fa", "card_inner": "#f0f2f5",
        "border": "#d0d7de", "border_light": "#c5ccd3",
        "text": "#1f2328", "text_mid": "#424a53", "text_secondary": "#656d76",
        "accent": "#0969da", "green": "#1a7f37", "orange": "#9a6700",
        "purple": "#8250df", "tag_bg": "#eef1f5",
        "issue_bg": "#ddf4ff", "tldr_bg": "#ddf4ff", "tldr_border": "#b6e3ff",
    },
}


def gh_issue_pill(number, action, base_url, T):
    action_colors = {
        "closed": T["green"], "created PR": T["purple"], "merged": T["green"],
        "triaged": T["orange"], "reviewed": T["accent"], "worked on": T["accent"],
        "referenced": T["text_secondary"],
    }
    color = action_colors.get(action, T["text_secondary"])
    num_clean = re.sub(r"\D", "", str(number))

    if base_url and num_clean:
        href = f"{base_url}/issues/{num_clean}"
        link = f'<a href="{href}" style="color:{T["accent"]};text-decoration:none;" target="_blank">#{escape(num_clean)}</a>'
    else:
        link = f'<span style="color:{T["accent"]};">#{escape(num_clean)}</span>'

    return f'''<span style="display:inline-block;margin:3px 6px 3px 0;padding:4px 10px;
        background:{T['issue_bg']};border:1px solid {T['border']};
        border-radius:14px;font-size:12px;line-height:1.4;">
        {link}
        <span style="color:{color};font-size:11px;margin-left:5px;">{escape(action)}</span>
    </span>'''


def section_label(text, T):
    return f'''<div style="font-size:10px;font-weight:600;text-transform:uppercase;
        letter-spacing:0.8px;color:{T['text_secondary']};margin-bottom:8px;
        margin-top:16px;">{text}</div>'''


def build_html_email(summary_data, sessions, target_date, config):
    T = THEMES.get(config.get("theme", "dark"), THEMES["dark"])

    tldr_items = []
    session_items = []

    if summary_data and isinstance(summary_data, dict):
        tldr_items = summary_data.get("tldr", [])
        session_items = summary_data.get("sessions", [])
    elif summary_data and isinstance(summary_data, list):
        session_items = summary_data

    if not session_items:
        for s in sessions:
            session_items.append({
                "project": s["project"], "duration": s["duration"],
                "headline": s["user_messages"][0][:150] if s["user_messages"] else "No description",
                "details": " ".join(s["user_messages"][:5])[:500] if s["user_messages"] else "",
                "gh_issues": [{"number": r, "action": "referenced"} for r in s["gh_references"][:10]],
                "files": [f.split("/")[-1] for f in s["files_modified"][:10]],
                "decisions": [], "status": "completed",
            })
        if not tldr_items:
            tldr_items = [
                f"{s['project']}: {s['user_messages'][0][:80]}" if s["user_messages"] else s["project"]
                for s in sessions[:6]
            ]

    projects = {}
    for item in session_items:
        projects.setdefault(item.get("project", "Unknown"), []).append(item)

    total_sessions = sum(len(v) for v in projects.values())
    total_issues = sum(len(item.get("gh_issues", [])) for item in session_items)

    # TL;DR
    tldr_html = ""
    if tldr_items:
        bullets = "".join(
            f'''<tr><td style="padding:0 8px 6px 0;vertical-align:top;color:{T['accent']};font-size:14px;">&#x2022;</td>
                <td style="padding:0 0 6px 0;color:{T['text_mid']};font-size:13px;line-height:1.5;">{escape(str(b))}</td></tr>'''
            for b in tldr_items[:6]
        )
        tldr_html = f'''
        <div style="margin-bottom:24px;padding:16px 20px;background:{T['tldr_bg']};
            border:1px solid {T['tldr_border']};border-radius:10px;">
            <div style="font-size:13px;font-weight:700;color:{T['accent']};
                margin-bottom:12px;letter-spacing:0.3px;">&#x26A1; TL;DR</div>
            <table style="border-collapse:collapse;width:100%;">{bullets}</table>
        </div>'''

    # Project sections
    project_sections = ""
    for proj, items in projects.items():
        base_url = get_gh_base_url(proj, config)
        sessions_html = ""

        for item in items:
            duration = item.get("duration", "")
            status = item.get("status", "completed")
            status_color = T["green"] if status == "completed" else T["orange"]
            status_label = "\u2713 Completed" if status == "completed" else "\u25CB In Progress"
            headline = escape(item.get("headline", ""))
            details = escape(item.get("details", ""))

            gh_html = ""
            if item.get("gh_issues"):
                pills = "".join(gh_issue_pill(i.get("number", ""), i.get("action", "referenced"), base_url, T) for i in item["gh_issues"][:12])
                gh_html = f"{section_label('GitHub Activity', T)}<div>{pills}</div>"

            files_html = ""
            if item.get("files"):
                tags = "".join(
                    f'''<code style="display:inline-block;margin:3px 6px 3px 0;padding:3px 8px;
                        background:{T['tag_bg']};border:1px solid {T['border']};border-radius:4px;
                        font-size:11px;color:{T['text_secondary']};font-family:'SF Mono',Consolas,monospace;">{escape(f)}</code>'''
                    for f in item["files"][:10]
                )
                files_html = f"{section_label('Files Modified', T)}<div>{tags}</div>"

            dec_html = ""
            if item.get("decisions"):
                dec_items = "".join(
                    f'<li style="margin-bottom:5px;color:{T["text_mid"]};font-size:12px;line-height:1.5;">{escape(d)}</li>'
                    for d in item["decisions"][:5]
                )
                dec_html = f'{section_label("Key Decisions", T)}<ul style="margin:0;padding-left:16px;">{dec_items}</ul>'

            sessions_html += f'''
            <div style="padding:20px;background:{T['card']};border:1px solid {T['border']};
                border-radius:10px;margin-bottom:16px;">
                <table style="width:100%;border-collapse:collapse;margin-bottom:14px;">
                <tr>
                    <td style="padding:0;"><span style="color:{status_color};font-size:12px;font-weight:600;">{status_label}</span></td>
                    <td style="padding:0;text-align:right;"><span style="color:{T['text_secondary']};font-size:12px;">\U0001f552 {escape(item.get("time_range", duration) if item.get("time_range") else duration)}{f" ({escape(duration)})" if item.get("time_range") and duration else ""}</span></td>
                </tr></table>
                <div style="color:{T['text']};font-size:15px;font-weight:600;line-height:1.5;margin-bottom:12px;">{headline}</div>
                <div style="color:{T['text_mid']};font-size:13px;line-height:1.7;padding:14px 16px;
                    background:{T['card_inner']};border-radius:8px;border-left:3px solid {T['border_light']};">{details}</div>
                {gh_html}{files_html}{dec_html}
            </div>'''

        repo_link = f'<a href="{base_url}" style="color:{T["text_secondary"]};font-size:11px;text-decoration:none;" target="_blank">\U0001f517 repo</a>' if base_url else ""

        project_sections += f'''
        <div style="margin-bottom:28px;">
            <table style="width:100%;border-collapse:collapse;margin-bottom:14px;padding-bottom:10px;border-bottom:2px solid {T['border']};">
            <tr>
                <td style="padding:0;">
                    <span style="font-size:18px;vertical-align:middle;">\U0001f4c1</span>
                    <span style="font-size:17px;font-weight:700;color:{T['text']};vertical-align:middle;margin-left:6px;">{escape(proj)}</span>
                    <span style="display:inline-block;margin-left:10px;padding:3px 10px;background:{T['tag_bg']};border-radius:12px;font-size:11px;color:{T['text_secondary']};vertical-align:middle;">{len(items)} session{"s" if len(items) > 1 else ""}</span>
                </td>
                <td style="padding:0;text-align:right;">{repo_link}</td>
            </tr></table>
            {sessions_html}
        </div>'''

    return f'''<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background:{T['bg']};font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased;">
<div style="max-width:640px;margin:0 auto;padding:32px 20px;">
    <div style="text-align:center;margin-bottom:28px;">
        <div style="font-size:11px;text-transform:uppercase;letter-spacing:1.5px;color:{T['text_secondary']};margin-bottom:6px;">Daily Development Report</div>
        <div style="font-size:26px;font-weight:800;color:{T['text']};letter-spacing:-0.3px;">Claude Code Summary</div>
        <div style="font-size:14px;color:{T['text_secondary']};margin-top:6px;">{target_date}</div>
    </div>
    <table style="width:100%;border-collapse:collapse;margin-bottom:24px;">
    <tr>
        <td style="width:33%;text-align:center;padding:14px 0;background:{T['card']};border:1px solid {T['border']};border-radius:10px 0 0 10px;border-right:none;">
            <div style="font-size:22px;font-weight:800;color:{T['accent']};">{len(projects)}</div>
            <div style="font-size:10px;color:{T['text_secondary']};margin-top:2px;text-transform:uppercase;letter-spacing:0.5px;">Projects</div></td>
        <td style="width:34%;text-align:center;padding:14px 0;background:{T['card']};border:1px solid {T['border']};border-left:none;border-right:none;">
            <div style="font-size:22px;font-weight:800;color:{T['accent']};">{total_sessions}</div>
            <div style="font-size:10px;color:{T['text_secondary']};margin-top:2px;text-transform:uppercase;letter-spacing:0.5px;">Sessions</div></td>
        <td style="width:33%;text-align:center;padding:14px 0;background:{T['card']};border:1px solid {T['border']};border-radius:0 10px 10px 0;border-left:none;">
            <div style="font-size:22px;font-weight:800;color:{T['accent']};">{total_issues}</div>
            <div style="font-size:10px;color:{T['text_secondary']};margin-top:2px;text-transform:uppercase;letter-spacing:0.5px;">Issues</div></td>
    </tr></table>
    {tldr_html}
    {project_sections}
    <div style="text-align:center;margin-top:36px;padding-top:20px;border-top:1px solid {T['border']};">
        <div style="font-size:11px;color:{T['text_secondary']};line-height:1.6;">
            Automatically generated by <a href="https://github.com/iba-1/claude-daily-summary" style="color:{T['accent']};text-decoration:none;">claude-daily-summary</a><br>
            Summaries powered by Claude</div>
    </div>
</div></body></html>'''


# ── Main ─────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Summarize daily Claude Code conversations and email a digest.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Example:\n  python claude_daily_summary.py --dry-run\n  python claude_daily_summary.py --date 2026-03-25",
    )
    parser.add_argument("--dry-run", action="store_true", help="Build email and print HTML to stdout, don't send")
    parser.add_argument("--date", type=str, default=None, help="Summarize a specific date (YYYY-MM-DD)")
    parser.add_argument("--config", type=str, default=None, help="Path to config JSON file")
    parser.add_argument("--env", type=str, default=None, help="Path to .env file with secrets")
    parser.add_argument("--setup", action="store_true", help="Interactive first-time setup")
    parser.add_argument("--version", action="version", version=f"claude-daily-summary {__version__}")
    args = parser.parse_args()

    if args.setup:
        interactive_setup()
        return

    setup_logging()
    load_env(args.env)  # Load secrets from .env before anything else
    config = load_config(args.config)
    target_date = args.date or datetime.now().strftime("%Y-%m-%d")
    subject = f"\U0001f4cb Claude Code Summary \u2014 {target_date}"

    if not CLAUDE_PROJECTS_DIR.exists():
        print(f"ERROR: Claude Code projects directory not found at {CLAUDE_PROJECTS_DIR}")
        print("Make sure Claude Code is installed and has been used at least once.")
        sys.exit(1)

    try:
        log(f"Extracting sessions for {target_date}...")
        sessions = get_sessions(target_date)
        log(f"Found {len(sessions)} sessions")

        if not sessions:
            html = build_html_email(None, [], target_date, config)
            log("No sessions found")
        else:
            extract_text = build_extract_text(sessions)
            log(f"Extract: {len(extract_text)} chars")
            log("AI summarization...")
            summary_data = summarize_with_claude(extract_text, config)

            if summary_data:
                s = summary_data.get("sessions", summary_data) if isinstance(summary_data, dict) else summary_data
                log(f"AI: {len(s) if isinstance(s, list) else '?'} sessions")
                html = build_html_email(summary_data, sessions, target_date, config)
            else:
                log("AI failed, using fallback")
                html = build_html_email(None, sessions, target_date, config)

    except Exception as e:
        log(f"ERROR: {e}")
        log(traceback.format_exc())
        html = (
            "<html><body style='font-family:sans-serif;padding:20px;'>"
            "<h2>Daily summary encountered an error</h2>"
            "<p>Check local logs at <code>~/.claude/logs/</code> for details.</p>"
            "</body></html>"
        )

    if args.dry_run:
        print(html)
        log("Dry run — email not sent")
        return

    log(f"Sending: {subject}")
    if send_email(subject, html, config):
        log("Sent!")
    else:
        log("FAILED!")
        sys.exit(1)


if __name__ == "__main__":
    main()
