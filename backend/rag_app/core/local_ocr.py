"""Opt-in macOS OCR. Only construction loads the optional PyObjC frameworks."""

import platform
import sys
from io import BytesIO
from math import ceil

from PIL import Image

from .parsing import Recognition


class AppleVisionOCR:
    name = "apple-vision"

    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise RuntimeError("Apple Vision OCR requires macOS")
        try:
            import objc
            import Quartz
            import Vision
        except (ImportError, OSError) as exc:
            raise RuntimeError("Install the optional pyobjc-framework-Vision package") from exc

        self._objc = objc
        self._quartz = Quartz
        self._vision = Vision
        try:
            with objc.autorelease_pool():
                request = self._request()
                languages, error = request.supportedRecognitionLanguagesAndReturnError_(None)
                if error or not languages or "zh-Hans" not in languages:
                    raise RuntimeError("Apple Vision lacks Simplified Chinese recognition")
                self.version = f"1-macos{platform.mac_ver()[0]}-r{request.revision()}-py{objc.__version__}"
        except (AttributeError, objc.error) as exc:
            raise RuntimeError("Apple Vision OCR is unavailable on this system") from exc

    def _request(self):
        vision = self._vision
        request = vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(vision.VNRequestTextRecognitionLevelAccurate)
        request.setRecognitionLanguages_(["zh-Hans", "en-US"])
        request.setUsesLanguageCorrection_(False)
        return request

    def _pdf_page(self, data: bytes, number: int):
        quartz = self._quartz
        source = quartz.CGDataProviderCreateWithCFData(data)
        pdf = quartz.CGPDFDocumentCreateWithProvider(source)
        if not pdf or not 1 <= number <= quartz.CGPDFDocumentGetNumberOfPages(pdf):
            raise ValueError("Invalid PDF or page number")
        page = quartz.CGPDFDocumentGetPage(pdf, number)
        if page is None:
            raise ValueError("Missing PDF page")
        box = quartz.kCGPDFCropBox
        width, height = quartz.CGPDFPageGetBoxRect(page, box).size
        if min(width, height) <= 0:
            raise ValueError("Invalid PDF page dimensions")
        if quartz.CGPDFPageGetRotationAngle(page) % 180:
            width, height = height, width
        scale = min(3, 4096 / max(width, height))
        w, h = ceil(width * scale), ceil(height * scale)
        context = quartz.CGBitmapContextCreate(
            None,
            w,
            h,
            8,
            4 * w,
            quartz.CGColorSpaceCreateDeviceRGB(),
            quartz.kCGImageAlphaPremultipliedLast,
        )
        if context is None:
            raise RuntimeError("PDF rasterization failed")
        rect = quartz.CGRectMake(0, 0, w, h)
        quartz.CGContextSetRGBFillColor(context, 1, 1, 1, 1)
        quartz.CGContextFillRect(context, rect)
        transform = quartz.CGPDFPageGetDrawingTransform(page, box, rect, 0, True)
        quartz.CGContextConcatCTM(context, transform)
        quartz.CGContextDrawPDFPage(context, page)
        return quartz.CGBitmapContextCreateImage(context)

    def _handler(self, data: bytes, media_type: str, page_number: int | None):
        handler = self._vision.VNImageRequestHandler.alloc()
        if media_type == "application/pdf" and page_number is not None:
            page = self._pdf_page(data, page_number)
            if page is None:
                raise RuntimeError("PDF rasterization failed")
            return handler.initWithCGImage_options_(page, {})
        if media_type in {"image/png", "image/jpeg"} and page_number is None:
            with Image.open(BytesIO(data)) as image:
                orientation = image.getexif().get(274, 1)
            if orientation not in range(1, 9):
                raise ValueError("Invalid image orientation")
            return handler.initWithData_orientation_options_(data, orientation, {})
        raise ValueError("Expected PNG, JPEG, or a one-based PDF page")

    def recognize(self, data: bytes, *, media_type: str, page_number: int | None) -> Recognition:
        try:
            with self._objc.autorelease_pool():
                request = self._request()
                handler = self._handler(data, media_type, page_number)
                if handler is None:
                    raise RuntimeError("Apple Vision could not read the image")
                ok, error = handler.performRequests_error_([request], None)
                if not ok or error or not request.results():
                    raise RuntimeError("Apple Vision did not recognize text")
                lines = []
                confidence = 1.0
                for observation in request.results():
                    candidates = observation.topCandidates_(1)
                    if not candidates or not candidates[0].string().strip():
                        raise RuntimeError("Apple Vision returned an unreadable line")
                    lines.append(str(candidates[0].string()))
                    confidence = min(confidence, candidates[0].confidence())
                return Recognition(text="\n".join(lines), confidence=confidence)
        except self._objc.error as exc:
            raise RuntimeError("Apple Vision OCR failed") from exc
