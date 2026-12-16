"""Library build options and registration output without touching a registry."""

import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from rpp_common.logger import RppLogger
from rpp_cli import commands
from rpp_cli.logging_helpers import configure_logging


def test_register_forwards_jobs_optimized_profile_and_link(tmp_path):
    manager = Mock()
    manager.register_plugin_library.return_value = str(tmp_path)
    args = SimpleNamespace(library_args=["register", "--jobs=4", str(tmp_path),
                                        "--build-type", "OptimizedRelease", "--link"])
    assert commands.command_library(args, library_manager=manager) == 0
    manager.register_plugin_library.assert_called_once_with(str(tmp_path.resolve()),
        link_register=True, jobs=4, build_type="OptimizedRelease")


def test_refresh_forwards_jobs_and_canonical_symbol_profile(tmp_path):
    manager = Mock()
    manager.get_library_path.return_value = tmp_path
    args = SimpleNamespace(library_args=["refresh", "examples", "-j", "2",
                                        "--build-type", "ReleaseWithSymbols"])
    assert commands.command_library(args, library_manager=manager) == 0
    manager.refresh_plugin_library.assert_called_once_with(
        "examples", jobs=2, build_type="RelWithDebInfo", skip_current=True
    )


def test_override_forces_registration_and_refresh(tmp_path):
    manager = Mock()
    manager.get_library_path.return_value = str(tmp_path)
    manager.register_plugin_library.return_value = str(tmp_path)

    register_args = SimpleNamespace(library_args=["register", str(tmp_path), "--link", "--override"])
    refresh_args = SimpleNamespace(library_args=["refresh", "examples", "--override"])

    assert commands.command_library(register_args, library_manager=manager) == 0
    assert commands.command_library(refresh_args, library_manager=manager) == 0
    manager.register_plugin_library.assert_called_once_with(str(tmp_path.resolve()), link_register=True, override=True)
    manager.refresh_plugin_library.assert_called_once_with("examples")


@pytest.mark.parametrize("operation", ["register", "refresh"])
@pytest.mark.parametrize("arguments", [
    [], ["examples", "--jobs", "0"], ["examples", "-j", "-1"],
    ["examples", "--jobs", "two"], ["examples", "--jobs", "1.5"], ["examples", "--jobs"],
    ["examples", "--build-type", "Unknown"], ["examples", "--build-type"],
    ["examples", "--unknown"],
])
def test_invalid_build_options_do_not_initialize_registry(operation, arguments, monkeypatch, capsys):
    factory = Mock()
    monkeypatch.setattr(commands, "_get_library_manager", factory)
    assert commands.command_library(SimpleNamespace(library_args=[operation, *arguments])) == 1
    assert "Usage:" in capsys.readouterr().out
    factory.assert_not_called()


def test_rpp_registration_logs_reach_console_once_after_reconfiguration(capsys, monkeypatch):
    # Restore logger state so this test does not reconfigure other test output.
    targets = [logging.getLogger(name) for name in ("rpp_cli", "rpp_plugin_registrator")]
    states = [(target, list(target.handlers), target.level, target.propagate) for target in targets]
    for target in targets:
        target.handlers = []
    monkeypatch.setenv("NO_COLOR", "1")
    try:
        assert isinstance(configure_logging(), RppLogger)
        configure_logging()
        logger = RppLogger("rpp_plugin_registrator", use_native=True)
        logger.info("Found plugin %s", "examples::First")
        logger.info("[%s] %s", "First", "compiler output")
        output = capsys.readouterr()
        assert output.err.count("Found plugin examples::First") == 1
        assert output.err.count("[First] compiler output") == 1
        assert "INFO:" not in output.err
        assert not output.out
        assert targets[1].level == logging.INFO
    finally:
        for target, handlers, level, propagate in states:
            for handler in target.handlers:
                handler.close()
            target.handlers = handlers
            target.setLevel(level)
            target.propagate = propagate
