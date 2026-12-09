"""Completion contracts for the complete public CLI, using inert metadata."""
import argparse
import json
from pathlib import Path
import shlex

import pytest

from rpp_cli.completion import complete
from rpp_cli.parsers import BUILD_TYPES, build_library_parser, build_parser, build_test_parser


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def catalog(tmp_path):
    home, workspace = tmp_path / "home", tmp_path / "demo library"
    for name, path in (("demo", workspace), ("external", tmp_path / "external"),
                       ("available", tmp_path / "available")):
        write_json(home / "libraries" / f"{name}.json", {"Path": str(path)})
        write_json(home / "registry/libraries" / name / "manifest.json", {"Library": name})
        path.mkdir(parents=True, exist_ok=True)
        (path / "plugins.json").write_text("{}")
        write_json(path / "package.json", {"name": name})
    plugins = {
        "demo::Controller": {"PluginType": "demo::ControllerType", "PluginMetadata": {"Parameters": {
            "enabled": {"type": "bool"}, "limit": {"type": "double"},
            "mode": {"type": "str", "choices": ["fast", "safe"]}}}},
        "demo::Container": {"PluginType": "demo::ContainerType", "PluginMetadata": {"Components": {
            "child": "Option[demo::ControllerType]", "many": "List[demo::ControllerType]"}}},
        "external::Estimator": {"PluginType": "demo::EstimatorType"},
    }
    for name, data in plugins.items():
        library, short = name.split("::")
        write_json(home / "registry/libraries" / library / "rpp_plugins" / f"{short}.json",
                   dict(data, PluginName=name, Library=library))
    for short in ("ControllerType", "ContainerType", "EstimatorType"):
        write_json(home / "registry/libraries/demo/rpp_plugin_types" / f"{short}.json",
                   {"PluginTypeName": f"demo::{short}", "Library": "demo"})
    records = [
        {"Id": "drive-id", "Name": "Drive", "PluginName": "demo::Controller", "PluginType": "demo::ControllerType"},
        {"Id": "second-id", "Name": "Drive 2", "PluginName": "demo::Controller", "PluginType": "demo::ControllerType"},
        {"Id": "estimator-id", "Name": "Estimator", "PluginName": "external::Estimator", "PluginType": "demo::EstimatorType"},
        {"Id": "parent-id", "Name": "Container", "PluginName": "demo::Container", "PluginType": "demo::ContainerType",
         "SubcomponentSpec": {"child": "Option[demo::ControllerType]", "many": "List[demo::ControllerType]"},
         "Subcomponents": {"child": {"Id": "child-id"}}},
        {"Id": "child-id", "Name": "Linked Drive", "LinkedComponentId": "drive-id", "LinkedComponentWorkspace": "demo"},
    ]
    for record in records:
        write_json(workspace / ".rppws/parts/demo__controller" / record["Id"] / "description.json", record)
    marker = tmp_path / "executed-parameter-file"
    params = workspace / ".rppws/parts/demo__controller/drive-id/params/parameters.py"
    params.parent.mkdir(parents=True)
    params.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
                      "class ComponentParameters:\n    persisted_only = True\n    limit = 5.0\n    dynamic = object()\n")
    def script(root, filename, name, *, linked=False, library=None, source=None):
        path = source or root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("raise RuntimeError('completion must not execute scripts')\n")
        source_ref = str(path) if linked or not path.is_relative_to(root) else path.relative_to(root).as_posix()
        data = {"ScriptName": name, "ScriptPath": source_ref, "Linked": linked, "ScriptLibrary": library,
                "Spec": {"drive": "demo::ControllerType", "estimate": "Option[demo::EstimatorType]"},
                "ActiveConfiguration": "A", "Configurations": {
                    "A": {"Components": {"drive": [{"Id": "drive-id"}]}},
                    "B": {"Components": {"drive": [{"Id": "second-id"}]}}}}
        write_json(root / ".rppws/script_descriptions" / f"{filename}.json", data)
        return path
    script(workspace, "control.py", "control")
    remote = script(tmp_path / "external", "remote.py", "remote", library="external")
    script(workspace, "linked.py", "external::remote", linked=True, library="external", source=remote)
    script(tmp_path / "available", "fresh.py", "fresh", library="available")
    for name in ("plugin.py", "plugin.cpp", "plugin.hpp", "type.capnp", "script.c", "script.h", "notes.txt"):
        (workspace / name).write_text("# inert fixture\n")
    (workspace / "folder with spaces").mkdir()
    custom = tmp_path / "custom.json"
    write_json(custom, {"Plugins": {"custom::Only": {"PluginName": "custom::Only", "Library": "custom"}},
                        "PluginTypes": {"custom::Type": {"PluginTypeName": "custom::Type", "Library": "custom"}}})
    write_json(home / "config.json", {"CUSTOM_READ_SETTING": 1})
    return home, workspace, marker, custom


def suggestions(catalog, line, **kwargs):
    home, workspace, _, _ = catalog
    return set(complete(line, cwd=workspace, environ={"RPP_HOME": str(home)}, **kwargs))


def walk(parser, words):
    yield parser, words
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from walk(child, [*words, name])


def test_every_public_command_and_option_has_completion_from_its_parser(catalog):
    home, workspace, _, _ = catalog
    trees = [(build_parser(), ["rpp"]), (build_library_parser(), ["rpp", "library"]),
             (build_library_parser(scoped=True), ["rpp", "library", "demo"]),
             (build_test_parser(), ["rpp", "test"])]
    for parser, prefix in trees:
        for command, words in walk(parser, prefix):
            line = shlex.join(words) + " "
            for action in command._actions:
                assert action.completion_kind, (words, action.dest)
                if isinstance(action, argparse._SubParsersAction):
                    excluded = {"completion"} if words == ["rpp"] else set()
                    assert complete(line, cwd=workspace, environ={"RPP_HOME": str(home)}) == sorted(set(action.choices) - excluded)
                for flag in action.option_strings:
                    assert flag in suggestions(catalog, line + flag), (words, flag)


@pytest.mark.parametrize("line, expected", [
    ("rpp ", {"init-home", "pm", "ws", "registry", "library", "test", "compile"}),
    ("rpp comp", {"compile"}),
    ("rpp comple", set()),
    ("rpp library ", {"register", "create", "refresh", "unregister", "info", "list"}),
    ("rpp library demo ", {"register", "refresh", "unregister", "list", "info"}),
    ("rpp library refresh ", {"demo", "external", "available"}),
    ("rpp library refresh demo ", {"external", "available"}),
    ("rpp library unregister ", {"demo", "external", "available"}),
    ("rpp library info ", {"demo", "external", "available"}),
    ("rpp library refresh demo --build-type ", set(BUILD_TYPES)),
    ("rpp library register . --build-type=Rel", {"--build-type=Release", "--build-type=ReleaseWithSymbols", "--build-type=RelWithDebInfo"}),
    ("rpp library demo info ", {"Controller", "Container"}),
    ("rpp library demo unregister ", {"Controller", "Container"}),
    ("rpp library demo refresh Controller ", {"Container"}),
    ("rpp library demo info --type ", {"ControllerType", "ContainerType", "EstimatorType"}),
    ("rpp registry info ", {"demo::Controller", "demo::Container", "external::Estimator", "demo::ControllerType", "demo::ContainerType", "demo::EstimatorType"}),
    ("rpp registry config set ", {"USE_ROS2_COMPILATION", "RPP_CPP_CORE_PATH", "BUILD_TYPE"}),
    ("rpp registry config get ", {"USE_ROS2_COMPILATION", "RPP_CPP_CORE_PATH", "BUILD_TYPE", "CUSTOM_READ_SETTING"}),
    ("rpp registry config set USE_ROS2_COMPILATION ", {"true", "false"}),
    ("rpp registry config set BUILD_TYPE ", set(BUILD_TYPES)),
    ("rpp registry describe plugin.py --language ", {"cpp", "python"}),
    ("rpp completion --shell ", {"bash"}),
    ("rpp compile plugin.cpp --type ", {"plugin", "plugin-type"}),
    ("rpp compile plugin.cpp --plugin-type-name ", {"demo::ControllerType", "demo::ContainerType", "demo::EstimatorType"}),
    ("rpp ws create ", {"demo", "external", "available"}),
    ("rpp ws script create . new --language ", {"python", "cpp"}),
    ("rpp ws script remove . ", {"control", "external::remote"}),
    ("rpp ws script config list . ", {"control", "external::remote"}),
    ("rpp ws script config copy . control ", {"A", "B"}),
    ("rpp ws script config rename . control ", {"A", "B"}),
    ("rpp ws script config remove . control ", {"A", "B"}),
    ("rpp ws script config activate . control ", {"A", "B"}),
    ("rpp ws script config import . ", {"external::remote"}),
    ("rpp ws script config import . external::remote ", {"A", "B"}),
    ("rpp ws script load ", {"available", "available::fresh"}),
    ("rpp ws component create . New ", {"demo::Controller", "demo::Container", "external::Estimator"}),
    ("rpp ws component info . ", {"Drive", "Drive 2", "Estimator", "Container", "Linked Drive"}),
    ("rpp ws component rename . ", {"Drive", "Drive 2", "Estimator", "Container", "Linked Drive"}),
    ("rpp ws component remove . ", {"Drive", "Drive 2", "Estimator", "Container", "Linked Drive"}),
    ("rpp ws component context . ", {"Drive", "Drive 2", "Estimator", "Container", "Linked Drive"}),
    ("rpp ws component duplicate . ", {"Drive", "Drive 2", "Estimator", "Container"}),
    ("rpp ws component assign . control ", {"drive", "estimate"}),
    ("rpp ws component assign . control drive ", {"Drive 2"}),
    ("rpp ws component assign . control estimate ", {"Estimator"}),
    ("rpp ws component assign . control drive --configuration B ", {"Drive"}),
    ("rpp ws component assign . control drive --config B ", {"Drive"}),
    ("rpp ws component assign . control drive 'Drive 2' --configuration ", {"A", "B"}),
    ("rpp ws component unassign . control ", {"Drive"}),
    ("rpp ws component unassign . control --configuration B ", {"Drive 2"}),
    ("rpp ws component unassign . control Drive --slot ", {"drive"}),
    ("rpp ws component subcomponent create . ", {"Container"}),
    ("rpp ws component subcomponent create . Container ", {"child", "many"}),
    ("rpp ws component subcomponent create . Container child New ", {"demo::Controller"}),
    ("rpp ws component subcomponent assign . Container child ", {"Drive", "Drive 2"}),
    ("rpp ws component subcomponent remove . ", {"Container"}),
    ("rpp ws component subcomponent remove . Container ", {"child"}),
    ("rpp ws component subcomponent remove . Container child ", {"Linked Drive"}),
    ("rpp ws component parameter get . Drive ", {"persisted_only", "limit", "dynamic"}),
    ("rpp ws component parameter set . Drive ", {"persisted_only", "limit", "dynamic", "enabled", "mode"}),
    ("rpp ws component parameter get . 'Linked Drive' ", {"persisted_only", "limit", "dynamic"}),
    ("rpp ws component parameter set . Drive enabled ", {"true", "false"}),
    ("rpp ws component parameter set . Drive persisted_only ", {"true", "false"}),
    ("rpp ws component parameter set . Drive mode ", {"fast", "safe"}),
])
def test_contextual_candidates(catalog, line, expected):
    assert suggestions(catalog, line) == expected


@pytest.mark.parametrize("prefix, expected", [
    ("", ["create", "info", "list", "refresh", "register", "unregister"]),
    ("''", ["create", "info", "list", "refresh", "register", "unregister"]),
    ('""', ["create", "info", "list", "refresh", "register", "unregister"]),
    ("r", ["refresh", "register", "ra_library", "rz_library"]),
    ("reg", ["register"]),
    ("ra", ["ra_library"]),
    ("d", ["demo"]),
    ("missing", []),
])
def test_command_and_library_matches_keep_separate_ordered_groups(catalog, prefix, expected):
    home, workspace, _, _ = catalog
    # ra_library sorts before the matching commands alphabetically. A library
    # sharing a command's name must not produce a duplicate candidate.
    for name in ("ra_library", "rz_library", "register"):
        write_json(home / "libraries" / name / "plugins.json", {})
        write_json(home / "libraries" / name / "package.json", {"name": name})
    assert complete("rpp library " + prefix, cwd=workspace,
                    environ={"RPP_HOME": str(home)}) == expected


@pytest.mark.parametrize("line", [
    "rpp library create ", "rpp library refresh demo --jobs ", "rpp library refresh demo -j",
    "rpp registry describe plugin.py --plugin-id ", "rpp registry describe plugin.py --id ",
    "rpp ws script create . ", "rpp ws script config create . control ",
    "rpp ws script config copy . control A ", "rpp ws script config rename . control A ",
    "rpp ws component create . ", "rpp ws component rename . Drive ",
    "rpp ws component duplicate . Drive ", "rpp ws component subcomponent create . Container child ",
    "rpp ws component parameter set . Drive limit ", "rpp ws component parameter set . Drive unknown ",
])
def test_free_form_fields_do_not_fall_back_to_file_or_existing_name_completion(catalog, line):
    # A complete -j flag is offered before its value is entered.
    expected = {"-j"} if line.endswith(" -j") else set()
    assert suggestions(catalog, line) == expected


@pytest.mark.parametrize("command, included, excluded", [
    ("library register ./", "folder with spaces/", "plugin.py"),
    ("library demo register ./", "plugin.py", "type.capnp"),
    ("library demo register --type ./", "type.capnp", "plugin.py"),
    ("registry describe ./", "type.capnp", "notes.txt"),
    ("registry describe --language python ./", "plugin.py", "plugin.cpp"),
    ("registry describe --language cpp ./", "plugin.hpp", "plugin.py"),
    ("compile ./", "plugin.cpp", "plugin.py"),
    ("compile --type plugin-type ./", "type.capnp", "plugin.cpp"),
    ("ws script load-file . ./", "script.c", "type.capnp"),
    ("ws script create . new --path ./", "folder with spaces/", "plugin.py"),
    ("registry config set RPP_CPP_CORE_PATH ./", "folder with spaces/", "plugin.py"),
    ("test setup_tmp_rpp_with_test_plugins ./", "folder with spaces/", "plugin.py"),
])
def test_paths_and_supported_extensions(catalog, command, included, excluded):
    result = suggestions(catalog, "rpp " + command)
    assert "./" + included in result
    assert "./" + excluded not in result


def test_global_registry_home_and_environment_precedence(catalog, tmp_path):
    override = tmp_path / "alternate home"
    (override / "libraries/alternate").mkdir(parents=True)
    write_json(override / "libraries/alternate/plugins.json", {})
    write_json(override / "libraries/alternate/package.json", {"name": "alternate"})
    line = f"rpp --rpp-home {shlex.quote(str(override))} library refresh "
    assert suggestions(catalog, line) == {"alternate"}


def test_script_path_is_relative_to_workspace_even_outside_it(catalog, tmp_path):
    home, workspace, _, _ = catalog
    line = f"rpp ws script create {shlex.quote(str(workspace))} new --path ./folder"
    assert complete(line, cwd=tmp_path, environ={"RPP_HOME": str(home)}) == ["./folder with spaces/"]


def test_script_load_excludes_descriptions_the_catalog_cannot_load(catalog):
    library = catalog[1].parent / "available"
    description = library / ".rppws/script_descriptions/fresh.py.json"
    data = json.loads(description.read_text())
    data["ScriptName"] = "absolute"
    data["ScriptPath"] = str(library / "fresh.py")
    write_json(description.with_name("absolute.json"), data)
    assert suggestions(catalog, "rpp ws script load ") == {"available", "available::fresh"}


def test_registry_info_completes_an_explicit_id_prefix(catalog):
    path = catalog[0] / "registry/libraries/demo/rpp_plugins/Controller.json"
    data = json.loads(path.read_text())
    data["Id"] = "controller-internal-id"
    write_json(path, data)
    assert suggestions(catalog, "rpp registry info controller-internal-") == {"controller-internal-id"}


def test_external_registry_and_flags_after_the_cursor(catalog):
    custom = shlex.quote(str(catalog[3]))
    line = f"rpp registry info  --registry {custom}"
    point = len("rpp registry info ".encode())
    assert suggestions(catalog, line, point=point) == {"custom::Only", "custom::Type"}
    assert suggestions(catalog, f"rpp registry list --registry {custom} --library ") == {"custom"}
    line = "rpp library demo info  --type"
    assert suggestions(catalog, line, point=len("rpp library demo info ")) == {
        "ControllerType", "ContainerType", "EstimatorType"}
    line = "rpp ws component unassign . control  --configuration B"
    assert suggestions(catalog, line, point=len("rpp ws component unassign . control ")) == {"Drive 2"}


def test_bash_word_breaks_quotes_unicode_and_compound_lines(catalog):
    assert suggestions(catalog, "rpp compile plugin.cpp --plugin-type-name demo::Cont", native_word="Cont") == {
        "ControllerType", "ContainerType"}
    assert suggestions(catalog, "rpp library refresh demo --build-type=Optim", native_word="Optim") == {"OptimizedRelease"}
    assert suggestions(catalog, "rpp ws component info . 'Drive", native_word="'Drive") == {"Drive", "Drive 2"}
    assert suggestions(catalog, "rpp ws component info . Drive\\ ", native_word="Drive\\ ") == {"Drive 2"}
    assert suggestions(catalog, "echo ready && rpp library refresh d") == {"demo"}
    folder = catalog[1] / "données"
    folder.mkdir()
    line = "rpp library register ./donné"
    assert suggestions(catalog, line, point=len(line.encode())) == {"./données/"}


def test_component_ambiguity_uses_ids(catalog):
    path = catalog[1] / ".rppws/parts/demo__controller/second-id/description.json"
    data = json.loads(path.read_text()); data["Name"] = "Drive"; write_json(path, data)
    result = suggestions(catalog, "rpp ws component info . ")
    assert {"drive-id", "second-id"} <= result
    assert "Drive" not in result
    assert suggestions(catalog, "rpp ws component info . second-") == {"second-id"}


def test_completion_never_writes_metadata_or_executes_parameter_or_script_code(catalog):
    home, workspace, marker, _ = catalog
    def snapshot(root):
        return {str(path.relative_to(root)): path.read_bytes() if path.is_file() else None
                for path in root.rglob("*")}
    before = snapshot(home), snapshot(workspace)
    for line in ("rpp ws script remove . ", "rpp ws component parameter get . Drive ",
                 "rpp ws component parameter set . 'Linked Drive' ", "rpp library refresh "):
        suggestions(catalog, line)
    assert before == (snapshot(home), snapshot(workspace))
    assert not marker.exists()


def test_missing_and_malformed_metadata_keeps_static_completion_available(tmp_path):
    home = tmp_path / "not-created"
    assert set(complete("rpp registry ", cwd=tmp_path, environ={"RPP_HOME": str(home)})) == {
        "migrate", "describe", "list", "info", "config"}
    assert not home.exists()
    write_json(home / "registry/libraries/demo/rpp_plugins/broken.json", [])
    assert complete("rpp registry info ", cwd=tmp_path, environ={"RPP_HOME": str(home)}) == []


def test_cli_build_profiles_match_registration_profiles():
    from rpp_plugin_registrator.build_profiles import BUILD_PROFILES
    assert set(BUILD_TYPES) == {label for label, _ in BUILD_PROFILES} | {value for _, value in BUILD_PROFILES}
