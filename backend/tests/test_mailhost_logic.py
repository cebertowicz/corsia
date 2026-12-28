"""Mail hosts, the parts that need no server: settings, the known-host table, search translation,
message ids, message parsing and event expansion."""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from mailhost_fakes import SAMPLE_EVENTS, message

from connections.mailhost import account, caldav, dns, events, query, read
from connections.mailhost.endpoints import (
    BAD_ADDRESS, Endpoints, EndpointsRefused, Server, parse_address, parse_caldav, parse_server,
)
from connections.mailhost.known_hosts import KNOWN_HOSTS, known_host

TODAY = date(2026, 10, 21)


def test_known_hosts_cover_every_design_host_with_https_calendars_and_verifying_ports() -> None:
    names = {host.name for host in KNOWN_HOSTS}
    assert {"iCloud", "Yahoo", "Fastmail", "AOL", "Zoho", "GMX"} <= names
    for host in KNOWN_HOSTS:
        assert host.imap.port == 993 and host.smtp.port in (465, 587), host.name
        assert host.caldav is None or host.caldav.startswith("https://"), host.name
        assert host.app_password_url.startswith("https://") and host.click_path, host.name


def test_a_known_address_gets_the_tables_servers_and_icloud_tries_the_bare_name() -> None:
    host = known_host("Sam.Lee@iCloud.com")
    assert host is not None and host.name == "iCloud"
    found = host.endpoints("Sam.Lee@iCloud.com")
    assert (found.imap.host, found.smtp.host, found.known) == ("imap.mail.me.com", "smtp.mail.me.com", True)
    assert found.usernames(None) == ("Sam.Lee@iCloud.com", "Sam.Lee")
    assert known_host("pat@example.org") is None


def test_unknown_host_uses_complete_rfc_srv_discovery_before_asking_for_servers() -> None:
    records = {
        "_imaps._tcp.example.test": [SimpleNamespace(priority=0, weight=0, target="imap.example.test.", port=993)],
        "_submission._tcp.example.test": [SimpleNamespace(priority=0, weight=0, target="smtp.example.test.", port=587)],
        "_caldavs._tcp.example.test": [SimpleNamespace(priority=0, weight=0, target="cal.example.test.", port=443)],
    }
    found = dns.discover("example.test", "sam@example.test", resolver=lambda name, kind: records[name])
    assert found is not None
    assert found.imap == Server("imap.example.test", 993)
    assert found.smtp == Server("smtp.example.test", 587)
    assert found.caldav == "https://cal.example.test:443/"


def test_unknown_host_ignores_partial_or_unusable_srv_answers() -> None:
    assert dns.discover("example.test", "sam@example.test", resolver=lambda *_: []) is None
    records = {
        "_imaps._tcp.example.test": [SimpleNamespace(priority=0, weight=0, target=".", port=993)],
        "_submission._tcp.example.test": [SimpleNamespace(priority=0, weight=0, target="smtp.example.test.", port=587)],
    }
    assert dns.discover("example.test", "sam@example.test", resolver=lambda name, kind: records[name]) is None


def test_zoho_and_gmx_say_to_turn_imap_on_first() -> None:
    for address in ("a@zoho.eu", "b@gmx.net"):
        assert "IMAP" in (known_host(address).endpoints(address).enable_imap_step or "")


def test_settings_round_trip_and_reject_incomplete_json() -> None:
    original = Endpoints(
        name="example.test", known=False, username="sam", imap=Server("imap.example.test", 993),
        smtp=Server("smtp.example.test", None), caldav="https://cal.example.test/", calendars=("https://cal.example.test/a/",),
        imap_username="sam", caldav_username="sam",
    )
    assert Endpoints.from_dict(original.as_dict()) == original
    assert Endpoints.from_dict({"name": "x"}) is None
    assert Endpoints.from_dict("nope") is None
    assert original.smtp_ports() == (465, 587) and original.imap_port() == 993
    assert original.password_destinations() == ["cal.example.test", "imap.example.test", "smtp.example.test"]


@pytest.mark.parametrize("value", ["", "a b", "no-at-sign", "a@b c", '"q"@example.com', None, 5])
def test_bad_addresses_are_refused_with_one_fixed_line(value) -> None:
    with pytest.raises(EndpointsRefused) as raised:
        parse_address(value)
    assert str(raised.value) == BAD_ADDRESS


@pytest.mark.parametrize("value", ["", "https://mail.example.com", "mail.example.com/path", "mail..example.com", "mail.example.com:abc",
                                   "mail.example.com:0", "mail.example.com:70000", "-bad.example.com", "a b"])
def test_bad_servers_are_refused_without_echoing_them(value) -> None:
    with pytest.raises(EndpointsRefused) as raised:
        parse_server(value, field_name="imap")
    assert value.strip() == "" or value not in str(raised.value)


def test_servers_parse_with_and_without_a_port() -> None:
    assert parse_server("Mail.Example.com", field_name="imap") == Server("mail.example.com", None)
    assert parse_server("mail.example.com:143", field_name="imap") == Server("mail.example.com", 143)
    assert Server("m", 143).tls_starts_with_starttls(imap=True) and not Server("m", 993).tls_starts_with_starttls(imap=True)
    assert Server("m", 587).tls_starts_with_starttls(imap=False) and not Server("m", 465).tls_starts_with_starttls(imap=False)


@pytest.mark.parametrize("value", ["http://cal.example.com/", "https://user:pw@cal.example.com/", "cal.example.com", "https:///x", None])
def test_caldav_must_be_a_plain_https_address(value) -> None:
    with pytest.raises(EndpointsRefused):
        parse_caldav(value)
    assert parse_caldav("https://cal.example.com/dav/") == "https://cal.example.com/dav/"


def test_search_translates_gmail_style_terms_and_quotes_every_value() -> None:
    assert query.criteria("from:sam newer_than:7d", today=TODAY) == ["FROM", '"sam"', "SINCE", "14-Oct-2026"]
    assert query.criteria('"quarterly report" -subject:lunch is:unread', today=TODAY) == [
        "TEXT", '"quarterly report"', "NOT", "SUBJECT", '"lunch"', "UNSEEN"]
    assert query.criteria("after:2026/10/01 before:2026-10-15", today=TODAY) == [
        "SINCE", "01-Oct-2026", "BEFORE", "15-Oct-2026"]
    assert query.criteria("", today=TODAY) == ["ALL"]


def test_a_model_written_query_cannot_add_an_imap_command() -> None:
    found = query.criteria('x" ALL "DELETE', today=TODAY)
    assert all(part in ("TEXT",) or part.startswith('"') for part in found)
    assert '\\"' in found[1]


@pytest.mark.parametrize("text", ["a OR b", "has:attachment", "label:work", "tricky\r\nA1 LOGOUT", "is:important", "newer_than:soon",
                                  " ".join(f"w{i}" for i in range(13))])
def test_unsupported_searches_are_refused_with_the_list_of_what_works(text) -> None:
    with pytest.raises(query.QueryRefused) as raised:
        query.criteria(text, today=TODAY)
    assert str(raised.value) == query.SUPPORTED


def test_non_ascii_search_text_gets_its_own_line() -> None:
    with pytest.raises(query.QueryRefused) as raised:
        query.criteria("café", today=TODAY)
    assert str(raised.value) == query.NOT_ASCII


def test_message_ids_are_account_tag_uidvalidity_uid_and_nothing_else() -> None:
    mine = read.mint_message_id("account-a", 7, 12)
    assert read.parse_message_id("account-a", mine) == (7, 12)
    tag = mine.split("-")[0]
    assert read.check_message_id(f" {tag}-007-0012 ", "account-a") == f"{tag}-7-12"
    for bad in ("7", "7-12", f"{tag}-7-12 ALL", f"{tag}-7-12;", "a-b-c", "", None, f"{tag}--1-2", f"{tag}-1234567890123-1"):
        with pytest.raises(read.MessageNotFound) as raised:
            read.parse_message_id("account-a", bad)
        assert str(raised.value) == read.NOT_FOUND


def test_another_accounts_message_id_is_not_found_even_with_the_same_uidvalidity_and_uid() -> None:
    theirs = read.mint_message_id("account-b", 7, 12)
    assert theirs != read.mint_message_id("account-a", 7, 12)
    with pytest.raises(read.MessageNotFound) as raised:
        read.parse_message_id("account-a", theirs)
    assert str(raised.value) == read.NOT_FOUND
    with pytest.raises(read.MessageNotFound):
        read.check_message_id(theirs, "account-a")
    assert read.check_message_id(theirs, "account-b") == theirs


def test_a_message_parses_to_headers_and_a_text_body_and_html_loses_its_tags() -> None:
    headers, body = read.parse(message("Hello  there", "plain body"), with_body=True)
    assert headers["subject"] == "Hello there" and headers["from"].endswith("<sam@example.com>") and body == "plain body"
    _, html_body = read.parse(message("h", "<p>Hi <b>there</b></p><script>alert(1)</script>", html=True), with_body=True)
    assert html_body == "Hi  there" or html_body.split() == ["Hi", "there"]
    assert read.parse(message("h", "body"), with_body=False)[1] == ""


def test_events_expand_repeats_inside_the_window_and_mark_all_day_and_free_time() -> None:
    window = (datetime(2026, 10, 22, tzinfo=timezone.utc), datetime(2026, 10, 28, tzinfo=timezone.utc))
    found = events.summaries([SAMPLE_EVENTS, "not a calendar"], window)
    assert [item["title"] for item in found] == ["Standup", "Holiday", "Weekly sync"]
    standup, holiday, weekly = found
    assert standup["attendees"] == ["sam@example.com"] and standup["free/busy"] == "busy"
    assert holiday["start"] == "2026-10-23" and holiday["free/busy"] == "free"
    assert weekly["id"].startswith("weekly-1@2026-10-26T18:00:00")


def _reply(before: str = "", events_text: str = SAMPLE_EVENTS) -> str:
    return (f'<?xml version="1.0"?>{before}<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response>'
            f"<d:href> /work/caf\u00e9.ics </d:href><d:propstat><d:prop><c:calendar-data>{events_text}</c:calendar-data></d:prop>"
            "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>")


@pytest.mark.parametrize("content", [
    _reply("<!DOCTYPE d>").encode(),
    _reply('<!DOCTYPE d SYSTEM "https://cal.example.test/d.dtd">').encode(),
    _reply("<!-- calendar --><!DOCTYPE d>").encode(),
    _reply("<!DOCTYPE d>").encode("utf-16"),
], ids=["bare", "system-id", "after-a-comment", "utf-16"])
def test_a_calendar_reply_that_declares_a_document_type_is_refused(content) -> None:
    with pytest.raises(caldav.CalendarUnavailable):
        caldav._responses(content)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_an_ordinary_calendar_reply_reads_whole(encoding) -> None:
    text = "caf\u00e9 <!DOCTYPE d> " * caldav.PARSE_SLICE_BYTES
    escaped = text.replace("<", "&lt;")
    [(href, props)] = caldav._responses(_reply(events_text=escaped).encode(encoding))
    assert href == "/work/caf\u00e9.ics" and list(props) == [caldav.C + "calendar-data"]
    assert props[caldav.C + "calendar-data"].text == text


@pytest.mark.parametrize("content", [b"", b"not xml", _reply().encode()[:-5]], ids=["empty", "not-xml", "cut-short"])
def test_a_calendar_reply_that_is_not_whole_xml_is_refused(content) -> None:
    with pytest.raises(caldav.CalendarUnavailable):
        caldav._responses(content)


def test_an_ordinary_calendar_reply_reads_on_a_python_whose_parser_has_no_flush(monkeypatch) -> None:
    monkeypatch.setattr(caldav.ET, "XMLParser", type("Older", (caldav.ET.XMLParser,), {"flush": None}))
    [(href, _props)] = caldav._responses(_reply().encode())
    assert href == "/work/caf\u00e9.ics"


@pytest.mark.parametrize("comment_slices", [0, 10], ids=["first", "after-a-long-comment"])
def test_a_calendar_reply_is_refused_at_its_document_type(monkeypatch, comment_slices) -> None:
    fed: list[int] = []

    class Counting(caldav.ET.XMLParser):
        def feed(self, data) -> None:
            fed.append(len(data))
            super().feed(data)

    monkeypatch.setattr(caldav.ET, "XMLParser", Counting)
    declared = " ".join(f"a{number} CDATA #IMPLIED" for number in range(50_000))
    comment = f"<!--{'c' * comment_slices * caldav.PARSE_SLICE_BYTES}-->"
    content = _reply(f"{comment}<!DOCTYPE d [<!ATTLIST d {declared}>]>").encode()
    assert len(content) > (comment_slices + 10) * caldav.PARSE_SLICE_BYTES
    with pytest.raises(caldav.CalendarUnavailable):
        caldav._responses(content)
    assert fed == [caldav.PARSE_SLICE_BYTES] * (comment_slices + 1)


def test_a_key_label_is_the_address_for_a_typed_in_host_and_never_drops_the_address() -> None:
    typed = Endpoints(name="work.test", known=False, username="you@work.test", imap=Server("imap.work.test", 993), smtp=Server("smtp.work.test", 465))
    assert account.key_label(typed, "you@work.test") == "you@work.test"
    known = known_host("you@icloud.com")
    assert known is not None and account.key_label(known.endpoints("you@icloud.com"), "you@icloud.com") == "iCloud key: you@icloud.com"
    long_host = "very-long-mail-host-name-for-testing-and-then-some-more-words-still.example.test"
    address = f"you@{long_host}"
    label = account.key_label(Endpoints(name=long_host, known=False, username=address, imap=Server("i", 993), smtp=Server("s", 465)), address)
    assert len(label) <= account.KEY_LABEL_MAX and label.startswith("you@very-long-mail-host") and label.endswith("…")
