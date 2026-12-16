from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path
import re
import os
import sys
import tempfile
import traceback
from typing import Any, Dict, Optional, Tuple


from rpp_plugin_registrator.payload_builders import build_plugin_type_info_payload
from rpp_plugin_registrator.plugin_descriptors import (
    parse_plugin_file, parse_plugin_type_file
)
from rpp_plugin_registrator.plugin_validators import validate_plugin, validate_plugin_type
from rpp_plugin_registrator.library_manager import LibraryManager
import rpp_plugin_registrator.plugin_type_registrator as registry_api
import rpp_plugin_registrator.registry_config as rp
from rpp_common.logger import RppLogger
from rpp_plugin_registrator.plugin_descriptors.core import PluginTypeInfo, PluginInfo
from rpp_orchestrator.script_catalog import ScriptCatalog
from rpp_orchestrator.script_handle import language_spec
from rpp_orchestrator.workspace import Workspace, create_workspace, open_workspace
from rpp_plugin_registrator.supported_plugins_and_types import (
    get_supported_plugin_type_extensions,
    get_supported_plugin_extensions
)

from .testing import setup_tmp_rpp_with_test_plugins

logger = RppLogger(__name__, use_native=True)

def _make_description_payload(parsed, validation_result, is_plugin=False) -> Dict:
    payload = {
        "SourceFile": str(parsed.get("SourceFile")),
        "SourceLanguage": parsed.get("SourceLanguage"),
        "ClassName": parsed.get("ClassName"),
        "ValidationResult": {
            "IsValid": validation_result.is_valid,
            "Message": validation_result.message,
        },
    }
    if is_plugin and validation_result.is_valid:
        payload["PluginType"] = validation_result.validation_data.plugin_type
    if parsed.get("Id") is not None:
        payload["Id"] = parsed["Id"]
    return payload

def _describe_source(source_path: Path, *, language=None, plugin_id=None) -> list[dict]:
    plugin_type_extensions = get_supported_plugin_type_extensions()
    source_ext = source_path.suffix.lower()
    descriptions = []
    if source_ext in plugin_type_extensions:
        if language is not None:
            raise ValueError("--language applies to plugin implementations, not Cap'n Proto plugin types")
        parsed = parse_plugin_type_file(source_path, plugin_id_override=plugin_id)
        if not parsed.is_valid or not parsed.data.plugins:
            return descriptions
        for p in parsed.data.plugins:
            iface_desc = parsed.data.interfaces.get(p.interface_name)
            desc = PluginTypeInfo(
                info=build_plugin_type_info_payload(p, iface_desc, source_path),
                register_data=None
            )
            if plugin_id is not None:
                desc.info["Id"] = plugin_id
            validation_result = validate_plugin_type(desc)
            descriptions.append(_make_description_payload(desc.info, validation_result, is_plugin=False))
        return descriptions
    plugin_extensions = get_supported_plugin_extensions()
    if source_ext in plugin_extensions or language is not None:
        if language == "python":
            from rpp_plugin_registrator.plugin_descriptors.python import parse_python_plugin
            parsed = parse_python_plugin(source_path, plugin_id)
        elif language == "cpp":
            from rpp_plugin_registrator.plugin_descriptors.cpp import parse_cpp_plugin
            parsed = parse_cpp_plugin(source_path, plugin_id)
        elif language is None:
            parsed = parse_plugin_file(source_path, plugin_id_override=plugin_id)
        else:
            raise ValueError(f"Unsupported source language: {language}")
        if not parsed.is_valid or not parsed.data.plugins:
            return descriptions
        plugin_types = registry_api.get_plugin_types()
        for p in parsed.data.plugins:
            p = dict(p)
            if plugin_id is not None:
                p["Id"] = plugin_id
            desc = PluginInfo(
                info=p,
                register_data=None
            )
            validation_result = validate_plugin(desc, plugin_types)
            descriptions.append(_make_description_payload(p, validation_result, is_plugin=True))
    return descriptions



def _get_library_manager(library_manager=None) -> LibraryManager:
    return library_manager if library_manager is not None else LibraryManager()

def command_describe(args) -> None:
    # Expose existing generated Python interfaces without initializing a home
    # or creating folders, as LibraryManager's normal startup would do.
    interfaces = rp.get_app_interfaces_path() / "python"
    if interfaces.is_dir() and str(interfaces) not in sys.path:
        sys.path.insert(0, str(interfaces))
    source_path = Path(args.source).resolve()
    description = _describe_source(source_path, language=getattr(args, "language", None),
                                   plugin_id=getattr(args, "plugin_id", None))
    print(json.dumps(description, indent=2, sort_keys=False))


def command_library_register(args, library_manager=None) -> int:
    if hasattr(args, "lib_path") and getattr(args, "lib_path") is not None:
        manager = _get_library_manager(library_manager)
        lib_path = Path(args.lib_path).expanduser().resolve()
        if not lib_path.exists():
            print(f"Library path does not exist: {lib_path}")
            return 1

        link_register = bool(getattr(args, "link", False))
        options = {key: getattr(args, key) for key in ("jobs", "build_type") if getattr(args, key, None) is not None}
        if getattr(args, "override", False):
            options["override"] = True
        registered_path = manager.register_plugin_library(str(lib_path), link_register=link_register, **options)
        if link_register:
            print(f"Linked library: {registered_path}")
        else:
            print(f"Registered library: {registered_path}")
        return 0
    return 1


def command_library_unregister(args, library_manager: LibraryManager = None) -> None:
    if hasattr(args, "lib_name") and getattr(args, "lib_name") is not None:
        manager = _get_library_manager(library_manager)
        removed = manager.remove_plugin_library(args.lib_name)
        print(f"Removed library: {removed}")
        return

def command_library_create(args, library_manager=None) -> None:
    manager = _get_library_manager(library_manager)
    library_root = getattr(args, "path", None)
    if library_root is None:
        created_library = manager.get_or_create_plugin_library(args.lib_name)
    else:
        library_root = Path(library_root).expanduser().resolve()
        if not library_root.is_dir():
            raise ValueError(
                f"Linked library path is not an existing directory: {library_root}"
            )
        created_library = manager.get_or_create_plugin_library(
            args.lib_name, str(library_root)
        )
    print(f"Created library: {args.lib_name} at {created_library.path}")




def _registry_setting_name(setting_name: str) -> str:
    normalized_name = setting_name.strip()
    if not normalized_name.isupper():
        raise ValueError(f"Setting name must be uppercase: {normalized_name}")
    return normalized_name


def command_registry_config_list(args) -> None:
    config = rp.get_config()
    print(json.dumps(config, indent=2, sort_keys=False))


def command_registry_config_get(args) -> None:
    setting_name = _registry_setting_name(args.setting_name)
    persisted_config = rp.get_config()
    if setting_name in persisted_config:
        value = persisted_config[setting_name]
    else:
        value = rp.get_setting(setting_name)
    print(json.dumps({setting_name: value}, indent=2, sort_keys=False))


def command_registry_config_set(args) -> int:
    setting_name = _registry_setting_name(args.setting_name)
    if rp.set_to_config(setting_name, args.setting_value):
        return 0
    return 1


def command_registry_setting(args) -> int | None:
    """Handle the former KEY=VALUE interface for direct Python callers."""
    expression = getattr(args, "expression", None)

    if expression is None:
        return command_registry_config_list(args)

    setting_name, separator, setting_value = expression.partition("=")
    if not separator:
        raise ValueError(
            "Configuration expressions require KEY=VALUE; "
            "use 'rpp registry config set KEY VALUE' from the CLI"
        )

    args.setting_name = setting_name
    args.setting_value = setting_value
    return command_registry_config_set(args)


def command_registry_migrate(args, library_manager=None) -> int:
    from rpp_plugin_registrator.migration import (
        migrate_registry, plan_registry_migration,
    )

    try:
        # Planning must not initialize or silently update native libraries.
        manager = library_manager if library_manager is not None else LibraryManager(
            skip_layout_check=True, source_libraries=False)
        plan = plan_registry_migration(manager)
        print(f"Target registrator version: {plan.target_version}")
        print("Migration order: " + " -> ".join(plan.libraries), flush=True)
        if args.dry_run:
            return 0
        backup = migrate_registry(
            manager,
            progress=lambda message: logger.info(message, extra={"rpp_color": "yellow"}),
            restore_on_error=not getattr(args, "no_restore", False),
        )
    except Exception as error:
        print(f"Registry migration failed: {error}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        return 1
    print(f"Registry migration completed. Backup retained at: {backup}")
    return 0


def command_library_refresh(args, library_manager=None) -> int:
    libraries = [args.library] if isinstance(args.library, str) else args.library
    manager = _get_library_manager(library_manager)
    for library in libraries:
        if manager.get_library_path(library) is None:
            logger.error("Library '%s' does not exist.", library)
            return 1

    options = {key: getattr(args, key) for key in ("jobs", "build_type") if getattr(args, key, None) is not None}
    if not getattr(args, "override", False):
        options["skip_current"] = True
    for library in libraries:
        manager.refresh_plugin_library(library, **options)
    logger.info("Library refresh completed.")
    return 0


def command_library_info(args, library_manager=None) -> None:
    library = args.library
    manager = _get_library_manager(library_manager)
    info = manager.get_library_info(library, only_registered=True)
    plugins = {}
    plugin_types = {}

    try:
        library_path = manager.get_library_path(library)
        if library_path:
            manifest_path = Path(manager._manifest_path(Path(library_path).name))
            if manifest_path.exists():
                manifest_payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                plugins = manifest_payload.get("Plugins", {})
                plugin_types = manifest_payload.get("PluginTypes", {})
                info["RegisteredRppPluginRegistratorVersion"] = manifest_payload.get(
                    "RegisteredRppPluginRegistratorVersion")
    except Exception:
        pass

    info = dict(info)
    info["Plugins"] = plugins
    info["PluginTypes"] = plugin_types
    print(json.dumps(info, indent=2, sort_keys=False))


def command_library_list(args, library_manager=None) -> None:
    del args
    manager = _get_library_manager(library_manager)
    libraries = manager.list_plugin_libraries()
    print(json.dumps(libraries, indent=2, sort_keys=False))


def command_library_register_plugin(args, library_manager=None) -> None:
    manager = _get_library_manager(library_manager)
    source_path = Path(args.file_name).expanduser().resolve()
    if not source_path.exists() or not source_path.is_file():
        raise ValueError(f"Plugin source file does not exist: {source_path}")
    manager.register_plugin_from_source(str(source_path), args.library)
    print(f"Registered plugin file '{source_path}' into library '{args.library}'")


def _registered_library_source(library_path: str | Path, source_file: str) -> Path:
    library_path = Path(library_path).resolve()
    source_path = (library_path / source_file).resolve()
    if not source_path.is_relative_to(library_path):
        raise ValueError(
            f"Source file is outside library '{library_path.name}': {source_path}"
        )
    if not source_path.is_file():
        raise ValueError(f"Source file does not exist: {source_path}")
    return source_path


def command_library_refresh_plugin(args, library_manager=None) -> int:
    manager = _get_library_manager(library_manager)
    library_path_text = manager.get_library_path(args.library)
    if library_path_text is None:
        print(f"Library '{args.library}' does not exist.")
        return 1

    plugin = manager.get_plugin_info_from_lib(args.plugin_name, args.library)
    plugin_name = plugin.get("PluginName")
    source_file = plugin.get("SourceFile")
    if not plugin_name or not source_file:
        raise ValueError(
            f"Plugin '{args.plugin_name}' in library '{args.library}' has incomplete source metadata."
        )

    source_path = _registered_library_source(library_path_text, source_file)

    manager.unregister_plugin(plugin_name, args.library, remove_from_json=False)
    manager.register_plugin_from_source(str(source_path), args.library)
    print(f"Refreshed plugin '{plugin_name}' in library '{args.library}'")
    return 0


def command_library_refresh_plugin_types(args, library_manager=None) -> int:
    manager = _get_library_manager(library_manager)
    library_path = manager.get_library_path(args.library)
    if library_path is None:
        print(f"Library '{args.library}' does not exist.")
        return 1

    source_paths = []
    for plugin_type_name in args.plugin_type_names:
        plugin_type = manager.get_plugin_type_info_from_lib(plugin_type_name, args.library)
        source_file = plugin_type.get("SourceFile")
        if not plugin_type.get("PluginTypeName") or not source_file:
            raise ValueError(
                f"Plugin type '{plugin_type_name}' in library '{args.library}' "
                "has incomplete source metadata."
            )
        source_path = _registered_library_source(library_path, source_file)
        if source_path not in source_paths:
            source_paths.append(source_path)

    # Schemas own their shared structs and interfaces. Refresh each complete file once.
    for source_path in source_paths:
        registered_types = manager.register_plugin_type_from_source(
            source_path, args.library, override=True
        )
        for plugin_type in registered_types:
            print(
                f"Refreshed plugin type '{plugin_type['PluginTypeName']}' "
                f"in library '{args.library}'"
            )
    return 0


def command_library_unregister_plugin(args, library_manager=None) -> int:
    manager = _get_library_manager(library_manager)
    plugin_name = args.plugin_name
    library = args.library
    manager.unregister_plugin(plugin_name, library)
    print(f"Unregistered plugin '{plugin_name}' from library '{library}'")
    return 0


def command_library_list_plugins(args, library_manager=None) -> None:
    manager = _get_library_manager(library_manager)
    plugins = manager.get_library_plugins(args.library)
    print(json.dumps(plugins, indent=2, sort_keys=False))


def command_library_info_plugin(args, library_manager=None) -> None:
    manager = _get_library_manager(library_manager)
    plugin = manager.get_plugin_info_from_lib(args.plugin_name, args.library)
    print(json.dumps(plugin, indent=2, sort_keys=False))


def command_library_register_plugin_type(args, library_manager=None) -> None:
    manager = _get_library_manager(library_manager)
    source_path = Path(args.file_name).expanduser().resolve()
    if not source_path.is_file():
        raise ValueError(f"Plugin type source file does not exist: {source_path}")
    if not manager.is_supported_plugin_type_file(source_path):
        raise ValueError(f"Unsupported plugin type source file: {source_path}")

    registered_types = manager.register_plugin_type_from_source(
        source_path,
        args.library,
        override=bool(getattr(args, "override", False)),
    )
    for plugin_type in registered_types:
        plugin_type_name = plugin_type.get("PluginTypeName", source_path.stem)
        print(f"Registered plugin type '{plugin_type_name}' in library '{args.library}'")


def command_library_unregister_plugin_type(args, library_manager=None) -> int:
    manager = _get_library_manager(library_manager)
    plugin_type_name = args.plugin_type_name
    if "::" not in plugin_type_name:
        plugin_type_name = f"{args.library}::{plugin_type_name}"
    if not manager.unregister_plugin_type(plugin_type_name):
        print(f"Plugin type '{plugin_type_name}' was not found.")
        return 1
    print(f"Unregistered plugin type '{plugin_type_name}'")
    return 0


def command_library_list_plugin_types(args, library_manager=None) -> None:
    manager = _get_library_manager(library_manager)
    library = getattr(args, "library", None)
    if library is None:
        plugin_types = registry_api.list_registered_plugin_types().get(
            "PluginTypes", {}
        )
    else:
        plugin_types = manager.get_library_plugin_types(library)
    print(json.dumps(plugin_types, indent=2, sort_keys=False))


def command_library_info_plugin_type(args, library_manager=None) -> None:
    manager = _get_library_manager(library_manager)
    plugin_type = manager.get_plugin_type_info_from_lib(
        args.plugin_type_name, args.library
    )
    print(json.dumps(plugin_type, indent=2, sort_keys=False))


def _parse_library_build_options(tokens, *, register):
    from .parsers import build_library_parser
    parsed = build_library_parser().parse_args(["register" if register else "refresh", *tokens])
    if register:
        parsed.target = parsed.lib_path
    else:
        parsed.target = parsed.library[0] if len(parsed.library) == 1 else parsed.library
    return parsed


def command_library(args, library_manager=None):
    from .parsers import build_library_parser
    tokens = args.library_args or []
    parser = build_library_parser()
    actions = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    try:
        scoped = bool(tokens and tokens[0] not in actions.choices and not tokens[0].startswith("-"))
        options = build_library_parser(scoped=True).parse_args(tokens[1:]) if scoped else parser.parse_args(tokens)
    except ValueError as error:
        print(f"Error: {error}")
        return 1
    if not scoped:
        handler = {
            "create": command_library_create,
            "register": command_library_register,
            "refresh": command_library_refresh,
            "unregister": command_library_unregister,
            "info": command_library_info,
            "list": command_library_list,
        }[options.library_action]
        return handler(options, library_manager=library_manager)
    options.library = tokens[0]
    action = options.library_action
    if action == "register":
        handler = command_library_register_plugin_type if options.plugin_types else command_library_register_plugin
    elif action == "list":
        handler = command_library_list_plugin_types if options.plugin_types else command_library_list_plugins
    elif action == "refresh":
        if options.plugin_types:
            options.plugin_type_names = options.plugin_name
            return command_library_refresh_plugin_types(options, library_manager=library_manager)
        for name in options.plugin_name:
            result = command_library_refresh_plugin(
                argparse.Namespace(library=options.library, plugin_name=name), library_manager=library_manager)
            if result != 0:
                return result
        return 0
    else:
        options.plugin_type_name = options.plugin_name
        if action == "unregister":
            handler = command_library_unregister_plugin_type if options.plugin_types else command_library_unregister_plugin
        else:
            handler = command_library_info_plugin_type if options.plugin_types else command_library_info_plugin
    return handler(options, library_manager=library_manager)


def command_test(args):
    from .parsers import build_test_parser
    options = build_test_parser().parse_args(args.test_args or [])
    out_dir = Path(options.out_dir).expanduser().resolve() if options.out_dir else None
    handle = setup_tmp_rpp_with_test_plugins(out_dir, override=options.override)
    print(json.dumps({"home": str(handle.home), "test_lib": handle.test_lib,
                     "out_dir": str(handle.out_dir), "plugins": handle.plugins}, indent=2, sort_keys=False))


def command_init_home(args) -> None:
    use_ros2_compilation = os.environ.get(
        "USE_ROS2_COMPILATION", os.environ.get("RPP_USE_ROS2_COMPILATION")
    )
    if use_ros2_compilation is not None:
        print(f"Setting USE_ROS2_COMPILATION to '{use_ros2_compilation}'"
              f" from environment variable RPP_USE_ROS2_COMPILATION")
        rp.set_to_config("USE_ROS2_COMPILATION", str(use_ros2_compilation).lower())

    registry_api.ensure_rpp_layout(
        override_initialization=args.override,
        init_anot_only=args.init_anot_only,
    )
    paths = registry_api.get_rpp_paths()
    print(f"Initialized rpp home at: {paths['home']}")
    print(f"Descriptions: {paths['descriptions']}")
    print(f"Interfaces: {paths['interfaces']}")
    print(f"Registry: {paths['registry']}")


def command_pm(args) -> int:
    plugin_manager_module = importlib.import_module("rpp_plugin_registrator.gui")
    result = plugin_manager_module.main()
    return int(result or 0)


def command_ws(args) -> int:
    # Loading an older workspace CLI can import Qt. Only GUI commands need it.
    workspace_module = importlib.import_module("rpp_orchestrator.cli")
    workspace_root = getattr(args, "root", None)
    if workspace_root:
        return int(workspace_module.main(["--root", workspace_root]) or 0)
    return int(workspace_module.main([]) or 0)


def _open_existing_workspace(
        workspace_path: str | Path, library_manager=None
) -> Workspace:
    if library_manager is not None:
        registered_path = library_manager.get_library_path(str(workspace_path))
        if registered_path is not None:
            workspace_root = Path(registered_path).expanduser().resolve()
            if Workspace.workspace_exists(workspace_root):
                return open_workspace(workspace_root)

    requested_path = Path(workspace_path).expanduser().resolve()
    if Workspace.workspace_exists(requested_path):
        return open_workspace(requested_path)

    manager = library_manager if library_manager is not None else _get_library_manager()
    registered_path = manager.get_library_path(str(workspace_path))
    if registered_path is not None:
        workspace_root = Path(registered_path).expanduser().resolve()
        if Workspace.workspace_exists(workspace_root):
            return open_workspace(workspace_root)

    raise ValueError(
        f"Workspace '{workspace_path}' was not found. Expected a workspace path "
        "or a registered library containing .rppws."
    )


def _workspace_path_from_args(args) -> str:
    workspace_path = getattr(args, "workspace", ".")
    if workspace_path == "." and getattr(args, "root", None):
        return args.root
    return workspace_path


def command_ws_list(args, library_manager=None) -> int:
    manager = _get_library_manager(library_manager)
    catalog = ScriptCatalog(manager)
    workspaces = []
    for library in manager.list_plugin_libraries():
        library_path = Path(library["Path"]).expanduser().resolve()
        if not Workspace.workspace_exists(library_path):
            continue
        scripts = catalog.list_library_scripts(library["Name"])
        workspaces.append({
            "Name": library["Name"],
            "Path": str(library_path),
            "Type": library["Type"],
            "Version": library["Version"],
            "Scripts": [script.script_name for script in scripts],
        })

    workspaces.sort(key=lambda workspace: workspace["Name"])
    if args.json:
        print(json.dumps(workspaces, indent=2, sort_keys=False))
        return 0

    if not workspaces:
        print("No registered workspaces found.")
        return 0

    for workspace in workspaces:
        print(f"- {workspace['Name']}: {workspace['Path']}")
        for script_name in workspace["Scripts"]:
            print(f"  - {script_name}")
    return 0


def command_ws_info(args) -> int:
    workspace = _open_existing_workspace(_workspace_path_from_args(args))
    scripts = []
    for script in workspace.list_scripts():
        script_info = dict(script.load_description())
        script_info["ResolvedPath"] = str(script.path)
        scripts.append(script_info)

    components = []
    for component in workspace.get_part_records().values():
        component_info = dict(component.to_dict())
        component_info["Folder"] = str(component.folder)
        components.append(component_info)

    if not args.json:
        print("Scripts:")
        for script in scripts:
            print(f"- {script.get('ScriptName', Path(script['ResolvedPath']).stem)}")
        print("Components:")
        for component in components:
            print(f"- {component['Name']}")
        return 0

    summary = {
        "Name": workspace.name,
        "Root": str(workspace.root),
        "ScriptCount": len(scripts),
        "Scripts": scripts,
        "ComponentCount": len(components),
        "Components": components,
    }
    print(json.dumps(summary, indent=2, sort_keys=False))
    return 0


def command_ws_script_list(args, library_manager=None) -> int:
    workspace = _open_existing_workspace(
        _workspace_path_from_args(args), library_manager
    )
    scripts = []
    for script in workspace.list_scripts():
        description = script.load_description()
        configurations = description.get("Configurations", {})
        scripts.append({
            "ScriptName": description.get("ScriptName", script.path.stem),
            "Path": str(script.path),
            "Linked": bool(description.get("Linked", False)),
            "Library": description.get("ScriptLibrary"),
            "ActiveConfiguration": description.get("ActiveConfiguration"),
            "Configurations": list(configurations),
        })

    scripts.sort(key=lambda script: (script["ScriptName"], script["Path"]))
    if args.json:
        print(json.dumps(scripts, indent=2, sort_keys=False))
        return 0

    if not scripts:
        print("No scripts found.")
        return 0

    for script in scripts:
        source = "linked" if script["Linked"] else "local"
        active_configuration = script["ActiveConfiguration"] or "none"
        print(
            "- {} [{}, active: {}]".format(
                script["ScriptName"], source, active_configuration
            )
        )
    return 0


def _find_workspace_script(workspace: Workspace, script_reference: str):
    matches = []
    for script in workspace.list_scripts():
        description = script.load_description()
        references = {
            str(script.path),
            script.path.name,
            script.path.stem,
            description.get("ScriptName"),
        }
        try:
            references.add(script.path.relative_to(workspace.root).as_posix())
        except (TypeError, ValueError):
            pass
        if script_reference in references:
            matches.append(script)

    if not matches:
        raise ValueError(f"Workspace script '{script_reference}' was not found.")
    if len(matches) > 1:
        options = ", ".join(str(script.path) for script in matches)
        raise ValueError(
            f"Workspace script reference '{script_reference}' is ambiguous: {options}"
        )
    return matches[0]


def _workspace_script_from_args(args) -> tuple[Workspace, object]:
    workspace = _open_existing_workspace(args.workspace)
    return workspace, _find_workspace_script(workspace, args.script_name)


def command_ws_component_create(args, library_manager=None) -> int:
    workspace = _open_existing_workspace(args.workspace, library_manager)
    component = workspace.create_component(args.component_name, args.plugin_name)
    print(f"Created component: {component.name} ({component.id})")
    return 0


def _find_workspace_component(workspace: Workspace, component_reference: str):
    """Resolve a workspace component by its persistent ID or displayed name."""
    return workspace.get_component(component_reference)


def _component_summary(component) -> dict[str, Any]:
    """Build JSON-safe component data for CLI inspection."""
    payload = dict(component.to_dict())
    payload["Folder"] = str(component.folder)
    return payload


def _component_parameter_source_folder(workspace: Workspace, component) -> Path:
    """Return the parameter source folder used by the workspace editor."""
    source_folder = workspace.resolve_linked_folder(component.id)
    if source_folder is None:
        raise ValueError(
            f"Could not resolve parameter source for component '{component.id}'."
        )
    return Path(source_folder)


def _parse_component_parameter_value(value: str) -> Any:
    """Use JSON for structured values while keeping bare console values strings."""
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _validate_component_parameter_name(parameter_name: str) -> str:
    normalized_name = parameter_name.strip()
    if not normalized_name.isidentifier():
        raise ValueError(
            "Component parameter names must be valid Python identifiers: "
            f"{parameter_name}"
        )
    return normalized_name


def _find_parent_subcomponent(
        workspace: Workspace, parent, slot_name: str, component_reference: str):
    if not hasattr(parent, "subcomponents"):
        raise ValueError(
            f"Component '{parent.id}' cannot contain subcomponents."
        )

    slot_components = parent.subcomponents.get(slot_name)
    if slot_components is None:
        raise ValueError(
            f"Slot '{slot_name}' has no assigned subcomponents on '{parent.name}'."
        )
    if not isinstance(slot_components, list):
        slot_components = [slot_components]

    matches = []
    for subcomponent_info in slot_components:
        record = workspace.get_part_record_by_id(subcomponent_info.id)
        if record is None:
            continue
        if component_reference in {record.id, record.name}:
            matches.append(record)

    if not matches:
        raise ValueError(
            f"Subcomponent '{component_reference}' was not found in slot "
            f"'{slot_name}' on '{parent.name}'."
        )
    if len(matches) > 1:
        options = ", ".join(record.id for record in matches)
        raise ValueError(
            f"Subcomponent reference '{component_reference}' is ambiguous in "
            f"slot '{slot_name}': {options}"
        )
    return matches[0]


def command_ws_component_list(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    components = [
        _component_summary(component)
        for component in workspace.get_part_records().values()
    ]
    components.sort(key=lambda component: (component["Name"], component["Id"]))

    if args.json:
        print(json.dumps(components, indent=2, sort_keys=False))
        return 0

    if not components:
        print("No components found.")
        return 0

    for component in components:
        print(f"- {component['Name']} ({component['Id']})")
    return 0


def command_ws_component_info(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    component = _find_workspace_component(workspace, args.component_reference)
    print(json.dumps(_component_summary(component), indent=2, sort_keys=False))
    return 0


def command_ws_component_rename(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    component = _find_workspace_component(workspace, args.component_reference)
    if not hasattr(component, "plugin_type"):
        raise ValueError("A linked subcomponent cannot be renamed.")
    new_name = args.new_name.strip()
    if not new_name:
        raise ValueError("Component name cannot be empty.")

    component.name = new_name
    workspace.write_part_descriptor(component.folder, component)
    print(f"Renamed component: {component.name} ({component.id})")
    return 0


def command_ws_component_duplicate(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    component = _find_workspace_component(workspace, args.component_reference)
    duplicate = workspace.duplicate_component(component.id, args.new_name)
    print(f"Duplicated component: {duplicate.name} ({duplicate.id})")
    return 0


def command_ws_component_remove(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    component = _find_workspace_component(workspace, args.component_reference)
    workspace.remove_component(component.id)
    print(f"Removed component: {component.name} ({component.id})")
    return 0


def command_ws_component_assign(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    script = _find_workspace_script(workspace, args.script_name)
    component = _find_workspace_component(workspace, args.component_reference)
    if not hasattr(component, "plugin_type"):
        raise ValueError(
            "A linked subcomponent cannot be assigned to a script. "
            "Use its source component instead."
        )
    workspace.assign_component_to_script(
        script,
        args.slot_name,
        component.id,
        configuration_name=args.configuration_name,
    )
    print(
        f"Assigned component '{component.name}' to slot '{args.slot_name}' "
        f"of {script.path}"
    )
    return 0


def command_ws_component_unassign(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    script = _find_workspace_script(workspace, args.script_name)
    component = _find_workspace_component(workspace, args.component_reference)
    workspace.remove_component_from_script(
        script,
        component.id,
        component_key=args.slot_name,
        configuration_name=args.configuration_name,
    )
    print(f"Removed component '{component.name}' from {script.path}")
    return 0


def command_ws_component_subcomponent_create(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    parent = _find_workspace_component(workspace, args.parent_component)
    if not hasattr(parent, "subcomponents"):
        raise ValueError(
            f"Component '{parent.id}' cannot contain subcomponents."
        )
    subcomponent = workspace.create_subcomponent(
        parent.folder,
        args.slot_name,
        args.component_name,
        args.plugin_name,
    )
    print(f"Created subcomponent: {subcomponent.name} ({subcomponent.id})")
    return 0


def command_ws_component_subcomponent_assign(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    parent = _find_workspace_component(workspace, args.parent_component)
    component = _find_workspace_component(workspace, args.component_reference)
    if not hasattr(parent, "subcomponents"):
        raise ValueError(
            f"Component '{parent.id}' cannot contain subcomponents."
        )
    _, assigned_component = workspace.assign_subcomponent_to_parent(
        parent.id,
        args.slot_name,
        component.id,
    )
    print(
        f"Assigned subcomponent: {assigned_component.name} "
        f"({assigned_component.id})"
    )
    return 0


def command_ws_component_subcomponent_remove(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    parent = _find_workspace_component(workspace, args.parent_component)
    subcomponent = _find_parent_subcomponent(
        workspace, parent, args.slot_name, args.component_reference
    )
    workspace.remove_subcomponent(
        parent.id,
        args.slot_name,
        subcomponent.id,
        handle_parent_update=True,
    )
    print(f"Removed subcomponent: {subcomponent.name} ({subcomponent.id})")
    return 0


def command_ws_component_parameter_get(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    component = _find_workspace_component(workspace, args.component_reference)
    source_folder = _component_parameter_source_folder(workspace, component)
    parameters = workspace.component_parameter_store.load(source_folder)

    if args.parameter_name is None:
        print(json.dumps(parameters, indent=2, sort_keys=False))
        return 0

    parameter_name = _validate_component_parameter_name(args.parameter_name)
    if parameter_name not in parameters:
        raise ValueError(
            f"Parameter '{parameter_name}' was not found on component "
            f"'{component.name}'."
        )
    print(json.dumps(parameters[parameter_name], indent=2, sort_keys=False))
    return 0


def command_ws_component_parameter_set(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    component = _find_workspace_component(workspace, args.component_reference)
    parameter_name = _validate_component_parameter_name(args.parameter_name)
    source_folder = _component_parameter_source_folder(workspace, component)
    parameters = workspace.component_parameter_store.load(source_folder)
    parameters[parameter_name] = _parse_component_parameter_value(args.value)
    parameters_path = workspace.component_parameter_store.save(
        source_folder, parameters
    )
    print(f"Saved parameter '{parameter_name}' to {parameters_path}")
    return 0


def command_ws_component_context(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    component = _find_workspace_component(workspace, args.component_reference)
    source_folder = _component_parameter_source_folder(workspace, component)
    parameters_path = workspace.component_parameter_store.ensure_parameters_file(
        source_folder
    )
    description_path = workspace.part_description_path(component.folder)
    print(json.dumps({
        "ComponentFolder": str(component.folder),
        "ParameterSourceFolder": str(source_folder),
        "ParametersPath": str(parameters_path),
        "DescriptionPath": str(description_path) if description_path else None,
    }, indent=2, sort_keys=False))
    return 0


def command_ws_script_config_list(args) -> int:
    _, script = _workspace_script_from_args(args)
    description = script.load_description()
    configurations = description["Configurations"]
    active_configuration = description["ActiveConfiguration"]

    if args.json:
        print(json.dumps({
            "ActiveConfiguration": active_configuration,
            "Configurations": configurations,
        }, indent=2, sort_keys=False))
        return 0

    for configuration_name in configurations:
        prefix = "*" if configuration_name == active_configuration else " "
        print(f"{prefix} {configuration_name}")
    return 0


def command_ws_script_config_create(args) -> int:
    workspace, script = _workspace_script_from_args(args)
    options = {}
    if getattr(args, "namespace", None) is not None:
        options["script_parameters"] = {"namespace": args.namespace}
    workspace.create_script_configuration(script, args.configuration_name, **options)
    print(f"Created configuration '{args.configuration_name}' for {script.path}")
    return 0


def command_ws_script_config_copy(args) -> int:
    workspace, script = _workspace_script_from_args(args)
    workspace.duplicate_script_configuration(
        script, args.source_configuration_name, args.configuration_name
    )
    print(
        f"Copied configuration '{args.source_configuration_name}' to "
        f"'{args.configuration_name}' for {script.path}"
    )
    return 0


def command_ws_script_config_import(args, library_manager=None) -> int:
    target_workspace = _open_existing_workspace(
        args.workspace, library_manager
    )
    source_workspace_name, separator, source_script_name = (
        args.source_script_name.partition("::")
    )
    if not separator or not source_workspace_name or not source_script_name:
        raise ValueError(
            "Source script must use the workspace::script form shown by "
            "rpp ws list."
        )

    source_workspace = _open_existing_workspace(
        source_workspace_name, library_manager
    )
    target_script = _find_workspace_script(
        target_workspace, args.source_script_name
    )
    source_script = _find_workspace_script(
        source_workspace, source_script_name
    )
    component_ids = target_workspace.import_script_configuration(
        source_workspace,
        source_script,
        args.configuration_name,
        target_script,
        args.configuration_name,
    )
    print(
        f"Imported configuration {args.configuration_name} into "
        f"{target_script.path}."
    )
    print(f"Copied root components: {len(component_ids)}")
    return 0


def command_ws_script_config_rename(args) -> int:
    workspace, script = _workspace_script_from_args(args)
    workspace.rename_script_configuration(
        script, args.configuration_name, args.new_configuration_name
    )
    print(
        f"Renamed configuration '{args.configuration_name}' to "
        f"'{args.new_configuration_name}' for {script.path}"
    )
    return 0


def command_ws_script_config_remove(args) -> int:
    workspace, script = _workspace_script_from_args(args)
    workspace.delete_script_configuration(script, args.configuration_name)
    print(f"Removed configuration '{args.configuration_name}' from {script.path}")
    return 0


def command_ws_script_config_activate(args) -> int:
    workspace, script = _workspace_script_from_args(args)
    workspace.set_active_script_configuration(script, args.configuration_name)
    print(f"Activated configuration '{args.configuration_name}' for {script.path}")
    return 0


def command_ws_script_remove(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    script = _find_workspace_script(workspace, args.script_name)
    workspace.remove_script(script.path)
    print(f"Removed script: {script.path}")
    return 0


def command_ws_script_load(args, library_manager=None) -> int:
    workspace = _open_existing_workspace(
        _workspace_path_from_args(args), library_manager
    )
    for loaded_script in workspace.list_scripts():
        description = loaded_script.load_description()
        if not description.get("Linked"):
            continue
        if args.script_name not in {
            description.get("ScriptName"),
            description.get("ScriptLibrary"),
        }:
            continue
        script_name = description.get("ScriptName", loaded_script.path.stem)
        raise ValueError(
            f"Registered script '{script_name}' is already loaded in "
            f"workspace '{workspace.name}'."
        )

    catalog = ScriptCatalog(library_manager)
    scripts = catalog.list_registered_scripts(
        exclude_library=workspace.name, workspace=workspace
    )
    matches = [script for script in scripts if script.script_name == args.script_name]
    if not matches:
        matches = [script for script in scripts if script.library == args.script_name]
    if not matches:
        raise ValueError(f"Registered script '{args.script_name}' was not found.")
    if len(matches) > 1:
        options = ", ".join(script.script_name for script in matches)
        raise ValueError(
            f"Library '{args.script_name}' has multiple scripts. Choose one: {options}"
        )

    selected_script = matches[0]
    script = workspace.link_registered_script(
        selected_script.path,
        selected_script.script_name,
        selected_script.library,
        selected_script.language,
    )
    print(f"Loaded script: {script.path}")
    return 0


def command_ws_script_load_file(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    source_path = Path(args.source).expanduser().resolve()
    if not source_path.is_file():
        raise ValueError(f"Script source file does not exist: {source_path}")

    script = workspace.load_script(source_path)
    print(f"Loaded script: {script.path}")
    return 0


def command_ws_script_create(args) -> int:
    workspace = _open_existing_workspace(args.workspace)
    script_name = Path(args.name)
    if script_name.is_absolute() or script_name.parent != Path("."):
        raise ValueError("Script name must not include a directory path.")

    relative_directory = Path(args.path)
    if relative_directory.is_absolute():
        raise ValueError("Script path must be relative to the workspace root.")
    script_directory = (workspace.root / relative_directory).resolve()
    if not script_directory.is_relative_to(workspace.root):
        raise ValueError("Script path must remain within the workspace root.")
    if not script_directory.is_dir():
        raise ValueError(f"Script directory does not exist: {script_directory}")

    script_path = script_directory / script_name
    if not script_path.suffix:
        script_path = script_path.with_suffix(language_spec(args.language).extension)
    if script_path.exists():
        raise FileExistsError(f"Script already exists: {script_path}")

    script = workspace.create_script(script_path, language=args.language)
    print(f"Created script: {script.path}")
    return 0


def command_ws_create(args, library_manager=None) -> int:
    manager = _get_library_manager(library_manager)
    library_path = manager.get_library_path(args.library)
    if library_path is None:
        raise ValueError(
            f"Library '{args.library}' was not found. Register or create the "
            "library before creating its workspace."
        )

    workspace_root = Path(library_path).expanduser().resolve()
    if not manager.is_valid_plugin_library(str(workspace_root)):
        raise ValueError(
            f"Workspace root must be a valid plugin library: {workspace_root}"
        )

    create_workspace(workspace_root, name=workspace_root.name)
    print(f"Created workspace in library '{args.library}': {workspace_root}")
    return 0


def _list_registered_plugins() -> Dict[str, Any]:
    plugins = {}
    libraries_path = rp.get_app_registry_path() / "libraries"
    if not libraries_path.is_dir():
        return plugins

    for plugin_path in sorted(libraries_path.glob("*/rpp_plugins/*.json")):
        plugin = json.loads(plugin_path.read_text(encoding="utf-8"))
        plugin_name = plugin.get("PluginName")
        if not isinstance(plugin_name, str) or not plugin_name:
            raise ValueError(
                f"Plugin registry file has no PluginName: {plugin_path}"
            )
        plugins[plugin_name] = plugin
    return plugins


def command_list_registry(args) -> None:
    registry_key = "PluginTypes" if args.plugin_types else "Plugins"
    if getattr(args, "registry", None):
        from .completion_metadata import registry_file
        supplied = registry_file(Path(args.registry).expanduser().resolve())
        registry = {registry_key: supplied[registry_key]}
    elif args.plugin_types:
        registry = registry_api.list_registered_plugin_types()
    else:
        registry = {"Plugins": _list_registered_plugins()}
    entries = registry.get(registry_key, {})

    library = args.library
    if library:
        entries = {
            entry_name: data
            for entry_name, data in entries.items()
            if data.get("Library") == library
            or entry_name.partition("::")[0] == library
        }
        registry = dict(registry)
        registry[registry_key] = entries

    if args.json:
        print(json.dumps(registry, indent=2, sort_keys=False))
        return

    entry_label = "plugin types" if args.plugin_types else "plugins"
    print(f"Total {entry_label}: {len(entries)}")
    if library:
        print(f"\n{library}:")
        entries_by_library = {library: entries}
    else:
        entries_by_library = {}
        for entry_name, data in entries.items():
            entry_library = data.get(
                "Library", entry_name.partition("::")[0] or "unknown")
            entries_by_library.setdefault(entry_library, {})[entry_name] = data

    for entry_library in sorted(entries_by_library):
        if not library:
            print(f"\n{entry_library}:")
        for entry_name in sorted(entries_by_library[entry_library]):
            data = entries_by_library[entry_library][entry_name]
            source_language = data.get("SourceLanguage", "?")
            name = data.get("Name", "?")
            print(f"- {entry_name} [{source_language}] {name}")


def command_registry_info(args) -> None:
    from .completion_metadata import Metadata
    metadata = Metadata(rp.RPP_HOME)
    registry = getattr(args, "registry", None)
    if registry:
        from .completion_metadata import registry_file
        registry_file(metadata.path(registry))  # Diagnose malformed/missing files for execution.
    matches = []
    for kind in ("Plugins", "PluginTypes"):
        for name, entry in metadata.entries(kind, registry).items():
            if args.tag in (name, entry.get("Id"), name.rpartition("::")[2]):
                matches.append((kind, name, entry))
    if not matches:
        print(f"No registry info found for tag '{args.tag}'")
        return
    if len(matches) > 1:
        options = ", ".join(f"{name} ({kind})" for kind, name, _ in matches)
        raise ValueError(f"Registry tag '{args.tag}' is ambiguous: {options}. "
                         "Use a qualified name, or 'rpp library LIBRARY info NAME [--type]' to select its kind.")
    print(json.dumps(matches[0][2], indent=2, sort_keys=False))


def command_compile(args) -> int:
    rp.load_and_set_config(LibraryManager())
    source_path = Path(args.source).expanduser().resolve()
    if not source_path.exists() or not source_path.is_file():
        raise ValueError(f"Plugin source file does not exist: {source_path}")

    plugin_type_extensions = get_supported_plugin_type_extensions()
    plugin_extensions = get_supported_plugin_extensions()
    source_ext = source_path.suffix.lower()

    if args.type == "plugin-type":
        if source_ext not in plugin_type_extensions:
            raise ValueError(f"Invalid plugin type source file extension:"
                + f" {source_ext}. Supported extensions: {plugin_type_extensions}")
        print(f"Compiled plugin type source: {source_path}")
        return 0
    if source_ext in [".cpp", ".hpp"]:
        from rpp_plugin_registrator.plugin_registrator.cpp import compile_cpp_plugin

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_out_dir = Path(tmp_dir)

            if args.plugin_type_name is None:
                succ, plugin_type, class_name = \
                    _cpp_try_extract_plugin_type_name_and_class_name_from_source(source_path)
            else:
                plugin_type = args.plugin_type_name
                class_name = None
                succ = True
            if succ is False or plugin_type is None:
                raise ValueError(f"Failed to extract plugin type name from source: {source_path}."
                    + " Compile with --plugin-type-name to specify the plugin type name.")

            plugin_type_library = plugin_type.split("::")[0]
            err_msg, compile_cmd, out_file_path = compile_cpp_plugin(source_path, args.library,
                plugin_type, plugin_type_library, tmp_out_dir,
                class_name=class_name, suppress_warnings=False,
                print_to_console=True, verbose=args.verbose)
        if err_msg:
            print(err_msg, file=sys.stderr)
            return 1
        print(f"Successfully compiled plugin source: {source_path}")
        return 0

    raise ValueError("Unsupported plugin source file extension:"
        +f" {source_ext}. Supported extensions: {plugin_type_extensions + plugin_extensions}")

def _cpp_try_extract_plugin_type_name_and_class_name_from_source(source_path: Path) \
         -> Tuple[bool, Optional[str], Optional[str]]:
    plugin_type_imports_re = r'^[ \t]*#[ \t]*include[ \t]*["<]([^">]*rpp_plugin_types[^">]*)[">]'
    base_class_pattern = re.compile(r"""
        class\s+
        (\S+)
        \s*:\s*
        (?:public|private|protected)?
        \s+(\S+)
    """, re.VERBOSE | re.DOTALL)
    with open(source_path, 'r', encoding='utf-8') as f:
        content = f.read()


    imports = re.findall(plugin_type_imports_re, content, re.MULTILINE)
    base_classes = base_class_pattern.findall(content)

    for b in base_classes:
        base_class = b[1]
        plugin_type = base_class
        plugin_name = plugin_type.split("::")[-1]
        class_name = b[0]
        for imp in imports:
            if plugin_name in imp:
                print("[RPP COMPILE]:"
                      + f" Found plugin type '{plugin_type}' in source: {source_path}\n")
                return True, plugin_type, class_name
    return False, None, None


def _render_bash_completion():
    from .shell_completion import render_bash_completion
    return render_bash_completion()


def command_completion(args):
    if (args.shell or "bash").lower() != "bash":
        raise ValueError("Only bash completion is currently supported.")
    print(_render_bash_completion(), end="")
