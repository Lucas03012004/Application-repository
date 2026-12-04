import html
import io
import logging
import os
import uuid

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, Response
from PIL import Image

from app.storage import StorageBackend

logger = logging.getLogger("cleandrop")

# Activation automatique d'Application Insights (OpenTelemetry) uniquement en production Azure
if os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING"):
    try:
        from azure.monitor.opentelemetry import configure_azure_monitor

        configure_azure_monitor()
        logger.info("Azure Monitor OpenTelemetry active.")
    except Exception as exc:
        logger.warning("Impossible d'initialiser Azure Monitor OpenTelemetry : %s", exc)

app = FastAPI(title="CleanDrop - Zero-Metadata File Share")
storage = StorageBackend()


def count_exif_tags(raw_bytes: bytes) -> int:
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            exif = img.getexif()
            return len(exif) if exif else 0
    except Exception:
        return 0


@app.get("/health")
def health_check():
    """Endpoint sonde par l'Azure Load Balancer."""
    kv_ok = storage.check_key_vault()
    return {"status": "healthy", "key_vault_connected": kv_ok}


@app.get("/", response_class=HTMLResponse)
def home():
    records = sorted(
        storage.list_records(),
        key=lambda r: r.get("CreatedAt", ""),
        reverse=True,
    )
    rows = "".join(
        f"<tr>"
        f"<td>{html.escape(str(r.get('Filename', '')))}</td>"
        f"<td><span class='badge {str(r.get('Status', '')).lower()}'>{html.escape(str(r.get('Status', '')))}</span></td>"
        f"<td>{int(r.get('ExifFound', 0))} tag(s) EXIF detecte(s)</td>"
        f"<td><a href='/download/{html.escape(str(r.get('RowKey', '')))}'>Telecharger propre</a></td>"
        f"</tr>"
        for r in records
    )
    return f"""
    <!doctype html>
    <html lang="fr">
    <head>
      <meta charset="utf-8" />
      <meta name="viewport" content="width=device-width, initial-scale=1" />
      <title>CleanDrop — Partage Zero-Metadata</title>
      <style>
        body {{ font-family: system-ui, -apple-system, sans-serif; max-width: 860px; margin: 40px auto; padding: 0 20px; color: #0f172a; background: #f8fafc; }}
        h1 {{ color: #0369a1; margin-bottom: 6px; }}
        .subtitle {{ color: #475569; margin-top: 0; margin-bottom: 24px; }}
        .card {{ background: #ffffff; border: 1px solid #cbd5e1; border-radius: 12px; padding: 24px; margin-bottom: 24px; box-shadow: 0 1px 3px rgba(0,0,0,0.05); }}
        table {{ width: 100%; border-collapse: collapse; background: #ffffff; border-radius: 10px; overflow: hidden; border: 1px solid #e2e8f0; }}
        th, td {{ text-align: left; padding: 12px; border-bottom: 1px solid #e2e8f0; }}
        th {{ background: #f1f5f9; font-size: 0.9rem; }}
        button {{ background: #0284c7; color: white; border: none; padding: 10px 18px; border-radius: 8px; cursor: pointer; font-weight: 600; }}
        button:hover {{ background: #0369a1; }}
        .badge {{ padding: 4px 10px; border-radius: 999px; font-size: 0.8rem; font-weight: 600; }}
        .badge.cleaned {{ background: #dcfce7; color: #166534; }}
        .badge.pending {{ background: #fef9c3; color: #854d0e; }}
        #msg {{ margin-top: 12px; font-weight: 500; color: #0369a1; }}
      </style>
    </head>
    <body>
      <h1>CleanDrop</h1>
      <p class="subtitle">Audit et nettoyage asynchrone des metadonnees EXIF/GPS sur Microsoft Azure</p>
      <div class="card">
        <form id="uploadForm">
          <input type="file" id="fileInput" name="file" accept="image/*" required />
          <button type="submit">Uploader &amp; Nettoyer</button>
        </form>
        <div id="msg"></div>
      </div>
      <h2>Fichiers traites</h2>
      <table>
        <thead><tr><th>Fichier</th><th>Statut</th><th>Audit EXIF</th><th>Action</th></tr></thead>
        <tbody>{rows or "<tr><td colspan='4'>Aucun fichier uploade pour le moment.</td></tr>"}</tbody>
      </table>
      <script>
        document.getElementById("uploadForm").addEventListener("submit", async (e) => {{
          e.preventDefault();
          const msg = document.getElementById("msg");
          const fileInput = document.getElementById("fileInput");
          if (!fileInput.files.length) return;
          const formData = new FormData();
          formData.append("file", fileInput.files[0]);
          msg.textContent = "Upload en cours...";
          const res = await fetch("/upload", {{ method: "POST", body: formData }});
          if (res.ok) {{
            const data = await res.json();
            msg.textContent = `Fichier envoye (${{data.exif_tags_detected}} tag(s) EXIF detecte(s)). Actualisation...`;
            setTimeout(() => window.location.reload(), 1200);
          }} else {{
            msg.textContent = "Erreur lors de l'upload.";
          }}
        }});
      </script>
    </body>
    </html>
    """


@app.post("/upload")
async def upload_file(file: UploadFile = File(...)):
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Fichier vide")
    file_id = str(uuid.uuid4())
    exif_count = count_exif_tags(content)
    storage.save_upload(file_id, file.filename or "image.png", content, exif_count)
    return {
        "file_id": file_id,
        "filename": file.filename,
        "exif_tags_detected": exif_count,
        "status": "QUEUED_FOR_SANITIZATION",
    }


@app.get("/download/{file_id}")
def download_file(file_id: str):
    data = storage.get_processed_file(file_id)
    if data is None:
        raise HTTPException(
            status_code=404,
            detail="Fichier en cours de nettoyage ou introuvable",
        )
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="clean-{file_id}.png"'},
    )
