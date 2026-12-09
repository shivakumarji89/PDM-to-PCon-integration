"""Import & Compare domain models (fields only - no logic)."""
from __future__ import annotations

from dataclasses import dataclass, field

MODE_ARTICLE = "article"
MODE_GENERIC = "generic"

# Row statuses (comparison table)
MATCH = "Match"
CODE_BLANK = "Match (Excel code blank)"
DESC_DIFF = "Description differs"
CODE_DIFF = "Code differs"
EXCEL_ONLY_PROPERTY = "Excel-only property"
EXCEL_ONLY_VALUE = "Excel-only value"
PDM_ONLY_PROPERTY = "PDM-only property"
PDM_ONLY_VALUE = "PDM-only value"
AMBIGUOUS = "Ambiguous mapping"

# History statuses
H_PENDING = "Pending"
H_COMPARED = "Compared"
H_ACCEPTED = "Accepted"
H_CANCELLED = "Cancelled"
H_REVIEW = "Needs Review"


@dataclass
class ExcelValue:
    description: str = ""
    code: str = ""
    notes: str = ""
    row: int = 0          # 1-based row in the pasted grid


@dataclass
class ExcelFeature:
    name: str = ""
    description: str = ""
    code: str = ""
    notes: str = ""
    row: int = 0
    col: int = -1         # 0-based grid column of the feature (wide layout), -1 = n/a
    values: list[ExcelValue] = field(default_factory=list)


@dataclass
class ParsedSheet:
    grid: list[list[str]] = field(default_factory=list)   # raw cells, positions preserved
    header_row: int = -1                                    # 0-based index into grid, -1 = none
    columns: dict[str, int] = field(default_factory=dict)   # role -> column index
    prefixes: list[str] = field(default_factory=list)       # distinct product prefixes, order seen
    features: list[ExcelFeature] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    layout: str = ""                                        # "long" | "wide" | ""
    meta: dict[str, str] = field(default_factory=dict)      # wide: Version / Product / Product Description
    notes: list[tuple[int, str]] = field(default_factory=list)  # wide: (grid row, Notes text)
    assumptions: list[str] = field(default_factory=list)    # disclosed non-fatal parsing assumptions
    # Wide: identification columns that MAY be a PDM Attribute (the 'Product' column), parsed like
    # features but kept out of ``features`` until PDM evidence promotes them (see scope.py).
    meta_features: list[ExcelFeature] = field(default_factory=list)


@dataclass
class Candidate:
    base: str = ""
    article_id: str = ""
    name: str = ""
    reason: str = ""
    overlap: float = 0.0   # share of Excel features found among the base's PDM properties
    exact: bool = False    # the pasted prefix equals the base code


@dataclass
class Identification:
    candidates: list[Candidate] = field(default_factory=list)
    selected: Candidate | None = None   # set only when the match is certain
    message: str = ""


@dataclass
class CompareRow:
    kind: str = "value"            # "property" | "value"
    property_label: str = ""
    pdm_desc: str = ""
    pdm_code: str = ""
    xl_desc: str = ""
    xl_code: str = ""
    status: str = ""
    property_id: str = ""
    value_id: str = ""
    is_option: bool = False
    xl_row: int = 0
    class_desc: str = ""  # Description stored in the selected Class Creation Attribute class.
    class_code: str = ""  # Code stored in the selected Class Creation Attribute class.


@dataclass
class PlannedChange:
    id: int = 0
    action: str = ""               # add_property | add_value | set_value_name | set_value_code
    description: str = ""
    class_name: str = ""
    class_id: str = ""
    property_id: str = ""
    property_name: str = ""
    old_code: str = ""
    value_id: str = ""
    code: str = ""
    value: str = ""
    is_difference: bool = False    # changes existing data (vs. adding missing data)
    default_checked: bool = False
    blocked: str = ""              # non-empty: cannot be applied, with the reason
