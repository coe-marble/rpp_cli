"""Read-only completion data. Never instantiate workspace/registry managers.

Only persisted metadata and statically visible parameter assignments are read;
user scripts, parameter modules, native plugins and GUI modules are not loaded.
"""
from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re


PLUGIN_EXTENSIONS = (".py", ".cpp", ".hpp")
SCRIPT_EXTENSIONS = (".py", ".cpp", ".hpp", ".c", ".h")
UNKNOWN = object()


def read_json(path, *, strict=False):
    try:
        text = Path(path).read_text(encoding="utf-8")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            # Library link files may use JSON5, as accepted by LibraryManager.
            import json5
            return json5.loads(text)
    except (OSError, ValueError, TypeError, ImportError, RecursionError) as error:
        if strict:
            raise ValueError(f"Cannot read metadata '{path}': {error}") from error
        return {}


def registry_file(path):
    """Load an explicit registry file for both execution and completion."""
    data = read_json(path, strict=True)
    if not isinstance(data, dict):
        raise ValueError(f"Registry '{path}' must contain a JSON object")
    result = {"Plugins": {}, "PluginTypes": {}}
    if any(key in data for key in result):
        for key in result:
            entries = data.get(key, {})
            if not isinstance(entries, dict) or any(not isinstance(item, dict) for item in entries.values()):
                raise ValueError(f"Registry '{path}': {key} must map names to metadata objects")
            result[key] = entries
    elif "PluginTypeName" in data or "PluginName" in data:
        kind = "PluginTypes" if "PluginTypeName" in data else "Plugins"
        name = data.get("PluginTypeName", data.get("PluginName"))
        if not isinstance(name, str) or not name:
            raise ValueError(f"Registry '{path}': entry name must be a nonempty string")
        result[kind][name] = data
    else:
        for name, entry in data.items():
            if not isinstance(entry, dict):
                raise ValueError(f"Registry '{path}': entry '{name}' must be a metadata object")
            kind = "PluginTypes" if "PluginTypeName" in entry else "Plugins"
            result[kind][name] = entry
    return result


def base_slot(spec):
    if not isinstance(spec, str):
        return None
    value = spec.strip()
    while True:
        match = re.fullmatch(r"(?:List|Option)\s*\[\s*(.*?)\s*\]", value)
        if not match:
            return value
        value = match.group(1)


@dataclass
class Component:
    data: dict
    folder: Path

    @property
    def id(self):
        return self.data.get("Id", self.folder.name)

    @property
    def name(self):
        value = self.data.get("Name")
        return value if isinstance(value, str) and value else self.id

    @property
    def linked(self):
        return "LinkedComponentId" in self.data


@dataclass
class Script:
    data: dict
    path: Path

    @property
    def name(self):
        value = self.data.get("ScriptName")
        return value if isinstance(value, str) and value else self.path.stem

    def references(self, root):
        names = {self.name, self.path.name, self.path.stem, str(self.path)}
        if self.path.is_relative_to(root):
            names.add(self.path.relative_to(root).as_posix())
        return names


class Metadata:
    def __init__(self, home=None, *, cwd=None, environ=None):
        self.environ = os.environ if environ is None else environ
        self.cwd = Path.cwd() if cwd is None else Path(cwd)
        self.home = self.path(home if home is not None else self.environ.get("RPP_HOME", str(Path.home() / ".rpp")))
        self._libraries = None
        self._entries = {}
        self._components = {}
        self._scripts = {}

    def path(self, value, base=None):
        # Expand known environment names without invoking a shell.
        value = re.sub(r"\$(?:\{(\w+)\}|(\w+))",
            lambda match: self.environ.get(match.group(1) or match.group(2), match.group(0)), str(value))
        path = Path(value).expanduser()
        return (path if path.is_absolute() else (base or self.cwd) / path).resolve()

    def libraries(self):
        if self._libraries is None:
            self._libraries = {}
            folder = self.home / "libraries"
            if folder.is_dir():
                for entry in sorted(folder.iterdir()):
                    if entry.name.startswith(".") or entry.name == "slprj":
                        continue
                    if entry.is_dir() and self._is_library(entry):
                        self._libraries[entry.name] = entry.resolve()
                    elif entry.suffix == ".json":
                        record = read_json(entry)
                        target = record.get("Path") if isinstance(record, dict) else None
                        if isinstance(target, str) and self._is_library(self.path(target)):
                            self._libraries[entry.stem] = self.path(target)
        return self._libraries

    @staticmethod
    def _is_library(path):
        return (path / "plugins.json").is_file() and any(
            (path / filename).is_file() for filename in ("package.json", "package.xml"))

    def workspace(self, reference="."):
        path = self.path(reference)
        if (path / ".rppws").is_dir():
            return path
        registered = self.libraries().get(str(reference))
        return registered if registered and (registered / ".rppws").is_dir() else None

    def entries(self, kind="Plugins", registry=None):
        key = (kind, registry)
        if key not in self._entries:
            entries = {}
            if registry:
                try:
                    entries = registry_file(self.path(registry))[kind]
                except ValueError:
                    pass
            else:
                subfolder = "rpp_plugins" if kind == "Plugins" else "rpp_plugin_types"
                root = self.home / "registry" / "libraries"
                for path in sorted(root.glob(f"*/{subfolder}/*.json")):
                    info = read_json(path)
                    if not isinstance(info, dict):
                        continue
                    name = info.get("PluginName" if kind == "Plugins" else "PluginTypeName")
                    if not name:
                        name = f"{path.parents[1].name}::{path.stem}"
                    if isinstance(name, str):
                        entries[name] = info
                legacy = self.home / "registry" / "rpp_plugin_types.json"
                if kind == "PluginTypes" and legacy.is_file():
                    try:
                        for name, info in registry_file(legacy)[kind].items():
                            entries.setdefault(name, info)
                    except ValueError:
                        pass
            field = "PluginName" if kind == "Plugins" else "PluginTypeName"
            self._entries[key] = {info.get(field, name): info for name, info in entries.items()
                                  if isinstance(info, dict) and isinstance(info.get(field, name), str)
                                  and info.get(field, name)}
        return self._entries[key]

    def scripts(self, root):
        if root is None:
            return []
        if root not in self._scripts:
            scripts = []
            for path in sorted((root / ".rppws" / "script_descriptions").glob("*.json")):
                info = read_json(path)
                if not isinstance(info, dict) or not isinstance(info.get("ScriptPath"), str):
                    continue
                source = self.path(info["ScriptPath"], root)
                if source.is_file() and source.suffix in SCRIPT_EXTENSIONS:
                    scripts.append(Script(info, source))
            self._scripts[root] = scripts
        return self._scripts[root]

    def script(self, root, reference):
        matches = [item for item in self.scripts(root) if reference in item.references(root)]
        return matches[0] if len(matches) == 1 else None

    def script_names(self, root, *, linked_only=False, prefix=""):
        scripts = [item for item in self.scripts(root) if not linked_only or item.data.get("Linked")]
        counts = Counter(item.name for item in scripts)
        result = []
        for item in scripts:
            preferred = item.name if counts[item.name] == 1 else str(item.path)
            result.append(preferred)
            if prefix and not preferred.startswith(prefix):
                result.extend(name for name in item.references(root) if name.startswith(prefix))
        return result

    def registered_scripts(self, root=None):
        loaded_libraries = {item.data.get("ScriptLibrary") for item in self.scripts(root)
                            if item.data.get("Linked")}
        available = {}
        for name, path in self.libraries().items():
            if name in loaded_libraries or (root and (path == root or name == root.name)):
                continue
            for script in self.scripts(path):
                if (not script.data.get("Linked") and
                        not Path(script.data["ScriptPath"]).expanduser().is_absolute() and
                        script.path.is_relative_to(path)):
                    available[f"{name}::{script.name}"] = script
        return available

    def components(self, root):
        if root is None:
            return []
        if root not in self._components:
            records = []
            for path in sorted((root / ".rppws" / "parts").glob("**/description.json")):
                info = read_json(path)
                if isinstance(info, dict) and isinstance(info.get("Id"), str):
                    records.append(Component(info, path.parent))
            self._components[root] = records
        return self._components[root]

    def component(self, root, reference):
        records = self.components(root)
        by_id = next((item for item in records if item.id == reference), None)
        matches = [item for item in records if item.name == reference]
        return by_id or (matches[0] if len(matches) == 1 else None)

    def component_names(self, records, prefix=""):
        counts = Counter(item.name for item in records)
        result = []
        for item in records:
            if counts[item.name] == 1:
                result.append(item.name)
            if counts[item.name] > 1 or (prefix and item.id.startswith(prefix)):
                result.append(item.id)
        return result

    def source_component(self, root, component):
        seen = set()
        while component and component.linked:
            key = (root, component.id)
            if key in seen:
                return None
            seen.add(key)
            source_workspace = component.data.get("LinkedComponentWorkspace")
            if source_workspace and source_workspace != root.name:
                root = self.workspace(source_workspace)
            component = self.component(root, component.data.get("LinkedComponentId"))
        return component

    def parent_slots(self, component):
        if not component or component.linked:
            return {}
        info = self.entries().get(component.data.get("PluginName"), {})
        metadata = info.get("PluginMetadata", {})
        metadata = metadata if isinstance(metadata, dict) else {}
        declared = metadata.get("Components", {})
        slots = dict(declared) if isinstance(declared, dict) else {}
        persisted = component.data.get("SubcomponentSpec", {})
        slots.update(persisted if isinstance(persisted, dict) else {})
        return slots

    def children(self, root, parent, slot=None):
        if not parent:
            return []
        result = []
        assigned = parent.data.get("Subcomponents", {})
        if not isinstance(assigned, dict):
            return []
        for name, entries in assigned.items():
            if slot is not None and slot != name:
                continue
            if not isinstance(entries, list):
                entries = [entries]
            for entry in entries:
                if isinstance(entry, dict):
                    item = self.component(root, entry.get("Id"))
                    if item:
                        result.append(item)
        return result

    def parameter_data(self, root, component):
        component = self.source_component(root, component)
        if component is None:
            return {}, {}
        persisted = {}
        try:
            source = (component.folder / "params" / "parameters.py").read_text(encoding="utf-8")
            tree = ast.parse(source)
            for cls in tree.body:
                if not isinstance(cls, ast.ClassDef) or cls.name != "ComponentParameters":
                    continue
                for statement in cls.body:
                    if isinstance(statement, ast.Assign):
                        targets, value = statement.targets, statement.value
                    elif isinstance(statement, ast.AnnAssign):
                        if statement.value is None:
                            continue
                        targets, value = [statement.target], statement.value
                    else:
                        continue
                    if isinstance(value, ast.Lambda):
                        continue
                    for target in targets:
                        if isinstance(target, ast.Name) and not target.id.startswith("_"):
                            try:
                                persisted[target.id] = ast.literal_eval(value)
                            except (ValueError, TypeError, SyntaxError, RecursionError):
                                persisted[target.id] = UNKNOWN
        except (OSError, SyntaxError, ValueError, RecursionError):
            pass
        plugin = self.entries().get(component.data.get("PluginName"), {})
        metadata = plugin.get("PluginMetadata", {})
        declared = metadata.get("Parameters", {}) if isinstance(metadata, dict) else {}
        return persisted, declared if isinstance(declared, dict) else {}
