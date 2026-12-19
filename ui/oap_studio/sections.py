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
