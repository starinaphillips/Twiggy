"""The .env loader: real environment variables win, nothing is logged, a missing file is fine."""
import logging

from app import config

SECRET = "sk-test-SECRET-value-123"


def test_real_environment_variable_wins_over_the_file(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text(f"TW_TEST_KEY=from-file\nTW_TEST_ONLY_FILE=file-only\n", encoding="utf-8")
    monkeypatch.setenv("TW_TEST_KEY", "from-real-env")
    monkeypatch.delenv("TW_TEST_ONLY_FILE", raising=False)
    assert config.load_env_file(f) == 1                      # only the variable that was not already set
    import os
    assert os.environ["TW_TEST_KEY"] == "from-real-env"
    assert os.environ["TW_TEST_ONLY_FILE"] == "file-only"
    monkeypatch.delenv("TW_TEST_ONLY_FILE")


def test_an_empty_real_variable_still_wins(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("TW_TEST_EMPTY=from-file\n", encoding="utf-8")
    monkeypatch.setenv("TW_TEST_EMPTY", "")
    config.load_env_file(f)
    import os
    assert os.environ["TW_TEST_EMPTY"] == ""


def test_no_value_or_name_is_logged(tmp_path, monkeypatch, caplog):
    f = tmp_path / ".env"
    f.write_text(f"TW_TEST_SECRET={SECRET}\n", encoding="utf-8")
    monkeypatch.delenv("TW_TEST_SECRET", raising=False)
    with caplog.at_level(logging.DEBUG):
        config.load_env_file(f)
    import os
    monkeypatch.delitem(os.environ, "TW_TEST_SECRET")
    assert "Loaded 1 setting" in caplog.text
    assert SECRET not in caplog.text and "TW_TEST_SECRET" not in caplog.text


def test_missing_file_is_fine_and_does_nothing(tmp_path):
    assert config.load_env_file(tmp_path / "nope.env") == 0


def test_parser_handles_quotes_comments_export_and_a_powershell_bom(tmp_path, monkeypatch):
    assert config.parse_env_text(
        '# comment\n\nexport A=1\nB="two words"\nC=\'x\'\nD=val # trailing\nE=\nbad line\n=novalue\nF=a=b\n'
    ) == {"A": "1", "B": "two words", "C": "x", "D": "val", "E": "", "F": "a=b"}
    f = tmp_path / ".env"
    f.write_bytes(b"\xef\xbb\xbfTW_TEST_BOM=ok\n")           # what PowerShell's Out-File writes
    monkeypatch.delenv("TW_TEST_BOM", raising=False)
    config.load_env_file(f)
    import os
    assert os.environ["TW_TEST_BOM"] == "ok"
    monkeypatch.delitem(os.environ, "TW_TEST_BOM")


def test_the_env_file_is_not_tracked_by_git():
    import subprocess
    out = subprocess.run(["git", "ls-files", ".env"], cwd=config.ROOT, capture_output=True, text=True).stdout
    assert out.strip() == ""
