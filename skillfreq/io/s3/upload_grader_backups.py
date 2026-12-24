"""Upload all grader ZIPs to S3, keeping existing historical backups intact.

Run python upload_grader_backups.py to upload every ZIP in data/outputs/graders using
the skillfreq-temp AWS profile. No input prompts. An optional ZIP path
limits the upload to one file.
"""

import argparse
import os
from pathlib import Path
import sys
import zipfile

import boto3
from botocore.exceptions import BotoCoreError, ClientError


DEFAULT_BUCKET = "skillfreq-data-616252805920-us-east-1-an"
BACKUP_PREFIX = "backup/historical_grading"
DEFAULT_DIRECTORY = Path(__file__).resolve().parents[3] / "data" / "outputs" / "graders"


def zip_path(value):
    """Accept pasted paths, including surrounding Explorer/PowerShell quotes."""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = DEFAULT_DIRECTORY / path
    path = path.resolve()
    if not path.is_file():
        raise ValueError(f"File not found: {path}")
    if path.suffix.lower() != ".zip" or not zipfile.is_zipfile(path):
        raise ValueError(f"Choose a valid ZIP archive: {path}")
    return path


def upload_zip(client, path, bucket):
    key = f"{BACKUP_PREFIX}/{path.name}"
    destination = f"s3://{bucket}/{key}"
    with path.open("rb") as body:
        try:
            # Atomically refuse replacement of an existing historical backup.
            client.put_object(
                Bucket=bucket,
                Key=key,
                Body=body,
                ContentType="application/zip",
                IfNoneMatch="*",
            )
        except ClientError as error:
            if error.response["Error"]["Code"] in ("PreconditionFailed", "412"):
                raise FileExistsError(
                    f"Backup already exists: {destination}. "
                    "Use a different ZIP filename to save another version."
                ) from error
            raise
    return destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "zip", nargs="?",
        help=f"Optional ZIP filename or full path; defaults to all ZIPs in {DEFAULT_DIRECTORY}",
    )
    parser.add_argument("--profile", default="skillfreq-temp", help="AWS profile (default: skillfreq-temp)")
    parser.add_argument(
        "--bucket", default=os.environ.get("S3_BUCKET_NAME") or DEFAULT_BUCKET,
        help="Destination bucket (defaults to S3_BUCKET_NAME or the SkillFreq bucket)",
    )
    parser.add_argument("--region", default="us-east-1", help="AWS region")
    args = parser.parse_args(argv)
    try:
        if args.zip is None:
            print(f"Default folder: {DEFAULT_DIRECTORY}")
            if not DEFAULT_DIRECTORY.is_dir():
                raise ValueError(f"Grader folder not found: {DEFAULT_DIRECTORY}")
            paths = sorted(
                path for path in DEFAULT_DIRECTORY.iterdir()
                if path.is_file() and path.suffix.lower() == ".zip"
            )
        else:
            paths = [zip_path(args.zip)]
        if not paths:
            print("No ZIP files to upload.")
            return 0
        session = boto3.Session(profile_name=args.profile, region_name=args.region)
        client = session.client("s3")
        uploaded = skipped = failed = 0
        for path in paths:
            try:
                path = zip_path(str(path))
                print(f"Uploading {path.name} to s3://{args.bucket}/{BACKUP_PREFIX}/ ...")
                destination = upload_zip(client, path, args.bucket)
            except FileExistsError:
                skipped += 1
                print(f"Skipped (filename already in bucket): {path.name}")
            except (ValueError, OSError, BotoCoreError, ClientError) as error:
                failed += 1
                print(f"Upload failed for {path.name}: {error}", file=sys.stderr)
            else:
                uploaded += 1
                print(f"Uploaded: {destination}")
    except (ValueError, OSError, BotoCoreError, ClientError) as error:
        print(f"Upload failed: {error}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nUpload cancelled.", file=sys.stderr)
        return 1
    print(f"Done: {uploaded} uploaded, {skipped} skipped, {failed} failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

