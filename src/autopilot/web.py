"""Read public web pages: main text and outbound links, from HTML or PDF."""

from __future__ import annotations

import io
import ipaddress
import logging
import re
import socket
from dataclasses import dataclass, field
from functools import lru_cache
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests

from autopilot.errors import PageError

log = logging.getLogger(__name__)

AGENT = "rss-reader"
HEADERS = {"User-Agent": f"Mozilla/5.0 (compatible; {AGENT}/1.0)"}
MAX_BYTES = 8_000_000
MAX_REDIRECTS = 5
MAX_PDF_PAGES = 12
TIMEOUT = 25


@dataclass
class Page:
    url: str
    text: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)  # (anchor text, url)


def domain(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def on_domain(url: str, domains: list[str] | set[str] | frozenset[str]) -> bool:
    host = domain(url)
    return any(host == d or host.endswith(f".{d}") for d in domains)


def check_public(url: str) -> None:
    """Links come from strangers' pages, so never follow one into a private network."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PageError("Not a web link")
    try:
        found = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    except (OSError, ValueError) as exc:
        raise PageError(f"Could not find {parts.hostname}") from exc
    if not all(ipaddress.ip_address(item[4][0]).is_global for item in found):
        raise PageError(f"{parts.hostname} is not a public site")


def _get(url: str) -> tuple[str, str, bytes]:
    """Final URL, content type and body. Checks every redirect, and limits the size."""
    for _ in range(MAX_REDIRECTS + 1):
        check_public(url)
        try:
            with requests.request(
                "GET", url, headers=HEADERS, timeout=TIMEOUT, stream=True, allow_redirects=False
            ) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                if not response.ok:
                    raise PageError(f"{domain(url)} answered HTTP {response.status_code}")
                body = b""
                for chunk in response.iter_content(1 << 16):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise PageError(f"The page at {domain(url)} is too large")
                return url, response.headers.get("Content-Type", "").lower(), body
        except requests.RequestException as exc:
            raise PageError(f"Could not read {domain(url)}: {type(exc).__name__}") from exc
    raise PageError(f"{domain(url)} redirects too many times")


@lru_cache(maxsize=256)
def _robots(origin: str) -> RobotFileParser:
    rules = RobotFileParser()
    try:
        rules.parse(_get(f"{origin}/robots.txt")[2].decode("utf-8", "ignore").splitlines())
    except PageError:
        rules.parse([])  # no readable robots.txt means no restrictions
    return rules


def allowed_by_robots(url: str) -> bool:
    parts = urlsplit(url)
    return _robots(f"{parts.scheme}://{parts.netloc}").can_fetch(AGENT, url)


def _pdf_text(body: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        pages = PdfReader(io.BytesIO(body)).pages[:MAX_PDF_PAGES]
        return "\n".join(page.extract_text() or "" for page in pages)
    except (PyPdfError, ValueError, KeyError, TypeError) as exc:
        raise PageError("The PDF could not be read") from exc


def parse_html(html: str, url: str) -> Page:
    import trafilatura

    text = trafilatura.extract(html, url=url) or ""
    marked = trafilatura.extract(html, url=url, include_links=True, output_format="markdown") or ""
    links = {}
    for label, target in re.findall(r"\[([^\]]+)\]\(([^)\s]+)\)", marked):
        target = urljoin(url, target)
        if target.startswith("http"):
            links.setdefault(target, " ".join(label.split()))
    return Page(url, text, [(label, target) for target, label in links.items()])


def read_page(url: str, *, respect_robots: bool = True) -> Page:
    if respect_robots and not allowed_by_robots(url):
        raise PageError(f"{domain(url)} does not allow automated reading")
    final, kind, body = _get(url)
    if "pdf" in kind or body.startswith(b"%PDF"):
        return Page(final, _pdf_text(body))
    if "html" in kind or "text/plain" in kind:
        return parse_html(body.decode("utf-8", "replace"), final)
    raise PageError(f"{domain(final)} returned something other than a page")
