"""Tests for GST credentials in the client vault (F-20)."""
import csv
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from vault import VaultManager, credential_sources


def _vault(tmp):
    return VaultManager(vault_path=os.path.join(tmp, "v.json"))


def test_gst_credentials_saved_and_read_back():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("Sample Pvt Ltd", "AABCP1234F", "01-01-1980", "testpass",
                              gst_username="GSTLOGIN01", gst_password="Gst@test")
        c = v.get_all_assessees()[0]
        assert c["gst_username"] == "GSTLOGIN01"
        assert c["gst_password"] == "Gst@test"
        assert c["password"] == "testpass"


def test_gst_password_is_encrypted_at_rest():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "v.json")
        v = VaultManager(vault_path=path)
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980", "testpass",
                              gst_username="u1", gst_password="SecretGst@test")
        raw = open(path).read()
        assert "SecretGst@test" not in raw
        assert "gst_password_enc" in raw


def test_update_keeps_gst_when_unrelated_field_changes():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        cid = v.add_update_assessee("Name One", "AABCP1234F", "01-01-1980", "testpass",
                                    gst_username="u1", gst_password="Gst@test2")
        v.add_update_assessee("Name Two", "AABCP1234F", "01-01-1980", "testpass",
                              assessee_id=cid, gst_username="u1", gst_password="Gst@test2")
        c = v.get_all_assessees()[0]
        assert c["name"] == "Name Two"
        assert c["gst_username"] == "u1"
        assert c["gst_password"] == "Gst@test2"


def test_clearing_gst_credentials():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        cid = v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980", "testpass",
                                    gst_username="u1", gst_password="Gst@test2")
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980", "testpass",
                              assessee_id=cid, gst_username="", gst_password="")
        c = v.get_all_assessees()[0]
        assert c["gst_username"] == ""
        assert c["gst_password"] == ""


def test_legacy_record_without_gst_fields():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "v.json")
        v = VaultManager(vault_path=path)
        raw = json.load(open(path))
        raw["key_check"] = v.encrypt_password("automated_tax_app_key")
        raw["assessees"] = [{
            "id": "legacy-1", "name": "Old Client", "pan": "AABCP1234F",
            "id_type": "PAN", "dob": "01-01-1980",
            "password_enc": v.encrypt_password("oldpass"),
            "email": "", "cc": "", "group": "", "credential_invalid": False,
        }]
        json.dump(raw, open(path, "w"))
        c = v.get_all_assessees()[0]
        assert c["gst_username"] == ""
        assert c["gst_password"] == ""
        # and can be filled in later without losing the ITD password
        v.add_update_assessee("Old Client", "AABCP1234F", "01-01-1980", "oldpass",
                              assessee_id="legacy-1", gst_username="newu",
                              gst_password="newp")
        c = v.get_all_assessees()[0]
        assert c["password"] == "oldpass"
        assert c["gst_username"] == "newu"


def test_csv_import_with_gst_columns():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        path = os.path.join(tmp, "clients.csv")
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Name", "Group", "PAN", "DOB", "Password", "Email", "CC",
                        "GST Username", "GST Password"])
            w.writerow(["With GST", "", "AABCP1234F", "01-01-1980", "testpass1", "", "",
                        "gstuser", "gstpass"])
            w.writerow(["No GST", "", "AABCP1235G", "02-02-1981", "testpass2", "", "", "", ""])
        added, updated, errors = v.import_bulk(path)
        assert (added, updated, errors) == (2, 0, [])
        by_pan = {c["pan"]: c for c in v.get_all_assessees()}
        assert by_pan["AABCP1234F"]["gst_username"] == "gstuser"
        assert by_pan["AABCP1234F"]["gst_password"] == "gstpass"
        assert by_pan["AABCP1235G"]["gst_username"] == ""


def test_csv_import_without_gst_columns_still_works():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        path = os.path.join(tmp, "clients.csv")
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Name", "PAN", "DOB", "Password"])
            w.writerow(["Legacy", "AABCP1236H", "03-03-1982", "testpass3"])
        added, updated, errors = v.import_bulk(path)
        assert (added, errors) == (1, [])
        assert v.get_all_assessees()[0]["gst_username"] == ""


def test_export_import_round_trip():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("Ab Client", "AABCP1234F", "01-01-1980", "testpass1",
                              gst_username="u1", gst_password="g1")
        out = os.path.join(tmp, "export.csv")
        v.export_data(out)
        headers = next(csv.reader(open(out)))
        assert "GST Username" in headers and "GST Password" in headers

        v2 = VaultManager(vault_path=os.path.join(tmp, "v2.json"))
        added, updated, errors = v2.import_bulk(out)
        assert (added, errors) == (1, [])
        c = v2.get_all_assessees()[0]
        assert (c["gst_username"], c["gst_password"]) == ("u1", "g1")
        assert c["password"] == "testpass1"


def test_xlsx_round_trip():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980", "testpass1",
                              gst_username="ux", gst_password="gx")
        out = os.path.join(tmp, "export.xlsx")
        v.export_data(out)
        v2 = VaultManager(vault_path=os.path.join(tmp, "v2.json"))
        added, updated, errors = v2.import_bulk(out)
        assert errors == []
        assert len(v2.get_all_assessees()) == 1
        c = v2.get_all_assessees()[0]
        assert (c["gst_username"], c["gst_password"]) == ("ux", "gx")


def test_template_contains_gst_columns():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        for name in ("template.csv", "template.xlsx"):
            path = os.path.join(tmp, name)
            v.generate_template(path)
            assert os.path.exists(path)
        assert "GST Username" in open(os.path.join(tmp, "template.csv")).readline()
        from openpyxl import load_workbook
        wb = load_workbook(os.path.join(tmp, "template.xlsx"))
        headers = [c.value for c in wb["Clients"][1]]
        assert "GST Username" in headers and "GST Password" in headers


# ── Enable flags: which portal flows a client belongs to (F-23) ─────────────

def test_gst_only_client_needs_no_pan_or_password():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("GST Only Trader", "", "", "",
                              gst_username="gstuser1", gst_password="gstpass1",
                              enable_income_tax=False, enable_gst=True,
                              enable_tds=False)
        c = v.get_all_assessees()[0]
        assert c["pan"] == ""
        assert c["password"] == ""
        assert credential_sources(c) == ["GST"]


def test_tds_only_client_is_tagged_tds_and_nothing_else():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("Sample Deductor", "ABCD12345E", "", "",
                              tds_username="tdsu", tds_password="tdsp",
                              enable_income_tax=False, enable_gst=False,
                              enable_tds=True)
        c = v.get_all_assessees()[0]
        assert credential_sources(c) == ["TDS"]


def test_disabling_a_portal_removes_it_from_the_lists():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        cid = v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980",
                                    "testpass", gst_username="gu",
                                    gst_password="gp", enable_income_tax=True,
                                    enable_gst=True, enable_tds=False)
        assert credential_sources(v.get_all_assessees()[0]) == ["Income Tax", "GST"]
        # turn GST off but keep the stored credentials around
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980",
                              "testpass", assessee_id=cid, gst_username="gu",
                              gst_password="gp", enable_income_tax=True,
                              enable_gst=False, enable_tds=False)
        assert credential_sources(v.get_all_assessees()[0]) == ["Income Tax"]


def test_enable_flags_default_to_inferring_from_credentials():
    """Callers that predate the flags (imports, old code) keep working."""
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980",
                              "testpass", gst_username="gu", gst_password="gp")
        assert credential_sources(v.get_all_assessees()[0]) == ["Income Tax", "GST"]


def test_pan_without_password_rejected_when_income_tax_enabled():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        try:
            v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980", "",
                                  enable_income_tax=True)
        except ValueError as e:
            assert "password" in str(e).lower()
        else:
            raise AssertionError("income-tax client without password should fail")


def test_enable_columns_round_trip_csv():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("GST Only Trader", "", "", "",
                              gst_username="gstuser1", gst_password="gstpass1",
                              enable_income_tax=False, enable_gst=True,
                              enable_tds=False)
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980",
                              "testpass", enable_income_tax=True,
                              enable_gst=False, enable_tds=False)
        out = os.path.join(tmp, "export.csv")
        v.export_data(out)
        headers = next(csv.reader(open(out)))
        assert "Enable Income Tax" in headers and "Enable GST" in headers

        v2 = VaultManager(vault_path=os.path.join(tmp, "v2.json"))
        added, updated, errors = v2.import_bulk(out)
        assert errors == []
        by_name = {c["name"]: c for c in v2.get_all_assessees()}
        assert credential_sources(by_name["GST Only Trader"]) == ["GST"]
        assert credential_sources(by_name["Sample Client"]) == ["Income Tax"]


def test_client_can_have_all_three_portals():
    """A taxpayer with a PAN login, a deductor login and a GST login is normal
    — the three are independent, each module uses its own user id."""
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee(
            "Sample Client", "AABCP1234F", "01-01-1980", "testpass",
            tds_username="tdsu", tds_password="tdsp",
            gst_username="gstu", gst_password="gstp",
            enable_income_tax=True, enable_gst=True, enable_tds=True)
        c = v.get_all_assessees()[0]
        assert credential_sources(c) == ["Income Tax", "TDS", "GST"]
        assert c["password"] == "testpass"
        assert c["tds_password"] == "tdsp"
        assert c["gst_password"] == "gstp"


def test_csv_import_can_enable_all_three_at_once():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        path = os.path.join(tmp, "clients.csv")
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Name", "PAN", "DOB", "Password",
                        "TDS Username", "TDS Password",
                        "GST Username", "GST Password",
                        "Enable Income Tax", "Enable GST", "Enable TDS"])
            w.writerow(["Sample Client", "AABCP1234F", "01-01-1980", "testpass",
                        "tdsu", "tdsp", "gstu", "gstp", "Yes", "Yes", "Yes"])
        added, updated, errors = v.import_bulk(path)
        assert (added, errors) == (1, [])
        c = v.get_all_assessees()[0]
        assert credential_sources(c) == ["Income Tax", "TDS", "GST"]
        # each login keeps its own credentials
        assert c["password"] == "testpass"
        assert (c["tds_username"], c["tds_password"]) == ("tdsu", "tdsp")
        assert (c["gst_username"], c["gst_password"]) == ("gstu", "gstp")


def test_imported_gst_only_row_carries_no_income_tax_tag():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        path = os.path.join(tmp, "clients.csv")
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Name", "PAN", "DOB", "Password",
                        "GST Username", "GST Password",
                        "Enable Income Tax", "Enable GST", "Enable TDS"])
            w.writerow(["GST Only Trader", "", "", "", "gstu", "gstp",
                        "No", "Yes", "No"])
        added, updated, errors = v.import_bulk(path)
        assert (added, errors) == (1, [])
        assert credential_sources(v.get_all_assessees()[0]) == ["GST"]


# ── B-52: a new GST-only client must not overwrite the previous one ─────────

def _add_gst_only(v, name, username):
    return v.add_update_assessee(name, "", "", "", gst_username=username,
                                 gst_password="testpass", email="client@example.com",
                                 group="Sample Group", enable_income_tax=False,
                                 enable_gst=True, enable_tds=False)


def test_two_gst_only_clients_added_in_a_row_both_survive():
    """The reported bug: adding a GST-only client used to replace the last one."""
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980",
                              "testpass", enable_income_tax=True,
                              enable_gst=False, enable_tds=False)
        first = _add_gst_only(v, "Sample Pvt Ltd", "GSTLOGIN01")
        second = _add_gst_only(v, "Test User", "GSTLOGIN02")

        clients = v.get_all_assessees()
        assert len(clients) == 3
        assert first != second
        by_user = {c["gst_username"]: c for c in clients}
        assert set(by_user) == {"", "GSTLOGIN01", "GSTLOGIN02"}
        # each keeps its own name, group, email and password
        one = by_user["GSTLOGIN01"]
        assert (one["name"], one["gst_password"], one["group"],
                one["email"]) == ("Sample Pvt Ltd", "testpass",
                                  "Sample Group", "client@example.com")
        assert by_user["GSTLOGIN02"]["name"] == "Test User"
        # the PAN client is untouched
        assert by_user[""]["name"] == "Sample Client"


def test_adding_a_client_with_an_existing_gst_username_is_refused():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        _add_gst_only(v, "Sample Pvt Ltd", "GSTLOGIN01")
        try:
            _add_gst_only(v, "Test User", "GSTLOGIN01")
        except ValueError as e:
            msg = str(e)
            assert "already exists" in msg
            assert "GSTLOGIN01" in msg
            # names the client that owns the login, so the user can find it
            assert "Sample Pvt Ltd" in msg
        else:
            raise AssertionError("duplicate GST username should be refused")

        clients = v.get_all_assessees()
        assert [c["name"] for c in clients] == ["Sample Pvt Ltd"]
        assert clients[0]["gst_username"] == "GSTLOGIN01"


def test_duplicate_gst_username_check_ignores_case_and_spaces():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        _add_gst_only(v, "Sample Pvt Ltd", "GSTLOGIN01")
        try:
            _add_gst_only(v, "Test User", "  gstlogin01 ")
        except ValueError as e:
            assert "already exists" in str(e)
        else:
            raise AssertionError("case-different duplicate should be refused")


def test_editing_a_client_keeps_its_own_gst_username():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        cid = _add_gst_only(v, "Sample Pvt Ltd", "GSTLOGIN01")
        # re-saving the same client with its own username is not a duplicate
        v.add_update_assessee("Sample Pvt Ltd Renamed", "", "", "", assessee_id=cid,
                              gst_username="GSTLOGIN01", gst_password="testpass",
                              enable_income_tax=False, enable_gst=True,
                              enable_tds=False)
        clients = v.get_all_assessees()
        assert len(clients) == 1
        assert clients[0]["name"] == "Sample Pvt Ltd Renamed"


def test_editing_a_client_to_another_clients_gst_username_is_refused():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        _add_gst_only(v, "Sample Pvt Ltd", "GSTLOGIN01")
        second = _add_gst_only(v, "Test User", "GSTLOGIN02")
        try:
            v.add_update_assessee("Test User", "", "", "", assessee_id=second,
                                  gst_username="GSTLOGIN01", gst_password="testpass",
                                  enable_income_tax=False, enable_gst=True,
                                  enable_tds=False)
        except ValueError as e:
            assert "already exists" in str(e)
        else:
            raise AssertionError("taking another client's login should be refused")
        by_user = {c["gst_username"]: c["name"] for c in v.get_all_assessees()}
        assert by_user == {"GSTLOGIN01": "Sample Pvt Ltd",
                           "GSTLOGIN02": "Test User"}


def test_csv_import_adds_two_different_gst_only_rows():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980",
                              "testpass", enable_income_tax=True,
                              enable_gst=False, enable_tds=False)
        path = os.path.join(tmp, "clients.csv")
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Name", "PAN", "DOB", "Password",
                        "GST Username", "GST Password",
                        "Enable Income Tax", "Enable GST", "Enable TDS"])
            w.writerow(["Sample Pvt Ltd", "", "", "", "GSTLOGIN01", "testpass",
                        "No", "Yes", "No"])
            w.writerow(["Test User", "", "", "", "GSTLOGIN02", "testpass",
                        "No", "Yes", "No"])
        added, updated, errors = v.import_bulk(path)
        assert (added, updated, errors) == (2, 0, [])
        by_user = {c["gst_username"]: c for c in v.get_all_assessees()}
        assert set(by_user) == {"", "GSTLOGIN01", "GSTLOGIN02"}
        assert by_user["GSTLOGIN01"]["name"] == "Sample Pvt Ltd"
        assert by_user["GSTLOGIN02"]["name"] == "Test User"


def test_csv_import_reports_duplicate_gst_username_instead_of_overwriting():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        _add_gst_only(v, "Sample Pvt Ltd", "GSTLOGIN01")
        path = os.path.join(tmp, "clients.csv")
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Name", "PAN", "DOB", "Password",
                        "GST Username", "GST Password",
                        "Enable Income Tax", "Enable GST", "Enable TDS"])
            w.writerow(["Test User", "", "", "", "GSTLOGIN01", "testpass",
                        "No", "Yes", "No"])
        added, updated, errors = v.import_bulk(path)
        assert added == 0 and updated == 0
        assert len(errors) == 1 and "already exists" in errors[0]
        clients = v.get_all_assessees()
        assert [c["name"] for c in clients] == ["Sample Pvt Ltd"]


# ── B-52: the same rules hold for TDS-only clients ──────────────────────────

def _add_tds_only(v, name, username, tan="", password="testpass"):
    return v.add_update_assessee(name, tan, "", "", tds_username=username,
                                 tds_password=password, email="client@example.com",
                                 group="Sample Group", enable_income_tax=False,
                                 enable_gst=False, enable_tds=True)


def test_two_tds_only_clients_without_a_tan_both_survive():
    """A TDS-only client can have no TAN and no PAN — the same blank-ID trap
    that hit GST-only clients must not collapse two of them either."""
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        first = _add_tds_only(v, "Sample Deductor", "TDSUSER01")
        second = _add_tds_only(v, "Test User", "TDSUSER02")

        clients = v.get_all_assessees()
        assert len(clients) == 2 and first != second
        by_user = {c["tds_username"]: c for c in clients}
        assert set(by_user) == {"TDSUSER01", "TDSUSER02"}
        assert (by_user["TDSUSER01"]["name"], by_user["TDSUSER01"]["group"],
                by_user["TDSUSER01"]["email"]) == (
            "Sample Deductor", "Sample Group", "client@example.com")
        assert by_user["TDSUSER02"]["name"] == "Test User"
        assert credential_sources(by_user["TDSUSER01"]) == ["TDS"]


def test_two_tds_clients_with_the_same_tan_but_different_logins_are_refused():
    """A TAN identifies one deductor. Handing the same TAN to a second client
    with a different TDS login would silently replace the first — refuse it
    and point the user at Edit Client."""
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        _add_tds_only(v, "Sample Deductor", "TDSUSER01", tan="ABCD12345E")
        try:
            _add_tds_only(v, "Test User", "TDSUSER02", tan="ABCD12345E")
        except ValueError as e:
            msg = str(e)
            assert "ABCD12345E" in msg and "already exists" in msg
            assert "Sample Deductor" in msg and "TDS username" in msg
        else:
            raise AssertionError("same TAN with a different login should be refused")

        clients = v.get_all_assessees()
        assert len(clients) == 1
        assert (clients[0]["name"], clients[0]["tds_username"]) == (
            "Sample Deductor", "TDSUSER01")


def test_two_pan_clients_with_the_same_pan_but_different_gst_logins_are_refused():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980", "testpass",
                              gst_username="GSTLOGIN01", gst_password="testpass",
                              enable_income_tax=True, enable_gst=True,
                              enable_tds=False)
        try:
            v.add_update_assessee("Test User", "AABCP1234F", "01-01-1980", "testpass",
                                  gst_username="GSTLOGIN02", gst_password="testpass",
                                  enable_income_tax=True, enable_gst=True,
                                  enable_tds=False)
        except ValueError as e:
            assert "AABCP1234F" in str(e) and "GST username" in str(e)
        else:
            raise AssertionError("same PAN with a different GST login should be refused")
        assert len(v.get_all_assessees()) == 1


def test_same_pan_and_same_login_still_updates_the_client():
    """The normal re-save path is untouched."""
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980", "testpass",
                              gst_username="GSTLOGIN01", gst_password="testpass")
        v.add_update_assessee("Sample Client Renamed", "AABCP1234F", "01-01-1980",
                              "testpass", gst_username="GSTLOGIN01",
                              gst_password="testpass")
        clients = v.get_all_assessees()
        assert len(clients) == 1
        assert clients[0]["name"] == "Sample Client Renamed"


def test_adding_a_client_with_an_existing_tds_username_is_refused():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        _add_tds_only(v, "Sample Deductor", "TDSUSER01")
        try:
            _add_tds_only(v, "Test User", "TDSUSER01")
        except ValueError as e:
            msg = str(e)
            assert "TDS username" in msg and "already exists" in msg
            assert "Sample Deductor" in msg
        else:
            raise AssertionError("duplicate TDS username should be refused")
        assert [c["name"] for c in v.get_all_assessees()] == ["Sample Deductor"]


def test_duplicate_tds_username_check_ignores_case_and_spaces():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        _add_tds_only(v, "Sample Deductor", "TDSUSER01")
        try:
            _add_tds_only(v, "Test User", " tdsuser01 ")
        except ValueError as e:
            assert "already exists" in str(e)
        else:
            raise AssertionError("case-different duplicate should be refused")


def test_editing_a_client_keeps_its_own_tds_username():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        cid = _add_tds_only(v, "Sample Deductor", "TDSUSER01")
        v.add_update_assessee("Sample Deductor Renamed", "", "", "", assessee_id=cid,
                              tds_username="TDSUSER01", tds_password="testpass",
                              enable_income_tax=False, enable_gst=False,
                              enable_tds=True)
        clients = v.get_all_assessees()
        assert len(clients) == 1
        assert clients[0]["name"] == "Sample Deductor Renamed"


def test_gst_and_tds_are_checked_independently():
    """A GST-only client and a TDS-only client may share a name; each username
    is checked against its own portal only."""
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        _add_gst_only(v, "Sample Pvt Ltd", "SAMEUSER01")
        _add_tds_only(v, "Sample Deductor", "SAMEUSER01")
        assert len(v.get_all_assessees()) == 2


def test_stored_username_is_checked_even_when_its_portal_is_unticked():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        # import-style record: TDS username kept but the TDS flow turned off
        v.add_update_assessee("Sample Deductor", "", "", "",
                              tds_username="TDSUSER01", tds_password="testpass",
                              enable_income_tax=False, enable_gst=False,
                              enable_tds=False)
        try:
            _add_tds_only(v, "Test User", "TDSUSER01")
        except ValueError as e:
            assert "already exists" in str(e)
        else:
            raise AssertionError("a stored login must not be given to another client")


def test_csv_import_adds_two_different_tds_only_rows():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        path = os.path.join(tmp, "clients.csv")
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Name", "PAN", "DOB", "Password",
                        "TDS Username", "TDS Password",
                        "Enable Income Tax", "Enable GST", "Enable TDS"])
            w.writerow(["Sample Deductor", "", "", "", "TDSUSER01", "testpass",
                        "No", "No", "Yes"])
            w.writerow(["Test User", "", "", "", "TDSUSER02", "testpass",
                        "No", "No", "Yes"])
        added, updated, errors = v.import_bulk(path)
        assert (added, updated, errors) == (2, 0, [])
        by_user = {c["tds_username"]: c["name"] for c in v.get_all_assessees()}
        assert by_user == {"TDSUSER01": "Sample Deductor", "TDSUSER02": "Test User"}


def test_csv_import_reports_duplicate_tds_username_instead_of_overwriting():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        _add_tds_only(v, "Sample Deductor", "TDSUSER01")
        path = os.path.join(tmp, "clients.csv")
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Name", "PAN", "DOB", "Password",
                        "TDS Username", "TDS Password",
                        "Enable Income Tax", "Enable GST", "Enable TDS"])
            w.writerow(["Test User", "", "", "", "TDSUSER01", "testpass",
                        "No", "No", "Yes"])
        added, updated, errors = v.import_bulk(path)
        assert added == 0 and updated == 0
        assert len(errors) == 1 and "already exists" in errors[0]
        assert [c["name"] for c in v.get_all_assessees()] == ["Sample Deductor"]


def test_resave_by_pan_with_blank_login_keeps_the_stored_logins():
    """A save that leaves the GST/TDS boxes empty must not wipe logins that are
    already stored for that client (B-52)."""
    with tempfile.TemporaryDirectory() as tmp:
        v = _vault(tmp)
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980", "testpass",
                              gst_username="GSTLOGIN01", gst_password="testpass",
                              tds_username="TDSUSER01", tds_password="testpass",
                              enable_income_tax=True, enable_gst=True,
                              enable_tds=True)
        v.add_update_assessee("Sample Client", "AABCP1234F", "01-01-1980", "newpass",
                              enable_income_tax=True, enable_gst=True,
                              enable_tds=True)
        c = v.get_all_assessees()[0]
        assert len(v.get_all_assessees()) == 1
        assert c["password"] == "newpass"
        assert (c["gst_username"], c["gst_password"]) == ("GSTLOGIN01", "testpass")
        assert (c["tds_username"], c["tds_password"]) == ("TDSUSER01", "testpass")
