# rpp_cli

Command-line entry point for RPP registry, library, workspace, and [component][glossary-component] operations.

Register or refresh a library using parallel plugin compilation:

```bash
rpp library register /path/to/library --link --jobs 4 --build-type OptimizedRelease
rpp library refresh rpp_control rpp_localization --override -j 4 --build-type ReleaseWithSymbols
```

Pass one or more names to `refresh`. The command checks that each library exists,
processes them in the order given, and stops on the first failure. Registration
and refresh skip libraries when both the package version and the registrator
version match the completed registration. Pass `--override` to rebuild the
library's plugin types and plugins after edits that leave the versions unchanged.
The same options apply to each library in a refresh command.

`--jobs` must be a positive integer and defaults to 4. Schemas are prepared in
Cap'n Proto dependency order, then C++ type interfaces compile in parallel using
the job limit. Type publication finishes before plugin compilation starts. Build profiles
are Debug, Release, ReleaseWithSymbols (also RelWithDebInfo), and OptimizedRelease
(`-O3` with GCC/Clang). Registration progress and tagged compiler output are
reported through the RPP logger on stderr.
CLI mode omits the `INFO:` prefix, lists schema order one file per line, and uses
library-relative source paths. Warnings and errors keep their severity labels.

Enable Bash Tab completion in the active shell:

```bash
eval "$(rpp completion --shell bash)"
```

Completion covers every command and flag, build profiles, supported source files,
registered libraries/plugins/types, and workspace scripts/configurations,
components, compatible slots and persisted parameter names. It respects
`--rpp-home`, `RPP_HOME`, options after the cursor, quoted paths and `::` names.
New names, numeric arguments and arbitrary JSON remain free-form. Parameter
values offer known booleans and declared choices. The completion backend reads
metadata without initializing a registry, importing plugins/GUI/ROS, or executing
script and parameter files. Bash handles common prefixes and multiple matches
using the user's normal completion settings.
Where commands and names share an argument, an empty prefix offers only
commands. Typing a prefix also offers matching names, with commands first and
each group sorted alphabetically.

`registry list/info --registry FILE` reads an explicit JSON/JSON5 registry.
`registry info` accepts plugin and plugin-type names or IDs, rejecting ambiguous
matches with instructions for selecting a library and kind. `registry describe`
honors `--language` and `--plugin-id`/`--id` overrides.

Documentation is maintained in `rpp_docs`:

- [CLI reference](../../rpp_docs/docs/cli.md).
- [Registry upgrades](../../rpp_docs/docs/registry.md#upgrade-an-existing-registry).

[Read the guide on GitHub](https://github.com/coe-marble/rpp_docs/blob/develop/docs/cli.md).

[glossary-component]: https://github.com/coe-marble/rpp_docs/blob/develop/docs/glossary.md#component "Component: a saved plugin configuration with parameters and optional subcomponents."
