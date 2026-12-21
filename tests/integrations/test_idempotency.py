from responder_lambda.integrations.idempotency import InMemoryDeliveryStore


def test_an_unknown_incident_has_no_record():
    assert InMemoryDeliveryStore().get_delivery("k1", "slack") is None


def test_a_recorded_delivery_can_be_read_back():
    store = InMemoryDeliveryStore()

    store.record_delivery("k1", "slack", "sent")

    assert store.get_delivery("k1", "slack") == "sent"


def test_records_are_kept_per_incident_and_per_destination():
    store = InMemoryDeliveryStore()

    store.record_delivery("k1", "slack", "sent")

    assert store.get_delivery("k1", "jira") is None
    assert store.get_delivery("k2", "slack") is None


def test_the_first_write_wins():
    store = InMemoryDeliveryStore()

    store.record_delivery("k1", "jira", "created:INC-1")
    store.record_delivery("k1", "jira", "created:INC-2")

    assert store.get_delivery("k1", "jira") == "created:INC-1"


def test_stores_do_not_share_state():
    first, second = InMemoryDeliveryStore(), InMemoryDeliveryStore()

    first.record_delivery("k1", "slack", "sent")

    assert second.get_delivery("k1", "slack") is None
