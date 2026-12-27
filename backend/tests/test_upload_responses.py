"""How an upload's address answers: shown in place for pictures, PDFs and videos, a file to save for the rest."""

from __future__ import annotations

import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

PAGE = b"<!doctype html><title>page</title><p>text</p>"
DRAWING = b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><rect width="4" height="4"/></svg>'
PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj<</Type/Catalog>>endobj\n%%EOF\n"
MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + b"\x00" * 16
MOV = b"\x00\x00\x00\x14ftypqt  \x00\x00\x02\x00qt  " + b"\x00" * 16
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 32
# MP4-family labels that phones, cameras, Apple's apps and streaming tools write, beyond the ones an agent reads as video.
PLAYED_LABELS = (
    "iso7 iso8 iso9 isoa isob isoc isod avc3 hvc1 hev1 av01 dby1 mmp4 mp71 cmf2 cmfc cmff cmfs msdh "
    "3gp4 3gp5 3gp6 3gp7 3gp8 3gp9 3g2a 3g2b 3g2c "
    "M4V_ M4VH M4VP F4V_ f4v_ CAEP caqv LCAG MFSM MSNV NDSC XAVC XFVC niko pana senv"
).split()


def _labelled(label: bytes) -> bytes:
    """The start of an MP4-family file carrying this label."""
    return b"\x00\x00\x00\x18ftyp" + label + b"\x00\x00\x02\x00isommp42" + b"\x00" * 16


def _picture(kind: str) -> bytes:
    image = io.BytesIO()
    Image.new("RGB", (2, 2), color="seagreen").save(image, format=kind)
    return image.getvalue()


@pytest.fixture(params=["registered", "legacy"])
def serve(request, main_db, monkeypatch, tmp_path):
    """Store bytes under a name on one of the two upload paths, and answer its address over HTTP."""
    from api import uploads
    from infra import config

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    legacy = tmp_path / "legacy-uploads"
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    monkeypatch.setattr(uploads, "UPLOADS_DIR", legacy)

    async def _signed_in(_credential):
        return {"id": "steve"}

    monkeypatch.setattr(uploads, "authenticate_async", _signed_in)
    app = FastAPI()
    app.include_router(uploads.router)
    client = TestClient(app)
    client.params = {"token": "signed-in"}

    def _serve(name: str, content: bytes, *, once_stored=lambda: None):
        if request.param == "legacy":
            stored = legacy / "steve" / "legacy-id" / name
            stored.parent.mkdir(parents=True)
            stored.write_bytes(content)
            url = f"/api/uploads/steve/legacy-id/{name}"
        else:
            sent = client.post(
                "/api/upload", params={"thread_id": "main-1"}, files={"file": (name, content, "image/png")},
            )
            assert sent.status_code == 200, sent.text
            url = sent.json()["url"]
        once_stored()
        answer = client.get(url)
        assert answer.status_code == 200
        assert answer.content == content
        return answer

    return _serve


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("page.html", PAGE),
        ("page.xhtml", PAGE),
        ("drawing.svg", DRAWING),
        ("report.pdf.html", PAGE),
        # The name says picture, PDF or video; the bytes are none of them.
        ("page.png", PAGE),
        ("page.pdf", PAGE),
        ("page.mp4", PAGE),
        ("drawing.png", DRAWING),
        ("notes.txt", b"plain words"),
        ("data.zip", b"PK\x03\x04rest"),
        # A PDF starts with its header; one further in is text about a PDF, or a file with something in front of it.
        ("exported.pdf", b"\xef\xbb\xbf\r\n" + PDF),
        ("page.html", b"<!-- %PDF-1.4 -->" + PAGE),
        ("notes.md", b"A PDF starts with %PDF-1.4 in its first line."),
        # The same container as MP4, holding sound, a camera's raw picture or a label nobody registered.
        ("song.m4a", _labelled(b"M4A ")),
        ("raw.cr3", _labelled(b"crx ")),
        ("unknown.mp4", _labelled(b"zzzz")),
        ("empty.png", b""),
    ],
)
def test_an_upload_that_is_not_a_picture_pdf_or_video_is_a_file_to_save(serve, name, content):
    answer = serve(name, content)

    assert answer.headers["content-disposition"] == f'attachment; filename="{name}"'
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in answer.headers["content-security-policy"]


@pytest.mark.parametrize(
    ("name", "content", "shown_as"),
    [
        ("photo.png", _picture("PNG"), "image/png"),
        ("photo.jpg", _picture("JPEG"), "image/jpeg"),
        ("photo.gif", _picture("GIF"), "image/gif"),
        ("photo.webp", _picture("WEBP"), "image/webp"),
        ("scan.ppm", _picture("PPM"), "image/x-portable-pixmap"),
        ("clip.mp4", MP4, "video/mp4"),
        ("clip.mov", MOV, "video/quicktime"),
        ("clip.webm", WEBM, "video/webm"),
        # The bytes decide, whatever the name says.
        ("photo.pdf.html", _picture("PNG"), "image/png"),
        ("both.html", _picture("GIF") + PAGE, "image/gif"),
        ("both.svg", _picture("PNG") + DRAWING, "image/png"),
    ],
)
def test_a_picture_or_video_is_shown_in_place_under_the_type_of_its_bytes(serve, name, content, shown_as):
    answer = serve(name, content)

    assert answer.headers["content-type"] == shown_as
    assert "content-disposition" not in answer.headers
    assert answer.headers["x-content-type-options"] == "nosniff"
    policy = answer.headers["content-security-policy"].split("; ")
    assert "default-src 'none'" in policy
    assert "sandbox" in policy
    # Without this a video opened on its own never loads.
    assert ("media-src 'self'" in policy) == shown_as.startswith("video/")


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("report.pdf", PDF),
        ("report.html", PDF),
    ],
)
def test_a_pdf_is_shown_in_place_without_the_policy_that_stops_it_drawing(serve, name, content):
    answer = serve(name, content)

    assert answer.headers["content-type"] == "application/pdf"
    assert "content-disposition" not in answer.headers
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" not in answer.headers


@pytest.mark.parametrize("label", PLAYED_LABELS)
def test_a_video_is_shown_in_place_under_each_label_a_browser_plays(serve, label):
    answer = serve("clip.bin", _labelled(label.replace("_", " ").encode()))

    assert answer.headers["content-type"] == "video/mp4"
    assert "content-disposition" not in answer.headers
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["content-security-policy"].endswith("sandbox; media-src 'self'")


@pytest.mark.parametrize("label", [b"heic", b"mif1", b"avif", b"avis"])
def test_a_picture_in_the_same_container_is_never_sent_as_a_video(serve, label):
    assert not serve("photo.mp4", _labelled(label)).headers["content-type"].startswith("video/")


def test_a_label_only_a_browser_plays_changes_neither_the_upload_limit_nor_what_agents_read():
    from pathlib import Path

    from core.media_reads import detect_media

    assert detect_media(_labelled(b"M4V "), Path("clip.mp4")) is None


def test_a_picture_that_mentions_a_pdf_header_is_still_a_picture(serve):
    picture = _picture("GIF") + PDF

    assert serve("photo.gif", picture).headers["content-type"] == "image/gif"


def test_an_upload_whose_bytes_cannot_be_judged_is_a_file_to_save(serve, monkeypatch):
    from core import media_reads

    def _fails(*_args, **_kwargs):
        raise RuntimeError("decoder fault")

    # Storing an upload judges its bytes too, so the fault starts only once the file is stored.
    answer = serve(
        "photo.png", _picture("PNG"), once_stored=lambda: monkeypatch.setattr(media_reads, "detect_media", _fails),
    )

    assert answer.headers["content-disposition"] == 'attachment; filename="photo.png"'
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in answer.headers["content-security-policy"]
