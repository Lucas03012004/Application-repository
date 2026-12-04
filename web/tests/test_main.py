import io
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app, count_exif_tags

client = TestClient(app)


def test_health_endpoint():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_upload_list_and_download_image():
    img_buf = io.BytesIO()
    Image.new("RGB", (32, 32), color="blue").save(img_buf, format="PNG")
    img_buf.seek(0)

    response = client.post(
        "/upload",
        files={"file": ("sample.png", img_buf.getvalue(), "image/png")},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "QUEUED_FOR_SANITIZATION"
    file_id = payload["file_id"]

    home = client.get("/")
    assert home.status_code == 200
    assert "sample.png" in home.text

    dl = client.get(f"/download/{file_id}")
    assert dl.status_code == 200
    assert len(dl.content) > 0


def test_exif_metadata_is_detected_and_stripped():
    img = Image.new("RGB", (24, 24), color="red")
    exif = img.getexif()
    exif[271] = "TestCameraBrand"   # Make
    exif[272] = "SecretPhoneModel"  # Model

    raw_buf = io.BytesIO()
    img.save(raw_buf, format="JPEG", exif=exif)
    raw_bytes = raw_buf.getvalue()

    assert count_exif_tags(raw_bytes) == 2

    upload_res = client.post(
        "/upload",
        files={"file": ("photo_with_exif.jpg", raw_bytes, "image/jpeg")},
    )
    assert upload_res.status_code == 200
    payload = upload_res.json()
    assert payload["exif_tags_detected"] == 2

    dl = client.get(f"/download/{payload['file_id']}")
    assert dl.status_code == 200
    assert count_exif_tags(dl.content) == 0
