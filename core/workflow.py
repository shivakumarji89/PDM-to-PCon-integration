"""Workflow definition for the MK Product Workbench.

Defines the ordered set of workflow steps used by the navigator and the
center workspace stack. This is pure metadata - no business logic.
"""
from __future__ import annotations

from dataclasses import dataclass

from core.enums import WorkflowStep


@dataclass(frozen=True)
class WorkflowItem:
    """Presentation metadata for a single workflow step."""

    step: WorkflowStep
    title: str
    description: str


# Ordered list that drives both the navigator and the page stack.
WORKFLOW_ITEMS: tuple[WorkflowItem, ...] = (
    WorkflowItem(WorkflowStep.PRODUCT, "Product", "Select and review the active product."),
    WorkflowItem(WorkflowStep.ARTICLES, "Articles", "Manage articles for the product."),
    WorkflowItem(WorkflowStep.CLASS_CREATION, "Class Creation",
                 "Assign order-code letters, select values, and create visual/misc properties."),
    WorkflowItem(WorkflowStep.TEXT, "Text",
                 "Author localized text blocks for articles, properties and values."),
    WorkflowItem(WorkflowStep.RELATION, "Relation Object",
                 "Author configuration relations (preconditions and code actions)."),
    WorkflowItem(WorkflowStep.PRICING, "Pricing",
                 "Compute PDM-accurate OCD prices and review year-over-year changes."),
    WorkflowItem(WorkflowStep.PRICING_RELATION, "Pricing Relation",
                 "Generate the PA_PRICING relation that merges config to price varconds."),
    WorkflowItem(WorkflowStep.REVIEW, "Review", "Review the assembled configuration."),
    WorkflowItem(WorkflowStep.MAINTENANCE_COMPARISON, "PDM ↔ MDB Comparison",
                 "Compare the Maintenance PDM scope with the released MDB data."),
    WorkflowItem(WorkflowStep.ENGINEERING, "Engineering", "Read-only view of the engineering hierarchy."),
    WorkflowItem(WorkflowStep.MAINTENANCE, "Bulk Update",
                 "Run bulk maintenance operations on published product packages."),
    WorkflowItem(WorkflowStep.BULK_PRICE_UPDATE, "Price Update",
                 "Review and roll published price lists forward across selected series."),
    WorkflowItem(WorkflowStep.BULK_VERSION_UPDATE, "Version Update",
                 "Review and update OCD and ODB export versions for selected series."),
    WorkflowItem(WorkflowStep.BULK_REPOSITORY_LINK, "Repository Link",
                 "Discover published series and establish their PDM product links."),
    WorkflowItem(WorkflowStep.SYTELINE_EXPORT, "SyteLine Export",
                 "Configure the standalone legacy SyteLine export module."),
    # Metatype module: independent of the CET SIF feature flag below.
    WorkflowItem(WorkflowStep.METATYPE_CREATION, "Create Metatype",
                 "Create a polymorphic Metatype for a series in the HMX repository."),
    WorkflowItem(WorkflowStep.METATYPE_ARTICLES, "Articles",
                 "Inspect the selected series and confirm the articles in scope."),
    WorkflowItem(WorkflowStep.METATYPE_PROPERTIES, "Properties",
                 "Define and validate the polymorphic property identity."),
    WorkflowItem(WorkflowStep.METATYPE_VALUES, "Property Values",
                 "Define property values and their article validity."),
    WorkflowItem(WorkflowStep.METATYPE_TEXTS, "Texts",
                 "Enter and validate localized property and value texts."),
    WorkflowItem(WorkflowStep.METATYPE_SETUP, "Setup",
                 "Review setup requirements for the Metatype."),
    WorkflowItem(WorkflowStep.METATYPE_RELATIONS, "Relations / Ordering",
                 "Review relation and property ordering requirements."),
    WorkflowItem(WorkflowStep.METATYPE_REVIEW, "Final Review",
                 "Review the complete specification and validation findings."),
    WorkflowItem(WorkflowStep.METATYPE_REPOSITORY_ANALYSIS, "Repository Analysis",
                 "Scan the HMX repository for Metatype data and build status (read-only)."),
)

# --- CET SIF Validation (self-contained, easily disconnectable) -------------
# Set False (or delete this block) to fully disconnect the CET SIF Validation
# workflow: its navigator entry, page and step all disappear with no other
# change needed elsewhere.
CET_SIF_VALIDATION_ENABLED = True

if CET_SIF_VALIDATION_ENABLED:
    WORKFLOW_ITEMS = WORKFLOW_ITEMS + (
        WorkflowItem(WorkflowStep.CET_SIF_VALIDATION, "CET SIF Validation",
                     "Validate CET-generated SIF files (standalone tool)."),
        WorkflowItem(WorkflowStep.OBX_VALIDATION, "OBX Validation",
                     "Validate OBX files against PDM (standalone tool)."),
    )

# --- Article OBX Generator (OCD Engine) (self-contained, easily disconnectable) --
# Fully standalone: no pCon plugin, SDK or pCon.planner involved.
# Set False to remove the navigator entry, page and step with no other change.
OCD_ARTICLE_OBX_GENERATOR_ENABLED = True

if OCD_ARTICLE_OBX_GENERATOR_ENABLED:
    WORKFLOW_ITEMS = WORKFLOW_ITEMS + (
        WorkflowItem(WorkflowStep.PCON_ARTICLE_OBX_GENERATOR, "Article OBX Generator (OCD Engine)",
                     "Enumerate valid SKUs with the standalone OCD Engine and export an OBX."),
    )


#: Workflow steps whose page holds several logical sections (explorers). The
#: workflow sidebar renders these as indented sub-selections beneath the step
#: while it is active; the page owns what each index shows via
#: ``select_subsection(index)``. Steps absent from this map have no sub-navigation.
WORKFLOW_SUBSECTIONS: dict[WorkflowStep, tuple[str, ...]] = {
    WorkflowStep.CLASS_CREATION: ("Attributes", "Options", "Visual / Misc"),
}
