"""Read one secret string from AWS Secrets Manager."""

from typing import Any

import boto3

REGION = "ap-southeast-2"


class SecretReadError(Exception):
    """A secret could not be read. The message is a fixed code, never secret data."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def read_secret_string(secret_id: str, *, client: Any = None) -> str:
    """Return the secret's string value.

    Codes: SECRET_UNAVAILABLE:<ExceptionType> and SECRET_NOT_A_STRING. AWS error
    text can include the secret's name and account details, so it is dropped.
    """

    try:
        secrets_client = client or boto3.client("secretsmanager", region_name=REGION)
        response = secrets_client.get_secret_value(SecretId=secret_id)
    # Deliberate failure boundary: only the exception type is kept.
    except Exception as error:  # noqa: BLE001
        raise SecretReadError(f"SECRET_UNAVAILABLE:{type(error).__name__}") from None

    value = response.get("SecretString") if isinstance(response, dict) else None

    if not isinstance(value, str):
        raise SecretReadError("SECRET_NOT_A_STRING")

    return value
