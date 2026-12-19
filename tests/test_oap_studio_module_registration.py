"""MK OAP Studio is registered as its own top-level module (metadata only)."""
from core.enums import WorkflowStep
from core.modules import (
    MODULE_ITEMS,
    WorkbenchModule,
    is_active_module,
    module_title,
    module_workflows,
)


def test_oap_studio_is_a_separate_active_module():
    assert WorkbenchModule.OAP_STUDIO is not WorkbenchModule.OAP
    assert WorkbenchModule.OAP_STUDIO.value == "oap_studio"
    assert is_active_module(WorkbenchModule.OAP_STUDIO)
    assert module_title(WorkbenchModule.OAP_STUDIO) == "MK OAP Studio"
    assert [i.module for i in MODULE_ITEMS].count(WorkbenchModule.OAP_STUDIO) == 1


def test_oap_studio_has_no_workflow_steps():
    # No steps: the main window shows the self-contained MK OAP Studio page, never a PDM-backed workflow.
    assert module_workflows(WorkbenchModule.OAP_STUDIO) == ()


def test_existing_modules_are_unchanged():
    assert module_workflows(WorkbenchModule.OAP) == (WorkflowStep.PRODUCT,)
    for m in (WorkbenchModule.MAINTENANCE, WorkbenchModule.METATYPE, WorkbenchModule.QA_VALIDATION,
              WorkbenchModule.BULK_UPDATE, WorkbenchModule.OAP):
        assert is_active_module(m)
