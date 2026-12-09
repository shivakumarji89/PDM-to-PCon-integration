"""Read-only PDM product-series loader for the Data Centre Text Master."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Event
from typing import Callable, Iterable


@dataclass(frozen=True)
class PdmSeriesGroup:
    """A ProductRange/series and its products from the PDM product registry."""

    series_id: str
    series_name: str
    products: tuple


@dataclass(frozen=True)
class PdmSeriesLoadIssue:
    series_id: str
    series_name: str
    message: str


@dataclass(frozen=True)
class PdmSeriesLoadResult:
    snapshots: tuple
    issues: tuple
    cancelled: bool = False


class PdmSeriesTextSourceLoader:
    """Load series Snapshots in an isolated application context.

    The isolated context is deliberate: PDMService's normal family-loading
    path owns a SnapshotManager. Giving it a separate context prevents a Data
    Centre refresh from replacing the user's active Workbench Snapshot.
    """

    def __init__(self, config):
        from core.application_context import ApplicationContext

        self.context = ApplicationContext(config)
        self.pdm_service = self.context.pdm_service

    def list_series(self, *, force_refresh: bool = False) -> list[PdmSeriesGroup]:
        """Return unique PDM ProductRanges, optionally refreshing the PDM catalogue cache."""
        products = (
            self.pdm_service.get_cached_products(force_refresh=True)
            if force_refresh
            else self.pdm_service.get_cached_products()
        )
        grouped = {}
        for product in products:
            series_id = str(getattr(product, "series_id", "") or "").strip()
            product_id = str(getattr(product, "id", "") or "").strip()
            if not series_id or not product_id:
                continue
            entry = grouped.setdefault(
                series_id,
                {
                    "name": str(getattr(product, "range_name", "") or "").strip(),
                    "products": [],
                },
            )
            if not entry["name"]:
                entry["name"] = str(getattr(product, "name", "") or series_id)
            entry["products"].append(product)

        return [
            PdmSeriesGroup(
                series_id=series_id,
                series_name=data["name"] or series_id,
                products=tuple(data["products"]),
            )
            for series_id, data in sorted(
                grouped.items(),
                key=lambda pair: (pair[1]["name"].casefold(), pair[0]),
            )
        ]

    def load_snapshots(
        self,
        groups: Iterable[PdmSeriesGroup],
        *,
        progress: Callable[[str, int, int], None] | None = None,
        cancel_event: Event | None = None,
    ) -> PdmSeriesLoadResult:
        """Load each selected ProductRange and derive its English text blocks.

        A failed series is reported independently and successful Snapshots
        are returned for diagnostics. The Data Centre caller decides whether
        the batch is complete enough to scan; its UI requires every selected
        series to load before creating a combined refresh run. Cancellation is
        checked between series because the existing PDM family loader does not
        expose cooperative cancellation to callers outside its worker token.
        """
        selected = list(groups)
        snapshots = []
        issues = []
        total = len(selected)

        for index, group in enumerate(selected, start=1):
            if cancel_event is not None and cancel_event.is_set():
                return PdmSeriesLoadResult(tuple(snapshots), tuple(issues), True)

            try:
                result = self.pdm_service.load_family(
                    list(group.products),
                    family_name=group.series_name,
                    initialize_engineering=False,
                )
                if not result.ok or result.snapshot is None:
                    issues.append(PdmSeriesLoadIssue(
                        group.series_id, group.series_name,
                        result.message or "PDM returned no Snapshot.",
                    ))
                    continue

                snapshot = result.snapshot
                snapshot.metadata.source = "PDM"
                snapshot.metadata.product_code = (
                    getattr(snapshot.product, "code", "") or group.series_id
                )
                snapshot.product.series_id = group.series_id
                snapshot.product.range_name = group.series_name
                self.context.engineering_text_service.rebuild_text_blocks(snapshot)
                snapshots.append(snapshot)
            except Exception as error:
                issues.append(PdmSeriesLoadIssue(
                    group.series_id, group.series_name, str(error)
                ))
            finally:
                if progress is not None:
                    progress(group.series_name, index, total)

        return PdmSeriesLoadResult(tuple(snapshots), tuple(issues), False)
