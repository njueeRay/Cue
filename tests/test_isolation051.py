"""仅使用合成的原始 thread/start 回包与临时配置，不连接 Codex。"""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from engine import codex_runtime as runtime


class RuntimeEnvironment(unittest.TestCase):
    def test_child_allowlist_and_cli_path(self):
        env = {"HOME": "/synthetic", "PATH": "/custom", "CODEX_HOME": "/synthetic/codex",
               "HTTPS_PROXY": "synthetic", "OPENAI_API_KEY": "secret", "CUE_PRIVATE": "secret"}
        with patch.dict(os.environ, env, clear=True), patch.object(runtime.shutil, "which") as which:
            child = runtime._env()
            self.assertEqual(set(child), {"HOME", "PATH", "CODEX_HOME", "HTTPS_PROXY"})
            self.assertEqual(child["PATH"].split(os.pathsep),
                             ["/synthetic/.local/bin", "/opt/homebrew/bin", "/usr/local/bin",
                              "/usr/bin", "/bin", "/custom"])
            self.assertIs(runtime._binary(), which.return_value)
            which.assert_called_once_with("codex", path=child["PATH"])
            self.assertEqual(dict(os.environ), env)


class ThreadIsolation(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cwd = self.home / "work"
        self.cwd.mkdir()
        self.start = dict(model="fake", modelProvider="openai", approvalPolicy="never",
                          cwd=str(self.cwd), runtimeWorkspaceRoots=[], instructionSources=[],
                          sandbox=dict(type="readOnly", networkAccess=False),
                          thread=dict(id="t", ephemeral=True, modelProvider="openai",
                                      cwd=str(self.cwd), environments=[]))

    def check(self, **fields):
        return runtime._check_thread({**self.start, **fields}, "fake", str(self.cwd), self.home)

    def test_global_source_and_cwd_alias(self):
        alias = self.home / "alias"
        alias.symlink_to(self.cwd)
        for name in ("AGENTS.md", "AGENTS.override.md"):
            self.assertEqual(self.check(cwd=str(alias), instructionSources=[str(self.home / name)]), "t")

    def test_required_evidence(self):
        for key in ("instructionSources", "runtimeWorkspaceRoots", "sandbox", "thread", "cwd",
                    "model", "modelProvider", "approvalPolicy"):
            data = self.start.copy()
            del data[key]
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                runtime._check_thread(data, "fake", str(self.cwd), self.home)
        for value in (None, False, "", {}, 0, ["/synthetic"]):
            with self.subTest(roots=value), self.assertRaises(RuntimeError):
                self.check(runtimeWorkspaceRoots=value)
        for sandbox in (None, [], {"type":"readOnly"}, {"type":"workspaceWrite","networkAccess":False},
                        *(dict(type="readOnly", networkAccess=v) for v in (0, None, True, "", "false"))):
            with self.subTest(sandbox=sandbox), self.assertRaises(RuntimeError):
                self.check(sandbox=sandbox)

    def test_thread_consistency(self):
        for fields in (dict(id=" "), dict(id=3), dict(ephemeral=1), dict(modelProvider="other"), dict(model="other"),
                       dict(cwd=str(self.home)), dict(environments=[{"runtimeWorkspaceRoots":["/x"]}])):
            with self.subTest(fields=fields), self.assertRaises(RuntimeError):
                self.check(thread={**self.start["thread"], **fields})

    def test_untrusted_sources_and_redaction(self):
        link = self.home / "AGENTS.md"
        link.symlink_to(self.cwd / "SYNTHETIC")
        for sources in (None, {}, [None], ["AGENTS.md"], [str(link)], [str(self.cwd / "AGENTS.md")],
                        [str(self.home / "SYNTHETIC")]):
            with self.subTest(sources=sources), self.assertRaises(RuntimeError) as caught:
                self.check(instructionSources=sources)
            self.assertNotIn(str(self.home), str(caught.exception))
            self.assertNotIn("SYNTHETIC", str(caught.exception))


class McpHeaders(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.home / "config.toml"

    def test_only_header_names_cross_process_boundary(self):
        self.assertEqual(runtime._mcp_names(self.home), [])
        self.config.write_text(
            '\ufeff[mcp_servers.demo]\nurl = "SYNTHETIC"\n'
            '[mcp_servers.demo.env]\nSYNTHETIC = "SYNTHETIC"\n'
            ' [ "mcp_servers" . "two-2" . http_headers ] # SYNTHETIC\n'
            "\t['mcp_servers'.'A_1']\n# [mcp_servers.ignored]\n"
            '[mcp_servers_extra.other]\n')
        run = subprocess.run

        def inspect(*args, **kwargs):
            result = run(*args, **kwargs)
            self.assertNotIn(b"SYNTHETIC", result.stdout)
            self.assertNotIn(b"http_headers", result.stdout)
            return result

        with patch.object(runtime.subprocess, "run", inspect):
            self.assertEqual(runtime._mcp_names(self.home), ["A_1", "demo", "two-2"])

    def test_unrepresentable_or_ambiguous_declarations_fail_closed(self):
        for entry in ('[mcp_servers."a.b"]', "[mcp_servers.'a b']", '[mcp_servers."测试"]',
                      '[mcp_servers."a\\u0062"]', '[[mcp_servers.demo]]', '[mcp_servers]',
                      'mcp_servers = {x = {}}', '"mcp_servers".demo.command = "SYNTHETIC"'):
            self.config.write_text("[mcp_servers.demo]\n" + entry + "\n")
            with self.subTest(entry=entry), self.assertRaisesRegex(RuntimeError, "^无法确认 MCP 隔离$"):
                runtime._mcp_names(self.home)

    def test_escaped_root_cannot_hide_a_server(self):
        for root in (r'mcp\u005fservers', r'\U0000006Dcp_servers'):
            self.config.write_text(f'["{root}".demo]\n')
            with self.subTest(root=root), self.assertRaisesRegex(RuntimeError, "^无法确认 MCP 隔离$"):
                runtime._mcp_names(self.home)

    def test_scan_failure_is_not_an_empty_list(self):
        self.config.write_text("# synthetic\n")
        for exc in (OSError("SYNTHETIC"), subprocess.TimeoutExpired("SYNTHETIC", 1)):
            with patch.object(runtime.subprocess, "run", side_effect=exc), \
                    self.assertRaisesRegex(RuntimeError, "^无法确认 MCP 隔离$"):
                runtime._mcp_names(self.home)
