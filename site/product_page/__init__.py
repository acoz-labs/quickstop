"""The Quickstop page: how it is built, published and checked. Run it as bin/product-page."""

DOMAIN = 'quickstop.acoz.dev'
ADDRESS = f'https://{DOMAIN}'
REPOSITORY = 'https://github.com/acoz-labs/quickstop'


class Problem(Exception):
    """A refusal or failure whose text is safe to show: it never holds a credential."""


class Stopped(BaseException):
    """The run was told to stop. Not an Exception, so no handler takes it for a failed request."""
