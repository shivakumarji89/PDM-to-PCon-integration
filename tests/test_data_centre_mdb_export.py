from pathlib import Path
from types import SimpleNamespace

from data_centre.storage.database import DataCentreDatabase
from data_centre.domains.raw_inventory import RawOptionValueInventoryRepository, RawOptionValueRecord
from data_centre.domains.standardisation import StandardisationRepository
from data_centre.domains.standardisation.mdb_export import MappedTerminologyMdbExportService


class FakeMdb:
    def __init__(self):
        self.rows = {101: "Old finish"}
        self.applied = []

    def read_schema(self, path):
        return {
            "tables": [{"TABLE_NAME": "tCOMd_Text"}],
            "columns": [
                {"TABLE_NAME": "tCOMd_Text", "COLUMN_NAME": "com_TextID"},
                {"TABLE_NAME": "tCOMd_Text", "COLUMN_NAME": "com_Text_1_en"},
                {"TABLE_NAME": "tCOMd_Text", "COLUMN_NAME": "com_Text_1_de"},
            ],
        }

    def read_table(self, path, sql):
        ids = [int(value) for value in sql.split(" IN (", 1)[1].split(")", 1)[0].split(",")]
        return [{"com_TextID": key, "com_Text_1_en": self.rows[key]} for key in ids if key in self.rows]

    def execute_batch(self, path, operations, transaction=False):
        assert transaction is True
        before = dict(self.rows)
        try:
            for operation in operations:
                key = operation["where"]["com_TextID"]
                self.rows[key] = operation["set"]["com_Text_1_en"]
                self.applied.append(operation)
        except Exception:
            self.rows = before
            return SimpleNamespace(ok=False, first_error=lambda: "failed")
        return SimpleNamespace(ok=True, first_error=lambda: None)


def test_mapped_terminology_mdb_export_previews_backups_and_verifies(tmp_path):
    database = DataCentreDatabase(tmp_path / "export.sqlite3")
    raw = RawOptionValueInventoryRepository(database)
    standards = StandardisationRepository(database)
    raw.upsert_many([RawOptionValueRecord(
        source_key="occ-1", source_system="OCD", manufacturer="MK", program="Seating",
        series_id="SER-1", series_name="Series One", article_nr="A-100",
        property_class_id="Option", property_id="finish", property_text_id="1",
        property_name="Finish", option_id="finish", option_text_id="1",
        option_name="Finish", option_value_id="black", option_value_text_id="101",
        option_value="Jet Black",
    )])
    standard_id = standards.create_draft(category="option_value", standard_text="Black")
    standards.approve(standard_id)
    standards.map_source_keys(category="option_value", source_keys=["occ-1"], standard_id=standard_id)

    target = tmp_path / "target.mdb"
    target.write_bytes(b"fake-mdb")
    fake = FakeMdb()
    exporter = MappedTerminologyMdbExportService(standards, fake)
    preview = exporter.build_preview(target, category="option_value")
    assert preview["updates"] == 1
    assert preview["operations"][0]["set"] == {"com_Text_1_en": "Black"}
    assert preview["operations"][0]["where"] == {"com_TextID": 101}

    result = exporter.apply(preview, confirm=True)
    assert result["verified"] is True
    assert result["updated"] == 1
    assert fake.rows[101] == "Black"
    assert target.read_bytes() == b"fake-mdb"
    assert (tmp_path / Path(result["backup_path"]).name).read_bytes() == b"fake-mdb"
