"""The six MK OAP Studio workflow sections, as shared ``WorkflowSection`` configuration."""
from __future__ import annotations

from ui.components.workflow_sections import WorkflowSection

OAP_SECTIONS: tuple[WorkflowSection, ...] = (
    WorkflowSection(
        "sources", "Source articles", "Select OCD and Metatype source articles.",
        "Select OCD and Metatype articles from the connected HM or Knoll repositories.",
        "Select the HM or Knoll repository, then list and add the required OCD and Metatype articles."),
    WorkflowSection(
        "types", "Types", "Configure OAP types and their source mappings.",
        "Configure OAP types and map them to the selected source articles.",
        "Define OAP types and verify that each type is mapped to the correct source articles."),
    WorkflowSection(
        "design", "Design", "Configure OAP interactors, actions and text.",
        "Configure interactors, actions and text for the OAP package.",
        "Configure interactors, actions and text before moving on to asset preparation."),
    WorkflowSection(
        "assets", "Assets", "Manage images and other OAP assets.",
        "Manage images and other assets referenced by the OAP design.",
        "Add and review the images and other assets referenced by the OAP design."),
    WorkflowSection(
        "validation", "Validation", "Review validation findings and resolve issues.",
        "Review validation findings and resolve errors before generation.",
        "Resolve validation errors and review warnings before generating the package."),
    WorkflowSection(
        "generation", "Generation", "Generate and inspect OAP 1.6 packages.",
        "Generate and inspect the OAP 1.6 package.",
        "Generate the OAP 1.6 package after validation and inspect the generated output."),
)
OAP_SECTION_KEYS: tuple[str, ...] = tuple(s.step for s in OAP_SECTIONS)


#: The three approved workflow stages shown in the sidebar; each lists the existing screens (``OAP_SECTIONS``
#: keys) that are its child destinations. The screens themselves are unchanged.
OAP_STAGES: tuple[WorkflowSection, ...] = (
    WorkflowSection(
        "stage_source", "Source", "Source articles and OAP types.",
        "Select the source articles and define the OAP types.",
        "Select the source articles, then check the OAP types mapped to them."),
    WorkflowSection(
        "stage_design", "Design", "Design records and assets.",
        "Configure the OAP design and its assets.",
        "Inspect and refine the OAP design, then prepare its assets."),
    WorkflowSection(
        "stage_validate", "Validation and Generation", "Validate and generate the package.",
        "Validate the design and generate the OAP 1.6 package.",
        "Resolve validation errors, then generate the package."),
)
OAP_STAGE_CHILDREN: dict[str, tuple[str, ...]] = {
    "stage_source": ("sources", "types"),
    "stage_design": ("design", "assets"),
    "stage_validate": ("validation", "generation"),
}
OAP_STAGE_KEYS: tuple[str, ...] = tuple(s.step for s in OAP_STAGES)
#: Design editors that live under the Design screen (names match ``DesignTab.section_names``).
OAP_DESIGN_SECTIONS: tuple[str, ...] = (
    "Interactors", "Actions", "Choice lists", "Texts", "Image sets", "Objects",
    "Live OAP tables", "Source record inventory")


def stage_of(section: str) -> str:
    return next(stage for stage, children in OAP_STAGE_CHILDREN.items() if section in children)


def child_index(section: str) -> int:
    return OAP_STAGE_CHILDREN[stage_of(section)].index(section)
