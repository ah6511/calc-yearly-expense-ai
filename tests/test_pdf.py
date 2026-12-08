"""Unit tests for PDF account ID redaction."""

from expense_ai.pdf import REDACTED_ACCOUNT_ID, redact_account_ids


def test_redact_account_ids_chase_repeated_and_unlabeled_variants() -> None:
    sample = (
        "JPMorgan Chase Bank, N.A.\n"
        "Account Number: 000000123456789\n"
        "P O Box 182051\n"
        "Columbus, OH 43218 - 2051\n"
        "--- Page Break ---\n"
        "Account Number: 000000123456789\n"
        "Transfer from account 123456789 reference\n"
        "01/02 ATM Withdrawal 400.00\n"
    )
    result = redact_account_ids(sample)

    assert "000000123456789" not in result
    assert "123456789" not in result
    assert f"Account Number: {REDACTED_ACCOUNT_ID}" in result
    assert f"Transfer from account {REDACTED_ACCOUNT_ID} reference" in result
    assert "01/02 ATM Withdrawal 400.00" in result
    assert "P O Box 182051" in result


def test_redact_account_ids_alternative_labels_and_masked_prefixes() -> None:
    sample = (
        "Account #: 1234-5678-9012\n"
        "Acct ID: 9876543210\n"
        "Account: ****8506\n"
        "Account Number:\n"
        "000000555666777\n"
    )
    result = redact_account_ids(sample)

    assert "1234-5678-9012" not in result
    assert "9876543210" not in result
    assert "****8506" not in result
    assert "000000555666777" not in result
    assert result.count(REDACTED_ACCOUNT_ID) == 4


def test_redact_account_ids_preserves_prose_and_transactions() -> None:
    sample = (
        "• Your name and account number;\n"
        "keep a balance at the beginning of each day of $1,500.00 or more in this account.\n"
        "10/24 City of Napervil UT Bill 289.78\n"
        "10/29 Chase Credit Crd Autopay PPD ID: 4760039224 39.58\n"
    )
    assert redact_account_ids(sample) == sample


def test_redact_account_ids_is_idempotent() -> None:
    sample = "Account Number: 000000123456789\n01/02 Coffee Shop 5.25\n"
    once = redact_account_ids(sample)
    twice = redact_account_ids(once)
    assert once == twice
    assert f"Account Number: {REDACTED_ACCOUNT_ID}" in once
