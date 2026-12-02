"""Web extraction remains correct when several callers parse concurrently."""
from concurrent.futures import ThreadPoolExecutor

from tools.web import WebFetchTool


def test_concurrent_html_extraction_preserves_each_document():
    tool = WebFetchTool()
    documents = [
        f"<html><head><title>Title {i}</title></head><body>"
        f"<article><p>Distinct content {i} " + "word " * 80 + "</p></article></body></html>"
        for i in range(8)
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda doc: tool._extract_html(doc, "markdown"), documents))
    for i, result in enumerate(results):
        assert f"Title {i}" in result
        assert f"Distinct content {i}" in result
