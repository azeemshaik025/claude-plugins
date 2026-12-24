"""Drives the real Chrome on a throwaway profile, against a page served on this machine.

Needs macOS, Google Chrome and Node 22. Run it outside a sandbox: Chrome can't start inside one.
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "agent-chrome")
PAGE = b"""<!doctype html><title>Shop</title>
<input id=q><input id=f type=file><button id=b>Go</button><p id=out></p>
<script>b.onclick = e => { out.textContent = q.value + ' trusted=' + e.isTrusted }</script>"""


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        if self.path == "/login":
            self.send_header("Set-Cookie", "signed=in; Max-Age=3600")
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


class AgentChrome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="agent-chrome-test-")
        cls.profile = os.path.join(cls.tmp, "profile")
        server = HTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.url = "http://127.0.0.1:%d" % server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.run_tool("stop", "--force")
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def run_tool(cls, *args, tool=TOOL, stdin=""):
        return subprocess.run([tool] + list(args), input=stdin, capture_output=True, text=True, timeout=60,
                              env=dict(os.environ, AGENT_CHROME_PROFILE=cls.profile))

    def call(self, *args, **kw):
        r = self.run_tool(*args, **kw)
        self.assertTrue(r.stdout, r.stderr)
        return json.loads(r.stdout)

    def test_read(self):
        self.assertEqual(self.call("read", self.url, "--eval", "document.title")["result"], "Shop")
        self.assertEqual(self.call("read", self.url, "--eval", "--stdin", stdin="1 + 1")["result"], 2)

    def test_a_thrown_error_is_reported(self):
        self.assertIn("nope", self.call("read", self.url, "--eval", "nope()")["error"])

    def test_session_fills_clicks_and_uploads(self):
        path = os.path.join(self.tmp, "cv.txt")
        with open(path, "w") as f:
            f.write("x")
        self.call("--session", "s1", "open", self.url)
        self.addCleanup(self.run_tool, "--session", "s1", "close")
        self.assertTrue(self.call("--session", "s1", "fill", "#q", "it's here")["ok"])
        self.assertTrue(self.call("--session", "s1", "click", "#b")["ok"])
        self.assertEqual(self.call("--session", "s1", "eval", "out.textContent")["result"],
                         "it's here trusted=true")
        self.assertTrue(self.call("--session", "s1", "upload", "#f", path)["ok"])
        self.assertEqual(self.call("--session", "s1", "eval", "f.files[0].name")["result"], "cv.txt")
        self.assertIn("b", [e["id"] for e in self.call("--session", "s1", "snapshot")["els"]])

    def test_sessions_do_not_share_a_tab(self):
        for name in ("a", "b"):
            self.call("--session", name, "open", self.url + "/" + name)
            self.addCleanup(self.run_tool, "--session", name, "close")
        self.assertTrue(self.call("--session", "a", "url")["url"].endswith("/a"))

    def test_stop_refuses_while_a_session_has_a_tab(self):
        self.call("--session", "busy", "open", self.url)
        self.addCleanup(self.run_tool, "--session", "busy", "close")
        r = self.run_tool("stop")
        self.assertEqual(r.returncode, 1)
        self.assertIn("session busy", r.stderr)

    def test_a_sign_in_survives_a_restart(self):
        self.call("read", self.url + "/login")
        self.assertEqual(self.run_tool("stop", "--force").returncode, 0)
        self.assertEqual(self.call("read", self.url, "--eval", "document.cookie")["result"], "signed=in")

    def test_a_session_name_cannot_leave_its_folder(self):
        self.assertFalse(self.call("--session", "../../x", "open", self.url)["ok"])

    def test_works_through_a_symlink(self):
        link = os.path.join(self.tmp, "agent-chrome")
        os.symlink(os.path.realpath(TOOL), link)
        self.assertEqual(self.call("read", self.url, "--eval", "1", tool=link)["result"], 1)

    def test_profile_is_private(self):
        self.call("read", self.url)
        self.assertEqual(os.stat(self.profile).st_mode & 0o777, 0o700)

    def test_unknown_command_prints_usage(self):
        r = self.run_tool("frobnicate")
        self.assertEqual(r.returncode, 2)
        self.assertIn("agent-chrome read <url>", r.stderr)


if __name__ == "__main__":
    unittest.main()
