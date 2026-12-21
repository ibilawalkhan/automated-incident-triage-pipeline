import pytest

from responder_lambda import aws_secrets
from responder_lambda.aws_secrets import SecretReadError, read_secret_string


class FakeClient:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.requests = []

    def get_secret_value(self, **kwargs):
        self.requests.append(kwargs)

        if self.error:
            raise self.error

        return self.response


def test_the_secret_string_is_returned():
    client = FakeClient({"SecretString": "placeholder"})

    assert read_secret_string("name", client=client) == "placeholder"
    assert client.requests == [{"SecretId": "name"}]


def test_the_default_client_uses_the_agreed_region(monkeypatch):
    seen = {}

    def fake(service, **kwargs):
        seen.update(service=service, **kwargs)
        return FakeClient({"SecretString": "x"})

    monkeypatch.setattr(aws_secrets.boto3, "client", fake)

    read_secret_string("name")

    assert seen == {"service": "secretsmanager", "region_name": "ap-southeast-2"}


def test_aws_errors_keep_only_the_type():
    class AccessDenied(Exception):
        pass

    client = FakeClient(error=AccessDenied("arn:aws:secretsmanager:secret-name"))

    with pytest.raises(SecretReadError) as error:
        read_secret_string("name", client=client)

    assert error.value.code == "SECRET_UNAVAILABLE:AccessDenied"
    assert "arn" not in str(error.value)
    assert error.value.__suppress_context__ is True


def test_a_client_that_cannot_be_created_is_reported_the_same_way(monkeypatch):
    def broken(service, **kwargs):
        raise RuntimeError("no region details")

    monkeypatch.setattr(aws_secrets.boto3, "client", broken)

    with pytest.raises(SecretReadError, match="SECRET_UNAVAILABLE:RuntimeError"):
        read_secret_string("name")


@pytest.mark.parametrize(
    "response", [{"SecretBinary": b"x"}, {"SecretString": None}, {}, "nope", None]
)
def test_a_response_without_a_string_is_rejected(response):
    client = FakeClient(response)

    with pytest.raises(SecretReadError, match="SECRET_NOT_A_STRING"):
        read_secret_string("name", client=client)
