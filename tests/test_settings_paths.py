"""Home-relative storage paths. 中文：家目录下的存储路径。"""

from pathlib import Path

import pytest

from config.settings import Settings


@pytest.mark.parametrize(("name", "kind"), [
    ("sqlite_path", str), ("faiss_index_path", str), ("onnx_model_dir", str),
    ("openvino_model_dir", str), ("openvino_cache_dir", str),
    ("program_policy_bundle_path", Path), ("program_policy_source_dir", Path),
    ("program_catalog_source_dir", Path), ("class_schedule_path", Path),
])
def test_home_paths_from_environment(monkeypatch, tmp_path, name, kind):
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setenv(name.upper(), "~/local")
    value = getattr(Settings(_env_file=None), name)
    assert isinstance(value, kind) and Path(value) == tmp_path / "local"


@pytest.mark.parametrize("value", [
    "./local//~", "dir/~/x", "./~/x", "~other/path", "/var/tmp/x", "",
])
def test_other_strings_unchanged(value):
    assert Settings(_env_file=None, sqlite_path=value).sqlite_path == value


def test_home_alone_and_optional_paths():
    settings = Settings(_env_file=None, sqlite_path="~", class_schedule_path=Path("~/schedule"),
                        openvino_cache_dir=None)
    assert settings.sqlite_path == str(Path.home())
    assert settings.class_schedule_path == Path.home() / "schedule"
    assert settings.openvino_cache_dir is None
