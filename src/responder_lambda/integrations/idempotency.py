from typing import Protocol


class DeliveryStore(Protocol):
    """Remembers which destinations already received which incident.

    SQS delivers messages at least once, so the same incident can be processed
    again after a partial failure. Without a record, a retry would post to Slack
    a second time even though only Jira had failed.

    A real implementation (planned: DynamoDB with a TTL) should make
    `record_delivery` a single conditional write, so two Lambda containers
    cannot both claim the same incident and destination.
    """

    def get_delivery(self, incident_key: str, destination: str) -> str | None:
        """Return the stored detail if already delivered, otherwise None."""

    def record_delivery(self, incident_key: str, destination: str, detail: str) -> None:
        """Remember a successful delivery. The detail is a short fixed string."""


class InMemoryDeliveryStore:
    """A store for tests and local runs. It forgets everything when the process ends."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], str] = {}

    def get_delivery(self, incident_key: str, destination: str) -> str | None:
        return self._records.get((incident_key, destination))

    def record_delivery(self, incident_key: str, destination: str, detail: str) -> None:
        # First write wins, matching a conditional write in a real database.
        self._records.setdefault((incident_key, destination), detail)
