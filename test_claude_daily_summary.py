#!/usr/bin/env python3
"""Tests for claude_daily_summary.py — run with: python -m unittest test_claude_daily_summary -v"""

import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import claude_daily_summary as cds


class TestScrubSecrets(unittest.TestCase):
    def test_scrubs_api_key_assignment(self):
        self.assertIn("[REDACTED]", cds.scrub_secrets('api_key = "xk_fake_abc123def456ghi789jkl"'))

    def test_scrubs_bearer_token(self):
        # Fake bearer token for testing
        fake_bearer = "Bearer " + "a1b2c3d4e5f6" * 3
        self.assertIn("[REDACTED]", cds.scrub_secrets(f"Authorization: {fake_bearer}"))

    def test_scrubs_aws_key(self):
        # Fake AWS key pattern (AKIA + 16 uppercase alphanumeric)
        fake_aws = "AKIA" + "X" * 16
        self.assertIn("[REDACTED]", cds.scrub_secrets(f"aws_key = {fake_aws}"))

    def test_scrubs_jwt(self):
        # Construct a fake JWT-like pattern (base64url.base64url)
        fake_jwt = "eyJmYWtlIjoiand0In0.eyJmYWtlIjoicGF5bG9hZCJ9"
        result = cds.scrub_secrets(f"token: {fake_jwt}")
        self.assertNotIn("eyJ", result)

    def test_scrubs_connection_string(self):
        self.assertNotIn("postgres://", cds.scrub_secrets("DATABASE_URL=postgres://user:pass@host:5432/db"))

    def test_scrubs_private_key(self):
        self.assertNotIn("PRIVATE KEY", cds.scrub_secrets("-----BEGIN RSA PRIVATE KEY-----\nMIIEow..."))

    def test_scrubs_github_pat(self):
        fake_pat = "ghp_" + "F" * 36
        self.assertNotIn("ghp_", cds.scrub_secrets(fake_pat))

    def test_scrubs_resend_key(self):
        fake_resend = "re_" + "FaKeKeY" * 5
        self.assertNotIn("re_FaKe", cds.scrub_secrets(f"RESEND_API_KEY={fake_resend}"))

    def test_preserves_normal_text(self):
        text = "Fixed the login bug in auth.py and deployed to staging"
        self.assertEqual(cds.scrub_secrets(text), text)

    def test_preserves_short_hash(self):
        text = "git commit abc123"
        self.assertEqual(cds.scrub_secrets(text), text)


class TestExtractGhReferences(unittest.TestCase):
    def test_extracts_issue_number(self):
        refs = cds.extract_gh_references("Fixed #123 and #456")
        self.assertIn("123", refs)
        self.assertIn("456", refs)

    def test_ignores_css_hex_color(self):
        refs = cds.extract_gh_references("color: #161b22; background: #0d1117;")
        # 161b22 is not all digits, so #161 would be extracted only if b22 doesn't block it
        # The key test: ensure we don't get nonsense numbers from hex colors
        for r in refs:
            self.assertTrue(r.isdigit(), f"Non-digit ref found: {r}")

    def test_extracts_with_word_boundary(self):
        self.assertIn("42", cds.extract_gh_references("issue #42 is done"))

    def test_ignores_number_over_5_digits(self):
        refs = cds.extract_gh_references("code #123456 should not match")
        self.assertNotIn("123456", refs)

    def test_extracts_github_url(self):
        refs = cds.extract_gh_references("see github.com/org/repo/issues/789")
        self.assertIn("org/repo/issues/789", refs)

    def test_extracts_gh_cli_command(self):
        refs = cds.extract_gh_references("ran: gh issue close 42 --reason completed")
        self.assertTrue(any("gh issue close" in r for r in refs))

    def test_empty_text(self):
        self.assertEqual(cds.extract_gh_references(""), set())


class TestExtractTextFromContent(unittest.TestCase):
    def test_string_content(self):
        self.assertEqual(cds.extract_text_from_content("hello world"), "hello world")

    def test_list_content_with_text_block(self):
        content = [{"type": "text", "text": "hello"}, {"type": "tool_result", "content": "..."}]
        self.assertEqual(cds.extract_text_from_content(content), "hello")

    def test_empty_list(self):
        self.assertEqual(cds.extract_text_from_content([]), "")

    def test_none_content(self):
        self.assertEqual(cds.extract_text_from_content(None), "")

    def test_multiple_text_blocks(self):
        content = [{"type": "text", "text": "first"}, {"type": "text", "text": "second"}]
        result = cds.extract_text_from_content(content)
        self.assertIn("first", result)
        self.assertIn("second", result)


class TestCleanText(unittest.TestCase):
    def test_strips_html_tags(self):
        self.assertEqual(cds.clean_text("<b>hello</b>"), "hello")

    def test_strips_transcript_line(self):
        text = "some text\nFull transcript available at: /tmp/foo/bar.txt\nmore text"
        result = cds.clean_text(text)
        self.assertNotIn("transcript", result)
        self.assertIn("some text", result)

    def test_preserves_plain_text(self):
        self.assertEqual(cds.clean_text("just normal text"), "just normal text")

    def test_strips_nested_tags(self):
        self.assertIn("content", cds.clean_text("<div><span>content</span></div>"))


class TestLoadConfig(unittest.TestCase):
    def test_loads_valid_config(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump({"email_to": "test@example.com", "theme": "light"}, f)
            f.flush()
            config = cds.load_config(f.name)
            self.assertEqual(config["email_to"], "test@example.com")
            self.assertEqual(config["theme"], "light")
            self.assertEqual(config["email_provider"], "resend")
        os.unlink(f.name)

    def test_returns_defaults_for_missing_file(self):
        config = cds.load_config("/nonexistent/path.json")
        self.assertEqual(config["email_provider"], "resend")
        self.assertEqual(config["claude_model"], "haiku")

    def test_returns_defaults_for_invalid_json(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            f.write("not json{{{")
            f.flush()
            config = cds.load_config(f.name)
            self.assertEqual(config["email_provider"], "resend")
        os.unlink(f.name)


class TestLoadEnv(unittest.TestCase):
    def test_loads_env_file(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".env", delete=False) as f:
            f.write("TEST_CDS_VAR=hello_world\n")
            f.flush()
            # Ensure not already set
            os.environ.pop("TEST_CDS_VAR", None)
            cds.load_env(f.name)
            self.assertEqual(os.environ.get("TEST_CDS_VAR"), "hello_world")
            del os.environ["TEST_CDS_VAR"]
        os.unlink(f.name)

    def test_strips_quotes(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".env", delete=False) as f:
            f.write('TEST_CDS_QUOTED="some_value"\n')
            f.flush()
            os.environ.pop("TEST_CDS_QUOTED", None)
            cds.load_env(f.name)
            self.assertEqual(os.environ.get("TEST_CDS_QUOTED"), "some_value")
            del os.environ["TEST_CDS_QUOTED"]
        os.unlink(f.name)

    def test_skips_comments_and_blanks(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".env", delete=False) as f:
            f.write("# comment\n\nTEST_CDS_REAL=yes\n")
            f.flush()
            os.environ.pop("TEST_CDS_REAL", None)
            cds.load_env(f.name)
            self.assertEqual(os.environ.get("TEST_CDS_REAL"), "yes")
            del os.environ["TEST_CDS_REAL"]
        os.unlink(f.name)

    def test_does_not_override_existing(self):
        os.environ["TEST_CDS_EXIST"] = "original"
        with tempfile.NamedTemporaryFile(mode="w", suffix=".env", delete=False) as f:
            f.write("TEST_CDS_EXIST=overridden\n")
            f.flush()
            cds.load_env(f.name)
            self.assertEqual(os.environ["TEST_CDS_EXIST"], "original")
            del os.environ["TEST_CDS_EXIST"]
        os.unlink(f.name)

    def test_missing_file_is_noop(self):
        cds.load_env("/nonexistent/file.env")  # Should not raise

    def test_handles_single_quotes(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".env", delete=False) as f:
            f.write("TEST_CDS_SQ='single_quoted'\n")
            f.flush()
            os.environ.pop("TEST_CDS_SQ", None)
            cds.load_env(f.name)
            self.assertEqual(os.environ.get("TEST_CDS_SQ"), "single_quoted")
            del os.environ["TEST_CDS_SQ"]
        os.unlink(f.name)


class TestWriteEnvFile(unittest.TestCase):
    def test_writes_with_restricted_perms(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "test.env"
            cds.write_env_file({"MY_KEY": "my_value"}, str(path))
            self.assertTrue(path.exists())
            # Check permissions (owner read/write only)
            mode = oct(path.stat().st_mode)[-3:]
            self.assertEqual(mode, "600")
            content = path.read_text()
            self.assertIn("MY_KEY=my_value", content)

    def test_writes_multiple_entries(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "test.env"
            cds.write_env_file({"A": "1", "B": "2"}, str(path))
            content = path.read_text()
            self.assertIn("A=1", content)
            self.assertIn("B=2", content)


class TestGetGhBaseUrl(unittest.TestCase):
    def test_matches_keyword(self):
        config = {"github_repos": {"my-api": "https://github.com/org/my-api"}}
        self.assertEqual(cds.get_gh_base_url("my-api", config), "https://github.com/org/my-api")

    def test_partial_match(self):
        config = {"github_repos": {"backend": "https://github.com/org/backend"}}
        self.assertEqual(cds.get_gh_base_url("speakart-backend-api", config), "https://github.com/org/backend")

    def test_no_match(self):
        config = {"github_repos": {"backend": "https://github.com/org/backend"}}
        self.assertIsNone(cds.get_gh_base_url("frontend", config))

    def test_empty_repos(self):
        self.assertIsNone(cds.get_gh_base_url("anything", {"github_repos": {}}))

    def test_case_insensitive(self):
        config = {"github_repos": {"myapp": "https://github.com/org/myapp"}}
        self.assertEqual(cds.get_gh_base_url("MyApp-Service", config), "https://github.com/org/myapp")


class TestGetSessions(unittest.TestCase):
    def _make_jsonl(self, tmpdir, project_name, entries):
        pdir = Path(tmpdir) / f"-Users-testuser-{project_name}"
        pdir.mkdir(parents=True, exist_ok=True)
        jf = pdir / "test-session.jsonl"
        with open(jf, "w") as f:
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
        return jf

    def test_extracts_user_messages(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            today = datetime.now().strftime("%Y-%m-%d")
            entries = [
                {"type": "user", "message": {"content": "Fix the login bug"}, "timestamp": f"{today}T10:00:00Z"},
                {"type": "assistant", "message": {"content": "I'll fix the login bug in auth.py by checking the session token."}, "timestamp": f"{today}T10:01:00Z"},
                {"type": "user", "message": {"content": "Also check issue #42"}, "timestamp": f"{today}T10:02:00Z"},
            ]
            self._make_jsonl(tmpdir, "my-project", entries)

            with patch.object(cds, "CLAUDE_PROJECTS_DIR", Path(tmpdir)):
                with patch.object(cds, "USERNAME", "testuser"):
                    sessions = cds.get_sessions(today)

            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0]["project"], "my-project")
            self.assertEqual(sessions[0]["messages"], 3)
            self.assertIn("Fix the login bug", sessions[0]["user_messages"][0])
            self.assertIn("42", sessions[0]["gh_references"])

    def test_skips_meta_messages(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            today = datetime.now().strftime("%Y-%m-%d")
            entries = [
                {"type": "user", "isMeta": True, "message": {"content": "system stuff"}, "timestamp": f"{today}T10:00:00Z"},
                {"type": "user", "message": {"content": "real message"}, "timestamp": f"{today}T10:01:00Z"},
                {"type": "user", "toolUseResult": {"success": True}, "message": {"content": "tool result"}, "timestamp": f"{today}T10:02:00Z"},
            ]
            self._make_jsonl(tmpdir, "proj", entries)

            with patch.object(cds, "CLAUDE_PROJECTS_DIR", Path(tmpdir)):
                with patch.object(cds, "USERNAME", "testuser"):
                    sessions = cds.get_sessions(today)

            self.assertEqual(len(sessions), 1)
            self.assertEqual(len(sessions[0]["user_messages"]), 1)
            self.assertIn("real message", sessions[0]["user_messages"][0])

    def test_scrubs_secrets_in_messages(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            today = datetime.now().strftime("%Y-%m-%d")
            # Use a pattern that matches SECRET_PATTERNS: "token = <long_value>"
            fake_secret = "supersecretvalue12345678"
            entries = [
                {"type": "user", "message": {"content": f"Set token = {fake_secret}"}, "timestamp": f"{today}T10:00:00Z"},
                {"type": "assistant", "message": {"content": f"I see the token = {fake_secret}, let me use it for auth."}, "timestamp": f"{today}T10:01:00Z"},
                {"type": "user", "message": {"content": "ok thanks"}, "timestamp": f"{today}T10:02:00Z"},
            ]
            self._make_jsonl(tmpdir, "proj", entries)

            with patch.object(cds, "CLAUDE_PROJECTS_DIR", Path(tmpdir)):
                with patch.object(cds, "USERNAME", "testuser"):
                    sessions = cds.get_sessions(today)

            for msg in sessions[0]["user_messages"] + sessions[0]["assistant_messages"]:
                self.assertNotIn(fake_secret, msg)

    def test_calculates_duration(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            today = datetime.now().strftime("%Y-%m-%d")
            entries = [
                {"type": "user", "message": {"content": "start work"}, "timestamp": f"{today}T10:00:00Z"},
                {"type": "assistant", "message": {"content": "Starting to work on the feature now, this is a long response."}, "timestamp": f"{today}T10:30:00Z"},
                {"type": "user", "message": {"content": "end work"}, "timestamp": f"{today}T11:15:00Z"},
            ]
            self._make_jsonl(tmpdir, "proj", entries)

            with patch.object(cds, "CLAUDE_PROJECTS_DIR", Path(tmpdir)):
                with patch.object(cds, "USERNAME", "testuser"):
                    sessions = cds.get_sessions(today)

            self.assertEqual(sessions[0]["duration"], "1h 15m")

    def test_excludes_sessions_from_other_dates(self):
        """Sessions whose timestamps fall on a different date should not appear."""
        with tempfile.TemporaryDirectory() as tmpdir:
            today = datetime.now().strftime("%Y-%m-%d")
            yesterday = "2026-03-26"
            entries = [
                {"type": "user", "message": {"content": "old work"}, "timestamp": f"{yesterday}T10:00:00Z"},
                {"type": "assistant", "message": {"content": "I did the old work, here is a detailed response about it."}, "timestamp": f"{yesterday}T10:30:00Z"},
                {"type": "user", "message": {"content": "more old work"}, "timestamp": f"{yesterday}T11:00:00Z"},
            ]
            self._make_jsonl(tmpdir, "proj", entries)

            with patch.object(cds, "CLAUDE_PROJECTS_DIR", Path(tmpdir)):
                with patch.object(cds, "USERNAME", "testuser"):
                    sessions = cds.get_sessions(today)

            self.assertEqual(len(sessions), 0)


class TestBuildExtractText(unittest.TestCase):
    def test_formats_sessions(self):
        sessions = [{
            "project": "my-app", "messages": 10, "duration": "30m",
            "user_messages": ["Fix the bug"], "assistant_messages": ["I fixed it by updating the handler."],
            "gh_references": ["42"], "files_modified": ["src/app.py"], "commands_run": ["git commit -m 'fix'"],
        }]
        result = cds.build_extract_text(sessions)
        self.assertIn("my-app", result)
        self.assertIn("Fix the bug", result)
        self.assertIn("42", result)

    def test_returns_none_for_empty(self):
        self.assertIsNone(cds.build_extract_text([]))


class TestBuildHtmlEmail(unittest.TestCase):
    def test_contains_project_name(self):
        sessions = [{
            "project": "test-proj", "messages": 5, "duration": "10m",
            "user_messages": ["did stuff"], "assistant_messages": [],
            "gh_references": [], "files_modified": [], "commands_run": [],
        }]
        config = {"theme": "dark", "github_repos": {}}
        html = cds.build_html_email(None, sessions, "2026-03-26", config)
        self.assertIn("test-proj", html)

    def test_contains_tldr_from_summary(self):
        summary = {
            "tldr": ["Built the login feature", "Fixed 3 bugs"],
            "sessions": [{
                "project": "app", "duration": "1h", "headline": "Login feature",
                "details": "Built it.", "gh_issues": [], "files": [],
                "decisions": [], "status": "completed",
            }],
        }
        config = {"theme": "dark", "github_repos": {}}
        html = cds.build_html_email(summary, [], "2026-03-26", config)
        self.assertIn("Built the login feature", html)
        self.assertIn("TL;DR", html)

    def test_light_theme(self):
        sessions = [{
            "project": "p", "messages": 5, "duration": "10m",
            "user_messages": ["x"], "assistant_messages": [],
            "gh_references": [], "files_modified": [], "commands_run": [],
        }]
        config = {"theme": "light", "github_repos": {}}
        html = cds.build_html_email(None, sessions, "2026-03-26", config)
        self.assertIn("#ffffff", html)

    def test_escapes_html_in_content(self):
        summary = {
            "tldr": ['<script>alert("xss")</script>'],
            "sessions": [{
                "project": "app", "duration": "1h", "headline": '<img onerror="alert(1)">',
                "details": "Normal.", "gh_issues": [], "files": [],
                "decisions": [], "status": "completed",
            }],
        }
        config = {"theme": "dark", "github_repos": {}}
        html = cds.build_html_email(summary, [], "2026-03-26", config)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn('<img onerror', html)

    def test_clickable_github_links(self):
        summary = {
            "tldr": ["Fixed bugs"],
            "sessions": [{
                "project": "my-api", "duration": "1h", "headline": "Bug fixes",
                "details": "Fixed stuff.", "gh_issues": [{"number": "42", "action": "closed"}],
                "files": [], "decisions": [], "status": "completed",
            }],
        }
        config = {"theme": "dark", "github_repos": {"my-api": "https://github.com/org/my-api"}}
        html = cds.build_html_email(summary, [], "2026-03-26", config)
        self.assertIn('href="https://github.com/org/my-api/issues/42"', html)


class TestSendEmail(unittest.TestCase):
    def test_unknown_provider_fails(self):
        config = {"email_provider": "pigeon", "email_to": "test@example.com"}
        self.assertFalse(cds.send_email("subject", "<p>body</p>", config))

    def test_missing_email_to_fails(self):
        config = {"email_provider": "resend", "email_to": ""}
        self.assertFalse(cds.send_email("subject", "<p>body</p>", config))


class TestGhIssuePill(unittest.TestCase):
    def test_renders_clickable_link(self):
        T = cds.THEMES["dark"]
        html = cds.gh_issue_pill("42", "closed", "https://github.com/org/repo", T)
        self.assertIn('href="https://github.com/org/repo/issues/42"', html)
        self.assertIn("#42", html)
        self.assertIn("closed", html)

    def test_renders_without_base_url(self):
        T = cds.THEMES["dark"]
        html = cds.gh_issue_pill("99", "referenced", None, T)
        self.assertNotIn("href", html)
        self.assertIn("#99", html)

    def test_strips_non_digits(self):
        T = cds.THEMES["dark"]
        html = cds.gh_issue_pill("abc42xyz", "closed", "https://github.com/org/repo", T)
        self.assertIn("#42", html)


if __name__ == "__main__":
    unittest.main()
