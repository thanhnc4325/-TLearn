"""Citation markers in AI Tutor answers.

The model writes `[trang N]` markers; the frontend turns every one of them into a button
that jumps to slide N. A marker is therefore only allowed to survive in the text the user
sees if N is a page that was REALLY retrieved (or, for the full-lesson summary, really had
content) for THIS answer. Everything else -- an invented page, a page of no use to this
answer, a page number beyond the deck, a malformed marker -- is removed from the text, not
just from `cited_pages`.

Accepted, normalised forms:   [trang 8]   [page 8]   [Trang 8]   [trang 8, 9]   [trang 8 và 9]
Removed outright:             [trang 17] (not retrieved)   [trang 99] (outside the deck)
                              [trang abc]   [trang]   [trang 8 - 9]   an unclosed "[trang 8"
Adjacent duplicates collapse: [trang 8][trang 8]  ->  [trang 8]
"""

import re

# Any short bracketed group; whether it is "ours" is decided from its content.
_BRACKET_GROUP = re.compile(r"\[[^\[\]\n]{0,60}\]")
# "[trang8]" (no space) is still a marker: the frontend pattern allows it, so it is checked too.
_MARKER_LIKE = re.compile(r"^\s*(?:trang|page)(?![A-Za-z])", re.IGNORECASE)
_NUMBER_LIST = re.compile(
    r"^\s*(?:trang|page)\s*(\d{1,4}(?:\s*(?:,|;|&|và|and)\s*\d{1,4})*)\s*$", re.IGNORECASE
)
# A marker opened but never closed ("... [trang 8 ..."): only the marker token goes.
_UNCLOSED = re.compile(r"\[\s*(?:trang|page)(?![A-Za-z])(?!\s*\d{1,4}\s*\])\s*\d{0,4}", re.IGNORECASE)
_ADJACENT_DUPLICATE = re.compile(r"(\[trang (\d+)\])(?:\s*\[trang \2\])+")


def sanitize_citations(text: str, valid_pages: set[int] | frozenset[int]) -> tuple[str, list[int]]:
    """Returns (clean_text, pages_cited_in_order_without_duplicates).

    Markers whose pages are all valid are kept and normalised to `[trang N]`; markers with
    a mix of valid and invalid pages keep only the valid ones; markers with no valid page,
    and malformed markers, are deleted. With `valid_pages` empty every marker is deleted.
    Text without any marker-like bracket is returned unchanged.
    """
    cited: list[int] = []
    changed = False

    def replace(match: re.Match[str]) -> str:
        nonlocal changed
        group = match.group(0)
        inner = group[1:-1]
        if not _MARKER_LIKE.match(inner):
            return group  # some other bracketed text: not ours, never touched
        listed = _NUMBER_LIST.match(inner)
        if listed is None:
            changed = True
            return ""  # malformed marker
        pages: list[int] = []
        for number in re.findall(r"\d+", listed.group(1)):
            page = int(number)
            if page in valid_pages and page not in pages:
                pages.append(page)
        if not pages:
            changed = True
            return ""
        cited.extend(p for p in pages if p not in cited)
        canonical = " ".join(f"[trang {p}]" for p in pages)
        if canonical != group:
            changed = True
        return canonical

    out = _BRACKET_GROUP.sub(replace, text)
    unclosed_removed = _UNCLOSED.sub("", out)
    if unclosed_removed != out:
        changed = True
        out = unclosed_removed
    collapsed = _ADJACENT_DUPLICATE.sub(r"\1", out)
    if collapsed != out:
        changed = True
        out = collapsed
    if changed:
        # Tidy only what a removal can leave behind; never touch untouched text.
        out = re.sub(r"(?<=\S)[ \t]+([.,;:!?)])", r"\1", out)
        out = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", out)
        out = re.sub(r"[ \t]+$", "", out, flags=re.MULTILINE)
    return out.strip(), cited
