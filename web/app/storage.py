import base64
import io
import json
import os
from datetime import datetime, timezone
from typing import Dict, List, Optional

from PIL import Image


def strip_exif_bytes(raw_bytes: bytes) -> bytes:
    """Re-encode une image sans ses metadonnees EXIF/GPS (utilise en mode local)."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        clean_img = Image.new(img.mode, img.size)
        clean_img.putdata(list(img.getdata()))
        out_buf = io.BytesIO()
        clean_img.save(out_buf, format=img.format or "PNG")
        return out_buf.getvalue()


class StorageBackend:
    def __init__(self) -> None:
        self.account_name = os.getenv("STORAGE_ACCOUNT_NAME")
        self.key_vault_uri = os.getenv("KEY_VAULT_URI")
        self.local_mode = not bool(self.account_name)
        self._memory_blobs: Dict[str, bytes] = {}
        self._memory_records: Dict[str, Dict] = {}

        if not self.local_mode:
            from azure.data.tables import TableServiceClient
            from azure.identity import DefaultAzureCredential
            from azure.keyvault.secrets import SecretClient
            from azure.storage.blob import BlobServiceClient
            from azure.storage.queue import QueueServiceClient

            credential = DefaultAzureCredential()
            self.blob_client = BlobServiceClient(
                account_url=f"https://{self.account_name}.blob.core.windows.net",
                credential=credential,
            )
            self.table_client = TableServiceClient(
                endpoint=f"https://{self.account_name}.table.core.windows.net",
                credential=credential,
            ).get_table_client("filemetadata")
            self.queue_client = QueueServiceClient(
                account_url=f"https://{self.account_name}.queue.core.windows.net",
                credential=credential,
            ).get_queue_client("sanitize-jobs")
            self.kv_client = (
                SecretClient(vault_url=self.key_vault_uri, credential=credential)
                if self.key_vault_uri
                else None
            )

    def check_key_vault(self) -> bool:
        if self.local_mode or not self.kv_client:
            return True
        secret = self.kv_client.get_secret("app-signing-secret")
        return bool(secret.value)

    def save_upload(
        self, file_id: str, filename: str, content: bytes, exif_count: int
    ) -> None:
        record = {
            "PartitionKey": "cleandrop",
            "RowKey": file_id,
            "Filename": filename,
            "Status": "PENDING",
            "ExifFound": exif_count,
            "CreatedAt": datetime.now(timezone.utc).isoformat(),
        }
        if self.local_mode:
            self._memory_blobs[f"uploads/{file_id}"] = content
            try:
                self._memory_blobs[f"processed/{file_id}"] = strip_exif_bytes(content)
                record["Status"] = "CLEANED"
            except Exception:
                self._memory_blobs[f"processed/{file_id}"] = content
            self._memory_records[file_id] = record
            return

        self.blob_client.get_blob_client("uploads", file_id).upload_blob(
            content, overwrite=True
        )
        self.table_client.upsert_entity(record)
        payload = json.dumps({"file_id": file_id, "filename": filename}).encode("utf-8")
        # Azure Functions Queue Trigger attend un message encode en Base64
        self.queue_client.send_message(base64.b64encode(payload).decode("utf-8"))

    def list_records(self) -> List[Dict]:
        if self.local_mode:
            return list(self._memory_records.values())
        return [
            dict(entity)
            for entity in self.table_client.query_entities(
                "PartitionKey eq 'cleandrop'"
            )
        ]

    def get_processed_file(self, file_id: str) -> Optional[bytes]:
        if self.local_mode:
            return self._memory_blobs.get(f"processed/{file_id}")
        try:
            return (
                self.blob_client.get_blob_client("processed", file_id)
                .download_blob()
                .readall()
            )
        except Exception:
            return None
