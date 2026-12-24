"""Exercise backup uploads without contacting AWS."""

import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from botocore.exceptions import ClientError, NoCredentialsError

from skillfreq.io.s3 import upload_grader_backups as connection


class S3BackupTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "saved grader.zip"
        with zipfile.ZipFile(self.path, "w") as archive:
            archive.writestr("example.py", "print('saved grader')")

    def test_quoted_paths_and_invalid_inputs(self):
        for quote in ('"', "'"):
            self.assertEqual(connection.zip_path(f" {quote}{self.path}{quote} "), self.path.resolve())
        with self.assertRaisesRegex(ValueError, "File not found"):
            connection.zip_path(str(self.path.with_name("missing.zip")))
        self.path.write_text("not a ZIP")
        with self.assertRaisesRegex(ValueError, "valid ZIP"):
            connection.zip_path(str(self.path))

    def test_upload_preserves_bytes_and_prevents_replacement(self):
        client = Mock()
        uploaded = {}

        def put_object(**kwargs):
            uploaded.update(kwargs)
            uploaded["Body"] = kwargs["Body"].read()

        client.put_object.side_effect = put_object
        destination = connection.upload_zip(client, self.path, "test-bucket")
        self.assertEqual(destination, "s3://test-bucket/backup/historical_grading/saved grader.zip")
        self.assertEqual(uploaded["Body"], self.path.read_bytes())
        self.assertEqual(uploaded["Bucket"], "test-bucket")
        self.assertEqual(uploaded["Key"], "backup/historical_grading/saved grader.zip")
        self.assertEqual(uploaded["IfNoneMatch"], "*")

    def test_duplicate_backup_is_reported(self):
        client = Mock()
        client.put_object.side_effect = ClientError(
            {"Error": {"Code": "PreconditionFailed", "Message": "Exists"}}, "PutObject"
        )
        with self.assertRaisesRegex(FileExistsError, "Backup already exists"):
            connection.upload_zip(client, self.path, "test-bucket")
        self.assertEqual(client.put_object.call_count, 1)

    def test_no_arguments_uploads_all_zips_without_prompts(self):
        second = self.path.with_name("second.ZIP")
        second.write_bytes(self.path.read_bytes())
        self.path.with_name("notes.txt").write_text("ignore")
        with patch.object(connection.boto3, "Session") as session, \
                patch.object(connection, "DEFAULT_DIRECTORY", self.path.parent), \
                patch("builtins.input", side_effect=AssertionError("Unexpected prompt")), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            result = connection.main([])
        self.assertEqual(result, 0)
        session.assert_called_once_with(profile_name="skillfreq-temp", region_name="us-east-1")
        calls = session.return_value.client.return_value.put_object.call_args_list
        self.assertEqual({call.kwargs["Key"] for call in calls}, {
            "backup/historical_grading/saved grader.zip",
            "backup/historical_grading/second.ZIP",
        })
        self.assertIn("2 uploaded, 0 skipped, 0 failed", output.getvalue())

    def test_batch_continues_past_existing_and_failed_files(self):
        for name in ("a.zip", "b.zip"):
            self.path.with_name(name).write_bytes(self.path.read_bytes())
        with patch.object(connection.boto3, "Session") as session, \
                patch.object(connection, "DEFAULT_DIRECTORY", self.path.parent), \
                contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()):
            session.return_value.client.return_value.put_object.side_effect = [
                ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject"),
                ClientError({"Error": {"Code": "AccessDenied"}}, "PutObject"),
                {},
            ]
            result = connection.main([])
        self.assertEqual(result, 1)
        self.assertIn("1 uploaded, 1 skipped, 1 failed", output.getvalue())

    def test_empty_folder_does_not_connect_to_aws(self):
        empty = self.path.parent / "empty"
        empty.mkdir()
        with patch.object(connection, "DEFAULT_DIRECTORY", empty), \
                patch.object(connection.boto3, "Session") as session, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(connection.main([]), 0)
        session.assert_not_called()

    def test_auth_failure_returns_error_without_success_message(self):
        with patch.object(connection.boto3, "Session") as session, \
                contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            session.return_value.client.return_value.put_object.side_effect = NoCredentialsError()
            result = connection.main([str(self.path), "--profile", "skillfreq-temp"])
        self.assertEqual(result, 1)
        self.assertIn("Upload failed", errors.getvalue())
        self.assertNotIn("Uploaded:", output.getvalue())


if __name__ == "__main__":
    unittest.main()
