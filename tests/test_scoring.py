"""Tests for the scorer. A buggy scorer gives fake numbers, which is worse than no numbers."""

from docextract.scoring import match_lines, routing, score_document, values_match


def gt(fields, line_items=None, expect_warnings=None, fully_labeled=False, schema="invoice"):
    return {"id": "x", "schema": schema, "source": "test", "split": "dev", "tags": [], "fields": fields,
            "line_items": line_items, "expect_warnings": expect_warnings, "fully_labeled": fully_labeled}


def output(data, needs_review=False):
    return {"data": data, "needs_review": needs_review, "warnings": [], "meta": {}}


# ------------------------------------------------------------ values_match


def test_amounts_allow_a_cent_of_rounding_only():
    assert values_match("total", 10.73, 10.73)
    assert values_match("total", 10.73, 10.735)
    assert not values_match("total", 10.73, 11.73)


def test_names_tolerate_punctuation_but_not_a_different_name():
    assert values_match("vendor_name", "SANYU STATIONERY SHOP", "Sanyu Stationery Shop.")
    assert values_match("vendor_name", "UNIHAKKA INTERNATIONAL SDN BHD", "UNIHAKKA INTERNATIONAL SDN. BHD.")
    assert not values_match("vendor_name", "SANYU STATIONERY SHOP", "GARDENIA BAKERIES")


def test_codes_must_match_exactly():
    assert values_match("invoice_number", "INV-2025-0042", "INV-2025-0042")
    assert not values_match("invoice_number", "INV-2025-0042", "INV-2025-0043")  # 1 char = wrong invoice


def test_dates_must_match_exactly():
    assert not values_match("invoice_date", "2025-03-07", "2025-07-03")  # day/month swap


def test_null_is_only_right_when_the_answer_is_null():
    assert values_match("discount", None, None)
    assert not values_match("discount", None, 5.0)
    assert not values_match("discount", 5.0, None)


def test_bool_is_not_compared_as_a_number():
    assert not values_match("prices_include_tax", False, 0.0)


# ----------------------------------------------------------- line matching


def test_lines_are_matched_by_content_not_position():
    expected = [{"description": "Coffee", "amount": 5.0}, {"description": "Tea", "amount": 3.0}]
    predicted = [{"description": "Tea", "amount": 3.0}, {"description": "Coffee", "amount": 5.0}]
    assert len(match_lines(expected, predicted, "amount")) == 2


def test_one_missed_line_does_not_break_the_others():
    expected = [{"description": "A item", "amount": 1.0}, {"description": "B item", "amount": 2.0},
                {"description": "C item", "amount": 3.0}]
    predicted = [{"description": "A item", "amount": 1.0}, {"description": "C item", "amount": 3.0}]
    assert len(match_lines(expected, predicted, "amount")) == 2


# --------------------------------------------------------------- documents


def test_unlabeled_fields_are_not_scored():
    s = score_document(gt({"total": 10.0}), output({"total": 10.0, "vendor_name": "anything"}))
    assert [f["field"] for f in s["fields"]] == ["total"]
    assert s["all_correct"]


def test_failed_extraction_counts_as_missed():
    s = score_document(gt({"total": 10.0}), {"data": None, "needs_review": True, "error": "refusal"})
    assert s["fields"][0]["outcome"] == "missed"


def test_planted_error_copied_correctly_still_needs_a_human():
    # The model copied the wrong printed total perfectly. Extraction is right, the document is not.
    s = score_document(gt({"total": 11.73}, expect_warnings=True), output({"total": 11.73}, needs_review=True))
    assert s["all_correct"] and s["needs_human"] and s["flagged"]


def test_wrong_line_detail_makes_document_incorrect():
    lines = [{"description": "Paper", "quantity": 2.0, "unit_price": 5.0, "amount": 10.0}]
    pred = [{"description": "Paper", "quantity": 3.0, "unit_price": 5.0, "amount": 10.0}]
    s = score_document(gt({}, line_items=lines), output({"line_items": pred}))
    assert s["lines"]["matched"] == 1 and not s["all_correct"]


# ----------------------------------------------------------------- routing


def test_routing_counts_slipped_errors():
    scores = [
        {"needs_human": True, "flagged": True},    # caught
        {"needs_human": True, "flagged": False},   # slipped: wrong data reaches the books
        {"needs_human": False, "flagged": True},   # false alarm
        {"needs_human": False, "flagged": False},  # clean pass
    ]
    r = routing(scores)
    assert (r["caught"], r["slipped"], r["false_alarm"], r["clean_pass"]) == (1, 1, 1, 1)
    assert r["catch_rate"] == 0.5 and r["auto_approved_correct"] == 0.5
