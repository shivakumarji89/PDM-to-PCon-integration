from types import SimpleNamespace

from core.enums import WorkflowStep
from workflow.manager import WorkflowManager


class _Host:
    def has_page(self, step):
        return True

    def is_ready(self, step):
        return False

    def activate(self, step):
        pass


def _ctx(active=None, imported=None):
    return SimpleNamespace(active_snapshot=active, mdb_import_snapshot=imported)


STEPS = [WorkflowStep.PRODUCT, WorkflowStep.ARTICLES, WorkflowStep.CLASS_CREATION]


def _product():
    return SimpleNamespace(product=SimpleNamespace(id="test-product"))


def test_workflow_unlocks_all_steps_when_pdm_product_loaded():
    manager = WorkflowManager(_ctx(active=_product()), _Host(), STEPS)
    assert manager.enabled_steps() == set(STEPS)


def test_workflow_unlocks_all_steps_when_repository_mdb_product_loaded():
    manager = WorkflowManager(_ctx(imported=_product()), _Host(), STEPS)
    assert manager.enabled_steps() == set(STEPS)


def test_workflow_remains_locked_without_either_product_source():
    manager = WorkflowManager(_ctx(), _Host(), STEPS)
    assert manager.enabled_steps() == {WorkflowStep.PRODUCT}



def test_bulk_update_tools_are_independently_enabled_without_loaded_product():
    steps = [
        WorkflowStep.PRODUCT,
        WorkflowStep.MAINTENANCE,
        WorkflowStep.BULK_PRICE_UPDATE,
        WorkflowStep.BULK_VERSION_UPDATE,
        WorkflowStep.BULK_REPOSITORY_LINK,
    ]
    manager = WorkflowManager(_ctx(), _Host(), steps)
    enabled = manager.enabled_steps()
    assert WorkflowStep.BULK_PRICE_UPDATE in enabled
    assert WorkflowStep.BULK_VERSION_UPDATE in enabled
    assert WorkflowStep.BULK_REPOSITORY_LINK in enabled
