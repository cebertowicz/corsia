"""Serialize in-process use and teardown of lxml-backed parsers."""
import threading

HTML_PARSE_LOCK = threading.RLock()
