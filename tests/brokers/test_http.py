"""Which HTTP outcomes mean placed, refused, or unknown.

Lifted from execute.post_once so an HTTP-based connector does not re-derive
which codes are ambiguous. 408 and 425 are the dangerous ones: the request
may have been processed."""
import pytest

from investbot.brokers.http import classify


@pytest.mark.parametrize("status", [200, 201])
def test_success_codes_are_placed(status):
    assert classify(status) == "placed"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_clean_client_errors_are_rejected(status):
    assert classify(status) == "rejected"


@pytest.mark.parametrize("status", [408, 425, 500, 502, 503, 504])
def test_timeouts_and_server_errors_are_ambiguous(status):
    assert classify(status) == "ambiguous"


@pytest.mark.parametrize("status", [100, 302, 600])
def test_anything_unrecognised_is_ambiguous(status):
    """Fail closed: a code we did not anticipate might mean placed."""
    assert classify(status) == "ambiguous"
