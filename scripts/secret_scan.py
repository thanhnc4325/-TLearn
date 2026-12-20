#!/usr/bin/env python3
"""Non-disclosing secret scan. NEVER prints a secret value (or its length): only file paths, line numbers, commit ids and ref names.

Modes
  --known FILE:REGEX   extract the secret(s) (regex group 1) from FILE *in memory*, then look for those exact values in
                       (a) the working tree, (b) every commit reachable from any ref or reflog, (c) every object in the object database
                       (including unreachable ones). Use this to find out where a KNOWN credential has spread.
  --generic            report credential-bearing URLs (scheme://user:password@host) and literal *PASSWORD*= assignments whose value is not an
                       obvious placeholder. Output is file:line and the kind of finding only.
Exit status: 0 = nothing found, 1 = findings, 2 = usage/error.
The temporary pattern file lives in the system temp directory with mode 600 and is deleted at the end.
"""
import argparse, os, re, subprocess, sys, tempfile
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".next", ".venv", "venv", ".pytest_cache"}
SKIP_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".zip", ".gz", ".tar", ".7z", ".bin", ".pt", ".pth", ".safetensors", ".gguf", ".onnx", ".wav", ".mp3", ".flac", ".mp4", ".pyc", ".dump", ".so", ".dll", ".exe", ".woff", ".woff2", ".ttf", ".pptx", ".docx", ".xlsx", ".npy", ".parquet"}
MAX_BYTES = 8 * 1024 * 1024
PLACEHOLDER = re.compile(r"^(?:\$|<|\{|__|%|\*{3}|x+$|none$|null$|changeme|change-me|example|placeholder|your[-_ ]|password$|secret$|pw$|test$)", re.I)
URL_CRED = re.compile(r"\b([a-z][a-z0-9+.\-]*)://([^:/\s@'\"`]+):([^@\s'\"`]+)@")
ASSIGN = re.compile(r"""\b([A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY)[A-Z0-9_]*)\s*[:=]\s*['"]?([^\s'"#]+)""")


def git(*args, check=True, text=False):
    return subprocess.run(["git", *args], capture_output=True, text=text, check=check)


def known_values(specs):
    vals = []
    for s in specs:
        k = 2 if len(s) > 2 and s[1] == ":" and s[2] in "/\\" else 0     # a Windows drive prefix ("C:/...") is part of the file name
        i = s.index(":", k)
        f, rx = s[:i], s[i + 1:]
        data = Path(f).read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(rx, data):
            v = m.group(1)
            if v:
                vals.append(v)
    return sorted(set(vals))


def iter_files(root):
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            p = Path(dp) / fn
            if p.suffix.lower() in SKIP_EXT:
                continue
            try:
                if p.stat().st_size > MAX_BYTES:
                    continue
            except OSError:
                continue
            yield p


def scan_tree(root, vals):
    hits = {}
    bvals = [v.encode() for v in vals]
    scanned = 0
    for p in iter_files(root):
        try:
            b = p.read_bytes()
        except OSError:
            continue
        scanned += 1
        n = sum(b.count(v) for v in bvals)
        if n:
            hits[str(p).replace("\\", "/")] = n
    return hits, scanned


def scan_history(vals, patfile):
    commits = git("rev-list", "--all", "--reflog", text=True).stdout.split()
    found = []
    if commits:
        for i in range(0, len(commits), 50):
            r = git("grep", "-l", "-F", "-f", patfile, *commits[i:i + 50], "--", check=False, text=True)
            found += [l for l in r.stdout.splitlines() if l.strip()]
    refs = {}
    for l in found:
        c = l.split(":", 1)[0]
        if c not in refs:
            r = git("for-each-ref", "--contains", c, "--format=%(refname)", check=False, text=True)
            refs[c] = r.stdout.split() or ["(reflog/unreferenced only)"]
    return commits, found, refs


def scan_objects(vals):
    """every object in the database, reachable or not (blobs only)."""
    bvals = [v.encode() for v in vals]
    p = subprocess.Popen(["git", "cat-file", "--batch-all-objects", "--batch"], stdout=subprocess.PIPE)
    n_obj = 0
    hits = []
    out = p.stdout
    while True:
        header = out.readline()
        if not header:
            break
        sha, typ, size = header.split()
        size = int(size)
        data = out.read(size)
        out.read(1)
        n_obj += 1
        if typ == b"blob" and any(v in data for v in bvals):
            hits.append(sha.decode())
    p.wait()
    return n_obj, hits


def generic(root):
    findings = []
    for p in iter_files(root):
        if p.suffix.lower() in {".log", ".sql", ".txt"} and "evidence" in p.parts:
            continue  # evidence logs/dumps are scanned only by --known
        try:
            lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        rel = str(p).replace("\\", "/")
        for i, line in enumerate(lines, 1):
            m = URL_CRED.search(line)
            if m and not PLACEHOLDER.match(m.group(3)):
                findings.append((rel, i, "credential-bearing URL"))
                continue
            m = ASSIGN.search(line)
            if m and len(m.group(2)) >= 8 and not PLACEHOLDER.match(m.group(2)):
                findings.append((rel, i, "literal secret-like assignment"))
    return findings


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--known", action="append", default=[], help="FILE:REGEX (group 1 = the secret)")
    ap.add_argument("--generic", action="store_true")
    ap.add_argument("--root", default=".")
    ap.add_argument("--no-history", action="store_true")
    a = ap.parse_args()
    if not a.known and not a.generic:
        ap.error("give --known and/or --generic")
    rc = 0
    if a.known:
        vals = known_values(a.known)
        print(f"known secrets extracted in memory: {len(vals)} (values not shown)")
        if not vals:
            print("nothing extracted; check the FILE:REGEX"); return 2
        hits, scanned = scan_tree(a.root, vals)
        print(f"[working tree] files scanned: {scanned}; files containing a known secret: {len(hits)}")
        for f, n in sorted(hits.items()):
            print(f"  {f}  occurrences={n}")
        rc |= bool(hits)
        if not a.no_history:
            fd, patfile = tempfile.mkstemp(prefix="secscan_"); os.close(fd)
            try:
                os.chmod(patfile, 0o600)
                Path(patfile).write_text("\n".join(vals) + "\n", encoding="utf-8")
                commits, found, refs = scan_history(vals, patfile)
                print(f"[git history] commits reachable from refs/reflog: {len(commits)}; matches (commit:path): {len(found)}")
                for l in found:
                    c = l.split(":", 1)[0]
                    print(f"  {l}   refs={','.join(refs[c])}")
                rc |= bool(found)
                n_obj, ohits = scan_objects(vals)
                print(f"[object database] objects scanned: {n_obj}; blobs containing a known secret: {len(ohits)}")
                for s in ohits:
                    print(f"  blob {s}")
                rc |= bool(ohits)
            finally:
                try:
                    Path(patfile).write_text("")
                    os.unlink(patfile)
                except OSError:
                    pass
    if a.generic:
        fs = generic(a.root)
        print(f"[generic] findings: {len(fs)} (file:line and kind only)")
        by = {}
        for f, i, k in fs:
            by.setdefault(f, []).append((i, k))
        for f in sorted(by):
            print(f"  {f}: " + ", ".join(f"L{i}" for i, _ in by[f][:8]) + (f" (+{len(by[f]) - 8} more)" if len(by[f]) > 8 else "") + f"  [{by[f][0][1]}]")
        rc |= bool(fs)
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
