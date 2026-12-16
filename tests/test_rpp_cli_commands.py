import argparse
import importlib
import io
import json
import sys
import tempfile
from contextlib import contextmanager
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock
import rpp_plugin_registrator.plugin_type_registrator as ptyp_reg_api
import pytest


def load_registrator_functions():
    import rpp_cli.commands as registrator
    return registrator

#TODO: Fix this
RPP_TESTING_PATH = Path(__file__).parent.parent.parent.resolve() \
    / "rpp_testing" / "rpp_testing"
FIXTURE_LIB_PATH = RPP_TESTING_PATH / "data" / "test_libs" / "test_lib_nn"

class BaseRegistratorTests:
    @pytest.fixture(autouse=True)
    def _registrator(self, monkeypatch):
        self.reg = load_registrator_functions()
        monkeypatch.setattr(sys, "path", sys.path.copy())
        yield

    @contextmanager
    def _temp_registry_home(self, scaffold_languages=None):

        import rpp_plugin_registrator.plugin_type_registrator
        if scaffold_languages is not None:
            rpp_plugin_registrator.plugin_type_registrator.SCAFFOLD_LANGUAGES = scaffold_languages
        else:
            rpp_plugin_registrator.plugin_type_registrator.SCAFFOLD_LANGUAGES = ["python"]

        import rpp_plugin_registrator.registry_config as rp
        self.original_rpp_home = rp.RPP_HOME
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / ".rpp"
            home.mkdir(parents=True, exist_ok=True)
            self.manager = self.reg.LibraryManager(rpp_home=home)
            try:
                yield home
            finally:
                rp.RPP_HOME = self.original_rpp_home
                rp.reset_module()
                rpp_plugin_registrator.plugin_type_registrator.reset_module()

class TestCLICommands(BaseRegistratorTests):

    def test_describe_plugin_prints_json_to_stdout(self):
        with self._temp_registry_home() as td:
            source = Path(td) / "sample_plugin.py"
            source.write_text(
                """
from rpp_plugin_types.rpp_testing import MotionController2D

class SamplePlugin(MotionController2D):
    def name(self) -> str:
        return \"sample\"

    def execute(self, input: str) -> str:
        return input
""".strip()
                + "\n",
                encoding="utf-8",
            )

            args = argparse.Namespace(source=str(source))
            out = io.StringIO()
            with redirect_stdout(out):
                self.reg.command_describe(args)

            payload = json.loads(out.getvalue())
            payload = payload[0]
            assert payload["SourceFile"] == str(source)
            assert payload["SourceLanguage"] == "python"
            assert payload["PluginType"] == "rpp_testing::MotionController2D"
            assert payload["ClassName"] == "SamplePlugin"
            assert payload["ValidationResult"]["IsValid"] == True
            assert payload["ValidationResult"]["Message"] is None


    def test_describe_plugin_type_prints_json_to_stdout(self):
        with self._temp_registry_home() as td:
            source = Path(td) / "sample_plugin_type.capnp"
            source.write_text(
                """@0xabcdefabcdefabcdef;
using Anot = import "rpp_common/anot.capnp";
interface SamplePluginType $Anot.plugin("SamplePluginType") {
  item @0 () -> ();
}
""",
                encoding="utf-8",
            )
            args = argparse.Namespace(source=str(source), language=None, plugin_id=None)
            out = io.StringIO()
            with redirect_stdout(out):
                self.reg.command_describe(args)

            payload = json.loads(out.getvalue())
            payload = payload[0]
            assert payload["SourceLanguage"] == "capnp"
            assert payload["ClassName"] == "SamplePluginType"
            assert payload["ValidationResult"]["IsValid"] == True

    def test_registry_config_get_reads_persisted_setting(self):
        with self._temp_registry_home():
            self.reg.rp.set_to_config("USE_ROS2_COMPILATION", "true")
            self.reg.rp.reset_module()
            args = argparse.Namespace(setting_name="USE_ROS2_COMPILATION")
            output = io.StringIO()

            with redirect_stdout(output):
                self.reg.command_registry_config_get(args)

            assert json.loads(output.getvalue()) == {"USE_ROS2_COMPILATION": True}

    def test_registry_get_setting_reads_persisted_compilation_mode(self):
        with self._temp_registry_home():
            self.reg.rp.set_to_config("USE_ROS2_COMPILATION", "true")
            self.reg.rp.reset_module()

            assert self.reg.rp.get_setting("USE_ROS2_COMPILATION")

    def test_registry_config_set_uses_structured_arguments(self):
        with self._temp_registry_home():
            args = argparse.Namespace(
                setting_name="USE_ROS2_COMPILATION",
                setting_value="true",
            )

            result = self.reg.command_registry_config_set(args)

            assert result == 0
            assert self.reg.rp.get_setting("USE_ROS2_COMPILATION")


    def test_registry_config_set_to_config_requires_uppercase_setting_name(self):
        with self._temp_registry_home() as td:
            with pytest.raises(ValueError):
                args = argparse.Namespace(expression="lowercase_setting=value")
                self.reg.command_registry_setting(args)

    def test_registry_config_set_to_config_sets_value_in_config_file(self):
        with self._temp_registry_home() as td:
            setting_name = "USE_ROS2_COMPILATION"
            setting_value = "true"
            args = argparse.Namespace(expression=f"{setting_name}={setting_value}")

            import rpp_plugin_registrator.registry_config as rp
            assert rp.get_setting(setting_name) == False
            self.reg.command_registry_setting(args)

            config_path = rp.get_app_config_path()
            assert config_path.exists(), f"Config file does not exist: {config_path}"

            with open(config_path, "r", encoding="utf-8") as f:
                config_data = json.load(f)

            assert setting_name in config_data
            assert config_data[setting_name] == True
            assert hasattr(rp, setting_name)
            assert rp.get_setting(setting_name) == True


    def test_init_home_forces_initialization_override(self):
        args = argparse.Namespace(override=True, init_anot_only=False)
        with mock.patch.object(self.reg.registry_api, "ensure_rpp_layout") as ensure_layout:
            self.reg.command_init_home(args)
        ensure_layout.assert_called_once_with(
            override_initialization=True,
            init_anot_only=False,
        )

    def test_init_home_accepts_anot_only_option(self):
        import rpp_cli.cli as cli

        parser = cli.build_parser()
        args = parser.parse_args(["init-home", "--init-anot-only"])

        assert args.init_anot_only

    def test_pm_command_invokes_gui_main(self):
        args = argparse.Namespace()
        fake_gui_module = mock.Mock()
        fake_gui_module.main.return_value = 0

        with mock.patch("rpp_cli.commands.importlib.import_module", return_value=fake_gui_module) as import_module:
            result = self.reg.command_pm(args)

        import_module.assert_called_once_with("rpp_plugin_registrator.gui")
        fake_gui_module.main.assert_called_once_with()
        assert result == 0


    def test_registry_list_plugins_reads_plugin_metadata_files(self):
        with self._temp_registry_home() as home:
            plugin_path = (
                home
                / "registry"
                / "libraries"
                / "rpp_control"
                / "rpp_plugins"
                / "WaterjetAllocator.json"
            )
            plugin_path.parent.mkdir(parents=True)
            plugin_path.write_text(
                json.dumps(
                    {
                        "PluginName": "rpp_control::WaterjetAllocator",
                        "Name": "WaterjetAllocator",
                        "SourceLanguage": "cpp",
                    }
                ),
                encoding="utf-8",
            )
            output = io.StringIO()

            with redirect_stdout(output):
                self.reg.command_list_registry(
                    argparse.Namespace(plugin_types=False, json=False, library=None)
                )

            assert "rpp_control::WaterjetAllocator" in output.getvalue()

    def test_registry_list_groups_unfiltered_entries_by_library(self):
        registry = {
            "PluginTypes": {
                "rpp_testing::DisturbanceGenerator2D": {
                    "Library": "rpp_testing",
                    "Name": "DisturbanceGenerator2D",
                    "SourceLanguage": "capnp",
                },
                "rpp_control::MotionController2D": {
                    "Library": "rpp_control",
                    "Name": "MotionController2D",
                    "SourceLanguage": "capnp",
                },
            }
        }
        output = io.StringIO()

        with mock.patch.object(
            self.reg.registry_api,
            "list_registered_plugin_types",
            return_value=registry,
        ), redirect_stdout(output):
            self.reg.command_list_registry(
                argparse.Namespace(plugin_types=True, json=False, library=None)
            )

        assert "rpp_testing:" in output.getvalue()
        assert "rpp_control:" in output.getvalue()

    def test_registry_list_filters_entries_by_library(self):
        registry = {
            "PluginTypes": {
                "rpp_testing::DisturbanceGenerator2D": {
                    "Library": "rpp_testing",
                    "Name": "DisturbanceGenerator2D",
                    "SourceLanguage": "capnp",
                },
                "rpp_control::MotionController2D": {
                    "Library": "rpp_control",
                    "Name": "MotionController2D",
                    "SourceLanguage": "capnp",
                },
            }
        }
        output = io.StringIO()

        with mock.patch.object(
            self.reg.registry_api,
            "list_registered_plugin_types",
            return_value=registry,
        ), redirect_stdout(output):
            self.reg.command_list_registry(
                argparse.Namespace(
                    plugin_types=True, json=False, library="rpp_control"
                )
            )

        assert "rpp_control::MotionController2D" in output.getvalue()
        assert "rpp_testing::DisturbanceGenerator2D" not in output.getvalue()

    @pytest.mark.parametrize("type_option", [[], ["--type"]])
    def test_registry_list_selects_plugins_by_default_and_types_with_flag(self, type_option):
        parser = importlib.import_module("rpp_cli.cli").build_parser()
        args = parser.parse_args([
            "registry", "list", *type_option, "--json", "--library", "example"
        ])
        entries = {
            "example::Selected": {"Library": "example"},
            "other::Excluded": {"Library": "other"},
        }
        output = io.StringIO()

        with mock.patch.object(
            self.reg, "_list_registered_plugins", return_value=entries
        ) as list_plugins, mock.patch.object(
            self.reg.registry_api, "list_registered_plugin_types",
            return_value={"PluginTypes": entries},
        ) as list_types, redirect_stdout(output):
            args.func(args)

        expected_key = "PluginTypes" if type_option else "Plugins"
        assert json.loads(output.getvalue()) == {
            expected_key: {"example::Selected": {"Library": "example"}}
        }
        if type_option:
            list_types.assert_called_once_with()
            list_plugins.assert_not_called()
        else:
            list_plugins.assert_called_once_with()
            list_types.assert_not_called()


class TestLibraryCommands(BaseRegistratorTests):

    def _register_test_lib_nn_dependencies(self):
        """Make the fixture's declared library dependency current first."""
        dependency = self.manager.get_or_create_plugin_library("data_driven_lib")
        self.manager.refresh_plugin_library(dependency.name)

    def test_library_registers_fixture_from_tests_data(self):
        with self._temp_registry_home() as home:
            fixture_lib = FIXTURE_LIB_PATH
            assert fixture_lib.exists(), f"Missing fixture library: {fixture_lib}"
            self._register_test_lib_nn_dependencies()

            args = argparse.Namespace(library_args=["register", str(fixture_lib)])
            self.reg.command_library(args, self.manager)

            libraries = self.manager.list_plugin_libraries()
            library_names = {lib["Name"] for lib in libraries}

            assert "test_lib_nn" in library_names

    def test_library_registers_fixture_plugin_types_from_plugins_json(self):
        with self._temp_registry_home() as home:
            fixture_lib = FIXTURE_LIB_PATH
            self._register_test_lib_nn_dependencies()
            args = argparse.Namespace(library_args=["register", str(fixture_lib)])

            self.reg.command_library(args, self.manager)

            manifest_path = home / "registry" / "libraries" / "test_lib_nn" / "manifest.json"
            assert manifest_path.exists()

            # test plugin type
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            assert "PluginTypes" in payload
            assert "test_lib_nn::TestNNType" in payload["PluginTypes"]
            nn_plugin = payload["PluginTypes"]["test_lib_nn::TestNNType"]
            assert nn_plugin["Library"] == "test_lib_nn"
            assert nn_plugin["PluginTypeName"] == "test_lib_nn::TestNNType"
            assert nn_plugin["ClassName"] == "TestNNType"

            # test plugin1
            assert "Plugins" in payload
            assert "test_lib_nn::TestController" in payload["Plugins"]
            plugin = payload["Plugins"]["test_lib_nn::TestController"]
            assert plugin["Library"] == "test_lib_nn"
            assert plugin["PluginType"] == "test_lib_nn::TestNNType"
            assert plugin["PluginName"] == "test_lib_nn::TestController"
            assert plugin["SourceLanguage"] == "python"

            plugin = payload["Plugins"]["test_lib_nn::TestController_common"]
            assert plugin["Library"] == "test_lib_nn"
            assert plugin["PluginType"] == "rpp_testing::MotionController2D"
            assert plugin["PluginName"] == "test_lib_nn::TestController_common"
            assert plugin["SourceLanguage"] == "python"

    def test_library_register_path_calls_register_component_library(self):
        with self._temp_registry_home():
            with tempfile.TemporaryDirectory() as td:
                lib_path = Path(td) / "my_lib"
                lib_path.mkdir(parents=True, exist_ok=True)

                manager = mock.Mock()
                manager.register_plugin_library.return_value = str(lib_path)

                args = argparse.Namespace(library_args=["register", str(lib_path)])
                self.reg.command_library(args, library_manager=manager)

                manager.register_plugin_library.assert_called_once_with(
                    str(lib_path.resolve()),
                    link_register=False,
                )

    def test_library_register_path_supports_link_install(self):
        with self._temp_registry_home():
            with tempfile.TemporaryDirectory() as td:
                lib_path = Path(td) / "my_lib"
                lib_path.mkdir(parents=True, exist_ok=True)

                manager = mock.Mock()
                manager.register_plugin_library.return_value = str(lib_path)

                args = argparse.Namespace(library_args=["register", str(lib_path), "--link"])
                self.reg.command_library(args, library_manager=manager)

                manager.register_plugin_library.assert_called_once_with(
                    str(lib_path.resolve()),
                    link_register=True,
                )

    def test_library_register_reports_missing_path(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            missing_path = Path("/tmp/does-not-exist-rpp-library")
            args = argparse.Namespace(library_args=["register", str(missing_path), "--link"])

            out = io.StringIO()
            with redirect_stdout(out):
                result = self.reg.command_library(args, library_manager=manager)

            manager.register_plugin_library.assert_not_called()
            assert result == 1
            assert "Library path does not exist:" in out.getvalue()

    def test_library_create_uses_rpp_library_root_by_default(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.get_or_create_plugin_library.return_value = mock.Mock(
                path=Path("/tmp/example")
            )
            args = argparse.Namespace(library_args=["create", "example"])

            result = self.reg.command_library(args, library_manager=manager)

            assert result is None
            manager.get_or_create_plugin_library.assert_called_once_with("example")

    def test_library_create_linked_path_is_explicit(self):
        with self._temp_registry_home():
            with tempfile.TemporaryDirectory() as td:
                manager = mock.Mock()
                manager.get_or_create_plugin_library.return_value = mock.Mock(
                    path=Path(td) / "example"
                )
                args = argparse.Namespace(
                    library_args=["create", "example", "--path", td]
                )

                self.reg.command_library(args, library_manager=manager)

                manager.get_or_create_plugin_library.assert_called_once_with(
                    "example", str(Path(td).resolve())
                )


    def test_library_unregister_calls_remove_plugin_library(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.remove_plugin_library.return_value = "/tmp/my_lib"

            args = argparse.Namespace(library_args=["unregister", "my_lib"])
            self.reg.command_library(args, library_manager=manager)

            manager.remove_plugin_library.assert_called_once_with("my_lib")

    def test_library_named_register_file_calls_register_plugin_from_file(self):
        with self._temp_registry_home():
            with tempfile.TemporaryDirectory() as td:
                source = Path(td) / "plugin.py"
                source.write_text("class X: pass\n", encoding="utf-8")

                manager = mock.Mock()
                args = argparse.Namespace(library_args=["data_driven_lib", "register", str(source)])

                self.reg.command_library(args, library_manager=manager)

                manager.register_plugin_from_source.assert_called_once_with(
                    str(source.resolve()),
                    "data_driven_lib",
                )

    def test_library_named_plugin_register_accepts_override(self):
        with self._temp_registry_home():
            with tempfile.TemporaryDirectory() as td:
                source = Path(td) / "plugin.py"
                source.write_text("class X: pass\n", encoding="utf-8")
                manager = mock.Mock()
                args = argparse.Namespace(
                    library_args=[
                        "data_driven_lib",
                        "register",
                        str(source),
                        "--override",
                    ]
                )

                self.reg.command_library(args, library_manager=manager)

                manager.register_plugin_from_source.assert_called_once_with(
                    str(source.resolve()), "data_driven_lib",
                )

    def test_library_named_plugin_refresh_uses_registered_source(self):
        with self._temp_registry_home():
            with tempfile.TemporaryDirectory() as td:
                library_path = Path(td)
                source = library_path / "plugins" / "sample.py"
                source.parent.mkdir()
                source.write_text("class Sample: pass\n", encoding="utf-8")
                manager = mock.Mock()
                manager.get_library_path.return_value = library_path
                manager.get_plugin_info_from_lib.return_value = {
                    "PluginName": "example::Sample",
                    "SourceFile": "plugins/sample.py",
                }
                args = argparse.Namespace(
                    library_args=["example", "refresh", "Sample"]
                )

                result = self.reg.command_library(args, library_manager=manager)

                assert result == 0
                manager.get_plugin_info_from_lib.assert_called_once_with(
                    "Sample", "example"
                )
                manager.unregister_plugin.assert_called_once_with(
                    "example::Sample", "example", remove_from_json=False
                )
                manager.register_plugin_from_source.assert_called_once_with(
                    str(source.resolve()), "example"
                )

    def test_library_named_plugin_refresh_accepts_multiple_plugins(self):
        with self._temp_registry_home():
            with tempfile.TemporaryDirectory() as td:
                library_path = Path(td)
                first_source = library_path / "plugins" / "first.py"
                second_source = library_path / "plugins" / "second.py"
                first_source.parent.mkdir()
                first_source.write_text("class First: pass\n", encoding="utf-8")
                second_source.write_text(
                    "class Second: pass\n", encoding="utf-8")
                manager = mock.Mock()
                manager.get_library_path.return_value = library_path
                manager.get_plugin_info_from_lib.side_effect = [
                    {
                        "PluginName": "example::First",
                        "SourceFile": "plugins/first.py",
                    },
                    {
                        "PluginName": "example::Second",
                        "SourceFile": "plugins/second.py",
                    },
                ]
                args = argparse.Namespace(
                    library_args=["example", "refresh", "First", "Second"]
                )

                result = self.reg.command_library(args, library_manager=manager)

                assert result == 0
                assert manager.get_plugin_info_from_lib.call_args_list == [mock.call("First", "example"),
                     mock.call("Second", "example")]
                assert manager.unregister_plugin.call_args_list == [mock.call("example::First", "example",
                               remove_from_json=False),
                     mock.call("example::Second", "example",
                               remove_from_json=False)]
                assert manager.register_plugin_from_source.call_args_list == [mock.call(str(first_source.resolve()), "example"),
                     mock.call(str(second_source.resolve()), "example")]


    @pytest.mark.parametrize(("shared_source", "type_names"), [
        (True, ["ControlLaw"]),
        (True, ["ControlLaw", "example::ActuationMapper"]),
        (False, ["ControlLaw", "example::ActuationMapper"]),
    ])
    def test_library_type_refresh_registers_each_complete_schema_once(self, tmp_path, shared_source, type_names):
        first_source = tmp_path / "control_law.capnp"
        second_source = first_source if shared_source else tmp_path / "mapper.capnp"
        first_source.write_text("@0xabcdefabcdefabcd;\n", encoding="utf-8")
        if not shared_source:
            second_source.write_text("@0xabcdefabcdefabce;\n", encoding="utf-8")

        manager = mock.Mock()
        manager.get_library_path.return_value = str(tmp_path)
        manager.get_plugin_type_info_from_lib.side_effect = [
            {"PluginTypeName": "example::ControlLaw", "SourceFile": str(first_source)},
            {"PluginTypeName": "example::ActuationMapper", "SourceFile": second_source.name},
        ]
        control_type = {"PluginTypeName": "example::ControlLaw"}
        mapper_type = {"PluginTypeName": "example::ActuationMapper"}
        manager.register_plugin_type_from_source.side_effect = (
            [[control_type, mapper_type]] if shared_source else [[control_type], [mapper_type]]
        )
        args = argparse.Namespace(library_args=[
            "example", "refresh", *type_names, "--type"
        ])
        output = io.StringIO()

        with redirect_stdout(output):
            result = self.reg.command_library(args, library_manager=manager)

        assert result == 0
        assert manager.get_plugin_type_info_from_lib.call_args_list == [
            mock.call(type_name, "example") for type_name in type_names
        ]
        expected_sources = [first_source] if shared_source else [first_source, second_source]
        assert manager.register_plugin_type_from_source.call_args_list == [
            mock.call(source.resolve(), "example", override=True)
            for source in expected_sources
        ]
        manager.get_plugin_info_from_lib.assert_not_called()
        manager.unregister_plugin_type.assert_not_called()
        assert "Refreshed plugin type 'example::ControlLaw'" in output.getvalue()
        assert "Refreshed plugin type 'example::ActuationMapper'" in output.getvalue()

    def test_library_named_refresh_calls_refresh_plugin_library(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.get_library_path.return_value = "/tmp/data_driven_lib"
            args = argparse.Namespace(library_args=["refresh", "data_driven_lib"])

            self.reg.command_library(args, library_manager=manager)

            manager.get_library_path.assert_called_once_with("data_driven_lib")
            manager.refresh_plugin_library.assert_called_once_with("data_driven_lib", skip_current=True)

    def test_library_refreshes_multiple_libraries_with_shared_options(self):
        manager = mock.Mock()
        manager.get_library_path.side_effect = lambda name: f"/tmp/{name}"
        args = argparse.Namespace(library_args=[
            "refresh", "rpp_control", "rpp_localization", "--jobs", "2", "--build-type", "Debug",
        ])

        assert self.reg.command_library(args, library_manager=manager) == 0
        assert manager.refresh_plugin_library.call_args_list == [
            mock.call("rpp_control", jobs=2, build_type="Debug", skip_current=True),
            mock.call("rpp_localization", jobs=2, build_type="Debug", skip_current=True),
        ]

    def test_missing_library_in_batch_prevents_any_refresh(self):
        manager = mock.Mock()
        manager.get_library_path.side_effect = ["/tmp/rpp_control", None]
        args = argparse.Namespace(library_args=["refresh", "rpp_control", "unknown"])

        assert self.reg.command_library(args, library_manager=manager) == 1
        manager.refresh_plugin_library.assert_not_called()

    def test_library_refresh_reports_missing_library(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.get_library_path.return_value = None
            args = argparse.Namespace(library_args=["refresh", "missing_lib"])

            with mock.patch.object(self.reg.logger, "error") as log_error:
                result = self.reg.command_library(args, library_manager=manager)

            manager.get_library_path.assert_called_once_with("missing_lib")
            manager.refresh_plugin_library.assert_not_called()
            assert result == 1
            log_error.assert_called_once_with("Library '%s' does not exist.", "missing_lib")

    def test_library_info_calls_get_library_info(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.get_library_info.return_value = {"Library": "rpp_control", "Version": "0.0.1"}
            manager.get_library_path.return_value = "/tmp/rpp_control"
            manager._manifest_path.return_value = "/tmp/rpp_control/autogen/manifest.json"
            args = argparse.Namespace(library_args=["info", "rpp_control"])

            out = io.StringIO()
            with redirect_stdout(out):
                self.reg.command_library(args, library_manager=manager)

            manager.get_library_info.assert_called_once_with("rpp_control", only_registered=True)
            payload = json.loads(out.getvalue())
            assert payload["Library"] == "rpp_control"
            assert "Plugins" in payload
            assert "PluginTypes" in payload

    def test_library_named_info_calls_get_library_info(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.get_library_info.return_value = {"Library": "data_driven_lib", "Version": "0.0.1"}
            manager.get_library_path.return_value = "/tmp/data_driven_lib"
            manager._manifest_path.return_value = "/tmp/data_driven_lib/autogen/manifest.json"
            args = argparse.Namespace(library_args=["info", "data_driven_lib"])

            out = io.StringIO()
            with redirect_stdout(out):
                self.reg.command_library(args, library_manager=manager)

            manager.get_library_info.assert_called_once_with("data_driven_lib", only_registered=True)
            payload = json.loads(out.getvalue())
            assert payload["Library"] == "data_driven_lib"
            assert "Plugins" in payload
            assert "PluginTypes" in payload

    def test_library_list_calls_list_plugin_libraries(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.list_plugin_libraries.return_value = [
                {"Name": "rpp"},
                {"Name": "rpp_control"},
            ]
            args = argparse.Namespace(library_args=["list"])

            out = io.StringIO()
            with redirect_stdout(out):
                self.reg.command_library(args, library_manager=manager)

            manager.list_plugin_libraries.assert_called_once_with()
            payload = json.loads(out.getvalue())
            assert [item["Name"] for item in payload] == ["rpp", "rpp_control"]

    def test_library_plugin_type_registers_source(self):
        with self._temp_registry_home():
            with tempfile.TemporaryDirectory() as td:
                source = Path(td) / "example.capnp"
                source.write_text("@0xabcdefabcdefabcdef;\n", encoding="utf-8")
                manager = mock.Mock()
                manager.is_supported_plugin_type_file.return_value = True
                manager.register_plugin_type_from_source.return_value = [
                    {"PluginTypeName": "example::Example"}
                ]
                args = argparse.Namespace(
                    library_args=[
                        "example", "register", str(source), "--type", "--override"
                    ]
                )

                self.reg.command_library(args, library_manager=manager)

                manager.register_plugin_type_from_source.assert_called_once_with(
                    source.resolve(), "example", override=True
                )

    def test_library_plugin_unregister_reports_success_without_return_value(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.unregister_plugin.return_value = None
            args = argparse.Namespace(
                library_args=["example", "unregister", "Sample"]
            )
            output = io.StringIO()

            with redirect_stdout(output):
                result = self.reg.command_library(args, library_manager=manager)

            assert result == 0
            manager.unregister_plugin.assert_called_once_with("Sample", "example")
            assert "Unregistered plugin 'Sample' from library 'example'" in output.getvalue()


    def test_library_plugin_type_unregisters_by_name(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.unregister_plugin_type.return_value = True
            args = argparse.Namespace(
                library_args=["example", "unregister", "Example", "--type"]
            )

            result = self.reg.command_library(args, library_manager=manager)

            manager.unregister_plugin_type.assert_called_once_with("example::Example")
            assert result == 0

    def test_library_plugin_type_lists_library_entries(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.get_library_plugin_types.return_value = {
                "example::Example": {"PluginTypeName": "example::Example"}
            }
            args = argparse.Namespace(
                library_args=["example", "list", "--type"]
            )
            output = io.StringIO()

            with redirect_stdout(output):
                self.reg.command_library(args, library_manager=manager)

            manager.get_library_plugin_types.assert_called_once_with("example")
            assert "example::Example" in json.loads(output.getvalue())

    def test_library_plugin_type_prints_info(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.get_plugin_type_info_from_lib.return_value = {
                "PluginTypeName": "example::Example"
            }
            args = argparse.Namespace(
                library_args=["example", "info", "Example", "--type"]
            )
            output = io.StringIO()

            with redirect_stdout(output):
                self.reg.command_library(args, library_manager=manager)

            manager.get_plugin_type_info_from_lib.assert_called_once_with(
                "Example", "example"
            )
            assert json.loads(output.getvalue())["PluginTypeName"] == "example::Example"

    def test_library_named_list_returns_plugins(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.get_library_plugins.return_value = {
                "example::Plugin": {"PluginName": "example::Plugin"}
            }
            args = argparse.Namespace(library_args=["example", "list"])
            output = io.StringIO()

            with redirect_stdout(output):
                self.reg.command_library(args, library_manager=manager)

            manager.get_library_plugins.assert_called_once_with("example")
            assert "example::Plugin" in json.loads(output.getvalue())

    def test_library_named_info_returns_plugin_metadata(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            manager.get_plugin_info_from_lib.return_value = {
                "PluginName": "example::Plugin"
            }
            args = argparse.Namespace(
                library_args=["example", "info", "Plugin"]
            )
            output = io.StringIO()

            with redirect_stdout(output):
                self.reg.command_library(args, library_manager=manager)

            manager.get_plugin_info_from_lib.assert_called_once_with(
                "Plugin", "example"
            )
            assert json.loads(output.getvalue())["PluginName"] == "example::Plugin"

    def test_library_register_usage_error_when_missing_path(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            args = argparse.Namespace(library_args=["register"])

            value = self.reg.command_library(args, library_manager=manager)
            assert value == 1

    def test_library_empty_args_returns_error(self):
        with self._temp_registry_home():
            manager = mock.Mock()
            args = argparse.Namespace(library_args=[])

            value = self.reg.command_library(args, library_manager=manager)
            assert value == 1
