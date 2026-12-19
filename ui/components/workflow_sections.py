"""Configuration of a page-local workflow section (one sidebar step + its heading and tip).

Page-local modules (such as MK OAP Studio) declare their steps as ``WorkflowSection`` data. The Workbench
feeds that data to the shared ``WorkflowSidebar`` and the shared ``WorkflowHeader`` - there is no per-module
navigation or header code.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WorkflowSection:
    step: str            #: key emitted by the sidebar; also the content-stack key
    title: str           #: sidebar step title and workflow header title
    description: str     #: sidebar step description
    heading: str         #: workflow header description for the active step
    tip: str             #: Workflow Tips card text for the active step
