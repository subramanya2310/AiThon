from agent.gst_status import UNKNOWN, lookup_status, normalise_status, parse_response


def test_invalid_gstin_rejected_without_network():
    def boom(_png):
        raise AssertionError("CAPTCHA must not be requested for an invalid GSTIN")

    r = lookup_status("NOT-A-GSTIN", boom)
    assert r.status == UNKNOWN and "format" in r.error


def test_normalise_status():
    assert normalise_status("Active") == "Active"
    assert normalise_status("Cancelled suo-moto") == "Cancelled"
    assert normalise_status("") == UNKNOWN


def test_parse_active():
    r = parse_response("X", {"sts": "Active", "lgnm": "ABC LTD", "tradeNam": "ABC", "rgdt": "01/07/2017"})
    assert r.is_active and r.legal_name == "ABC LTD"


def test_parse_errors_never_guess():
    assert parse_response("X", {"errorCode": "SWEB_9035"}).status == UNKNOWN
    assert parse_response("X", {}).status == UNKNOWN
