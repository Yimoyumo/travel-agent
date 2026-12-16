"""Jinja2 environment and public renderer for the self-contained guide HTML."""

from __future__ import annotations

import html as html_lib
from collections.abc import Sequence
from functools import lru_cache
from importlib import resources

from jinja2 import Environment, PackageLoader, select_autoescape
from markupsafe import Markup

from travel_agent.domain.models import Evidence, Itinerary
from travel_agent.rendering.html.context import build_itinerary_context

_TEMPLATE_NAME = "itinerary.html.j2"
_STATIC_CSS = "itinerary.css"
_STATIC_JS = "itinerary.js"


def _escape_output(value: object) -> Markup:
    """Escape template values with ``html.escape`` quote entities for stability."""

    if isinstance(value, Markup):
        return value
    return Markup(html_lib.escape(str(value), quote=True))


@lru_cache(maxsize=1)
def get_environment() -> Environment:
    """Return the cached Jinja2 environment with package and autoescape setup."""

    # The package template ends in ``.j2``, so include that suffix for autoescape.
    return Environment(
        loader=PackageLoader("travel_agent.rendering", "templates"),
        autoescape=select_autoescape(["html", "htm", "xml", "j2"]),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        finalize=_escape_output,
    )


@lru_cache(maxsize=2)
def load_static_asset(filename: str) -> str:
    """Read and strip a bundled static asset from package resources."""

    resource = (
        resources.files("travel_agent.rendering")
        .joinpath("static")
        .joinpath(filename)
    )
    return resource.read_text(encoding="utf-8").strip()


def render_itinerary_html(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render a self-contained, interactive HTML guide using only model facts."""

    context = build_itinerary_context(itinerary, evidence)
    context["css"] = Markup(load_static_asset(_STATIC_CSS))
    context["js"] = Markup(load_static_asset(_STATIC_JS))
    template = get_environment().get_template(_TEMPLATE_NAME)
    rendered = template.render(context)
    if not rendered.endswith("\n"):
        rendered += "\n"
    return rendered
