import os
from pathlib import Path

import pytest

from synapse_os.vault.fs import TMP_MARKER, ConflictError, VaultFS, VaultPathError


@pytest.fixture()
def fs(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    return VaultFS(root, tmp_path / "history", tmp_path / "trash", history_versions=3)


@pytest.mark.parametrize("bad", [
    "../outside.md", "a/../../outside.md", "/etc/passwd", "C:/Windows/win.ini", "C:\\evil.md",
    "\\\\server\\share\\x.md", "notes/CON.md", "notes/nul.txt", "a/b:c.md", "a\x00b.md", "", "   ",
    "folder./x.md", "x/..", "a/<b>.md",
])
def test_rejects_unsafe_paths(fs, bad):
    with pytest.raises(VaultPathError):
        fs.resolve(bad)


def test_symlink_escape_rejected(fs, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("secret")
    link = fs.root / "link"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(VaultPathError):
        fs.resolve("link/secret.md")


def test_atomic_write_and_conflict_detection(fs):
    h1 = fs.write_text_atomic("01 - Knowledge/A.md", "one", expected_hash="")
    text, h = fs.read_with_hash("01 - Knowledge/A.md")
    assert text == "one" and h == h1
    # Someone edits the file in Obsidian after we read it...
    (fs.root / "01 - Knowledge/A.md").write_text("human edit", encoding="utf-8")
    with pytest.raises(ConflictError):
        fs.write_text_atomic("01 - Knowledge/A.md", "machine edit", expected_hash=h1)
    assert fs.read_text("01 - Knowledge/A.md") == "human edit"  # human edit preserved


def test_create_only_never_overwrites(fs):
    fs.write_text_atomic("x.md", "first", expected_hash="")
    with pytest.raises(ConflictError):
        fs.write_text_atomic("x.md", "second", create_only=True)
    assert fs.read_text("x.md") == "first"


def test_history_snapshots_and_restore(fs):
    h = fs.write_text_atomic("n.md", "v1", expected_hash="")
    h = fs.write_text_atomic("n.md", "v2", expected_hash=h)
    fs.write_text_atomic("n.md", "v3", expected_hash=h)
    versions = fs.history("n.md")
    assert len(versions) >= 1
    contents = {fs.read_version("n.md", v["version"]) for v in versions}
    assert "v2" in contents or "v1" in contents
    with pytest.raises(Exception):
        fs.read_version("n.md", "../../etc/passwd")


def test_delete_goes_to_trash(fs):
    fs.write_text_atomic("gone.md", "bye", expected_hash="")
    dest = fs.delete_to_trash("gone.md")
    assert not (fs.root / "gone.md").exists()
    assert dest.exists() and dest.read_text() == "bye"


def test_interrupted_write_leaves_original_intact(fs, monkeypatch):
    fs.write_text_atomic("safe.md", "original content", expected_hash="")
    h = fs.file_hash("safe.md")

    def crash(src, dst):
        raise OSError("simulated power loss before rename")

    monkeypatch.setattr(os, "replace", crash)
    with pytest.raises(OSError):
        fs.write_text_atomic("safe.md", "new content", expected_hash=h)
    monkeypatch.undo()
    assert fs.read_text("safe.md") == "original content"
    # A stale temp file left by a real crash is ignored by listings and cleaned up.
    stale = fs.root / f"{TMP_MARKER}safe.md.1.1"
    stale.write_text("partial")
    os.utime(stale, (1, 1))
    assert all(TMP_MARKER not in f.rel_path for f in fs.iter_files())
    assert fs.cleanup_temp_files() == 1


def test_unique_path_is_vault_wide_case_insensitive(fs):
    fs.write_text_atomic("01 - Knowledge/Dengue.md", "x", expected_hash="")
    p = fs.unique_path("02 - Research", "dengue")
    assert p == "02 - Research/dengue 2.md"
