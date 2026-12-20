class IntegrationError(Exception):
    """A Slack, Jira or secret-loading failure.

    The message is only a short, fixed code such as "SLACK_HTTP_404". It never
    contains a URL, a response body or an exception message, because those can
    hold webhook addresses or incident content.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code
