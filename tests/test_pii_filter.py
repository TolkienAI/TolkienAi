"""The local PII filter (release brief, pii-filter-brief.md): offline tests, no brain calls.

Covers both tiers -- secrets/canaries that are never sent, and the MVP regex categories that get redacted and
reported -- plus the two things the brief is strict about: an ordinary message is left untouched, and a credit
card number is only redacted when it actually passes Luhn (so a plain long digit string is not mistaken for
one)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tolkienai.canary import CanaryStore
from tolkienai.pii_filter import note_for, scan_and_redact


class FakeSecrets:
    """Stands in for `Secrets.redact`: treats any given literal value as a secret."""
    def __init__(self, *values: str):
        self._values = values

    def redact(self, text: str) -> str:
        for value in self._values:
            text = text.replace(value, "[REDACTED]")
        return text


class PlainCategoriesTests(unittest.TestCase):
    def test_an_ordinary_message_passes_through_unchanged(self):
        result = scan_and_redact("Can you help me plan a trip to Lisbon next spring?")
        self.assertEqual(result.removed, [])
        self.assertFalse(result.changed)
        self.assertEqual(result.text, "Can you help me plan a trip to Lisbon next spring?")

    def test_ssn_is_redacted(self):
        result = scan_and_redact("My SSN is 123-45-6789, please file it.")
        self.assertNotIn("123-45-6789", result.text)
        self.assertIn("a Social Security number", result.removed)

    def test_a_valid_card_number_is_redacted_but_a_luhn_failing_lookalike_is_left_alone(self):
        valid = scan_and_redact("Card: 4111 1111 1111 1111 please")
        self.assertNotIn("4111 1111 1111 1111", valid.text)
        self.assertIn("a credit card number", valid.removed)

        invalid = scan_and_redact("Order number: 1234 5678 9012 3456")
        self.assertIn("1234 5678 9012 3456", invalid.text)
        self.assertEqual(invalid.removed, [])

    def test_phone_number_is_redacted(self):
        result = scan_and_redact("Call me at 555-123-4567 tomorrow.")
        self.assertNotIn("555-123-4567", result.text)
        self.assertIn("a phone number", result.removed)

    def test_email_is_redacted(self):
        result = scan_and_redact("reach me at jane.doe@example.com thanks")
        self.assertNotIn("jane.doe@example.com", result.text)
        self.assertIn("an email address", result.removed)

    def test_street_address_is_redacted(self):
        result = scan_and_redact("ship it to 221 Baker Street please")
        self.assertNotIn("221 Baker Street", result.text)
        self.assertIn("a street address", result.removed)

    def test_date_of_birth_is_redacted_only_near_birth_context(self):
        birth = scan_and_redact("I was born on 01/02/1990 in Ohio.")
        self.assertNotIn("01/02/1990", birth.text)
        self.assertIn("a date of birth", birth.removed)

        plain = scan_and_redact("The meeting moved to 01/02/1990, odd choice of date format.")
        self.assertIn("01/02/1990", plain.text)
        self.assertEqual(plain.removed, [])

    def test_several_categories_in_one_message_are_all_caught(self):
        result = scan_and_redact("I'm jane.doe@example.com, SSN 123-45-6789, call 555-123-4567.")
        self.assertIn("an email address", result.removed)
        self.assertIn("a Social Security number", result.removed)
        self.assertIn("a phone number", result.removed)


class SecretsAndCanaryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.canaries = CanaryStore(Path(self._tmp.name) / "canaries.json")

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_secret_is_never_sent(self):
        secrets = FakeSecrets("sk-super-secret-key-value")
        result = scan_and_redact("here is the key: sk-super-secret-key-value", secrets=secrets)
        self.assertNotIn("sk-super-secret-key-value", result.text)
        self.assertIn("a password, API key or secret", result.removed)

    def test_a_canary_token_is_blocked_exactly_like_a_secret(self):
        canary = self.canaries.add()
        result = scan_and_redact(f"token: {canary['token']}", canaries=self.canaries)
        self.assertNotIn(canary["token"], result.text)
        self.assertTrue(result.canary_hit)
        self.assertIn("a canary token", result.removed)

    def test_no_secrets_or_canaries_given_just_skips_those_tiers(self):
        result = scan_and_redact("plain text, nothing special")
        self.assertFalse(result.canary_hit)
        self.assertEqual(result.text, "plain text, nothing special")

    def test_empty_text_is_a_no_op(self):
        result = scan_and_redact("")
        self.assertEqual(result.text, "")
        self.assertEqual(result.removed, [])


class NoteForTests(unittest.TestCase):
    def test_empty_when_nothing_removed(self):
        self.assertEqual(note_for([]), "")

    def test_one_category_reads_naturally(self):
        self.assertEqual(note_for(["a phone number"]),
                         "I removed a phone number before sending this to the cloud model.")

    def test_several_categories_are_joined_with_and(self):
        note = note_for(["a phone number", "an email address", "a phone number"])
        self.assertEqual(note, "I removed a phone number and an email address before sending this to the "
                               "cloud model.")


if __name__ == "__main__":
    unittest.main()
