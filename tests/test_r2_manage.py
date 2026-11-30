"""Tests for the admin gate on destructive R2 actions."""

from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

from polymer_pipeline import r2_manage


class TestDeleteAllRequiresAdminPassword(unittest.TestCase):
    def setUp(self) -> None:
        self.client = MagicMock()
        self.client.delete_all.return_value = 7
        self.client_patch = patch.object(r2_manage, "get_r2_client", return_value=self.client)
        self.client_patch.start()

    def tearDown(self) -> None:
        self.client_patch.stop()

    def test_refuses_when_no_admin_password_configured(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("R2_ADMIN_PASSWORD", None)
            self.assertFalse(r2_manage.is_r2_admin_enabled())
            result = r2_manage.delete_all_from_r2("anything")
        self.assertEqual(result, {"deleted": 0, "errors": 1, "unauthorized": True})
        self.client.delete_all.assert_not_called()

    def test_refuses_wrong_or_empty_password(self) -> None:
        with patch.dict(os.environ, {"R2_ADMIN_PASSWORD": "s3cret"}):
            self.assertTrue(r2_manage.is_r2_admin_enabled())
            for candidate in ("wrong", "", None):
                with self.subTest(candidate=candidate):
                    result = r2_manage.delete_all_from_r2(candidate)
                    self.assertTrue(result["unauthorized"])
        self.client.delete_all.assert_not_called()

    def test_deletes_with_correct_password(self) -> None:
        with patch.dict(os.environ, {"R2_ADMIN_PASSWORD": "s3cret"}):
            result = r2_manage.delete_all_from_r2("s3cret")
        self.assertEqual(result, {"deleted": 7, "errors": 0})
        self.client.delete_all.assert_called_once()


if __name__ == "__main__":
    unittest.main()
