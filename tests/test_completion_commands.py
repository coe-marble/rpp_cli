"""Execution and completion must agree about grammar and metadata overrides."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from rpp_cli import commands


@pytest.mark.parametrize("tokens, handler", [
    (["create", "new"], "command_library_create"),
    (["create", "new", "--path", "."], "command_library_create"),
    (["register", ".", "--link", "-j2", "--build-type=OptimizedRelease"], "command_library_register"),
    (["refresh", "demo", "--jobs=2"], "command_library_refresh"),
    (["unregister", "demo"], "command_library_unregister"),
    (["info", "demo"], "command_library_info"),
    (["list"], "command_library_list"),
    (["demo", "register", "plugin.py", "--override"], "command_library_register_plugin"),
    (["demo", "register", "type.capnp", "--type", "--override"], "command_library_register_plugin_type"),
    (["demo", "refresh", "First"], "command_library_refresh_plugin"),
    (["demo", "refresh", "First", "Second", "--type"], "command_library_refresh_plugin_types"),
    (["demo", "unregister", "First"], "command_library_unregister_plugin"),
    (["demo", "unregister", "First", "--type"], "command_library_unregister_plugin_type"),
    (["demo", "info", "First"], "command_library_info_plugin"),
    (["demo", "info", "First", "--type"], "command_library_info_plugin_type"),
    (["demo", "list"], "command_library_list_plugins"),
    (["demo", "list", "--type"], "command_library_list_plugin_types"),
])
def test_library_variants_use_shared_grammar(tokens, handler, monkeypatch):
    target = Mock(return_value=0)
    monkeypatch.setattr(commands, handler, target)
    manager = Mock()
    assert commands.command_library(SimpleNamespace(library_args=tokens), manager) == 0
    target.assert_called_once()
    assert target.call_args.kwargs["library_manager"] is manager


def test_plugin_refresh_stops_on_the_first_failure(monkeypatch):
    target = Mock(side_effect=[0, 1, 0])
    monkeypatch.setattr(commands, "command_library_refresh_plugin", target)
    assert commands.command_library(SimpleNamespace(library_args=["demo", "refresh", "A", "B", "C"])) == 1
    assert [call.args[0].plugin_name for call in target.call_args_list] == ["A", "B"]


@pytest.mark.parametrize("tokens", [
    [], ["create"], ["register", ".", "extra"], ["refresh", "demo", "--jobs", "0"],
    ["demo", "unknown"], ["demo", "refresh"], ["demo", "list", "--override"],
    ["demo", "info", "A", "B"], ["demo", "refresh", "A", "--jobs", "2"],
])
def test_invalid_library_variants_do_not_initialize_registry(tokens, monkeypatch, capsys):
    factory = Mock(side_effect=AssertionError("must validate before constructing a registry"))
    monkeypatch.setattr(commands, "_get_library_manager", factory)
    assert commands.command_library(SimpleNamespace(library_args=tokens)) == 1
    assert "Usage:" in capsys.readouterr().out
    factory.assert_not_called()


def test_test_fixture_command_uses_shared_optional_directory_and_override(tmp_path, monkeypatch, capsys):
    handle = SimpleNamespace(home=tmp_path / ".rpp", out_dir=tmp_path, test_lib="fixture", plugins=[])
    setup = Mock(return_value=handle)
    monkeypatch.setattr(commands, "setup_tmp_rpp_with_test_plugins", setup)
    commands.command_test(SimpleNamespace(test_args=["setup_tmp_rpp_with_test_plugins", str(tmp_path), "--override"]))
    setup.assert_called_once_with(tmp_path.resolve(), override=True)
    assert json.loads(capsys.readouterr().out)["test_lib"] == "fixture"


@pytest.fixture
def external_registry(tmp_path, monkeypatch):
    monkeypatch.setattr(commands.rp, "RPP_HOME", tmp_path / "absent home")
    monkeypatch.setattr(commands, "LibraryManager", Mock(side_effect=AssertionError("read-only metadata query")))
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({
        "Plugins": {"demo::Impl": {"Id": "impl-id", "PluginName": "demo::Impl", "Library": "demo"}},
        "PluginTypes": {"demo::Contract": {"Id": "type-id", "PluginTypeName": "demo::Contract", "Library": "demo"}},
    }))
    return path


@pytest.mark.parametrize("types, expected", [(False, "Plugins"), (True, "PluginTypes")])
def test_registry_list_reads_explicit_file_without_initializing_home(external_registry, types, expected, capsys):
    commands.command_list_registry(SimpleNamespace(registry=str(external_registry), plugin_types=types,
                                                  library="demo", json=True))
    result = json.loads(capsys.readouterr().out)
    assert set(result) == {expected}
    assert len(result[expected]) == 1
    assert not commands.rp.RPP_HOME.exists()


@pytest.mark.parametrize("tag, field", [("demo::Impl", "PluginName"), ("impl-id", "PluginName"),
                                       ("demo::Contract", "PluginTypeName"), ("type-id", "PluginTypeName")])
def test_registry_info_resolves_plugins_types_and_ids(external_registry, tag, field, capsys):
    commands.command_registry_info(SimpleNamespace(tag=tag, registry=str(external_registry)))
    assert field in json.loads(capsys.readouterr().out)
    assert not commands.rp.RPP_HOME.exists()


def test_registry_info_rejects_ambiguous_names_with_actionable_alternatives(external_registry):
    payload = json.loads(external_registry.read_text())
    payload["Plugins"]["demo::Contract"] = {"PluginName": "demo::Contract", "Library": "demo"}
    external_registry.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match=r"ambiguous.*--type"):
        commands.command_registry_info(SimpleNamespace(tag="demo::Contract", registry=str(external_registry)))


@pytest.mark.parametrize("payload", ["not JSON", "[]", '{"Plugins": []}', '{"Plugins": {"broken": []}}',
                                     '{"PluginName": []}', '{"PluginTypeName": ""}'])
def test_registry_file_errors_are_reported_for_execution(external_registry, payload):
    external_registry.write_text(payload)
    with pytest.raises(ValueError):
        commands.command_list_registry(SimpleNamespace(registry=str(external_registry), plugin_types=False,
                                                      library=None, json=True))


@pytest.mark.parametrize("language", ["python", "cpp"])
def test_describe_honors_explicit_language_and_id(language, tmp_path, monkeypatch, capsys):
    source = tmp_path / "source.txt"
    source.write_text("inert parser fixture")
    info = {"SourceFile": str(source), "SourceLanguage": language, "ClassName": "Implementation"}
    parsed = SimpleNamespace(is_valid=True, data=SimpleNamespace(plugins=[info]))
    parser = Mock(return_value=parsed)
    module = "python.parse_python_plugin" if language == "python" else "cpp.parse_cpp_plugin"
    monkeypatch.setattr("rpp_plugin_registrator.plugin_descriptors." + module, parser)
    monkeypatch.setattr(commands.registry_api, "get_plugin_types", Mock(return_value={}))
    validation = SimpleNamespace(is_valid=True, message=None,
                                 validation_data=SimpleNamespace(plugin_type="demo::Contract"))
    validator = Mock(return_value=validation)
    monkeypatch.setattr(commands, "validate_plugin", validator)
    monkeypatch.setattr(commands, "_get_library_manager", Mock(side_effect=AssertionError("read-only describe")))
    commands.command_describe(SimpleNamespace(source=str(source), language=language, plugin_id="chosen-id"))
    parser.assert_called_once_with(source, "chosen-id")
    assert validator.call_args.args[0].info["Id"] == "chosen-id"
    result = json.loads(capsys.readouterr().out)[0]
    assert result["Id"] == "chosen-id"
    assert result["SourceLanguage"] == language


def test_describe_type_honors_id_and_rejects_implementation_language_override(tmp_path, monkeypatch, capsys):
    source = tmp_path / "type.capnp"
    source.write_text("inert parser fixture")
    parsed = SimpleNamespace(is_valid=True, data=SimpleNamespace(
        plugins=[SimpleNamespace(interface_name="Contract")], interfaces={}))
    parser = Mock(return_value=parsed)
    monkeypatch.setattr(commands, "parse_plugin_type_file", parser)
    monkeypatch.setattr(commands, "build_plugin_type_info_payload", Mock(return_value={
        "SourceFile": str(source), "SourceLanguage": "capnp", "ClassName": "Contract"}))
    monkeypatch.setattr(commands, "validate_plugin_type", Mock(return_value=SimpleNamespace(is_valid=True, message=None)))
    commands.command_describe(SimpleNamespace(source=str(source), language=None, plugin_id="type-id"))
    parser.assert_called_once_with(source, plugin_id_override="type-id")
    assert json.loads(capsys.readouterr().out)[0]["Id"] == "type-id"
    with pytest.raises(ValueError, match="--language applies"):
        commands.command_describe(SimpleNamespace(source=str(source), language="cpp", plugin_id=None))
