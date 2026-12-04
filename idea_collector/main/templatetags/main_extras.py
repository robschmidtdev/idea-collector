import re

from django import template
from django.utils.safestring import mark_safe

register = template.Library()

_ANCHOR_RE = re.compile(r"<a\b[^>]*>", re.IGNORECASE)
_HAS_HREF = re.compile(r"\bhref\s*=", re.IGNORECASE)
_HAS_TARGET = re.compile(r"\btarget\s*=", re.IGNORECASE)
_HAS_REL = re.compile(r"\brel\s*=", re.IGNORECASE)


def _add_target(match):
    tag = match.group(0)
    if not _HAS_HREF.search(tag) or _HAS_TARGET.search(tag):
        return tag
    extra = ""
    if not _HAS_REL.search(tag):
        extra += ' rel="noopener noreferrer"'
    extra += ' target="_blank"'
    if tag.endswith("/>"):
        return tag[:-2].rstrip() + extra + "/>"
    return tag[:-1] + extra + ">"


@register.filter(name="open_links_in_new_tab")
def open_links_in_new_tab(value):
    """Add target="_blank" to links so pywebview opens them in the default browser."""
    if not value:
        return value
    return mark_safe(_ANCHOR_RE.sub(_add_target, str(value)))
