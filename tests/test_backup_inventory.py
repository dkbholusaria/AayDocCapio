"""Tests for the backup inventory (F-19 / #19).

Covers the app-data allow-list, client-folder discovery, noise filtering,
symlink/exclusion handling and relpath safety. All names are synthetic
placeholders.

Run with:
    .venv/bin/python -m pytest tests/test_backup_inventory.py -q
"""

import os
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from backup.inventory import Inventory, InventoryOptions, collect

PAN = "AABCP1234F"
CLIENT = "Sample Client"
CLIENT_FOLDER = f"{PAN}-{CLIENT}"


@pytest.fixture
def app_dir(tmp_path):
    d = tmp_path / "appdata"
    d.mkdir()
    (d / "tax_vault.json").write_text("{}", encoding="utf-8")
    (d / "assessment_years.json").write_text("{}", encoding="utf-8")
    (d / "log_history.json").write_text("{}", encoding="utf-8")
    (d / "email_log.txt").write_text("client@example.com", encoding="utf-8")
    return d


@pytest.fixture
def docs_root(tmp_path):
    d = tmp_path / "downloads"
    d.mkdir()
    return d


@pytest.fixture
def client_dir(docs_root):
    d = docs_root / CLIENT_FOLDER
    (d / "26AS").mkdir(parents=True)
    (d / "26AS" / "26AS_SampleClient_2023-24.txt").write_text("data", encoding="utf-8")
    return d


def relpaths(inv):
    return [item.relpath for item in inv.items]


def test_appdata_allow_list_excludes_stray_files(app_dir, docs_root):
    (app_dir / "notes.md").write_text("dev", encoding="utf-8")
    (app_dir / "screenshot.png").write_bytes(b"\x89PNG")
    (app_dir / "__pycache__").mkdir()
    (app_dir / "__pycache__" / "x.pyc").write_bytes(b"\x00")
    inv = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    assert relpaths(inv) == [
        "appdata/assessment_years.json",
        "appdata/email_log.txt",
        "appdata/log_history.json",
        "appdata/tax_vault.json",
    ]
    assert inv.by_category()["appdata"] == 4


def test_challan_draft_optional(app_dir, docs_root):
    inv = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    assert "appdata/challan_draft.json" not in relpaths(inv)
    (app_dir / "challan_draft.json").write_text("{}", encoding="utf-8")
    inv = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    assert "appdata/challan_draft.json" in relpaths(inv)


def test_logs_excluded_by_default_and_included_when_asked(app_dir, docs_root):
    (app_dir / "app.log").write_text("log", encoding="utf-8")
    (app_dir / "startup_diag.log").write_text("log", encoding="utf-8")
    (app_dir / "open_folder.log").write_text("log", encoding="utf-8")
    (app_dir / "debug").mkdir()
    (app_dir / "debug" / "trace.txt").write_text("x", encoding="utf-8")

    default = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    assert not any("appdata/app.log" == r or "debug" in r for r in relpaths(default))

    with_logs = collect(InventoryOptions(
        app_dir=app_dir, documents_root=docs_root, include_logs=True))
    paths = relpaths(with_logs)
    assert "appdata/app.log" in paths
    assert "appdata/startup_diag.log" in paths
    assert "appdata/open_folder.log" in paths
    assert "appdata/debug/trace.txt" in paths


def test_batch_reports_included(app_dir, docs_root):
    reports = app_dir / "BatchReports"
    reports.mkdir()
    (reports / "BatchReport_placeholder.xlsx").write_bytes(b"xlsx")
    inv = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    assert "appdata/BatchReports/BatchReport_placeholder.xlsx" in relpaths(inv)


def test_client_folder_discovered_by_pattern(app_dir, docs_root, client_dir):
    inv = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    assert "documents/AABCP1234F-Sample Client/26AS/26AS_SampleClient_2023-24.txt" in relpaths(inv)
    item = next(i for i in inv.items if i.client == CLIENT_FOLDER)
    assert item.category == "documents"
    assert item.size == len("data")


def test_known_client_folder_included_even_when_unmatched(app_dir, docs_root):
    odd = docs_root / "Legacy-Client-Folder"
    odd.mkdir()
    (odd / "doc.txt").write_text("x", encoding="utf-8")
    other = docs_root / "NotAClient"
    other.mkdir()
    (other / "doc.txt").write_text("x", encoding="utf-8")

    inv = collect(InventoryOptions(
        app_dir=app_dir, documents_root=docs_root,
        known_client_folders=["Legacy-Client-Folder"]))
    paths = relpaths(inv)
    assert "documents/Legacy-Client-Folder/doc.txt" in paths
    assert not any("NotAClient" in r for r in paths)


def test_deleted_client_excluded_when_toggle_off(app_dir, docs_root, client_dir):
    retired = docs_root / "AABCP1235G-Retired Client"
    retired.mkdir()
    (retired / "old.txt").write_text("x", encoding="utf-8")

    on = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    assert any("Retired Client" in r for r in relpaths(on))

    off = collect(InventoryOptions(
        app_dir=app_dir, documents_root=docs_root,
        include_deleted_clients=False,
        known_client_folders=[CLIENT_FOLDER]))
    paths = relpaths(off)
    assert any(CLIENT_FOLDER in r for r in paths)
    assert not any("Retired Client" in r for r in paths)


def test_temp_and_noise_filtering(app_dir, docs_root, client_dir):
    sub = client_dir / "26AS"
    for name in ("a.tmp", "b.crdownload", "c.part", "~$lock.docx",
                 ".DS_Store", "Thumbs.db"):
        (sub / name).write_text("x", encoding="utf-8")
    browser = docs_root / CLIENT_FOLDER / "ms-playwright"
    browser.mkdir()
    (browser / "cache.bin").write_bytes(b"\x00")

    inv = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    names = [PurePosixPath(r).name for r in relpaths(inv)]
    for banned in ("a.tmp", "b.crdownload", "c.part", "~$lock.docx",
                   ".DS_Store", "Thumbs.db", "cache.bin"):
        assert banned not in names
    assert "26AS_SampleClient_2023-24.txt" in names
    assert any("browser:" in s for s in inv.skipped)


def test_symlink_skipped_with_warning_and_not_followed(app_dir, docs_root, client_dir, tmp_path):
    secret = tmp_path / "outside"
    secret.mkdir()
    (secret / "secret.txt").write_text("x", encoding="utf-8")
    link_file = client_dir / "26AS" / "linked.txt"
    link_dir = client_dir / "linked_dir"
    try:
        link_file.symlink_to(secret / "secret.txt")
        link_dir.symlink_to(secret, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported on this platform")

    inv = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    paths = relpaths(inv)
    assert not any("linked.txt" in r or "linked_dir" in r for r in paths)
    assert not any("secret.txt" in r for r in paths)
    assert any("link not followed" in w and "linked" in w for w in inv.warnings)


def test_excluded_destination_subtree_skipped(app_dir, docs_root):
    dest = docs_root / "AayDocCapio-Backups"
    dest.mkdir()
    (dest / "snapshot.zip").write_bytes(b"zip")
    inv = collect(InventoryOptions(
        app_dir=app_dir, documents_root=docs_root,
        extra_includes=[str(dest)], excluded_paths=[dest]))
    assert not any("AayDocCapio-Backups" in r for r in relpaths(inv))
    assert any("excluded:" in s for s in inv.skipped)

    # An appdata-log destination must be skipped too.
    dest2 = app_dir / "BatchReports" / "nested-backup"
    dest2.mkdir(parents=True)
    (dest2 / "old.zip").write_bytes(b"zip")
    inv2 = collect(InventoryOptions(
        app_dir=app_dir, documents_root=docs_root, excluded_paths=[dest2]))
    assert not any("nested-backup" in r for r in relpaths(inv2))


def test_extra_includes_and_excludes(app_dir, docs_root):
    extra = docs_root / "Archived"
    (extra / "2023-24").mkdir(parents=True)
    (extra / "2023-24" / "26AS_SampleClient_2023-24.txt").write_text("data", encoding="utf-8")
    keep = extra / "2023-24" / "26AS_SampleClient_2023-24.txt"
    (extra / "drop.tmp").write_text("x", encoding="utf-8")

    inv = collect(InventoryOptions(
        app_dir=app_dir, documents_root=docs_root,
        extra_includes=[str(extra)]))
    assert "documents/_extra/Archived/2023-24/26AS_SampleClient_2023-24.txt" in relpaths(inv)

    inv2 = collect(InventoryOptions(
        app_dir=app_dir, documents_root=docs_root,
        extra_includes=[str(extra)], extra_excludes=[str(keep)]))
    assert "documents/_extra/Archived/2023-24/26AS_SampleClient_2023-24.txt" not in relpaths(inv2)


def test_extra_include_seen_without_documents(app_dir, docs_root):
    extra = docs_root / "Archived"
    extra.mkdir()
    (extra / "26AS_SampleClient_2023-24.txt").write_text("data", encoding="utf-8")
    inv = collect(InventoryOptions(
        app_dir=app_dir, documents_root=None,
        extra_includes=[str(extra)]))
    assert "documents/_extra/Archived/26AS_SampleClient_2023-24.txt" in relpaths(inv)


def test_missing_documents_root(app_dir, tmp_path):
    missing = tmp_path / "does-not-exist"
    inv = collect(InventoryOptions(app_dir=app_dir, documents_root=missing))
    assert [i.category for i in inv.items] == ["appdata"] * len(inv.items)
    assert any("documents root" in w for w in inv.warnings)
    assert inv.roots["documents"] == str(missing)

    inv_none = collect(InventoryOptions(app_dir=app_dir, documents_root=None))
    assert inv_none.roots["documents"] == ""
    assert any("documents root" in w for w in inv_none.warnings)


def test_documents_can_be_disabled(app_dir, docs_root, client_dir):
    inv = collect(InventoryOptions(
        app_dir=app_dir, documents_root=docs_root, include_documents=False))
    assert all(i.category == "appdata" for i in inv.items)


def test_relpath_safety_and_ordering(app_dir, docs_root, client_dir):
    inv = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    assert inv.items
    for item in inv.items:
        pure = PurePosixPath(item.relpath)
        assert not pure.is_absolute()
        assert ".." not in pure.parts
        assert not item.relpath.startswith("/")
        assert ":" not in item.relpath
        assert item.relpath.split("/")[0] in ("appdata", "documents")
        assert item.source.is_absolute()
        assert str(item.source.resolve()) not in item.relpath
    assert relpaths(inv) == sorted(relpaths(inv))


def test_total_bytes_and_root_paths(app_dir, docs_root, client_dir):
    inv = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    expected = sum(p.stat().st_size for p in [app_dir / n for n in (
        "tax_vault.json", "assessment_years.json", "log_history.json",
        "email_log.txt")] + [client_dir / "26AS" / "26AS_SampleClient_2023-24.txt"])
    assert inv.total_bytes == expected
    assert all(i.size >= 0 and i.mtime_ns > 0 for i in inv.items)
    assert inv.roots["appdata"] == str(app_dir)
    assert inv.roots["documents"] == str(docs_root)


def test_unreadable_folder_warns_not_raises(app_dir, docs_root, client_dir, monkeypatch):
    import backup.inventory as inv_mod

    real_scandir = os.scandir

    def fake_scandir(path):
        if Path(path).name == "26AS":
            raise PermissionError("denied")
        return real_scandir(path)

    monkeypatch.setattr(inv_mod.os, "scandir", fake_scandir)
    inv = collect(InventoryOptions(app_dir=app_dir, documents_root=docs_root))
    assert any("could not read folder" in w for w in inv.warnings)
    # App data still collected; only the unreadable folder is missing.
    assert "appdata/tax_vault.json" in relpaths(inv)
    assert not any("26AS_SampleClient" in r for r in relpaths(inv))


def test_known_client_folder_includes_every_file(app_dir, docs_root):
    known = docs_root / "AABCP1235G-Other Client"
    known.mkdir()
    (known / "AABCP1235G-26AS.txt").write_text("x", encoding="utf-8")
    (known / "stray-export.csv").write_text("x", encoding="utf-8")
    inv = collect(InventoryOptions(
        app_dir=app_dir, documents_root=docs_root,
        known_client_folders=["AABCP1235G-Other Client"]))
    paths = relpaths(inv)
    assert "documents/AABCP1235G-Other Client/AABCP1235G-26AS.txt" in paths
    assert "documents/AABCP1235G-Other Client/stray-export.csv" in paths


def test_inventory_defaults():
    inv = Inventory(items=[], roots={}, warnings=[], skipped=[])
    assert inv.total_bytes == 0
    assert inv.by_category() == {"appdata": 0, "documents": 0}
