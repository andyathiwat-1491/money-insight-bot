from io import BytesIO
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from scripts.validate_test_report_setup import read_test_mapping, validate_stage
from services.mvp import StoreError
from services.supabase_read import SupabaseReader


class ReportSetupValidationTests(TestCase):
    def setUp(self) -> None:
        self.settings = {"SUPABASE_PROD_PUBLISHABLE_KEY": "sb_publishable_synthetic"}

    @patch("scripts.validate_test_report_setup.ProductionReader")
    def test_key_failure_and_success(self, reader) -> None:
        method = reader.return_value.request
        method.side_effect = [HTTPError("", 401, "", {}, None), {}]
        self.assertEqual(validate_stage("key", self.settings)[0], 10)
        self.assertEqual(validate_stage("key", self.settings), (0, {}))

    @patch("scripts.validate_test_report_setup.ProductionReader")
    def test_network_rate_and_server_errors_are_not_bad_input(self, reader) -> None:
        reader.return_value.request.side_effect = [
            URLError("synthetic"), HTTPError("", 429, "", {}, None), HTTPError("", 503, "", {}, None),
        ]
        for status in (20, 21, 22):
            self.assertEqual(validate_stage("key", self.settings)[0], status)

    @patch("scripts.validate_test_report_setup.ProductionReader", side_effect=StoreError("synthetic"))
    def test_missing_configuration_is_not_bad_input(self, _reader) -> None:
        self.assertEqual(validate_stage("key", self.settings), (24, {}))

    @patch("scripts.validate_test_report_setup.ROOT")
    @patch("scripts.validate_test_report_setup.ProductionReader")
    def test_invalid_credentials_do_not_identify_email_or_password(self, reader, root) -> None:
        fingerprint = root.__truediv__.return_value.__truediv__.return_value
        fingerprint.read_text.return_value = "a" * 64
        reader.return_value.request.side_effect = HTTPError(
            "", 400, "", {}, BytesIO(b'{"error_code":"invalid_credentials"}'),
        )
        self.settings.update(SUPABASE_PROD_REPORT_EMAIL="fixture" + "@" + "example.invalid",
                             SUPABASE_PROD_REPORT_PASSWORD="synthetic")
        status, details = validate_stage("auth", self.settings)
        self.assertEqual(status, 11)
        self.assertEqual(details["diagnostic"], "password grant: HTTP 400; Auth code: invalid_credentials.")

    def test_mapping_without_cursor_id_uses_single_bounded_read(self) -> None:
        reader = SupabaseReader()
        profile = [{"discord_user_id": str(10**17 + 1)}]
        with patch.object(reader, "request", return_value=profile) as request:
            with self.assertRaises(KeyError):
                reader.rows("users", "fixture", {"select": "discord_user_id", "id": "eq.synthetic"})
            request.reset_mock()
            self.assertEqual(read_test_mapping(reader, "fixture", "synthetic"), profile[0]["discord_user_id"])
            request.assert_called_once_with(
                "/rest/v1/users?select=discord_user_id&id=eq.synthetic&limit=2", "fixture",
            )

    @patch("scripts.validate_test_report_setup.ROOT")
    @patch("scripts.validate_test_report_setup.ProductionReader")
    def test_one_auth_attempt_followed_by_owner_mapping(self, reader, root) -> None:
        owner = "00000000-0000-4000-8000-000000000001"
        fingerprint = root.__truediv__.return_value.__truediv__.return_value
        fingerprint.read_text.return_value = sha256(owner.encode("ascii")).hexdigest()
        connection = reader.return_value
        connection.authenticated_owner.return_value = ("fixture", owner)
        connection.request.side_effect = [
            {"access_token": "fixture"}, [{"discord_user_id": str(10**17 + 1)}],
        ]
        self.settings.update(SUPABASE_PROD_REPORT_EMAIL="fixture" + "@" + "example.invalid",
                             SUPABASE_PROD_REPORT_PASSWORD="synthetic")
        status, details = validate_stage("auth", self.settings)
        self.assertEqual(status, 0)
        self.assertEqual(details, {"owner": owner, "recipient": str(10**17 + 1)})
        self.assertEqual(connection.request.call_count, 2)

    def test_recipient_mismatch_is_rejected_without_discord_request(self) -> None:
        self.settings.update(DISCORD_PROD_REPORT_OWNER_ID=str(10**17 + 1),
                             SPENDING_EXPECTED_TEST_REPORT_RECIPIENT=str(10**17 + 2))
        with patch("scripts.validate_test_report_setup.discord.Client") as client:
            self.assertEqual(validate_stage("recipient", self.settings), (10, {}))
            client.assert_not_called()
