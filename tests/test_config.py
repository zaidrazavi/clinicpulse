import os

from app.config import load_env_file


def test_env_file_loads_without_overriding_real_env(tmp_path, monkeypatch):
    for k in ("CP_T_KEY", "CP_T_QUOTED", "CP_T_EMPTY", "CP_T_REAL", "CP_T_COMMENT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CP_T_REAL", "from-host")
    f = tmp_path / ".env"
    f.write_text(
        "# comment\n"
        "CP_T_KEY=abc123\n"
        'export CP_T_QUOTED="with spaces"\n'
        "CP_T_EMPTY=\n"
        "CP_T_REAL=from-file\n"
        "CP_T_COMMENT=value # note\n"
        "not a setting\n",
        encoding="utf-8",
    )
    loaded = load_env_file(f)
    assert sorted(loaded) == ["CP_T_COMMENT", "CP_T_KEY", "CP_T_QUOTED"]
    assert os.environ["CP_T_KEY"] == "abc123"
    assert os.environ["CP_T_QUOTED"] == "with spaces"
    assert os.environ["CP_T_COMMENT"] == "value"
    assert "CP_T_EMPTY" not in os.environ
    assert os.environ["CP_T_REAL"] == "from-host"  # hosting settings always win
    for k in loaded:
        monkeypatch.delenv(k)


def test_missing_env_file_is_fine(tmp_path):
    assert load_env_file(tmp_path / "nope.env") == []
