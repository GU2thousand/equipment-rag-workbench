import os
import sys
from hashlib import sha256
from io import BytesIO

import pytest
from PIL import Image
from rag_app.core.local_ocr import AppleVisionOCR
from rag_app.core.models import Document
from rag_app.core.parsing import parse_document, review_queue


def test_non_mac_platform_is_unsupported(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(RuntimeError):
        AppleVisionOCR()


def test_missing_optional_bridge_is_reported(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "objc", None)
    with pytest.raises(RuntimeError):
        AppleVisionOCR()


@pytest.fixture
def blank_image():
    buffer = BytesIO()
    Image.new("RGB", (128, 96), "white").save(buffer, "PNG")
    data = buffer.getvalue()
    document = Document(
        document_id="blank",
        document_family_id="blank",
        document_number="sample",
        document_version="1",
        title="空白图片",
        filename="blank.png",
        source_hash=sha256(data).hexdigest(),
    )
    return document, data


def test_without_opt_in_image_enters_review_even_if_vision_is_installed(blank_image):
    parsed = parse_document(*blank_image)
    assert not parsed.blocks
    assert parsed.needs_review
    assert [item.reason for item in review_queue([parsed])] == ["ocr_unavailable"]


live = pytest.mark.skipif(
    os.getenv("CIVIC_TEST_APPLE_VISION") != "1", reason="requires explicit local macOS OCR"
)


@live
def test_real_vision_blank_image_fails_closed_after_retry(blank_image):
    parsed = parse_document(*blank_image, provider=AppleVisionOCR(), retries=1)
    assert not parsed.blocks
    assert parsed.needs_review
    assert [item.reason for item in review_queue([parsed])] == ["ocr_failed"]


@live
def test_real_vision_recognizes_clean_pages_and_routes_unreadable_text_to_review():
    from tools.verify_ocr import measure

    report = measure()
    assert report["ocr_lines"] == 10
    assert len(report["samples"]) == 6
    for sample in report["samples"]:
        if sample["sample"] == "degraded.jpg":
            if sample["missed"]:
                assert sample["needs_review"]
                assert sample["warnings"]
            continue
        assert sample["kinds"] == (["text"] if sample["target"] == "native" else ["ocr"])
        assert tuple(sample["actual"]) == sample["expected"]
        if sample["page"] is None:
            assert not sample["needs_review"]
