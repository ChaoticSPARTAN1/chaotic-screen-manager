# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The suite runs with a private HOME and cannot reach the network (tools/hermetic/guard.py).

Upstream's agent_codex reads ``~/.codex/auth.json`` and sends its token to chatgpt.com whenever a
screen asks for the agent status; under the harness it finds no login, and a planted one never
leaves this machine.
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from . import hermetic
from ._support import REPO, ScratchHome


class Hermetic(hermetic.GuardChecks):
    pass


@unittest.skipUnless((REPO / "upstream/agent_codex.py").is_file(), "JSAUX package not imported")
class UpstreamCodexStaysLocal(unittest.TestCase):
    @staticmethod
    def _codex():
        from chaotic_eink import shim  # noqa: PLC0415  (inside a ScratchHome: it names the upstream dir)
        return shim.import_upstream("agent_codex")

    def test_reads_no_login_outside_the_scratch_home(self):
        with ScratchHome() as home:
            self.codex = self._codex()
            self.assertEqual(self.codex.codex_home(), home.path("no-codex-login"))
            self.assertFalse(self.codex.codex_home().resolve().is_relative_to(hermetic.real_home() / ".codex"))
            auth = self.codex._load_auth()
            self.assertEqual(auth, {"access_token": None, "refresh_token": None, "account_id": None})
            with hermetic.expect_blocked() as seen:
                usage = self.codex._usage(auth, self.codex._auth_path(), force=True)
            self.assertEqual(usage["error"], "ai_agent_no_credentials")
            self.assertEqual(seen, [], "no login, no request")

    def test_a_planted_token_never_leaves_the_machine(self):
        with ScratchHome() as home:
            self.codex = self._codex()
            login = home.path("no-codex-login")
            login.mkdir()
            (login / "auth.json").write_text(json.dumps({"tokens": {
                "access_token": "planted", "refresh_token": "planted-refresh", "account_id": "acct"}}))
            before = (login / "auth.json").read_bytes()
            with hermetic.expect_blocked() as seen:
                usage = self.codex._usage(self.codex._load_auth(), self.codex._auth_path(), force=True)
            self.assertTrue(str(usage["error"]).startswith("ai_agent_request_failed"), usage)
            self.assertTrue(any("chatgpt.com" in what for what in seen), seen)
            self.assertEqual((login / "auth.json").read_bytes(), before)

    def test_the_harness_daemon_gets_an_empty_codex_home(self):
        from ._support import DaemonHarness  # noqa: PLC0415
        environment = DaemonHarness(Path(os.environ["HOME"]) / "daemon").environment()
        self.assertTrue(environment["JSAUX_AI_AGENT_CODEX_HOME"].endswith("no-codex-login"))
        self.assertEqual(environment["HOME"], os.environ["HOME"])


if __name__ == "__main__":
    unittest.main()
