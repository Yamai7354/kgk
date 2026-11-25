from datetime import datetime

from events.models import KnowledgeEvent
from events.projection import apply_graph_event
from graph.in_memory import InMemoryGraphStore
from models.statement import Statement


class TemporalEngine:
    """Bi-temporal query engine for real-world validity (`as_of`) and system belief replay (`as_known_at`)."""

    def filter_valid_at(self, statements: list[Statement], valid_at: datetime) -> list[Statement]:
        """Returns statements that were true in the real world at `valid_at`."""
        return [s for s in statements if s.is_active and s.is_valid_at(valid_at)]

    def reconstruct_as_known_at(self, events: list[KnowledgeEvent], system_dt: datetime) -> InMemoryGraphStore:
        """Reconstructs the exact graph projection as known by the system at `system_dt`."""
        reconstructed = InMemoryGraphStore()

        for event in events:
            if event.timestamp <= system_dt:
                apply_graph_event(reconstructed, event)

        return reconstructed
