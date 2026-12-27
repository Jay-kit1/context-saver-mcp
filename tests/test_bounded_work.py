import csv
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from context_saver import archive_extract, token_utils
from context_saver.archive_scan import build_archive_manifest
from context_saver.file_extract import extract_text_from_file
from context_saver.file_types import is_probably_binary
from context_saver.project_scan import scan_project


def test_prefix_never_materializes_whole_file(tmp_path, monkeypatch):
    file = tmp_path / "large.unknown"
    file.write_bytes(b"a" * 4096 + b"\0")
    monkeypatch.setattr(Path, "read_bytes", lambda p: pytest.fail("unbounded read"))
    assert not is_probably_binary(file)
    file.write_bytes(b"a" * 4095 + b"\0")
    assert is_probably_binary(file)


def test_one_encode_and_exact_windows(monkeypatch):
    class Encoding:
        calls = 0

        def encode(self, text):
            self.calls += 1
            return list(text)

        def decode(self, tokens, **kwargs):
            return "".join(tokens)

    enc = Encoding()
    monkeypatch.setattr(token_utils, "_get_encoding", lambda: enc)
    assert token_utils.split_text_by_tokens("abcdefghij", 4, 1) == ["abcd", "defg", "ghij"]
    assert enc.calls == 1


def test_unicode_boundaries_and_parallel_calls():
    enc = token_utils._get_encoding()
    strings = ["汉字🙂编码" * 50, "résumé\n🥳" * 30, "alpha beta " * 90]
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda s: token_utils.split_text_by_tokens(s, 9, 0), strings))
    for s, chunks in zip(strings, results):
        assert "".join(chunks) == s
        assert all(chunks)
        if enc is not None:
            assert all(len(enc.encode(c)) <= 9 for c in chunks)


def test_fallback_covers_tail_and_never_returns_empty_chunks(monkeypatch):
    monkeypatch.setattr(token_utils, "_get_encoding", lambda: None)
    for text in ["12345" * 400, "甲丙乙" * 200, "中a文9" * 100]:
        chunks = token_utils.split_text_by_tokens(text, 8, 0)
        assert "".join(chunks) == text
        assert all(0 < token_utils.count_tokens(c) <= 8 for c in chunks)


def test_reject_negative_overlap():
    with pytest.raises(ValueError):
        token_utils.split_text_by_tokens("abcdefghij", 3, -1)


def test_preview_matches_and_late_csv_errors(tmp_path):
    f = tmp_path / "rows.csv"
    f.write_text('a,"two,three"\n' + "ab,c\n" * 5000)
    assert extract_text_from_file(f) == "a,two,three" + "\nab,c" * 20
    with f.open("a") as out:
        out.write("x" * (csv.field_size_limit() + 1))
    with pytest.raises(csv.Error):
        extract_text_from_file(f)


@pytest.mark.parametrize("ext,count,offset", [("log", 80, 6), ("py", 120, 4)])
def test_exact_preview_windows(tmp_path, ext, count, offset):
    f = tmp_path / ("trace." + ext)
    lines = [f"ERROR {i}" for i in range(5000)]
    f.write_text("\n".join(lines))
    before = 3 if ext == "log" else 2
    expected = []
    for i in range(count):
        start, stop = max(0, i - before), i + offset
        expected.append(f"[lines {start + 1}-{stop}]\n" + "\n".join(lines[start:stop]))
    assert extract_text_from_file(f) == "\n\n".join(expected)


def test_manifest_uses_extracted_content_not_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    content = tmp_path / "extract"
    content.mkdir()
    (content / "normal.txt").write_text("hello")
    (content / "hidden.dat").write_bytes(b"abc\0x")
    (tmp_path / "normal.txt").write_bytes(b"abc\0x")
    members = {m.path: m for m in build_archive_manifest(content).members}
    assert members["hidden.dat"].skipped
    assert not members["normal.txt"].skipped


def test_extraction_cleans_partial_directory(tmp_path, monkeypatch):
    archive = tmp_path / "test.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("hello.txt", "hi")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(archive_extract.tempfile, "mkdtemp", lambda **kwargs: str(work))
    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(archive_extract, "safe_extract_archive", fail)
    with pytest.raises(OSError, match="disk full"):
        archive_extract.extract_archive_texts(archive)
    assert not work.exists()


@pytest.mark.parametrize("folder", ["sub", "src"])
def test_limit_applies_across_directories(tmp_path, folder):
    (tmp_path / folder).mkdir()
    (tmp_path / folder / "entry.py").write_text("a")
    (tmp_path / "root.py").write_text("b")
    scan = scan_project(tmp_path, max_files=1, with_summary=True)
    assert sum(scan["extension_counts"].values()) == 1
    assert scan["important_files"] == (["src/entry.py"] if folder == "src" else [])
    assert len(scan["ignored_paths"]) >= 1


def test_archive_limit_is_enforced_before_extraction(tmp_path):
    archive = tmp_path / "test.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("one.txt", "a")
        z.writestr("two.txt", "b")
    with pytest.raises(ValueError, match="max_files=1"):
        archive_extract.extract_archive_texts(archive, archive_extract.ArchiveOptions(max_files=1))


def test_utf8_overlap_and_too_small_budget(monkeypatch):
    class Bytes:
        def encode(self, text):
            return text.encode()

        def decode(self, tokens, **kwargs):
            return tokens.decode(**kwargs)

    monkeypatch.setattr(token_utils, "_get_encoding", Bytes)
    source = "甲🙂乙a🙂b丙"
    for window in range(4, 13):
        for overlap in range(window // 2 + 1):
            pieces = token_utils.split_text_by_tokens(source, window, overlap)
            seen = 0
            for piece in pieces:
                assert 0 < len(piece.encode()) <= window
                start = source.index(piece, max(0, seen - len(piece) + 1))
                assert start <= seen < start + len(piece)
                assert len(source[start:seen].encode()) <= overlap
                seen = start + len(piece)
            assert seen == len(source)
    with pytest.raises(ValueError, match="Unicode"):
        token_utils.split_text_by_tokens("🙂", 2)


def test_project_scan_skips_links(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "outside.txt").write_text("outside")
    (root / "in.txt").symlink_to(tmp_path / "outside.txt")
    (root / "loop").symlink_to(root, target_is_directory=True)
    result = scan_project(root)
    assert result["extension_counts"] == {}
    assert len(result["ignored_paths"]) == 2


def test_original_failure_survives_cleanup_error(tmp_path, monkeypatch):
    archive = tmp_path / "test.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("one.txt", "a")
    def fail(*args):
        raise OSError("extraction failed")
    def cleanup(*args):
        raise OSError("cleanup failed")
    with monkeypatch.context() as m:
        m.setattr(archive_extract.tempfile, "mkdtemp", lambda **kwargs: str(tmp_path))
        m.setattr(archive_extract, "safe_extract_archive", fail)
        m.setattr(archive_extract.shutil, "rmtree", cleanup)
        with pytest.raises(OSError, match="extraction failed") as failure:
            archive_extract.extract_archive_texts(archive)
        assert str(failure.value.__cause__) == "cleanup failed"


@pytest.mark.parametrize("width,overlap", [(0.5, 0), (4, 1.5), (True, 0), (3, False)])
def test_bad_window_types_rejected_before_tokenization(monkeypatch, width, overlap):
    monkeypatch.setattr(token_utils, "_get_encoding", lambda: pytest.fail("invalid window"))
    with pytest.raises(TypeError):
        token_utils.split_text_by_tokens("中", width, overlap)


def test_tar_filter_unavailable_fails_closed(tmp_path, monkeypatch):
    import tarfile
    source = tmp_path / "test.tar"
    with tarfile.open(source, "w"):
        pass
    monkeypatch.delattr(tarfile, "data_filter", raising=False)
    with pytest.raises(RuntimeError, match="data_filter"):
        archive_extract.safe_extract_archive(source, tmp_path / "out")


def test_regular_tar_roundtrip(tmp_path):
    import tarfile
    source = tmp_path / "test.tar"
    entry = tmp_path / "a.txt"
    entry.write_text("hello")
    with tarfile.open(source, "w") as archive:
        archive.add(entry, arcname="a.txt")
    if hasattr(tarfile, "data_filter"):
        dest = archive_extract.safe_extract_archive(source, tmp_path / "out")
        assert (dest / "a.txt").read_text() == "hello"
    else:
        with pytest.raises(RuntimeError, match="data_filter"):
            archive_extract.safe_extract_archive(source, tmp_path / "out")


def test_archived_docx_reaches_document_extractor(tmp_path):
    from docx import Document
    from io import BytesIO
    import shutil

    buf = BytesIO()
    document = Document()
    document.add_paragraph("document evidence")
    document.save(buf)
    archive = tmp_path / "docs.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("docs/record.DOCX", buf.getvalue())
        z.writestr("other.dat", b"abc\0xyz")
    result = archive_extract.extract_archive_texts(archive)
    try:
        assert result.read_files["docs/record.DOCX"] == "document evidence"
        assert result.skipped["other.dat"] == "binary or media file"
    finally:
        shutil.rmtree(result.extracted_dir)


def test_pdf_magic_does_not_prevent_specialized_reader(tmp_path):
    (tmp_path / "paper.pdf").write_bytes(b"%PDF-1.7\n\0")
    assert not build_archive_manifest(tmp_path).members[0].skipped
