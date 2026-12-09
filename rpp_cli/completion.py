"""Context-aware completion over the CLI grammar, without executing commands."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import sys

from .completion_metadata import Metadata, PLUGIN_EXTENSIONS, SCRIPT_EXTENSIONS, base_slot
from .parsers import BUILD_TYPES, REGISTRY_SETTINGS, build_library_parser, build_parser, build_test_parser


@dataclass
class Token:
    text: str
    start: int
    end: int
    operator: bool = False


def tokenize(line):
    """Tolerate unfinished quotes; decode quoting without evaluating shell code."""
    tokens, value = [], []
    start, quote, index = None, None, 0
    while index < len(line):
        char = line[index]
        if quote is None and (char.isspace() or char in ";|&"):
            if start is not None:
                tokens.append(Token("".join(value), start, index))
                start, value = None, []
            if char in ";|&" or char == "\n":
                end = index + 1
                if char in "|&" and line[end:end + 1] == char:
                    end += 1
                tokens.append(Token(line[index:end], index, end, True))
                index = end
            else:
                index += 1
            continue
        if start is None:
            start = index
        if char in "\"'" and quote is None:
            quote = char
        elif char == quote:
            quote = None
        elif char == "\\" and quote != "'" and index + 1 < len(line):
            following = line[index + 1]
            if quote is None or following in '\\"$`\n':
                if following != "\n":
                    value.append(following)
                index += 1
            else:
                value.append(char)
        else:
            value.append(char)
        index += 1
    if start is not None:
        tokens.append(Token("".join(value), start, len(line)))
    return tokens


def _decode(value):
    return "".join(token.text for token in tokenize(value) if not token.operator)


def _native_word(value):
    # Bash may pass a single word containing literal spaces, quoted or escaped.
    result, end = [], 0
    for token in tokenize(value):
        result.extend((value[end:token.start], token.text))
        end = token.end
    return "".join(result) + value[end:]


class Context:
    def __init__(self):
        self.values, self.used = {}, set()
        self.pending, self.invalid, self.end_options = None, False, False
        self.enter(build_parser())

    def enter(self, parser):
        # Preserve public REMAINDER syntax while using the same nested grammar
        # as the library/test dispatchers.
        scope = parser.completion_scope
        if scope == ("library",) and any(a.dest == "library_args" for a in parser._actions):
            parser = build_library_parser()
        elif scope == ("test",) and any(a.dest == "test_args" for a in parser._actions):
            parser = build_test_parser()
        self.parser = parser
        self.positionals = [action for action in parser._actions if not action.option_strings]
        self.position = 0
        for action in parser._actions:
            if action.dest not in self.values and action.default is not argparse.SUPPRESS:
                self.values[action.dest] = action.default

    def option(self, word):
        options = self.parser._option_string_actions
        key, separator, value = word.partition("=")
        if key in options:
            return options[key], value if separator else None
        if key.startswith("--") and self.parser.allow_abbrev:
            matches = [action for name, action in options.items() if name.startswith(key)]
            if len(matches) == 1:
                return matches[0], value if separator else None
        if word.startswith("-") and not word.startswith("--") and len(word) > 2:
            action = options.get(word[:2])
            if action is not None and action.nargs != 0:
                return action, word[2:]
        return None, None

    def current(self):
        return self.positionals[self.position] if self.position < len(self.positionals) else None

    def consume(self, word):
        if self.pending:
            self.values[self.pending.dest] = word
            self.pending = None
            return
        if not self.end_options and word == "--":
            self.end_options = True
            return
        if not self.end_options:
            option, inline = self.option(word)
            if option is not None:
                self.used.add(option.dest)
                if option.nargs == 0:
                    self.values[option.dest] = option.const if option.const is not None else True
                elif inline is not None:
                    self.values[option.dest] = inline
                else:
                    self.pending = option
                return
            if word.startswith("-"):
                self.invalid = True
                return
        action = self.current()
        if isinstance(action, argparse._SubParsersAction):
            if word in action.choices:
                self.values[action.dest] = word
                self.enter(action.choices[word])
            elif self.parser.completion_scope == ("library",):
                self.values["library"] = word
                self.enter(build_library_parser(scoped=True))
            else:
                self.invalid = True
        elif action is None:
            self.invalid = True
        else:
            if action.nargs in ("+", "*"):
                previous = self.values.get(action.dest)
                self.values[action.dest] = [*(previous if isinstance(previous, list) else []), word]
            else:
                self.values[action.dest] = word
                self.position += 1

    def future_options(self, words):
        """Options after the cursor also select registry, type and configuration."""
        if self.end_options:
            return
        pending = None
        for word in words:
            if pending is not None:
                self.values[pending.dest] = word
                pending = None
                continue
            if word == "--":
                break
            action, inline = self.option(word)
            if action is None:
                continue
            self.used.add(action.dest)
            if action.nargs == 0:
                self.values[action.dest] = action.const if action.const is not None else True
            elif inline is not None:
                self.values[action.dest] = inline
            else:
                pending = action


def _paths(metadata, prefix, *, base=None, directories=False, extensions=None):
    if prefix == "~":
        return ["~/"]
    parent, separator, name = prefix.rpartition("/")
    directory = metadata.path(parent + "/" if separator else ".", base)
    result = []
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            if not path.name.startswith(name) or (path.name.startswith(".") and not name.startswith(".")):
                continue
            candidate = (parent + "/" if separator else "") + path.name
            if path.is_dir():
                result.append(candidate + "/")
            elif not directories and (extensions is None or path.suffix.lower() in extensions):
                result.append(candidate)
    return result


def _root(metadata, context):
    reference = context.values.get("workspace") or "."
    if reference == "." and context.values.get("root") and context.parser.completion_scope in (
            ("ws", "info"), ("ws", "script", "list"), ("ws", "script", "load")):
        reference = context.values["root"]
    return metadata.workspace(reference)


def _configuration(script, context):
    if not script:
        return {}
    name = context.values.get("configuration_name") or script.data.get("ActiveConfiguration")
    configuration = script.data.get("Configurations", {}).get(name, {})
    return configuration.get("Components", {}) if isinstance(configuration, dict) else {}


def _ids(entries):
    if isinstance(entries, list):
        return {identity for entry in entries for identity in _ids(entry)}
    if isinstance(entries, dict):
        return {entries["Id"]} if isinstance(entries.get("Id"), str) else set()
    return {entries} if isinstance(entries, str) else set()


def _values(kind, prefix, context, metadata):
    values, scope = context.values, context.parser.completion_scope
    registry = values.get("registry")
    if kind == "directory":
        return _paths(metadata, prefix, directories=True)
    if kind == "workspace":
        return [name for name, path in metadata.libraries().items() if (path / ".rppws").is_dir()] + _paths(
            metadata, prefix, directories=True)
    if kind == "library":
        if registry:
            return sorted({info.get("Library", name.partition("::")[0])
                for category in ("Plugins", "PluginTypes")
                for name, info in metadata.entries(category, registry).items()})
        result = list(metadata.libraries())
        if scope == ("library", "refresh"):
            selected = values.get("library") or []
            return [name for name in result if name not in selected]
        if scope == ("registry", "list"):
            category = "PluginTypes" if values.get("plugin_types") else "Plugins"
            result += [info.get("Library", name.partition("::")[0])
                       for name, info in metadata.entries(category).items()]
        return result
    if kind in ("plugin", "plugin_type", "registry_entry", "library_entry", "compatible_plugin"):
        category = "PluginTypes" if kind == "plugin_type" or values.get("plugin_types") else "Plugins"
        entries = dict(metadata.entries(category, registry))
        if kind == "registry_entry":
            records = [*entries.items(), *metadata.entries("PluginTypes", registry).items()]
            return [name for name, _ in records] + [info["Id"] for _, info in records
                if prefix and isinstance(info.get("Id"), str) and info["Id"].startswith(prefix)]
        if kind == "library_entry":
            library = values.get("library", "")
            used = values.get("plugin_name")
            used = used if isinstance(used, list) else []
            already = {name if "::" in name else f"{library}::{name}" for name in used}
            return [name if prefix.startswith(library + "::") or "::" in name.removeprefix(library + "::")
                else name.removeprefix(library + "::")
                for name, info in entries.items() if name not in already and
                info.get("Library", name.partition("::")[0]) == library]
        if kind == "compatible_plugin":
            root = _root(metadata, context)
            parent = metadata.component(root, values.get("parent_component"))
            expected = base_slot(metadata.parent_slots(parent).get(values.get("slot_name")))
            return [name for name, info in entries.items() if expected and info.get("PluginType") == expected]
        return list(entries)
    if kind == "json_file":
        return _paths(metadata, prefix, extensions=(".json", ".json5"))
    if kind in ("plugin_source", "compile_source", "script_source"):
        extensions = SCRIPT_EXTENSIONS if kind == "script_source" else PLUGIN_EXTENSIONS
        if kind == "compile_source":
            extensions = (".capnp",) if values.get("type") == "plugin-type" else (".cpp", ".hpp")
        elif kind == "plugin_source":
            if scope == ("registry", "describe"):
                language = values.get("language")
                extensions = ((".py",) if language == "python" else (".cpp", ".hpp") if language == "cpp"
                              else (*PLUGIN_EXTENSIONS, ".capnp"))
            elif values.get("plugin_types"):
                extensions = (".capnp",)
        return _paths(metadata, prefix, extensions=extensions)
    if kind in ("setting", "persisted_setting", "setting_value"):
        if kind == "setting":
            return list(REGISTRY_SETTINGS)
        if kind == "persisted_setting":
            from .completion_metadata import read_json
            persisted = read_json(metadata.home / "config.json")
            keys = persisted if isinstance(persisted, dict) else {}
            return list(REGISTRY_SETTINGS) + [key for key in keys if isinstance(key, str) and key.isupper()]
        setting = values.get("setting_name")
        if setting == "USE_ROS2_COMPILATION":
            return ["true", "false"]
        if setting == "BUILD_TYPE":
            return list(BUILD_TYPES)
        return _paths(metadata, prefix, directories=True) if setting == "RPP_CPP_CORE_PATH" else []
    if kind in ("new", "flag", "remainder"):
        return []
    root = _root(metadata, context)
    if kind == "workspace_directory":
        return _paths(metadata, prefix, base=root, directories=True) if root else []
    if kind == "registered_script":
        scripts = metadata.registered_scripts(root)
        libraries = {}
        for name in scripts:
            library = name.partition("::")[0]
            libraries[library] = libraries.get(library, 0) + 1
        return list(scripts) + [name for name, count in libraries.items() if count == 1]
    if kind == "script":
        return metadata.script_names(root, prefix=prefix)
    if kind in ("import_script", "import_configuration"):
        references = metadata.script_names(root, linked_only=True)
        if kind == "import_script":
            return [name for name in references if "::" in name]
        source_name = values.get("source_script_name", "")
        library, separator, script_name = source_name.partition("::")
        if not separator or source_name not in references:
            return []
        source = metadata.script(metadata.workspace(library), script_name)
        return list(source.data.get("Configurations", {})) if source else []
    script = metadata.script(root, values.get("script_name"))
    assignments = _configuration(script, context)
    if kind == "configuration":
        return list(script.data.get("Configurations", {})) if script else []
    if kind == "script_slot":
        return list(script.data.get("Spec", {})) if script else []
    component = metadata.component(root, values.get("component_reference"))
    if kind == "assigned_slot":
        return [slot for slot, entries in assignments.items() if component and component.id in _ids(entries)]
    parent = metadata.component(root, values.get("parent_component"))
    if kind in ("parent_slot", "populated_parent_slot"):
        slots = metadata.parent_slots(parent)
        return [name for name in slots if kind == "parent_slot" or metadata.children(root, parent, name)]
    if kind in ("parameter", "persisted_parameter", "parameter_value"):
        persisted, declared = metadata.parameter_data(root, component)
        if kind == "persisted_parameter":
            return list(persisted)
        if kind == "parameter":
            return [*persisted, *declared]
        key = values.get("parameter_name")
        description = declared.get(key, {})
        description = description if isinstance(description, dict) else {}
        parameter_type = str(description.get("type", description.get("Type", ""))).lower()
        choices = description.get("choices", description.get("Choices", description.get("EnumValues")))
        if isinstance(choices, (list, dict)):
            return [choice if isinstance(choice, str) else json.dumps(choice) for choice in choices]
        if parameter_type in ("bool", "boolean") or isinstance(persisted.get(key), bool):
            return ["true", "false"]
        if parameter_type in ("path", "file", "directory"):
            return _paths(metadata, prefix, directories=parameter_type == "directory")
        return []
    records = metadata.components(root)
    if kind == "parent_component":
        records = [item for item in records if metadata.parent_slots(item)]
        if scope[-1] == "remove":
            records = [item for item in records if metadata.children(root, item)]
    elif kind == "duplicable_component":
        records = [item for item in records if not item.linked]
    elif kind == "child_component":
        records = metadata.children(root, parent, values.get("slot_name"))
    elif kind in ("assigned_component", "assignable_component"):
        slot = values.get("slot_name")
        selected = assignments.get(slot, []) if slot else list(assignments.values())
        assigned = _ids(selected)
        if kind == "assigned_component":
            records = [item for item in records if item.id in assigned]
        else:
            specs = metadata.parent_slots(parent) if "subcomponent" in scope else script.data.get("Spec", {}) if script else {}
            expected = base_slot(specs.get(slot))
            records = [item for item in records if not item.linked and expected and
                       item.data.get("PluginType") == expected and item.id not in assigned and
                       (parent is None or item.id != parent.id)]
    elif kind != "component":
        return []
    return metadata.component_names(records, prefix)


def _complete(line, point=None, *, native_word=None, cwd=None, environ=None):
    """Return insertion strings. POINT uses Bash/Readline's UTF-8 byte offset."""
    encoded = line.encode("utf-8")
    point = len(encoded) if point is None else max(0, min(point, len(encoded)))
    point = len(encoded[:point].decode("utf-8", errors="ignore"))
    tokens = tokenize(line)
    segment_start = max((token.end for token in tokens if token.operator and token.end <= point), default=0)
    segment_end = min((token.start for token in tokens if token.operator and token.start >= point), default=len(line))
    tokens = [token for token in tokens if not token.operator and token.start >= segment_start and token.end <= segment_end]
    current = next((token for token in tokens if token.start <= point < token.end or
                    token.start < point == token.end), None)
    prefix = _decode(line[current.start:point]) if current else ""
    left = [token.text for token in tokens if token is not current and token.end <= point]
    right = [token.text for token in tokens if token is not current and token.start >= point]
    program = next((index for index, word in enumerate(left) if Path(word).name == "rpp"), None)
    if program is None:
        return []
    context = Context()
    for word in left[program + 1:]:
        context.consume(word)
    if context.invalid:
        return []
    context.future_options(right)
    metadata = Metadata(context.values.get("rpp_home"), cwd=cwd, environ=environ)
    action = context.pending
    inline_prefix = ""
    value_prefix = prefix
    if action is None and not context.end_options and prefix.startswith("-"):
        option, inline = context.option(prefix)
        if option is not None and option.nargs != 0 and inline is not None:
            action, value_prefix = option, inline
            inline_prefix = prefix[:-len(inline)] if inline else prefix
        else:
            return sorted({name for name, option in context.parser._option_string_actions.items()
                           if name.startswith(prefix) and option.dest not in context.used})
    if action is None:
        action = context.current()
    commands = []
    if isinstance(action, argparse._SubParsersAction):
        commands = [name for name, parser in action.choices.items()
                    if not getattr(parser, "completion_hidden", False)]
        candidates = []
        if value_prefix and context.parser.completion_scope == ("library",):
            candidates = list(metadata.libraries())
    elif action is None:
        candidates = [name for name, option in context.parser._option_string_actions.items()
                      if option.dest not in context.used] if not context.end_options else []
    elif action.choices is not None:
        candidates = list(action.choices)
    else:
        candidates = _values(action.completion_kind, value_prefix, context, metadata)
    # Sort each group separately, then deduplicate without interleaving names
    # with commands. Empty command positions offer only commands.
    candidates = list(dict.fromkeys(
        inline_prefix + value
        for group in (commands, candidates)
        for value in sorted({str(value) for value in group})
        if value.startswith(value_prefix)
    ))
    # Bash splits qualified names and --option=value on its word-break chars.
    # Replace only the fragment Readline will actually replace, preserving ::,
    # equals signs, and any already-typed path prefix.
    if native_word is not None:
        native = _native_word(native_word)
        offset = len(prefix) - len(native) if prefix.endswith(native) else 0
        candidates = [value[offset:] for value in candidates if value.startswith(prefix[:offset])]
    return candidates


def complete(line, point=None, *, native_word=None, cwd=None, environ=None):
    try:
        return _complete(line, point, native_word=native_word, cwd=cwd, environ=environ)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        # Registry/workspace files may disappear or be half-published while
        # registration runs. Completion must remain quiet and read-only.
        return []


def completion_main(arguments):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--line", required=True)
    parser.add_argument("--point", type=int)
    parser.add_argument("--word")
    try:
        args = parser.parse_args(arguments)
        values = complete(args.line, args.point, native_word=args.word)
        for value in values:
            if "\0" not in value:
                sys.stdout.buffer.write(value.encode("utf-8") + b"\0")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        # Missing/changing metadata is ordinary while typing, not a CLI failure.
        return 0
    return 0
