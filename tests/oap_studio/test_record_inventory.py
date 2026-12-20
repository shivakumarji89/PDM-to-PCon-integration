from services.oap_studio import studio_store
from services.oap_studio.design_edit import set_record_lifecycle
from services.oap_studio.record_inventory import source_record_inventory


def test_inventory_uses_live_design_records_and_lifecycle_classification():
    studio = studio_store.new_project("Inventory")
    action = studio.design.add_prop_change("width", "Width", "1200")
    set_record_lifecycle(studio.design, "action", action.id, "standard")
    set_record_lifecycle(studio.design, "propchange", action.parameter, "customized")

    records = source_record_inventory(studio)
    by_key = {(record.table, record.record_id): record for record in records}

    assert by_key[("action", action.id)].category.endswith("standard")
    assert by_key[("propchange", action.parameter)].category.endswith("customized")
    assert by_key[("action", action.id)].record_id == action.id
