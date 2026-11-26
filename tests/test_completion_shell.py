"""Shell protocol and startup isolation. These tests do not run real commands."""
import os
import shlex
import shutil
import subprocess
import sys
import textwrap

import pytest

from rpp_cli.shell_completion import render_bash_completion


@pytest.mark.parametrize("arguments, required", [
    (["completion", "--shell", "bash"], b"complete -o nosort -F _rpp_completion rpp"),
    (["_complete", "--line=rpp reg", "--point=7", "--word=reg"], b"registry\0"),
    (["_complete", "--line=rpp registry --", "--word=--"], b"--help\0"),
])
def test_completion_startup_imports_no_registration_workspace_gui_or_ros_modules(tmp_path, arguments, required):
    script = textwrap.dedent("""\
        import importlib.abc
        import sys
        class ReadOnlyImports(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname.split('.')[0] in {
                    'rpp_common', 'rpp_plugin_registrator', 'rpp_orchestrator',
                    'rpp_py', 'rclpy', 'PyQt6', 'capnp',
                }:
                    raise AssertionError('Unexpected completion import: ' + fullname)
        sys.meta_path.insert(0, ReadOnlyImports())
        from rpp_cli.cli import main
        raise SystemExit(main())
        """)
    home = tmp_path / "missing registry"
    result = subprocess.run([sys.executable, "-c", script, *arguments],
        env={**os.environ, "RPP_HOME": str(home), "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode()
    assert required in result.stdout
    assert result.stderr == b""
    assert not home.exists()


@pytest.mark.skipif(os.name != "posix" or shutil.which("bash") is None,
                    reason="The shell transport harness requires POSIX Bash")
def test_bash_transports_names_with_spaces_and_metacharacters_without_evaluation(tmp_path):
    shell = tmp_path / "completion.bash"
    shell.write_text(render_bash_completion())
    registration = tmp_path / "completion-registration"
    marker = tmp_path / "must-not-exist"
    program = r'''
source "$1"
complete -p rpp > "$2"
COMP_LINE='rpp ws component info . '
COMP_POINT=${#COMP_LINE}
_rpp_completion rpp '' info
printf '%s\0' "${COMPREPLY[@]}"
'''
    # `command rpp` deliberately bypasses shell functions. Supply an inert
    # executable whose output is the same NUL-delimited protocol instead.
    binary = tmp_path / "rpp"
    payload = b"\0".join([b"Drive 2", f"$(touch {marker})".encode(), b"line\nbreak"]) + b"\0"
    binary.write_text("#!/usr/bin/env python3\nimport sys\n"
                      f"sys.stdout.buffer.write({payload!r})\n")
    binary.chmod(0o755)
    result = subprocess.run(["bash", "--noprofile", "--norc", "-c", program, "bash", str(shell), str(registration)],
        env={**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"]},
        capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode()
    assert result.stdout.split(b"\0")[:-1] == [b"Drive 2", f"$(touch {marker})".encode(), b"line\nbreak"]
    options = shlex.split(registration.read_text())
    assert ("-o", "nosort") in zip(options, options[1:])
    assert not marker.exists()
