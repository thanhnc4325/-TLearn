"""Master 4: no live migration destroys data in upgrade(). Static (reads files, opens no database). A TRUNCATE that appears only as `BEFORE TRUNCATE` (the no-truncate guard trigger) is
allowed; dropping an index/constraint/trigger/function is allowed (not data); comments are not statements. Gold proposal files are outside the live chain and are not checked here."""
import ast
import io
import re
import tokenize
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
DESTRUCTIVE = re.compile(r"drop_table|DROP\s+TABLE|DROP\s+SCHEMA|DROP\s+DATABASE|drop_column|DROP\s+COLUMN|DELETE\s+FROM|TRUNCATE", re.I)
GUARD_CONTEXT = re.compile(r"BEFORE\s+TRUNCATE|no_truncate|ai_no_truncate_guard|TRUNCATE\s+ON", re.I)


def _without_comments(src: str) -> str:
    toks = [t for t in tokenize.generate_tokens(io.StringIO(src).readline) if t.type != tokenize.COMMENT]
    return tokenize.untokenize(toks)


def _upgrade_sources():
    for f in sorted(VERSIONS.glob("*.py")):
        src = _without_comments(f.read_text(encoding="utf-8", errors="ignore"))
        tree = ast.parse(src)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "upgrade":
                yield f.name, ast.get_source_segment(src, node) or ""


def test_no_upgrade_function_drops_tables_columns_or_deletes_rows():
    offenders = []
    for name, body in _upgrade_sources():
        for m in DESTRUCTIVE.finditer(body):
            if GUARD_CONTEXT.search(body[max(0, m.start() - 40):m.end() + 60]):
                continue
            offenders.append((name, m.group(0)))
    assert offenders == [], offenders


def test_the_chain_has_no_duplicate_ids_and_every_file_is_a_revision():
    ids = []
    for f in sorted(VERSIONS.glob("*.py")):
        m = re.search(r"""^revision(?::\s*str)?\s*=\s*["']([0-9a-z]+)["']""", f.read_text(encoding="utf-8", errors="ignore"), re.M)
        assert m, f.name
        ids.append(m.group(1))
    # 41 since Round 17 (f4c9a1b3d5e7: slide annotations, AI daily limit, password reset tokens, auth audit -- additive)
    # 42 since 2026-12-07 (g5d0b2c4e6f8: admin account deletion -- additive)
    # 43 since 2026-12-07 (h6e1c3d5f7a9: 4 kept accounts + Primary Admin + refusal audit -- additive)
    # 44 since 2026-12-08 (i7f2d4e6a8b0: identity principals + non-login archival -- no historical row is deleted)
    # 45 since 2026-12-09 (j8g3e5f7b9c1: teacher labelling consent -- CHECK constraints widened, additive; not applied to DEV)
    # 46 since 2026-12-13 (k9h4f6a8c0d2: final security remediation -- additive; downgrade refuses while audit evidence exists; not applied to DEV)
    # 47 since 2026-12-14 (m3d6f8h0j2l4: consent & labeling workflow -- additive; downgrade refuses once the new source was used; not applied to DEV)
    # 48 since 2026-12-15 (n4e7g9i1k3m5: controlled demo workflow -- five new tables; downgrade refuses while demo history exists)
    # 49 since 2026-12-16 (o5f8h0j2l4n6: those tables become the review stage of Speaking -- renamed in place, no row or column dropped)
    assert len(ids) == len(set(ids)) == len(list(VERSIONS.glob("*.py"))) == 49
