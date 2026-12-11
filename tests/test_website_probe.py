"""Website probe tests: an email domain that serves a page means a website."""

from __future__ import annotations

import httpx

from discovery.website_probe import email_domain, probe_email_website


def _page(body: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, content=body.encode("utf-8"))


def _real_site() -> httpx.Response:
    body = "<html><head><title>Praxis Dr. Brömmer</title></head><body>" + "x" * 800
    return _page(body)


def test_email_domain_reads_the_part_after_the_at():
    assert email_domain("Info@Praxis-Broemmer.de") == "praxis-broemmer.de"
    assert email_domain("no-at-sign") is None
    assert email_domain(None) is None


def test_free_mail_provider_is_never_probed():
    calls: list[str] = []

    def get(url: str) -> httpx.Response:
        calls.append(url)
        return _real_site()

    assert probe_email_website("janine@web.de", get=get) is None
    assert probe_email_website("shop@gmail.com", get=get) is None
    assert calls == []


def test_a_live_page_on_the_email_domain_is_a_website():
    seen: list[str] = []

    def get(url: str) -> httpx.Response:
        seen.append(url)
        return _real_site()

    assert probe_email_website("info@praxis-broemmer.de", get=get) == (
        "https://praxis-broemmer.de"
    )
    assert seen == ["https://praxis-broemmer.de"]


def test_a_placeholder_page_is_not_a_website():
    def get(url: str) -> httpx.Response:
        body = "<html><head><title>OK</title></head><body>" + "x" * 800
        body += "Hosted By One.com | Webhosting made simple</body></html>"
        return _page(body)

    assert probe_email_website("info@sourtoe.de", get=get) is None


def test_https_failure_falls_back_to_http():
    def get(url: str) -> httpx.Response:
        if url.startswith("https://"):
            raise httpx.ConnectError("no TLS here")
        return _real_site()

    assert probe_email_website("info@ferienwohnung-pfaff.de", get=get) == (
        "http://ferienwohnung-pfaff.de"
    )


def test_a_dead_domain_is_not_a_website():
    def get(url: str) -> httpx.Response:
        raise httpx.ConnectError("no such host")

    assert probe_email_website("info@example-nowhere.de", get=get) is None


def test_an_error_page_is_not_a_website():
    def get(url: str) -> httpx.Response:
        return httpx.Response(404, content=b"not found" * 200)

    assert probe_email_website("info@example-nowhere.de", get=get) is None
