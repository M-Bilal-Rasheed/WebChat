"""
Unit tests for Document Processor service.
Tests file type support, text extraction, chunking, and metadata handling.
"""
import pytest
from unittest.mock import MagicMock, patch, AsyncMock
from langchain_core.documents import Document

from app.services.document_processor import (
    DocumentProcessor,
    get_document_processor,
)


# ==================== Fixtures ====================

@pytest.fixture
def processor():
    """Create a DocumentProcessor instance."""
    return DocumentProcessor()


@pytest.fixture
def sample_text_content():
    """Sample text file content."""
    return b"This is a sample text document.\nIt has multiple lines.\nAnd some content to process."


@pytest.fixture
def sample_html_content():
    """Sample HTML file content."""
    return b"""
    <!DOCTYPE html>
    <html>
    <head><title>Test Document</title></head>
    <body>
        <h1>Main Heading</h1>
        <p>This is the main content of the HTML document.</p>
        <p>It contains multiple paragraphs with information.</p>
    </body>
    </html>
    """


@pytest.fixture
def sample_markdown_content():
    """Sample Markdown file content."""
    return b"""# Document Title

## Section 1

This is the first section with some content.

## Section 2

This is the second section with more content.

- List item 1
- List item 2
- List item 3
"""


# ==================== File Type Support Tests ====================

class TestFileTypeSupport:
    """Tests for supported file type detection."""
    
    def test_is_supported_pdf(self, processor):
        """PDF files should be supported."""
        assert processor.is_supported("document.pdf") is True
        assert processor.is_supported("DOCUMENT.PDF") is True
    
    def test_is_supported_docx(self, processor):
        """DOCX files should be supported."""
        assert processor.is_supported("document.docx") is True
        assert processor.is_supported("report.DOCX") is True
    
    @pytest.mark.parametrize("name", ["old.doc", "slides.pptx", "sheet.xlsx"])
    def test_types_the_app_cannot_read_are_refused(self, processor, name):
        """Bug: these were offered on the form; .doc and .xlsx failed and a .pptx crashed the server."""
        assert processor.is_supported(name) is False
    
    def test_is_supported_txt(self, processor):
        """TXT files should be supported."""
        assert processor.is_supported("notes.txt") is True
        assert processor.is_supported("README.TXT") is True
    
    def test_is_supported_markdown(self, processor):
        """Markdown files should be supported."""
        assert processor.is_supported("README.md") is True
        assert processor.is_supported("docs.MD") is True
    
    def test_is_supported_csv(self, processor):
        """CSV files should be supported."""
        assert processor.is_supported("data.csv") is True
    
    def test_is_supported_html(self, processor):
        """HTML files should be supported."""
        assert processor.is_supported("page.html") is True
        assert processor.is_supported("page.htm") is True
    
    def test_is_supported_unsupported_type(self, processor):
        """Unsupported file types should return False."""
        assert processor.is_supported("image.png") is False
        assert processor.is_supported("video.mp4") is False
        assert processor.is_supported("archive.zip") is False
        assert processor.is_supported("binary.exe") is False
    
    def test_is_supported_no_extension(self, processor):
        """Files without extension should not be supported."""
        assert processor.is_supported("filename") is False
    
    def test_get_supported_types(self, processor):
        """Should return list of all supported extensions."""
        supported = processor.get_supported_types()
        
        assert ".pdf" in supported
        assert ".docx" in supported
        assert ".txt" in supported
        assert ".md" in supported
        assert ".csv" in supported
        assert ".html" in supported


# ==================== File Size Limit Tests ====================

class TestFileSizeLimits:
    """Tests for file size validation."""
    
    @pytest.mark.asyncio
    async def test_reject_oversized_file(self, processor):
        """Should reject files exceeding size limit."""
        large_content = b"x" * (51 * 1024 * 1024)  # 51MB
        
        result = await processor.process_file(large_content, "large.txt")
        
        assert result["success"] is False
        assert "too large" in result["error"].lower()
    
    @pytest.mark.asyncio
    async def test_accept_file_under_limit(self, processor, sample_text_content):
        """Should accept files under size limit."""
        result = await processor.process_file(sample_text_content, "small.txt")
        assert result["success"] is True


# ==================== Text Extraction Tests ====================

def docx_bytes(text):
    import io
    import zipfile
    out = io.BytesIO()
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="{ns}"><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
    return out.getvalue()


def pdf_bytes(text):
    stream = f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET".encode()
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n" % len(stream) + stream + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj" % i + body + b"endobj\n"
    start = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % start


class TestTextExtraction:
    """Real files in every offered format, read without mocks."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name,content,expected", [
        ("hours.pdf", pdf_bytes("Open on Saturday from nine"), "Open on Saturday from nine"),
        ("hours.docx", docx_bytes("Open on Saturday from nine"), "Open on Saturday from nine"),
        ("hours.txt", b"Open on Saturday from nine", "Open on Saturday from nine"),
        ("hours.md", b"# Hours\n\n- Open on Saturday from nine", "- Open on Saturday from nine"),
        ("prices.csv", b"Service,Price\nPhysio,45 pounds\n", "Service: Physio\nPrice: 45 pounds"),
        ("hours.html", b"<html><script>var x=1</script><p>Open on Saturday</p></html>", "Open on Saturday"),
        ("windows.txt", "Caf\u00e9 \u00a345".encode("cp1252"), "Caf\u00e9 \u00a345"),
    ])
    async def test_reads_the_text(self, processor, name, content, expected):
        result = await processor.process_file(content, name)
        assert result["success"] is True, result
        assert expected in result["text"]
        assert "var x" not in result["text"]
        assert result["word_count"] == len(result["text"].split())
        assert result["char_count"] == len(result["text"])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name,content", [("empty.txt", b""), ("blank.md", b" \n "), ("scan.pdf", pdf_bytes(""))])
    async def test_a_file_without_text_is_an_error(self, processor, name, content):
        """Bug: an empty file was reported as uploaded, and then never used in any answer."""
        result = await processor.process_file(content, name)
        assert result["success"] is False
        assert "No text found" in result["error"]


# ==================== Text Cleaning Tests ====================

class TestTextCleaning:
    """Tests for text cleaning functionality."""
    
    def test_clean_text_removes_excessive_newlines(self, processor):
        """Should reduce multiple newlines to double newlines."""
        text = "Line 1\n\n\n\n\nLine 2"
        
        result = processor._clean_text(text)
        
        assert "\n\n\n" not in result
        assert "Line 1\n\nLine 2" == result
    
    def test_clean_text_removes_excessive_spaces(self, processor):
        """Should reduce multiple spaces to single space."""
        text = "Word1    Word2     Word3"
        
        result = processor._clean_text(text)
        
        assert "  " not in result
        assert "Word1 Word2 Word3" == result
    
    def test_clean_text_removes_tabs(self, processor):
        """Should convert tabs to single space."""
        text = "Word1\t\t\tWord2"
        
        result = processor._clean_text(text)
        
        assert "\t" not in result
        assert "Word1 Word2" == result
    
    def test_clean_text_strips_whitespace(self, processor):
        """Should strip leading and trailing whitespace."""
        text = "   Content here   "
        
        result = processor._clean_text(text)
        
        assert result == "Content here"
    
    def test_clean_text_preserves_content(self, processor):
        """Should preserve actual content."""
        text = "Important content with numbers 123 and symbols !@#"
        
        result = processor._clean_text(text)
        
        assert "Important content" in result
        assert "123" in result
        assert "!@#" in result


# ==================== Document Combination Tests ====================

class TestDocumentCombination:
    """Tests for combining multiple documents."""
    
    def test_combine_single_document(self, processor):
        """Should return content of single document."""
        docs = [Document(page_content="Single document content")]
        
        result = processor._combine_documents(docs)
        
        assert result == "Single document content"
    
    def test_combine_multiple_documents(self, processor):
        """Should combine multiple documents with section markers."""
        docs = [
            Document(page_content="Content of page 1", metadata={"page": 1}),
            Document(page_content="Content of page 2", metadata={"page": 2}),
        ]
        
        result = processor._combine_documents(docs)
        
        assert "[Section 1]" in result
        assert "[Section 2]" in result
        assert "Content of page 1" in result
        assert "Content of page 2" in result
    
    def test_combine_documents_skips_empty(self, processor):
        """Should skip empty document content."""
        docs = [
            Document(page_content="Content"),
            Document(page_content="   "),
            Document(page_content="More content"),
        ]
        
        result = processor._combine_documents(docs)
        
        assert "Content" in result
        assert "More content" in result
    
    def test_combine_documents_separates_with_newlines(self, processor):
        """Should separate sections with double newlines."""
        docs = [
            Document(page_content="Section 1"),
            Document(page_content="Section 2"),
        ]
        
        result = processor._combine_documents(docs)
        
        assert "\n\n" in result


# ==================== Metadata Extraction Tests ====================

class TestMetadataExtraction:
    """Tests for metadata extraction from documents."""
    
    def test_extract_metadata_basic(self, processor):
        """Should extract basic metadata."""
        docs = [Document(page_content="Content", metadata={})]
        
        result = processor._extract_metadata(docs, ".txt")
        
        assert result["page_count"] == 1
        assert result["source_type"] == "TXT"
    
    def test_extract_metadata_from_pdf(self, processor):
        """Should extract PDF-specific metadata."""
        docs = [
            Document(page_content="Page 1", metadata={"total_pages": 5, "author": "John Doe"}),
            Document(page_content="Page 2", metadata={}),
        ]
        
        result = processor._extract_metadata(docs, ".pdf")
        
        assert result["page_count"] == 2
        assert result["total_pages"] == 5
        assert result["author"] == "John Doe"
    
    def test_extract_metadata_includes_title(self, processor):
        """Should include title if present in metadata."""
        docs = [Document(page_content="Content", metadata={"title": "Document Title"})]
        
        result = processor._extract_metadata(docs, ".docx")
        
        assert result["title"] == "Document Title"
    
    def test_extract_metadata_handles_none_values(self, processor):
        """Should skip None metadata values."""
        docs = [Document(page_content="Content", metadata={"author": None, "title": "Title"})]
        
        result = processor._extract_metadata(docs, ".pdf")
        
        assert "author" not in result
        assert result["title"] == "Title"


# ==================== Error Handling Tests ====================

class TestErrorHandling:
    """Tests for error handling in document processing."""
    
    @pytest.mark.asyncio
    async def test_unsupported_file_type_error(self, processor):
        """Should return error for unsupported file types."""
        result = await processor.process_file(b"content", "file.xyz")
        
        assert result["success"] is False
        assert "unsupported" in result["error"].lower()
        assert result["filename"] == "file.xyz"
    
    @pytest.mark.asyncio
    async def test_damaged_file_is_an_error(self, processor):
        """A file that is not really a PDF must give an error, not an exception."""
        result = await processor.process_file(b"not a pdf", "broken.pdf")
        assert result["success"] is False
        assert result["error"]


# ==================== process_file_to_documents Tests ====================

class TestProcessFileToDocuments:
    """Tests for process_file_to_documents method."""
    
    @pytest.mark.asyncio
    async def test_returns_documents(self, processor, sample_text_content):
        """Should return list of Document objects."""
        result = await processor.process_file_to_documents(sample_text_content, "test.txt")
        assert result and all(isinstance(doc, Document) for doc in result)
    
    @pytest.mark.asyncio
    async def test_raises_on_error(self, processor):
        """Should raise ValueError on processing error."""
        with pytest.raises(ValueError) as exc_info:
            await processor.process_file_to_documents(b"content", "file.xyz")
        
        assert "unsupported" in str(exc_info.value).lower()


# ==================== Singleton Tests ====================

class TestSingleton:
    """Tests for singleton pattern."""
    
    def test_get_document_processor_singleton(self):
        """get_document_processor should return singleton."""
        with patch("app.services.document_processor._processor", None):
            processor1 = get_document_processor()
            processor2 = get_document_processor()
            
            assert processor1 is processor2
    
    def test_document_processor_instance_type(self):
        """Singleton should be DocumentProcessor instance."""
        with patch("app.services.document_processor._processor", None):
            processor = get_document_processor()
            
            assert isinstance(processor, DocumentProcessor)


# ==================== Integration-style Tests ====================

class TestDocumentProcessorIntegration:
    """Integration-style tests combining multiple functionalities."""
    
    @pytest.mark.asyncio
    async def test_full_processing_pipeline(self, processor, sample_text_content):
        """Should complete full processing pipeline."""
        result = await processor.process_file(b"Full document\n\n\ncontent   here", "test.txt")
        
        assert result["success"] is True
        assert result["filename"] == "test.txt"
        assert result["file_type"] == ".txt"
        assert "processed_at" in result
        assert result["metadata"]["source_type"] == "TXT"
        assert result["text"] == "Full document\n\ncontent here"
    
    @pytest.mark.asyncio
    async def test_temp_file_cleanup(self, processor, sample_text_content):
        """Should clean up temp file after processing."""
        import os
        temp_paths = []
        
        original_unlink = os.unlink
        
        def track_unlink(path):
            temp_paths.append(path)
            return original_unlink(path)
        
        with patch("os.unlink", side_effect=track_unlink):
            await processor.process_file(docx_bytes("Content"), "test.docx")
        
        assert temp_paths and not os.path.exists(temp_paths[0])
