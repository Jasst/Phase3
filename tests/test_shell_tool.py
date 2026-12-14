# -*- coding: utf-8 -*-
from pulsenet.shelltool import ShellRunner
from pulsenet.tools import ChatTools


def test_shell_tool_gated_by_user(tmp_path):
    runner = ShellRunner(str(tmp_path), {}, {"SHELL_ENABLED": "1", "SHELL_ACCESS_USERS": "u1"})
    denied = ChatTools(recall=lambda q, k=5: [], remember=lambda t: {"status": "ok"},
                       attach_uid="u2", shell=runner)
    assert "shell_run" not in denied.available(web=False, memory=False)

    allowed = ChatTools(recall=lambda q, k=5: [], remember=lambda t: {"status": "ok"},
                        attach_uid="u1", shell=runner)
    assert "shell_run" in allowed.available(web=False, memory=False)
    out = allowed.run("shell_run", {"command": "Write-Output shell-ok"})
    assert out.ok
    assert "shell-ok" in out.text


def test_shell_tool_disabled_by_default(tmp_path):
    runner = ShellRunner(str(tmp_path), {}, {})
    tools = ChatTools(recall=lambda q, k=5: [], remember=lambda t: {"status": "ok"},
                      attach_uid="u1", shell=runner)
    assert "shell_run" not in tools.available(web=False, memory=False)
