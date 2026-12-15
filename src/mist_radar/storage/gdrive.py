"""Google Drive OAuth2 Desktop App storage backend with idempotent date-folder creation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from mist_radar.storage.base import StorageBackend

GDRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.file"]
_FOLDER_MIME = "application/vnd.google-apps.folder"


def authenticate_gdrive(credentials_file: Path, token_file: Path) -> Path:
    """Run interactive Desktop App OAuth2 flow and persist refresh_token to `token_file`."""
    if not credentials_file.exists():
        raise FileNotFoundError(
            f"Google OAuth credentials file not found: {credentials_file}. "
            "Download Desktop App credentials.json from Google Cloud Console."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(credentials_file), GDRIVE_SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(creds.to_json(), encoding="utf-8")
    return token_file


class GoogleDriveStorage(StorageBackend):
    """Uploads PDFs into Google Drive `Quant_Inbox/YYYY-MM-DD/` idempotently."""

    def __init__(
        self,
        *,
        token_file: Path,
        root_folder_name: str = "Quant_Inbox",
        service: Any | None = None,
    ) -> None:
        self.token_file = token_file
        self.root_folder_name = root_folder_name
        self._service = service

    def _get_service(self) -> Any:
        if self._service is not None:
            return self._service
        if not self.token_file.exists():
            raise FileNotFoundError(
                f"Google Drive token file not found: {self.token_file}. "
                "Run `mist-radar auth-gdrive` first."
            )

        creds = Credentials.from_authorized_user_file(str(self.token_file), GDRIVE_SCOPES)
        if not creds.valid:
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                self.token_file.write_text(creds.to_json(), encoding="utf-8")
            else:
                raise RuntimeError(
                    "Google Drive token is invalid and has no refresh_token. "
                    "Re-run `mist-radar auth-gdrive`."
                )

        self._service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return self._service

    def _ensure_folder(self, service: Any, name: str, parent_id: str | None = None) -> str:
        safe_name = name.replace("'", "\\'")
        query_parts = [
            f"mimeType='{_FOLDER_MIME}'",
            f"name='{safe_name}'",
            "trashed=false",
        ]
        if parent_id:
            query_parts.append(f"'{parent_id}' in parents")

        resp = (
            service.files()
            .list(
                q=" and ".join(query_parts),
                spaces="drive",
                fields="files(id, name)",
                pageSize=1,
            )
            .execute()
        )
        files = resp.get("files", [])
        if files:
            return str(files[0]["id"])

        metadata: dict[str, Any] = {"name": name, "mimeType": _FOLDER_MIME}
        if parent_id:
            metadata["parents"] = [parent_id]
        created = service.files().create(body=metadata, fields="id").execute()
        return str(created["id"])

    def upload(self, local_pdf: Path, date_str: str, filename: str) -> str:
        service = self._get_service()
        root_id = self._ensure_folder(service, self.root_folder_name)
        day_folder_id = self._ensure_folder(service, date_str, parent_id=root_id)

        safe_filename = filename.replace("'", "\\'")
        existing_resp = (
            service.files()
            .list(
                q=(
                    f"name='{safe_filename}' and '{day_folder_id}' in parents "
                    "and trashed=false"
                ),
                spaces="drive",
                fields="files(id, webViewLink)",
                pageSize=1,
            )
            .execute()
        )
        existing_files = existing_resp.get("files", [])
        media = MediaFileUpload(str(local_pdf), mimetype="application/pdf", resumable=True)

        if existing_files:
            file_id = str(existing_files[0]["id"])
            updated = (
                service.files()
                .update(
                    fileId=file_id,
                    media_body=media,
                    fields="id, webViewLink",
                )
                .execute()
            )
            return str(updated.get("webViewLink") or f"gdrive://{updated['id']}")

        created = (
            service.files()
            .create(
                body={"name": filename, "parents": [day_folder_id]},
                media_body=media,
                fields="id, webViewLink",
            )
            .execute()
        )
        return str(created.get("webViewLink") or f"gdrive://{created['id']}")
