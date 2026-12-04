"""Worker asynchrone CleanDrop (Azure Container Instances).

Lit la file Azure Queue "sanitize-jobs", retire les metadonnees EXIF/GPS des images
uploadees, depose le resultat dans le conteneur "processed" et passe le statut a CLEANED.
Authentification : Managed Identity (DefaultAzureCredential), aucun secret.
"""
import base64
import io
import json
import logging
import os
import time

from azure.data.tables import TableServiceClient, UpdateMode
from azure.identity import DefaultAzureCredential
from azure.storage.blob import BlobServiceClient
from azure.storage.queue import QueueClient
from PIL import Image

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cleandrop-worker")

MAX_ATTEMPTS = 5
PARTITION_KEY = "cleandrop"


def strip_metadata(raw_bytes: bytes) -> bytes:
    """Re-encode l'image sans aucune metadonnee EXIF/GPS."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        fmt = img.format or "PNG"
        source = img if img.mode in ("RGB", "RGBA", "L") else img.convert("RGB")
        clean_img = Image.new(source.mode, source.size)
        clean_img.paste(source)
    out_buf = io.BytesIO()
    clean_img.save(out_buf, format=fmt)
    return out_buf.getvalue()


def decode_message(content: str) -> dict:
    """Le message est du JSON encode en Base64 par l'API web."""
    try:
        return json.loads(base64.b64decode(content).decode("utf-8"))
    except Exception:
        return json.loads(content)


def set_status(table_client, file_id: str, status: str) -> None:
    table_client.update_entity(
        {"PartitionKey": PARTITION_KEY, "RowKey": file_id, "Status": status},
        mode=UpdateMode.MERGE,
    )


def process(content: str, blob_service, table_client) -> None:
    file_id = decode_message(content)["file_id"]
    raw_bytes = blob_service.get_blob_client("uploads", file_id).download_blob().readall()
    blob_service.get_blob_client("processed", file_id).upload_blob(
        strip_metadata(raw_bytes), overwrite=True
    )
    set_status(table_client, file_id, "CLEANED")
    log.info("Fichier %s nettoye avec succes.", file_id)


def main() -> None:
    account = os.environ["STORAGE_ACCOUNT_NAME"]
    queue_name = os.getenv("QUEUE_NAME", "sanitize-jobs")
    poll_seconds = int(os.getenv("POLL_SECONDS", "5"))

    credential = DefaultAzureCredential()
    queue = QueueClient(
        account_url=f"https://{account}.queue.core.windows.net",
        queue_name=queue_name,
        credential=credential,
    )
    blob_service = BlobServiceClient(
        account_url=f"https://{account}.blob.core.windows.net", credential=credential
    )
    table_client = TableServiceClient(
        endpoint=f"https://{account}.table.core.windows.net", credential=credential
    ).get_table_client("filemetadata")

    log.info("Worker demarre : compte=%s file=%s", account, queue_name)
    while True:
        handled = 0
        try:
            for msg in queue.receive_messages(messages_per_page=5, visibility_timeout=60):
                handled += 1
                try:
                    process(msg.content, blob_service, table_client)
                    queue.delete_message(msg)
                except Exception:
                    log.exception("Echec du traitement (essai %s)", msg.dequeue_count)
                    if msg.dequeue_count >= MAX_ATTEMPTS:
                        try:
                            set_status(table_client, decode_message(msg.content)["file_id"], "FAILED")
                        except Exception:
                            log.exception("Impossible de marquer le fichier en FAILED")
                        queue.delete_message(msg)
        except Exception:
            log.exception("Erreur de lecture de la file, nouvel essai")
            time.sleep(poll_seconds * 2)
        if handled == 0:
            time.sleep(poll_seconds)


if __name__ == "__main__":
    main()
