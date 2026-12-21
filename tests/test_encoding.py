"""Every text file in the project is plain UTF-8, so the rupee sign shows correctly on Windows."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEXT_SUFFIXES = {".py", ".md", ".json", ".html", ".js", ".css", ".txt", ".ini", ".yml", ".yaml", ".toml", ".csv"}
SKIP_DIRS = {".venv", ".git", "__pycache__", ".pytest_cache", "node_modules"}
# What UTF-8 text looks like after being wrongly decoded as Windows-1252. Built from code, so this
# file does not contain the garbage itself.
MOJIBAKE = tuple(ch.encode("utf-8").decode("cp1252", errors="replace") for ch in "₹é’“") + (chr(0xFFFD),)


def project_text_files():
    for p in ROOT.rglob("*"):
        if p.is_file() and p.suffix.lower() in TEXT_SUFFIXES and not (set(p.relative_to(ROOT).parts) & SKIP_DIRS):
            yield p


@pytest.mark.parametrize("path", sorted(project_text_files()), ids=lambda p: str(p.relative_to(ROOT)))
def test_file_is_clean_utf8(path):
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "has a BOM; save as plain UTF-8"
    text = raw.decode("utf-8")                       # raises if it is not valid UTF-8
    for bad in MOJIBAKE:
        assert bad not in text, f"looks like mojibake: {bad!r}"


def test_rupee_sign_is_real_in_core_messages():
    core_src = (ROOT / "app" / "core.py").read_text(encoding="utf-8")
    assert "₹" in core_src and " Rs " not in core_src


def test_editor_config_asks_for_utf8():
    assert "charset = utf-8" in (ROOT / ".editorconfig").read_text(encoding="utf-8")
    assert '"files.encoding": "utf8"' in (ROOT / ".vscode" / "settings.json").read_text(encoding="utf-8")
