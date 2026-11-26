from datetime import datetime, timezone

from provenance.models import ProvenanceConfig, ProvenanceEvent, ProvenanceRecord, Source


class ProvenanceTracker:
    """Provenance tracking with source registry and immutable lineage logging."""

    def __init__(
        self,
        config: ProvenanceConfig | None = None,
        *,
        enforce_sources: bool = False,
    ) -> None:
        self.config = config or ProvenanceConfig()
        self.enforce_sources = enforce_sources
        self._events: list[ProvenanceEvent] = []
        self._sources: dict[str, Source] = {}
        for source_id, authority in self.config.authorities.items():
            self.register_source(Source(id=source_id, authority=authority))

    def validate_source(self, source: str) -> None:
        if self.enforce_sources:
            valid_sources = set(self.config.authorities.keys())
            if source not in valid_sources:
                raise ValueError(
                    f"Unknown provenance source: '{source}'. Valid sources are: {sorted(valid_sources)}"
                )

    def register_source(self, source: Source) -> Source:
        self._sources[source.id] = source
        return source

    def get_source(self, source_id: str) -> Source | None:
        return self._sources.get(source_id)

    def record_ingestion(
        self, statement_id: str, record: ProvenanceRecord, *, timestamp: datetime | None = None
    ) -> ProvenanceEvent:
        self.validate_source(record.source)
        if record.authority is None and record.source in self.config.authorities:
            record = record.model_copy(update={"authority": self.config.authorities[record.source]})
        event = ProvenanceEvent(
            statement_id=statement_id,
            event_type="ingested",
            record=record,
            timestamp=timestamp or datetime.now(timezone.utc),
        )
        self._events.append(event)
        return event

    def record_retraction(
        self, statement_id: str, record: ProvenanceRecord, reason: str, *, timestamp: datetime | None = None
    ) -> ProvenanceEvent:
        self.validate_source(record.source)
        if record.authority is None and record.source in self.config.authorities:
            record = record.model_copy(update={"authority": self.config.authorities[record.source]})
        event = ProvenanceEvent(
            statement_id=statement_id,
            event_type="retracted",
            record=record.model_copy(update={"metadata": {**record.metadata, "reason": reason}}),
            timestamp=timestamp or datetime.now(timezone.utc),
        )
        self._events.append(event)
        return event

    def record_superseded(
        self, statement_id: str, record: ProvenanceRecord, reason: str, *, timestamp: datetime | None = None
    ) -> ProvenanceEvent:
        self.validate_source(record.source)
        if record.authority is None and record.source in self.config.authorities:
            record = record.model_copy(update={"authority": self.config.authorities[record.source]})
        event = ProvenanceEvent(
            statement_id=statement_id,
            event_type="superseded",
            record=record.model_copy(update={"metadata": {**record.metadata, "reason": reason}}),
            timestamp=timestamp or datetime.now(timezone.utc),
        )
        self._events.append(event)
        return event

    def lineage_for(self, statement_id: str) -> list[ProvenanceEvent]:
        return [e for e in self._events if e.statement_id == statement_id]

    def restore(self, events) -> None:
        """Rebuild lineage from history, including legacy reinforcement payloads."""
        from events.models import EventType

        restored = []
        for event in events:
            if event.event_type == EventType.ASSERT:
                record = ProvenanceRecord.model_validate(event.payload["provenance"])
                kind = "ingested"
            elif event.event_type == EventType.PROVENANCE_ATTACH:
                record = ProvenanceRecord.model_validate(
                    event.payload.get("provenance")
                    or {
                        "source": event.payload.get("source", event.actor),
                        "source_id": event.payload.get("source_id"),
                        "observed_at": event.timestamp,
                    }
                )
                kind = "ingested"
            elif event.event_type in (EventType.RETRACT, EventType.SUPERSEDE):
                record = ProvenanceRecord.model_validate(
                    event.payload.get("provenance")
                    or {
                        "source": "retraction-service",
                        "observed_at": event.timestamp,
                    }
                )
                reason_key = "retraction_reason" if event.event_type == EventType.RETRACT else "supersede_reason"
                record = record.model_copy(
                    update={
                        "metadata": {
                            **record.metadata,
                            reason_key: event.reason,
                            "reason": event.reason,
                        }
                    }
                )
                kind = "retracted" if event.event_type == EventType.RETRACT else "superseded"
            else:
                continue
            if event.target_id:
                restored.append(
                    ProvenanceEvent(
                        statement_id=event.target_id, event_type=kind, record=record, timestamp=event.timestamp
                    )
                )
        self._events = restored

    @property
    def events(self) -> list[ProvenanceEvent]:
        return list(self._events)
