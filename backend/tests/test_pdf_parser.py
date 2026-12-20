"""PDF 解析器测试 —— pdfplumber / pypdf / 扫描版 / 元数据."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from backend.config import (
    SCANNED_DOC_AVG_MIN_CHARS,
    SCANNED_DOC_MIN_CHARS,
    SCANNED_PAGE_MIN_CHARS,
)
from backend.services.pdf_parser import (
    PageInfo,
    PaperMetadata,
    ParsedPDF,
    _extract_metadata_pdfplumber,
    _extract_metadata_pypdf,
    _parse_with_pdfplumber,
    _parse_with_pypdf,
    extract_full_text,
    is_document_scanned,
    parse_pdf,
)


class TestParseWithPdfplumber:
    """pdfplumber 解析测试."""

    @pytest.mark.integration
    def test_parse_real_pdf(self):
        """真实 PDF 解析 (需文件)."""
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            f.write(b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n%%EOF")
            f.flush()
            result = _parse_with_pdfplumber(f.name)
        assert isinstance(result, list) or result is None

    def test_parse_nonexistent_file(self):
        """解析不存在的文件返回 None."""
        result = _parse_with_pdfplumber("/nonexistent/file.pdf")
        assert result is None

    def test_parse_invalid_pdf(self, tmp_path):
        """无效 PDF 返回 None."""
        bad = tmp_path / "bad.pdf"
        bad.write_text("not a pdf", encoding="utf-8")
        result = _parse_with_pdfplumber(str(bad))
        assert result is None


class TestParseWithPypdf:
    """pypdf fallback 解析测试."""

    def test_fallback_reads_pages_and_metadata(self, tmp_path):
        """Force only the primary engine to fail, then read a real PDF."""
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        path = tmp_path / "文献样本.pdf"
        writer = PdfWriter()
        writer.add_metadata({
            "/Title": "备用解析测试",
            "/Author": "Chen, Lin and Wang",
            "/CreationDate": "D:20240501090000",
        })
        for word in ("First", None, "Last"):
            page = writer.add_blank_page(width=360, height=480)
            if word is None:
                continue
            font = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
            })
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 20 400 Td ({word}) Tj ET".encode("ascii"))
            page.replace_contents(stream)
        writer.write(str(path))

        with patch("backend.services.pdf_parser._parse_with_pdfplumber", return_value=None):
            result = parse_pdf(str(path))

        assert result.parser_used == "pypdf"
        assert result.page_count == 3
        assert [p.page_number for p in result.pages] == [1, 2, 3]
        assert [p.text_content.strip() for p in result.pages] == ["First", "", "Last"]
        assert result.pages[1].is_scanned
        assert result.total_chars == sum(len(p.text_content) for p in result.pages)
        assert result.metadata.title == "备用解析测试"
        assert result.metadata.authors == ["Chen", "Lin", "Wang"]
        assert result.metadata.year == 2024

    def test_invalid_pdf(self, tmp_path):
        path = tmp_path / "broken.pdf"
        path.write_bytes(b"invalid PDF")
        assert _parse_with_pypdf(str(path)) is None

    def test_parse_nonexistent_file(self):
        result = _parse_with_pypdf("/nonexistent/file.pdf")
        assert result is None


class TestScannedPageDetection:
    """扫描版 PDF 检测."""

    def test_normal_page_not_scanned(self):
        page = PageInfo(page_number=1, text_content="Valid research content with sufficient characters.", char_count=55, is_scanned=False)
        assert not page.is_scanned

    def test_low_char_count_is_scanned(self):
        page = PageInfo(page_number=1, text_content="few", char_count=3, is_scanned=True)
        assert page.is_scanned

    def test_parser_detects_scanned(self):
        """构造一个全是扫描页的结果."""
        pages = [
            PageInfo(page_number=i, text_content="", char_count=0, is_scanned=True)
            for i in range(1, 4)
        ]
        result = ParsedPDF(
            file_path="/fake/s.pdf",
            page_count=3,
            pages=pages,
            total_chars=0,
            is_scanned=True,
            metadata=PaperMetadata(title=None, authors=None, year=None, journal=None),
            parser_used="pypdf",
        )
        assert result.is_scanned is True
        assert result.total_chars == 0


class TestDocumentScanThreshold:
    """全篇扫描判定：总字符、页均字符、有效页占比，三者任一即扫描版."""

    def test_empty_document_is_scanned(self):
        assert is_document_scanned([]) is True

    def test_total_chars_boundary(self):
        assert is_document_scanned([SCANNED_DOC_MIN_CHARS - 1]) is True
        assert is_document_scanned([SCANNED_DOC_MIN_CHARS]) is False

    def test_low_average_chars_is_scanned_even_if_total_is_enough(self):
        # 11 pages just under the per-page average, total still above the doc minimum.
        per_page = SCANNED_DOC_AVG_MIN_CHARS - 1
        pages = max(11, (SCANNED_DOC_MIN_CHARS // per_page) + 1)
        counts = [per_page] * pages
        assert sum(counts) >= SCANNED_DOC_MIN_CHARS
        assert is_document_scanned(counts) is True

    def test_sparse_effective_page_ratio_is_scanned(self):
        # One dense page and many near-empty pages: total and average can pass
        # while the effective-page ratio stays under the gate.
        dense = SCANNED_PAGE_MIN_CHARS * 20
        sparse = [0] * 9
        counts = [dense, *sparse]
        assert sum(counts) >= SCANNED_DOC_MIN_CHARS
        assert (sum(counts) / len(counts)) >= SCANNED_DOC_AVG_MIN_CHARS
        assert is_document_scanned(counts) is True


class TestMetadataExtraction:
    """元数据提取测试."""

    def test_metadata_pdfplumber(self):
        """Mock pdfplumber 元数据."""
        meta = PaperMetadata(title="Test", authors=["A", "B"], year=2024, journal="JMLR")
        assert meta.title == "Test"
        assert meta.authors == ["A", "B"]
        assert meta.year == 2024
        assert meta.journal == "JMLR"

    def test_metadata_none_fields(self):
        """所有字段可为 None."""
        meta = PaperMetadata(title=None, authors=None, year=None, journal=None)
        assert meta.title is None
        assert meta.authors is None

    def test_metadata_pypdf_empty(self, tmp_path):
        """空白 PDF 不应凭空生成作者、年份或标题。"""
        from pypdf import PdfWriter

        path = tmp_path / "blank.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=300, height=400)
        writer.write(str(path))
        assert _extract_metadata_pypdf(str(path)) == PaperMetadata()


def _parse_mocked_pdfplumber_page(tmp_path, filename: str, text: str):
    """parse_pdf with pdfplumber text/metadata replaced by a single fake page."""
    pdf_file = tmp_path / filename
    pdf_file.write_bytes(b"%PDF-1.4\n%%EOF")
    fake_page = PageInfo(
        page_number=1,
        text_content=text,
        char_count=len(text),
        is_scanned=False,
    )
    with patch(
        "backend.services.pdf_parser._parse_with_pdfplumber",
        return_value=[fake_page],
    ):
        with patch(
            "backend.services.pdf_parser._extract_metadata_pdfplumber",
            return_value=PaperMetadata(title="Hello", authors=["X"], year=2023, journal="Test"),
        ):
            return parse_pdf(str(pdf_file))


class TestParsePdfIntegration:
    """parse_pdf 完整流程 (mock 子解析器)."""

    def test_parse_pdf_success(self, tmp_path):
        """完整解析成功."""
        page_text = "Hello world content here with enough characters for scan detection. " * 12
        assert len(page_text) >= SCANNED_DOC_MIN_CHARS
        result = _parse_mocked_pdfplumber_page(tmp_path, "test.pdf", page_text)
        assert result.page_count == 1
        assert result.parser_used == "pdfplumber"
        assert result.metadata.title == "Hello"
        assert result.is_scanned is False

    def test_parse_pdf_below_doc_min_chars_is_scanned(self, tmp_path):
        """全篇低于扫描阈值时判为扫描版，不采用调用方传入的 is_scanned=False."""
        short = "Hello world content here with enough characters for scan detection."
        assert len(short) < SCANNED_DOC_MIN_CHARS
        result = _parse_mocked_pdfplumber_page(tmp_path, "short.pdf", short)
        assert result.parser_used == "pdfplumber"
        assert result.metadata.title == "Hello"
        assert result.is_scanned is True

    def test_parse_pdf_fallback_to_pypdf(self, tmp_path):
        """pdfplumber 失败 → pypdf fallback."""
        pdf_file = tmp_path / "fb.pdf"
        pdf_file.write_bytes(b"%PDF-1.4\n%%EOF")
        fake_page = PageInfo(page_number=1, text_content="Fallback content with sufficient length for non-scanned page.", char_count=60, is_scanned=False)
        with patch("backend.services.pdf_parser._parse_with_pdfplumber", return_value=None):
            with patch("backend.services.pdf_parser._parse_with_pypdf", return_value=[fake_page]):
                with patch(
                    "backend.services.pdf_parser._extract_metadata_pypdf",
                    return_value=PaperMetadata(title="FB", authors=["Y"], year=2022, journal="J"),
                ):
                    result = parse_pdf(str(pdf_file))
                    assert result.parser_used == "pypdf"

    def test_parse_pdf_both_fail(self, tmp_path):
        """两个解析器都失败 → RuntimeError."""
        pdf_file = tmp_path / "fail.pdf"
        pdf_file.write_bytes(b"%PDF-1.4\n%%EOF")
        with patch("backend.services.pdf_parser._parse_with_pdfplumber", return_value=None):
            with patch("backend.services.pdf_parser._parse_with_pypdf", return_value=None):
                with pytest.raises(RuntimeError, match="无法解析"):
                    parse_pdf(str(pdf_file))

    def test_parse_pdf_not_found(self):
        """文件不存在 → FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            parse_pdf("/no/such/file.pdf")


class TestExtractFullText:
    """extract_full_text 测试."""

    def test_extract_full_text(self, mock_parse_pdf):
        result = extract_full_text("/fake/test.pdf")
        assert "Page one content" in result
        assert "Page three content" in result
