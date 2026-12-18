"""Safe HTML text, link and notes fragment helpers for the template context."""

from __future__ import annotations

import html as html_lib
import re
from collections.abc import Sequence
from urllib.parse import urlsplit

from markupsafe import Markup

from travel_agent.core.links import (
    amap_web_url,
    is_allowed_amap_deeplink_endpoint,
    is_amap_deeplink,
)
from travel_agent.rendering.common import clean
from travel_agent.rendering.labels import provider_label

_BLOCKED_URL_PREFIXES = ("javascript:", "data:", "vbscript:")


def escape_html(value: object) -> str:
    """Escape display text with the same quote policy as the legacy renderer."""

    return html_lib.escape(clean(value), quote=True)


def escape_uncleaned(value: str) -> str:
    """Escape an already-trimmed URL with quote=True for HTML attributes."""

    return html_lib.escape(value, quote=True)


def is_safe_url(raw: str) -> bool:
    """Return whether a URL scheme is http(s), relative or an allowed Amap link."""

    normalized = re.sub(r"[\x00-\x20]+", "", raw).casefold()
    if normalized.startswith(_BLOCKED_URL_PREFIXES):
        return False
    try:
        parsed = urlsplit(normalized)
    except ValueError:
        return False
    scheme = parsed.scheme
    if scheme == "amapuri":
        return normalized.startswith("amapuri://") and is_allowed_amap_deeplink_endpoint(
            parsed.hostname,
            parsed.path,
        )
    if scheme in {"http", "https"}:
        return normalized.startswith(f"{scheme}://") and bool(parsed.netloc)
    if scheme:
        return False
    return True


def safe_link(
    label: str,
    url: str | None,
    *,
    css_class: str = "",
    amap_name: str | None = None,
) -> Markup:
    """Render a safe external link or an escaped blocked/empty placeholder.

    Supported ``amapuri://`` deep links are converted into HTTPS
    ``uri.amap.com`` links so they remain usable in ordinary browsers and when
    the delivery package is opened from disk. App-only links without a web
    equivalent remain blocked placeholders.
    """

    if url is None or not url.strip():
        return Markup('<span class="muted">无</span>')
    raw = url.strip()
    if is_amap_deeplink(raw):
        converted = amap_web_url(raw, name=amap_name)
        if converted is None:
            return Markup(
                f'<span class="blocked-link">{escape_uncleaned(raw)}</span>'
            )
        raw = converted
    if not is_safe_url(raw):
        return Markup(
            f'<span class="blocked-link">{escape_uncleaned(raw)}</span>'
        )
    href = escape_uncleaned(raw)
    class_attr = (
        f' class="{escape_uncleaned(css_class)}"' if css_class else ""
    )
    label_html = escape_html(label)
    return Markup(
        f'<a href="{href}"{class_attr} rel="noopener noreferrer" '
        f'target="_blank">{label_html}</a>'
    )


def source_link(
    provider: str | None,
    url: str | None,
    *,
    css_class: str = "btn btn-sm btn-ghost",
) -> Markup:
    """Render a provider-labelled source link or its empty placeholder."""

    if url is None or not url.strip():
        return Markup('<span class="muted">无</span>')
    return safe_link(
        f"查看来源（{provider_label(provider)}）",
        url,
        css_class=css_class,
    )


def notes_html(notes: Sequence[str]) -> Markup:
    """Render escaped item notes as a list or a muted empty placeholder."""

    if not notes:
        return Markup('<span class="muted">无</span>')
    items_html = "".join(
        f"<li>{escape_html(note)}</li>" for note in notes
    )
    return Markup(f'<ul class="note-list">{items_html}</ul>')
