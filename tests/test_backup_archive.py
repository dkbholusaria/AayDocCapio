"""Tests for the backup archive, manifest and path rules (F-19 / #19).

Round trips, atomic commit, cancellation, verification against corruption and
hash tampering, zip-slip protection on extract, and the safe-path helpers.
All data is synthetic.

Run with:
    .venv/bin/python -m pytest tests/test_backup_archive.py -q
"""

import io
import json
import os
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from backup.archive import (
    MANIFEST_NAME,
    PAYLOAD_PREFIX,
    ArchiveError,
    BackupCancelled,
    extract_to,
    read_manifest,
    verify_archive,
    write_archive,
)
from backup.manifest import (
    FileEntry,
    Manifest,
    ManifestError,
    deletion_tombstones,
    sha256_file,
)
from backup.paths import (
    UnsafePathError,
    is_browser_dir,
    is_client_folder,
    is_excluded_temp,
    is_safe_rel_path,
    is_within,
    mask_pan,
    parse_client_folder,
    resolve_under,
    safe_rel_path,
)

VAULT_TEXT = '{"assessees": [{"pan": "AABCP1234F", "name": "Sample Client"}]}'
DOC_TEXT = "26AS_SampleClient_2023-24 synthetic content"


# -- fixtures -------------------------------------------------------------


def make_source_tree(tmp_path):
    app = tmp_path / "appdata"
    app.mkdir()
    (app / "tax_vault.json").write_text(VAULT_TEXT)
    (app / "log_history.json").write_text("[]")
    docs = tmp_path / "docs" / "AABCP1234F-Sample Client" / "26AS"
    docs.mkdir(parents=True)
    (docs / "26AS_SampleClient_2023-24.txt").write_text(DOC_TEXT)
    return app, tmp_path / "docs"


def entries_for(app, docs):
    pairs = []
    files = [
        (app / "tax_vault.json", "appdata/tax_vault.json", "appdata", ""),
        (app / "log_history.json", "appdata/log_history.json", "appdata", ""),
        (
            docs / "AABCP1234F-Sample Client" / "26AS" / "26AS_SampleClient_2023-24.txt",
            "documents/AABCP1234F-Sample Client/26AS/26AS_SampleClient_2023-24.txt",
            "documents",
            "AABCP1234F-Sample Client",
        ),
    ]
    for source, relpath, category, client in files:
        entry = FileEntry(
            relpath=relpath,
            size=source.stat().st_size,
            mtime_ns=source.stat().st_mtime_ns,
            sha256=sha256_file(source),
            category=category,
            client=client,
        )
        entry.validate()
        pairs.append((source, entry))
    return pairs


def full_manifest(pairs):
    manifest = Manifest(snapshot_id="s1", backup_type="full", chain_id="c1", sequence=1)
    manifest.files = [entry for _, entry in pairs]
    manifest.roots = {"appdata": "/synthetic/app", "documents": "/synthetic/docs"}
    manifest.validate()
    return manifest


# -- path rules -----------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["../x", "a/../../b", "/etc/passwd", "C:\\Windows\\x", "\\\\server\\share", "", "a\x00b"],
)
def test_safe_rel_path_rejects_unsafe_values(value):
    with pytest.raises(UnsafePathError):
        safe_rel_path(value)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("appdata/tax_vault.json", "appdata/tax_vault.json"),
        ("documents\\AABCP1234F-Sample Client\\x.txt", "documents/AABCP1234F-Sample Client/x.txt"),
        ("./a//b/", "a/b"),
    ],
)
def test_safe_rel_path_normalises(value, expected):
    assert safe_rel_path(value) == expected


def test_resolve_under_refuses_escape(tmp_path):
    (tmp_path / "inside").mkdir()
    assert resolve_under(tmp_path, "inside/a.txt").name == "a.txt"
    with pytest.raises(UnsafePathError):
        resolve_under(tmp_path, "../outside.txt")


def test_is_within(tmp_path):
    inner = tmp_path / "repo" / "snapshots" / "a.adcbak"
    inner.parent.mkdir(parents=True)
    inner.write_text("x")
    assert is_within(inner, tmp_path / "repo")
    assert not is_within(tmp_path, tmp_path / "repo")
    assert is_within(tmp_path / "repo", tmp_path / "repo")


def test_client_folder_pattern():
    assert parse_client_folder("AABCP1234F-Sample Client") == ("AABCP1234F", "Sample Client")
    assert is_client_folder("AABCP1234F-Sample Client")
    assert not is_client_folder("AABCP1234F")
    assert not is_client_folder("Random Folder")
    assert not is_client_folder("AABCP1234F-")


def test_temp_and_browser_filters():
    for name in ("x.tmp", "y.CRDOWNLOAD", "z.part", "~$lock.docx", ".DS_Store", "Thumbs.db"):
        assert is_excluded_temp(name), name
    assert not is_excluded_temp("26AS_SampleClient_2023-24.txt")
    assert is_browser_dir("ms-playwright")
    assert not is_browser_dir("26AS")


def test_mask_pan_never_shows_full_pan():
    masked = mask_pan("AABCP1234F")
    assert masked.startswith("AAB")
    assert "AABCP1234" not in masked
    assert mask_pan("") == "XXXXX"



def test_is_safe_rel_path():
    assert is_safe_rel_path("appdata/a.json")
    assert not is_safe_rel_path("../a.json")


# -- manifest -------------------------------------------------------------


def test_manifest_requires_parent_for_incremental():
    manifest = Manifest(snapshot_id="s2", backup_type="incremental", chain_id="c1", sequence=2)
    with pytest.raises(ManifestError):
        manifest.validate()


def test_manifest_json_round_trip(tmp_path):
    app, docs = make_source_tree(tmp_path)
    manifest = full_manifest(entries_for(app, docs))
    manifest.deletions = ["appdata/gone.json"]
    manifest.warnings = ["skipped link: documents/x-link"]
    restored = Manifest.from_json(manifest.to_json())
    assert restored.snapshot_id == "s1"
    assert restored.total_bytes == manifest.total_bytes
    assert restored.deletions == ["appdata/gone.json"]
    assert restored.by_category() == {"appdata": 2, "documents": 1}


def test_manifest_rejects_future_schema_and_traversal():
    with pytest.raises(ManifestError):
        Manifest.from_dict({"schema_version": 9, "snapshot_id": "s", "backup_type": "full", "chain_id": "c", "sequence": 1, "created_at": "2026-11-30T10:00:00+00:00"})
    raw = json.loads(full_manifest([]).to_json())
    raw["files"] = [{"relpath": "../evil.txt", "size": 1, "mtime_ns": 0}]
    with pytest.raises(ManifestError):
        Manifest.from_dict(raw)


def test_deletion_tombstones():
    assert deletion_tombstones(["a", "b", "c"], ["b"]) == ["a", "c"]


# -- archive round trip ---------------------------------------------------


def test_full_archive_round_trip(tmp_path):
    app, docs = make_source_tree(tmp_path)
    pairs = entries_for(app, docs)
    manifest = full_manifest(pairs)
    target = tmp_path / "repo" / "snapshots" / "s1.adcbak"
    seen = []

    returned = write_archive(
        target,
        manifest,
        pairs,
        progress=lambda *args: seen.append(args),
    )

    assert target.is_file()
    assert len(returned.archive_sha256) == 64
    assert seen and seen[-1][0] == 3
    restored = read_manifest(target)
    assert [f.relpath for f in restored.sorted_files()] == sorted(e.relpath for _, e in pairs)
    assert verify_archive(target, full=True).ok

    out = tmp_path / "restore"
    extract_to(target, out)
    assert (out / "appdata" / "tax_vault.json").read_text() == VAULT_TEXT
    assert (out / "documents" / "AABCP1234F-Sample Client" / "26AS" / "26AS_SampleClient_2023-24.txt").read_text() == DOC_TEXT


def test_archive_keeps_manifest_inside(tmp_path):
    app, docs = make_source_tree(tmp_path)
    pairs = entries_for(app, docs)
    target = tmp_path / "s1.adcbak"
    write_archive(target, full_manifest(pairs), pairs)
    with zipfile.ZipFile(target) as zf:
        assert MANIFEST_NAME in zf.namelist()
        assert f"{PAYLOAD_PREFIX}appdata/tax_vault.json" in zf.namelist()


def test_archive_refuses_to_overwrite(tmp_path):
    app, docs = make_source_tree(tmp_path)
    pairs = entries_for(app, docs)
    target = tmp_path / "s1.adcbak"
    write_archive(target, full_manifest(pairs), pairs)
    with pytest.raises(ArchiveError):
        write_archive(target, full_manifest(pairs), pairs)


def test_cancel_leaves_no_archive(tmp_path):
    app, docs = make_source_tree(tmp_path)
    pairs = entries_for(app, docs)
    target = tmp_path / "s1.adcbak"

    def never():
        return True

    with pytest.raises(BackupCancelled):
        write_archive(target, full_manifest(pairs), pairs, cancel_check=never)
    assert not target.exists()
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("s1")] == []


def test_failure_mid_write_removes_temp_file(tmp_path, monkeypatch):
    app, docs = make_source_tree(tmp_path)
    pairs = entries_for(app, docs)
    target = tmp_path / "s1.adcbak"

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr("backup.archive.os.replace", boom)
    with pytest.raises(OSError):
        write_archive(target, full_manifest(pairs), pairs)
    assert not target.exists()
    assert not [p for p in tmp_path.iterdir() if p.suffix == ".partial"]


def test_missing_source_file_is_recorded_as_warning(tmp_path):
    app, docs = make_source_tree(tmp_path)
    pairs = entries_for(app, docs)
    missing = tmp_path / "gone.txt"
    entry = FileEntry(relpath="appdata/gone.txt", size=10, mtime_ns=0)
    manifest = full_manifest(pairs)
    manifest.files.append(entry)
    returned = write_archive(tmp_path / "s1.adcbak", manifest, [*pairs, (missing, entry)])
    assert any("appdata/gone.txt" in w for w in returned.warnings)
    assert returned.file("appdata/gone.txt") is None


# -- verification ---------------------------------------------------------


def _build_good_archive(tmp_path):
    app, docs = make_source_tree(tmp_path)
    pairs = entries_for(app, docs)
    target = tmp_path / "s1.adcbak"
    write_archive(target, full_manifest(pairs), pairs)
    return target


def test_verify_detects_truncated_archive(tmp_path):
    target = _build_good_archive(tmp_path)
    data = target.read_bytes()
    target.write_bytes(data[: len(data) // 2])
    result = verify_archive(target, full=True)
    assert not result.ok and result.errors


def test_verify_detects_hash_tampering(tmp_path):
    target = _build_good_archive(tmp_path)
    with zipfile.ZipFile(target) as zf:
        items = [(name, zf.read(name)) for name in zf.namelist()]
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in items:
            if name.endswith("tax_vault.json"):
                data = data + b"tampered"
            zf.writestr(name, data)
    result = verify_archive(target, full=True)
    assert not result.ok
    assert any("tax_vault.json" in e for e in result.errors)


def test_verify_reports_missing_payload_entry(tmp_path):
    target = _build_good_archive(tmp_path)
    with zipfile.ZipFile(target) as zf:
        items = [(n, zf.read(n)) for n in zf.namelist() if not n.endswith("log_history.json")]
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in items:
            zf.writestr(name, data)
    result = verify_archive(target, full=True)
    assert not result.ok
    assert any("log_history.json" in e for e in result.errors)


def test_verify_sample_mode_checks_config_files(tmp_path):
    target = _build_good_archive(tmp_path)
    result = verify_archive(target, full=False, sample=1)
    assert result.ok
    assert result.files_checked == 3  # 2 appdata + 1 sampled document


def test_read_manifest_rejects_non_archive(tmp_path):
    bogus = tmp_path / "bogus.adcbak"
    bogus.write_text("not a zip")
    with pytest.raises(ArchiveError):
        read_manifest(bogus)


def test_extract_rejects_zip_slip(tmp_path):
    evil = tmp_path / "evil.adcbak"
    manifest = full_manifest([]).to_json().encode()
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr(MANIFEST_NAME, manifest)
        zf.writestr(PAYLOAD_PREFIX + "../escaped.txt", b"nope")
    with pytest.raises(ArchiveError):
        extract_to(evil, tmp_path / "staging")
    assert not (tmp_path / "escaped.txt").exists()
