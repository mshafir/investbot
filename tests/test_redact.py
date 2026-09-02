from investbot.redact import redact_account, redact_payload


def test_redacts_all_but_last_four():
    assert redact_account("123456789") == "****6789"


def test_short_values_fully_redacted():
    assert redact_account("12") == "****"
    assert redact_account("1234") == "****"


def test_empty_and_none_are_safe():
    assert redact_account("") == "****"
    assert redact_account(None) == "****"


def test_redacts_nested_account_keys():
    payload = {
        "securitiesAccount": {
            "accountNumber": "987654321",
            "positions": [{"instrument": {"symbol": "AAPL"}}],
        }
    }
    out = redact_payload(payload)
    assert out["securitiesAccount"]["accountNumber"] == "****4321"
    assert out["securitiesAccount"]["positions"][0]["instrument"]["symbol"] == "AAPL"


def test_redacts_hash_values_and_lists():
    payload = [{"accountNumber": "111122223333", "hashValue": "ABCDEF123456"}]
    out = redact_payload(payload)
    assert out[0]["accountNumber"] == "****3333"
    assert out[0]["hashValue"] == "****3456"


def test_does_not_mutate_input():
    payload = {"accountNumber": "999988887777"}
    redact_payload(payload)
    assert payload["accountNumber"] == "999988887777"


def test_non_string_account_number_is_handled():
    out = redact_payload({"accountNumber": 123456789})
    assert out["accountNumber"] == "****6789"
