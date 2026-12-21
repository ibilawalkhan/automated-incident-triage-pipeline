import pytest

from responder_lambda.integrations.common.errors import IntegrationError
from responder_lambda.integrations.common.sanitize import (
    ELLIPSIS,
    clean_text,
    slack_escape,
    slack_text,
)

SECRET = "hunter2"


# --- clean_text -----------------------------------------------------------------


def test_ordinary_text_is_unchanged():
    assert clean_text("The function timed out.", 100) == "The function timed out."


def test_none_becomes_empty_text():
    assert clean_text(None, 100) == ""


def test_secrets_are_redacted_again():
    cleaned = clean_text(f'login failed password="{SECRET}"', 100)

    assert SECRET not in cleaned


def test_known_key_formats_are_redacted():
    cleaned = clean_text("key AKIAABCDEFGHIJKLMNOP and xoxb-1234567890-abcdef", 100)

    assert "AKIAABCDEFGHIJKLMNOP" not in cleaned
    assert "xoxb-1234567890" not in cleaned


def test_control_characters_are_removed_but_newlines_and_tabs_stay():
    cleaned = clean_text("a\x00b\x07c\x1bd\x7fe\tf\ng", 100)

    assert cleaned == "abcde\tf\ng"


def test_single_line_collapses_all_whitespace():
    assert clean_text("a\n\n b\t\tc  \r\n d", 100, single_line=True) == "a b c d"


def test_multiline_trims_line_ends_and_the_edges():
    assert clean_text("  first   \nsecond \n\n", 100) == "first\nsecond"


def test_long_text_is_truncated_with_an_ellipsis():
    cleaned = clean_text("x" * 500, 50)

    assert len(cleaned) == 50
    assert cleaned.endswith(ELLIPSIS)


def test_text_exactly_at_the_limit_is_not_truncated():
    assert clean_text("x" * 50, 50) == "x" * 50


def test_text_one_over_the_limit_is_truncated():
    assert clean_text("x" * 51, 50).endswith(ELLIPSIS)


def test_a_tiny_limit_is_rejected():
    with pytest.raises(ValueError):
        clean_text("x", 3)


def test_non_strings_are_converted():
    assert clean_text(42, 10) == "42"


# --- slack_escape ---------------------------------------------------------------


def test_the_three_special_characters_are_escaped():
    assert slack_escape("a & b < c > d") == "a &amp; b &lt; c &gt; d"


def test_ampersand_is_escaped_first_so_entities_are_not_double_escaped():
    assert slack_escape("<") == "&lt;"
    assert slack_escape("&lt;") == "&amp;lt;"


@pytest.mark.parametrize(
    "hostile",
    [
        "<!channel> everyone wake up",
        "<!here>",
        "<!everyone>",
        "<@U012AB3CD> look",
        "<https://evil.example|click me>",
        "<https://evil.example>",
    ],
)
def test_mentions_and_links_cannot_be_created(hostile):
    escaped = slack_escape(hostile)

    assert "<" not in escaped
    assert ">" not in escaped


def test_plain_text_is_untouched_by_escaping():
    assert slack_escape("nothing special here") == "nothing special here"


# --- slack_text -----------------------------------------------------------------


def test_slack_text_cleans_then_escapes():
    text = slack_text(f"<!channel> password={SECRET}\n", 100, single_line=True)

    assert text == "&lt;!channel&gt; password=[REDACTED]"


def test_slack_text_truncates_before_escaping_so_entities_stay_whole():
    text = slack_text("<" * 100, 20)

    assert text.count("&lt;") == text.count("&")
    assert "&l" not in text.replace("&lt;", "")


# --- IntegrationError -----------------------------------------------------------


def test_integration_error_carries_only_its_code():
    error = IntegrationError("SLACK_HTTP_404")

    assert error.code == "SLACK_HTTP_404"
    assert str(error) == "SLACK_HTTP_404"
