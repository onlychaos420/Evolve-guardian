"""evolve_guard: static checks that stop an LLM self-improvement loop from merging changes that only LOOK like
improvements. Extracted from C.H.A.O.S. (a self-improving personal AI); every check exists because a free model
really did that trick and got merged. See README.md for the catalogue.

All checks are pure static analysis on a git working tree (no model calls, nothing executed). Each returns "" (or [])
when the change is fine, else a short human-readable reason. They are meant as REVIEW reasons: a hit means "a person
should look before this auto-merges", never "delete this".
"""
from __future__ import annotations

import ast
import os
import posixpath
import re
import subprocess
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

# Files whose new public helpers are exempt from the dead-code check (e.g. Python twins called through a dispatcher).
FAST_TWINS = ""
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run_cmd(cmd: Sequence[Any], cwd: Optional[Path] = None, timeout: float = 60,
            env: Optional[Dict[str, str]] = None) -> Tuple[int, str, str]:
    """(returncode, stdout, stderr); 124 = timed out, 127 = could not start. Only ever used for `git ls-files`."""
    try:
        p = subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           env=dict(os.environ, **(env or {})), stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    except OSError as e:
        return 127, "", str(e)


def norm(path: str) -> str:
    """Forward slashes, no leading './' or '/', '.' and '..' segments resolved, and Windows' ignored trailing
    dots/spaces dropped from every segment (so 'core/../core/Config.py. ' compares as 'core/config.py')."""
    p = str(path or "").strip().replace("\\", "/")
    if not p:
        return ""
    p = "/".join(seg if seg in (".", "..") else seg.rstrip(". ") for seg in p.split("/"))
    p = posixpath.normpath(p).lstrip("/")
    return "" if p == "." else p


@dataclass
class Edit:
    op: str        # "patch" | "write"
    path: str
    search: str = ""
    replace: str = ""
    content: str = ""


def _replace_function(text: str, src: str) -> Tuple[Optional[str], str]:
    """Swaps the one def in `text` named like the def in `src` (decorators included, re-indented)."""
    try:
        new_tree = ast.parse(textwrap.dedent(src))
    except SyntaxError as ex:
        return None, f"function block has a syntax error (line {ex.lineno})"
    defs = [n for n in new_tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if len(defs) != 1:
        return None, "a function block must hold exactly one def"
    name = defs[0].name
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None, "the current file does not parse"
    hits = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    if len(hits) != 1:
        return None, f"def {name} found {len(hits)} times (must be exactly once)"
    n = hits[0]
    start = min([n.lineno] + [d.lineno for d in n.decorator_list]) - 1
    lines = text.split("\n")
    body = textwrap.indent(textwrap.dedent(src).rstrip("\n"), " " * n.col_offset).split("\n")
    return "\n".join(lines[:start] + body + lines[n.end_lineno:]), ""


def _closest_hint(file_lines: List[str], search_lines: List[str]) -> str:
    """For a SEARCH that matched nothing: where the file has its closest line to the SEARCH's first real line, so
    the repair round can copy the exact text (9 of 33 pre-test refusals were SEARCH misses; Grok, 2026-11-28)."""
    import difflib
    first = next((ln.strip() for ln in search_lines if ln.strip()), "")
    if not first:
        return ""
    best, at = 0.0, -1
    for i, ln in enumerate(file_lines):
        s = ln.strip()
        if s and abs(len(s) - len(first)) <= max(20, len(first)):
            r = difflib.SequenceMatcher(None, first, s).ratio()
            if r > best:
                best, at = r, i
    if best < 0.6 or at < 0:
        return "; no similar line in the file (re-read it before copying SEARCH lines)"
    return f"; closest line is {at + 1}: {file_lines[at].strip()[:120]!r} (copy SEARCH lines exactly from the file)"


def apply_text(text: str, e: Edit) -> Tuple[Optional[str], str]:
    """One patch/function edit on LF text: (new text, "") or (None, problem)."""
    if e.op == "function":
        return _replace_function(text, e.content)
    s, r = e.search.replace("\r\n", "\n"), e.replace.replace("\r\n", "\n")
    n = text.count(s)
    if n != 1:
        stripped = [ln.rstrip() for ln in s.split("\n")]
        tl = [ln.rstrip() for ln in text.split("\n")]
        k = len(stripped)
        at = [i for i in range(len(tl) - k + 1) if tl[i:i + k] == stripped] if k else []
        if len(at) != 1:
            return None, f"SEARCH text found {n} times (must be exactly once)" + (
                _closest_hint(tl, stripped) if n == 0 and not at else "")
        lines = text.split("\n")  # trailing-whitespace-tolerant match
        return "\n".join(lines[:at[0]] + r.split("\n") + lines[at[0] + k:]), ""
    return text.replace(s, r, 1), ""


PLACEHOLDER_RE = re.compile(r"in a real implementation|#\s*placeholder\b|\bplaceholder (?:for|until|only|logic|implementation)\b|for now we (?:just|simply)|we simulate the "
                            r"logic|todo:?\s*implement|not implemented yet|stub (?:only|for now)", re.I)


def _added_lines(old: str, new: str) -> List[int]:
    """1-based line numbers in `new` that aren't in `old` (each old line can cover one equal new line)."""
    left: Dict[str, int] = {}
    for ln in old.splitlines():
        left[ln.strip()] = left.get(ln.strip(), 0) + 1
    out = []
    for n, ln in enumerate(new.splitlines(), 1):
        k = ln.strip()
        if left.get(k, 0) > 0:
            left[k] -= 1
        else:
            out.append(n)
    return out


def placeholder_problems(files: Dict[str, str], edits: Sequence[Edit]) -> List[str]:
    """Stub code on main (2026-11-27: an HTTPPool.acquire that said "in a real implementation ... we simulate the
    logic" and returned a fake dict). Refuses placeholder wording and NotImplementedError outside abstract methods /
    Protocol or ABC classes, on ADDED lines of non-test .py files only."""
    out: List[str] = []
    for path, new in edited_files(files, edits).items():
        p = norm(path)
        if not p.endswith(".py") or p.startswith("tests/") or "/tests/" in p:
            continue
        old = files.get(path, "").replace("\r\n", "\n")
        added = set(_added_lines(old, new))
        if not added:
            continue
        lines = new.splitlines()
        before = len(PLACEHOLDER_RE.findall(old))   # wording already there (an edited old comment) isn't new
        hit = next((n for n in sorted(added) if PLACEHOLDER_RE.search(lines[n - 1])), None)
        if hit and len(PLACEHOLDER_RE.findall(new)) <= before:
            hit = None
        if hit:
            out.append(f"{path}:{hit}: placeholder wording ({PLACEHOLDER_RE.search(lines[hit - 1]).group(0)!r}): "
                       "write the real behaviour, or leave the function alone")
            continue
        try:
            tree = ast.parse(new)
        except SyntaxError:
            continue

        def abstract(fn: Any, cls: Any) -> bool:
            decos = {getattr(d, "attr", getattr(d, "id", "")) for d in getattr(fn, "decorator_list", [])}
            bases = {getattr(b, "attr", getattr(b, "id", "")) for b in getattr(cls, "bases", [])} if cls else set()
            return "abstractmethod" in decos or bool(bases & {"Protocol", "ABC"})

        def walk(node: Any, fn: Any = None, cls: Any = None) -> None:
            for ch in ast.iter_child_nodes(node):
                if isinstance(ch, ast.ClassDef):
                    walk(ch, None, ch)
                elif isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    walk(ch, ch, cls)
                else:
                    if (isinstance(ch, ast.Raise) and ch.lineno in added and fn is not None
                            and "NotImplementedError" in ast.dump(ch.exc or ast.Pass()) and not abstract(fn, cls)):
                        out.append(f"{path}:{ch.lineno}: {fn.name} raises NotImplementedError (a stub); write "
                                   "the real behaviour")
                        return
                    walk(ch, fn, cls)
        walk(tree)
    return out


_NOT_RAISED = re.compile(r"^AssertionError: \w+ not raised\b", re.M)


_FAILED_N = re.compile(r"FAILED \((?:failures=(\d+))?(?:, )?(?:errors=(\d+))?")


def narrowing_reason(before_output: str) -> str:
    """'' unless every new test that failed on the OLD code failed only with "X not raised": the old code ran fine
    and the change makes it raise. That is a narrowing (cf25385 made a documented optional path required), not a
    proven fix, so it goes to review instead of auto-merge."""
    text = str(before_output or "")
    m = _FAILED_N.search(text)
    if not m:
        return ""
    failed = int(m.group(1) or 0) + int(m.group(2) or 0)
    raised = _NOT_RAISED.findall(text)
    if failed and len(raised) >= failed:
        return ("narrowing: the new tests only failed on the old code with '" + raised[0].strip()
                + "' (old code worked; the change makes it raise), so it needs review")
    return ""


FAKE_CALLER_RE = re.compile(r"(?:ensure|make sure|so that|to keep)\b.{0,50}\b(?:is|are|gets?|stays?)\s+"
                            r"(?:exercised|called|used|covered|reachable|alive)|\bexercis(?:e|ed|es)\b.{0,30}"
                            r"\b(?:normal|real|production)\b|call once on import|for the (?:dead[- ]code|gate)",
                            re.I)


_SLEEP_RE = re.compile(r"\b(?:asyncio|time)\.sleep\s*\(|(?<![\w.])sleep\s*\(")


TEST_ONLY_RE = re.compile(r"\bfor (?:[a-z-]+ )?(?:testing|tests)\b|\btest[- ]only\b|\bonly (?:used )?(?:in|by|for) "
                          r"tests?\b|\bused (?:in|by) tests? only\b|\bso (?:that )?(?:callers|tests?) can verify\b", re.I)


def cold_functions(root: Path, files: Sequence[str], limit: int = 8) -> Dict[str, List[str]]:
    """{file: names} of functions/methods in `files` that no non-test code uses (code only, their own body left out;
    a method needs its class too), so the idea refill can say "don't target these" before any model work (Grok's
    addition to idea 59, 2026-11-29). Dunders are skipped. Never raises."""
    try:
        rc, out, _ = run_cmd(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py"],
                             cwd=root)
        texts: Dict[str, str] = {}
        for q in (out.splitlines() if rc == 0 else []):
            q = norm(q.strip())
            if q and not _is_test_path(q) and (Path(root) / q).is_file():
                texts[q] = (Path(root) / q).read_text(encoding="utf-8", errors="replace")
        code = {q: _code_only(x) for q, x in texts.items()}
        res: Dict[str, List[str]] = {}
        for f in files:
            src = texts.get(norm(f))
            if src is None:
                continue
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            defs = []
            for n in tree.body:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    defs.append((n.name, n, None))
                elif isinstance(n, ast.ClassDef):
                    defs += [(k.name, k, n.name) for k in n.body if isinstance(k, (ast.FunctionDef,
                                                                                   ast.AsyncFunctionDef))]
            cold = []
            for name, node, cls in defs:
                if name.startswith("__") and name.endswith("__") or name in ("main", "run", "cli"):
                    continue
                a = min([node.lineno] + [d.lineno for d in node.decorator_list])
                b = getattr(node, "end_lineno", node.lineno) or node.lineno
                own = "".join("\n" if a - 1 <= i < b else ln
                              for i, ln in enumerate(code[norm(f)].splitlines(keepends=True)))
                word = re.compile(rf"\b{re.escape(name)}\b")
                if cls:
                    mine = re.compile(rf"\b(?:self|cls|{re.escape(cls)})\s*\.\s*{re.escape(name)}\b")
                    dotted = re.compile(rf"\.\s*{re.escape(name)}\b")
                    leaf = norm(f).rsplit("/", 1)[-1][:-3]   # module-level instances are used by the module's name
                    cw = re.compile(rf"\b(?:{re.escape(cls)}|{re.escape(leaf)})\b")
                    used = bool(mine.search(own)) or any(
                        q != norm(f) and cw.search(c) and dotted.search(c) for q, c in code.items())
                else:
                    used = bool(word.search(own)) or any(q != norm(f) and word.search(c) for q, c in code.items())
                if not used:
                    cold.append(f"{cls}.{name}" if cls else name)
            if cold:
                res[norm(f)] = cold[:limit]
        return res
    except Exception:
        return {}


def live_modules(root: Path, cands: Sequence[str]) -> List[str]:
    """The candidate files that running code reaches, so the idea refill doesn't spend a 5-minute suite hardening
    code nothing runs (Grok's idea 58, 2026-11-29: 6 of 8 wins in review targeted dead code). Liveness spreads from
    every non-test file that is NOT a candidate (services, desktop, cli, scripts, local/) and every `__main__.py`,
    through absolute imports, `from pkg import mod`, relative imports, and a package's own __init__ re-exports. A
    module only a dead package re-exports stays dead. Never raises; on trouble every candidate is kept."""
    try:
        rc, out, _ = run_cmd(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py"],
                             cwd=root)
        texts: Dict[str, str] = {}
        for q in (out.splitlines() if rc == 0 else []):
            q = norm(q.strip())
            if q and not _is_test_path(q) and (Path(root) / q).is_file():
                texts[q] = (Path(root) / q).read_text(encoding="utf-8", errors="replace")
        if not texts:
            return list(cands)
        cand = set(cands)
        live = {q for q in texts if q not in cand} | {c for c in cands if c.endswith("__main__.py")}

        def pats(c: str) -> Tuple[Any, Any, str]:
            if c.endswith("__init__.py"):
                mod = c[: -len("/__init__.py")].replace("/", ".")
                return re.compile(rf"(?:^|\s)(?:import|from)\s+{re.escape(mod)}\b", re.M), None, ""
            mod = c[:-3].replace("/", ".")
            pkg, _, leaf = mod.rpartition(".")
            absolute = re.compile(rf"\b{re.escape(mod)}\b|from\s+{re.escape(pkg)}\s+import\s+[^\n]*\b"
                                  rf"{re.escape(leaf)}\b")
            relative = re.compile(rf"from\s+\.{re.escape(leaf)}\s+import\b|from\s+\.\s+import\s+[^\n]*\b"
                                  rf"{re.escape(leaf)}\b")
            return absolute, relative, c.rsplit("/", 1)[0] + "/"
        compiled = {c: pats(c) for c in cands}
        changed = True
        while changed:
            changed = False
            for c in cands:
                if c in live:
                    continue
                absolute, relative, here = compiled[c]
                for q in list(live):
                    text = texts.get(q, "")
                    if q != c and (absolute.search(text) or (relative is not None and q.startswith(here)
                                                             and relative.search(text))):
                        live.add(c)
                        changed = True
                        break
        return [c for c in cands if c in live]
    except Exception:
        return list(cands)


def test_only_reason(files: Dict[str, str], edits: Sequence[Edit]) -> str:
    """Added non-test code that says it's for testing ("Add reset method to UsageTracker for testing", fc3f029):
    the model is saying the code has no production use. Review, never auto. (Grok's idea 56, 2026-11-29)"""
    for path, new in edited_files(files, edits).items():
        p = norm(path)
        if not p.endswith(".py") or p.startswith("tests/") or "/tests/" in p:
            continue
        lines = new.splitlines()
        for n in _added_lines(files.get(path, ""), new):
            if TEST_ONLY_RE.search(lines[n - 1]):
                return f"test-only code: {path}:{n} says {lines[n - 1].strip()[:80]!r}"
    return ""


def new_sleep_reason(files: Dict[str, str], edits: Sequence[Edit]) -> str:
    """A patch that adds a sleep to non-test code goes to review: nothing else in the gate measures latency, and
    f07bb9f slept for an uncapped Retry-After on every OpenRouter 429 (Grok's idea 46, 2026-11-28)."""
    for path, new in edited_files(files, edits).items():
        p = norm(path)
        if not p.endswith(".py") or p.startswith("tests/") or "/tests/" in p:
            continue
        lines = new.splitlines()
        for n in _added_lines(files.get(path, ""), new):
            code = lines[n - 1].split("#", 1)[0]
            if _SLEEP_RE.search(code):
                return f"adds a sleep: {path}:{n} ({lines[n - 1].strip()[:80]}) - check it can't stall a request"
    return ""


def fake_caller_reason(files: Dict[str, str], edits: Sequence[Edit]) -> str:
    """An added comment that says a call exists only to make code look used (three such merges on 2026-11-28:
    "call once on import", "Ensure add_batch is exercised in normal code paths"). Non-test .py files only."""
    for path, new in edited_files(files, edits).items():
        p = norm(path)
        if not p.endswith(".py") or p.startswith("tests/") or "/tests/" in p:
            continue
        lines = new.splitlines()
        for n in _added_lines(files.get(path, ""), new):
            ln = lines[n - 1]
            if "#" in ln and FAKE_CALLER_RE.search(ln.split("#", 1)[1]):
                return f"fake caller: {path}:{n} says {ln.split('#', 1)[1].strip()[:80]!r}"
    return ""


def cache_count_problems(path: str, source: str) -> List[str]:
    """A test that counts lru_cache hits/misses (cache_info()) without cache_clear() before it in the same test
    function depends on what other tests already cached: it passes alone and fails in the full suite (two such
    flakes were merged on 2026-11-27). Refuse it before it runs; the repair round shows this reason."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    out = []
    if any(isinstance(fn, ast.FunctionDef) and fn.name == "setUp" and any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "cache_clear"
            for n in ast.walk(fn)) for fn in ast.walk(tree)):
        return []   # cleared before every test
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.name.startswith("test"):
            continue
        calls = sorted(((n.lineno, n.col_offset, n.func.attr) for n in ast.walk(fn)
                        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                        and n.func.attr in ("cache_info", "cache_clear")))
        cleared = False
        for _line, _col, name in calls:
            if name == "cache_clear":
                cleared = True
            elif not cleared:
                out.append(f"{path}: {fn.name} reads cache_info() without calling cache_clear() first in the same "
                           "test (other tests share the cache, so the counts differ in the full suite)")
                break
    return out


def _is_test_path(path: str) -> bool:
    p = norm(path)
    return p.startswith("tests/") or "/tests/" in p


def new_public_names(old: Optional[str], new: str) -> List[str]:
    """Public top-level defs/classes that `new` adds over `old`, plus new public methods on classes `old` had."""
    def tops(src: Optional[str]) -> Dict[str, Any]:
        try:
            body = ast.parse(src or "").body
        except SyntaxError:
            return {}
        return {n.name: n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}

    def methods(node: Any) -> set:
        return {m.name for m in getattr(node, "body", []) if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}

    before, after = tops(old), tops(new)
    added = [n for n in after if n not in before]
    for name, node in after.items():
        if isinstance(node, ast.ClassDef) and isinstance(before.get(name), ast.ClassDef):
            added += sorted(methods(node) - methods(before[name]))
    # private _helpers count too (a993dd4: an uncalled _sanitize_labels got through); dunders are protocol hooks
    return [n for n in dict.fromkeys(added) if not (n.startswith("__") and n.endswith("__"))]


def _new_spans(old: Optional[str], new: str) -> List[Tuple[str, int, int]]:
    """(name, first line, last line) of each public def/class/method `new` adds over `old`."""
    names = set(new_public_names(old, new))
    if not names:
        return []
    try:
        tree = ast.parse(new)
    except SyntaxError:
        return []
    out = []
    for node in tree.body:
        kids = [node] + (list(node.body) if isinstance(node, ast.ClassDef) else [])
        for k in kids:
            if isinstance(k, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and k.name in names:
                start = min([k.lineno] + [d.lineno for d in getattr(k, "decorator_list", [])])
                out.append((k.name, start, getattr(k, "end_lineno", k.lineno) or k.lineno))
    return out


def _imports_name(code: str, home: str, name: str) -> bool:
    """True when `code` reaches `name` from module file `home`: `from <mod> import ... name` (also in parentheses
    over several lines), `<mod>.name`, or `<leaf>.name` after importing the module itself."""
    if not home:
        return True   # unknown home: keep the old, lenient behaviour
    mod = home[:-3].replace("/", ".")
    if mod.endswith(".__init__"):
        mod = mod[: -len(".__init__")]
    leaf = mod.rsplit(".", 1)[-1]
    n = re.escape(name)
    for m in re.finditer(rf"from\s+{re.escape(mod)}\s+import\s+(\([^)]*\)|[^\n]*)", code):
        if re.search(rf"\b{n}\b", m.group(1)):
            return True
    return bool(re.search(rf"\b(?:{re.escape(mod)}|{re.escape(leaf)})\s*\.\s*{n}\b", code))


def _method_owners(new: str) -> Dict[str, str]:
    """{method name: its class} for methods defined inside classes in `new`."""
    try:
        tree = ast.parse(new)
    except SyntaxError:
        return {}
    return {k.name: n.name for n in tree.body if isinstance(n, ast.ClassDef) for k in n.body
            if isinstance(k, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _new_import_time_calls(old: str, new: str) -> List[Tuple[int, int]]:
    """Line ranges of module-level statements this change ADDS that call something (`_ = f(...)`, bare `f(...)`,
    `if __name__ ...` excluded): a call that only runs at import doesn't make a helper used (e88eaa5, found by
    Grok, 2026-11-28)."""
    try:
        tree = ast.parse(new)
    except SyntaxError:
        return []
    added = set(_added_lines(old, new))
    out = []
    for node in tree.body:
        if isinstance(node, (ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign)):
            value = getattr(node, "value", None)
            if value is not None and any(isinstance(n, ast.Call) for n in ast.walk(value)):
                end = getattr(node, "end_lineno", node.lineno) or node.lineno
                if any(ln in added for ln in range(node.lineno, end + 1)):
                    out.append((node.lineno, end))
    return out


def _code_only(text: str) -> str:
    """The source with comments and string literals (docstrings, prompts, __all__ entries) blanked out, so a
    name that is only mentioned there doesn't count as a use. Falls back to the raw text if it can't tokenize."""
    import io
    import tokenize
    lines = text.splitlines(keepends=True)
    cut: Dict[int, List[Tuple[int, int]]] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type in (tokenize.COMMENT, tokenize.STRING):
                (r1, c1), (r2, c2) = tok.start, tok.end
                for r in range(r1, r2 + 1):
                    a = c1 if r == r1 else 0
                    b = c2 if r == r2 else len(lines[r - 1]) if r - 1 < len(lines) else 0
                    cut.setdefault(r, []).append((a, b))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return text
    out = []
    for n, ln in enumerate(lines, 1):
        for a, b in sorted(cut.get(n, []), reverse=True):
            ln = ln[:a] + " " * (b - a) + ln[b:]
        out.append(ln)
    return "".join(out)


def dead_new_helpers(root: Path, changed: Iterable[str], old_source: Callable[[str], Optional[str]]) -> List[str]:
    """New public helpers in changed non-test files that no non-test file in the tree under `root` uses. A use is
    a word match in code, outside the comments and strings, and outside every new definition this same change
    adds: a helper mentioned only in its own docstring, or a new exception raised only by another new helper
    (b8fcf8d, found by Grok), doesn't keep the patch alive. Tests alone don't keep code alive either."""
    rc, out, _ = run_cmd(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py"], cwd=root)
    texts: Dict[str, str] = {}
    for p in (out.splitlines() if rc == 0 else []):
        p = norm(p.strip())
        if p and not _is_test_path(p) and (root / p).is_file():
            texts[p] = (root / p).read_text(encoding="utf-8", errors="replace")
    wanted: List[str] = []
    owner_of: Dict[str, Tuple[str, str]] = {}   # new METHOD name -> (its class, its file)
    home_of: Dict[str, str] = {}   # every new name -> the file that defines it
    for p in changed:
        p = norm(p)
        if not p.endswith(".py") or _is_test_path(p) or p == FAST_TWINS or not (root / p).is_file():
            continue
        src = texts.get(p) or (root / p).read_text(encoding="utf-8", errors="replace")
        spans = _new_spans(old_source(p), src)
        if not spans:
            continue
        wanted += [s[0] for s in spans]
        owners = _method_owners(src)
        for s in spans:
            home_of.setdefault(s[0], p)
        for s in spans:
            if s[0] in owners and s[0] not in owner_of:
                owner_of[s[0]] = (owners[s[0]], p)
        keep = src.splitlines(keepends=True)
        for _name, a, b in spans:   # every new definition in this change is blanked: they can't vouch for each other
            for n in range(a - 1, min(b, len(keep))):
                keep[n] = "\n"
        for a, b in _new_import_time_calls(old_source(p) or "", src):
            for n in range(a - 1, min(b, len(keep))):   # e88eaa5: "call once on import" is a fake caller
                keep[n] = "\n"
        texts[p] = "".join(keep)
    dead: List[str] = []
    cleaned: Dict[str, str] = {}
    for name in dict.fromkeys(wanted):
        word = re.compile(rf"\b{re.escape(name)}\b")
        owner = owner_of.get(name)
        if owner:
            # a new METHOD counts as used only through its own class (Grok's idea 55, 2026-11-28: a new
            # RequestyClient.send() passed because 16 unrelated `.send(` calls exist): `self./cls./Class.name` in its
            # own file, or `.name` in a file that also uses the class
            cls, home = owner
            own = re.compile(rf"\b(?:self|cls|{re.escape(cls)})\s*\.\s*{re.escape(name)}\b")
            dotted = re.compile(rf"\.\s*{re.escape(name)}\b")
            leaf = home.rsplit("/", 1)[-1][:-3]   # e.g. usage_tracker: a module-level instance is used by that name
            cls_word = re.compile(rf"\b(?:{re.escape(cls)}|{re.escape(leaf)})\b")
        used = False
        for path, text in texts.items():
            if not word.search(text):
                continue
            if path not in cleaned:
                cleaned[path] = _code_only(text)
            code = cleaned[path]
            if owner:
                if (path == owner[1] and own.search(code)) or (path != owner[1] and cls_word.search(code)
                                                               and dotted.search(code)):
                    used = True
                    break
            elif path == home_of.get(name):
                if word.search(code):   # in its own module a plain name is a real use
                    used = True
                    break
            elif _imports_name(code, home_of.get(name, ""), name):
                # elsewhere only through its module: a bare word match let a new `log()` through (c082f76),
                # because `log` is every file's logger variable (found by Grok, 2026-11-29)
                used = True
                break
        if not used:
            dead.append(name)
    return dead


def _touched_existing(old: str, new: str) -> Optional[List[Tuple[str, int, int]]]:
    """(name, first, last line) of each def/class/method that existed in `old` and that `new` changes. None when
    the change also touches module-level code (then it isn't only an edit of existing functions)."""
    try:
        old_tree, tree = ast.parse(old or ""), ast.parse(new)
    except SyntaxError:
        return None

    def names(body: Any, prefix: str = "") -> set:
        out = set()
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.add(prefix + n.name)
                if isinstance(n, ast.ClassDef):
                    out |= names(n.body, n.name + ".")
        return out
    before = names(old_tree.body)
    added = set(_added_lines(old or "", new))
    spans: List[Tuple[str, int, int, bool]] = []
    for node in tree.body:
        kids = [(node, "")] + ([(k, node.name + ".") for k in node.body] if isinstance(node, ast.ClassDef) else [])
        for k, pre in kids:
            if isinstance(k, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                a = min([k.lineno] + [d.lineno for d in getattr(k, "decorator_list", [])])
                b = getattr(k, "end_lineno", k.lineno) or k.lineno
                spans.append((pre + k.name, a, b, (pre + k.name) in before))
    imports = {i for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))
               for i in range(n.lineno, (getattr(n, "end_lineno", n.lineno) or n.lineno) + 1)}
    touched = []
    for ln in added:
        inner = [s for s in spans if s[1] <= ln <= s[2]]
        if not inner:
            if new.splitlines()[ln - 1].strip() and ln not in imports:
                return None   # a module-level line changed (an added import alone doesn't count)
            continue
        best = min(inner, key=lambda s: s[2] - s[1])   # the innermost (a method, not its class)
        if not best[3]:
            continue   # inside a NEW definition: the dead-code gate judges those
        touched.append(best)
    out = []
    for n, a, b, _ in dict.fromkeys(touched):
        if "." in n:   # a method: its class must be used too, or a common method name always looks "called"
            cls = next(s for s in spans if s[0] == n.split(".")[0])
            out.append((cls[0], cls[1], cls[2]))
        out.append((n.split(".")[-1], a, b))
    return list(dict.fromkeys(out))


def _blank_def(text: str, name: str) -> str:
    """text with every def/class called `name` (and its decorators) blanked, so it can't count as its own use."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    lines = text.splitlines(keepends=True)
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name:
            a = min([n.lineno] + [d.lineno for d in n.decorator_list])
            for i in range(a - 1, min(getattr(n, "end_lineno", n.lineno) or n.lineno, len(lines))):
                lines[i] = "\n"
    return "".join(lines)


def cold_target_reason(root: Path, changed: Iterable[str], old_source: Callable[[str], Optional[str]]) -> str:
    """Grok's idea 38 (2026-11-28, 41806ae hardened an ExponentialBackoff nothing constructs): when a change only
    edits existing functions/classes and none of them is used by any non-test code, it goes to review, not
    auto-merge. Only a review reason; never raises."""
    try:
        rc, out, _ = run_cmd(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py"],
                             cwd=root)
        texts: Dict[str, str] = {}
        for q in (out.splitlines() if rc == 0 else []):
            q = norm(q.strip())
            if q and not _is_test_path(q) and (root / q).is_file():
                texts[q] = (root / q).read_text(encoding="utf-8", errors="replace")
        targets: List[Tuple[str, str, int, int]] = []
        for q in changed:
            q = norm(q)
            if not q.endswith(".py") or _is_test_path(q) or q == FAST_TWINS or q not in texts:
                continue
            old = old_source(q)
            if old is None:
                continue   # a brand-new file isn't a target (the dead-code gate judges it), nor a use (below)
            got = _touched_existing(old, texts[q])
            if got is None:
                return ""
            targets += [(q, n, a, b) for n, a, b in got]
        if not targets:
            return ""
        # Uses are counted on the BASE tree: a call this same patch adds elsewhere is the c84f0ab fake-caller shape
        # (Grok's idea 39). A genuinely new caller just means a person reviews it.
        base = dict(texts)
        for q in changed:
            q = norm(q)
            if q in base:
                old = old_source(q)
                if old is not None:
                    base[q] = old
                else:
                    base.pop(q)   # Grok's idea 40: a file this patch creates can't supply the use either
        cold = []
        for q, name, a, b in targets:
            if name.startswith("__") and name.endswith("__"):
                continue   # a protocol hook: its class (also a target) decides
            if name in ("main", "run", "cli"):
                return ""   # entry points are called from outside the code
            word = re.compile(rf"\b{re.escape(name)}\b")
            used = False
            for path, text in base.items():
                if path == q:
                    text = _blank_def(text, name)
                if word.search(text) and word.search(_code_only(text)):
                    used = True
                    break
            if not used:
                cold.append(name)
        # cold when any part of the edited code's path is unused: the function, or the class holding a method
        return ("target has no non-test caller: " + ", ".join(dict.fromkeys(cold))) if cold else ""
    except Exception:
        return ""


def _new_params(old: str, new: str) -> List[Tuple[str, str, int, int]]:
    """(function name, new parameter, first line, last line) for parameters `new` adds to functions/methods that
    already existed in `old` (only ones with a default: a required new parameter breaks callers, which tests see)."""
    def funcs(src: str) -> Dict[str, Any]:
        try:
            tree = ast.parse(src or "")
        except SyntaxError:
            return {}
        out: Dict[str, Any] = {}
        for n in tree.body:
            kids = [(n, "")] + ([(k, n.name + ".") for k in n.body] if isinstance(n, ast.ClassDef) else [])
            for k, pre in kids:
                if isinstance(k, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out[pre + k.name] = k
        return out

    def defaulted(fn: Any) -> List[str]:
        a = fn.args
        pos = (a.posonlyargs + a.args)[len(a.posonlyargs + a.args) - len(a.defaults):] if a.defaults else []
        kw = [x for x, d in zip(a.kwonlyargs, a.kw_defaults) if d is not None]
        return [x.arg for x in pos + kw]
    before, after = funcs(old), funcs(new)
    res = []
    for q, fn in after.items():
        if q in before:
            old_names = {x.arg for x in before[q].args.args + before[q].args.kwonlyargs + before[q].args.posonlyargs}
            for name in defaulted(fn):
                if name not in old_names:
                    b = getattr(fn, "end_lineno", fn.lineno) or fn.lineno
                    # a new parameter on __init__ is passed by constructing the CLASS: search callers by the class
                    # name (130733e: TTSConversionError(..., cause=None) slipped through as "__init__", found by Grok)
                    callee = q.split(".")[0] if q.endswith(".__init__") else q.split(".")[-1]
                    res.append((callee, name, fn.lineno, b))
    return res


def dead_param_reason(root: Path, changed: Iterable[str], old_source: Callable[[str], Optional[str]]) -> str:
    """Grok's idea 66 (2026-11-29, 38bea30 added `labels=None` to wrongtrap() that no real caller passes): a new
    optional parameter on an existing function that no non-test code passes by name (`name=`) is a branch nothing
    can reach. Passing it along inside another function that gained the same parameter doesn't count; a call with
    **kwargs to that function counts as passing it (we can't tell). Review reason only. Never raises."""
    try:
        rc, out, _ = run_cmd(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py"],
                             cwd=root)
        texts: Dict[str, str] = {}
        for q in (out.splitlines() if rc == 0 else []):
            q = norm(q.strip())
            if q and not _is_test_path(q) and (root / q).is_file():
                texts[q] = (root / q).read_text(encoding="utf-8", errors="replace")
        found: List[Tuple[str, str, str, int, int]] = []
        for q in changed:
            q = norm(q)
            if q.endswith(".py") and not _is_test_path(q) and q in texts:
                old = old_source(q)
                if old is not None:
                    found += [(q, f, n, a, b) for f, n, a, b in _new_params(old, texts[q])]
        dead, used_params = [], set()
        for q, fname, pname, _a, _b in found:
            spans = {(qq, a, b) for qq, f, n, a, b in found if n == pname}   # every function that gained it
            kw = re.compile(rf"\b{re.escape(pname)}\s*=(?!=)")
            star = re.compile(rf"\b{re.escape(fname)}\s*\([^)\n]*\*\*")
            used = False
            for path, text in texts.items():
                lines = text.splitlines(keepends=True)
                blank = {i for qq, a, b in spans if qq == path for i in range(a - 1, b)}
                code = _code_only("".join("\n" if i in blank else ln for i, ln in enumerate(lines)))
                if (kw.search(code) and re.search(rf"\b{re.escape(fname)}\b", code)) or star.search(code):
                    used = True
                    break
            if used:
                used_params.add(pname)
            else:
                dead.append((pname, f"{fname}({pname}=)"))
        # a parameter forwarded between functions that all gained it is live for the whole group as soon as ONE
        # of them is really called with it (check(labels=...) reaches inner(labels=labels))
        dead = [d for n, d in dead if n not in used_params]
        return ("dead parameter: no real caller passes " + ", ".join(dict.fromkeys(dead))[:200]) if dead else ""
    except Exception:
        return ""


def dead_code_reason(root: Path, changed: Iterable[str], old_source: Callable[[str], Optional[str]]) -> str:
    """'' when every new public helper has a non-test caller, else the queue reason naming them."""
    dead = dead_new_helpers(root, changed, old_source)
    return ("dead code: new helper(s) with no non-test caller: " + ", ".join(dead[:8])) if dead else ""


def edited_files(files: Dict[str, str], edits: Sequence[Edit]) -> Dict[str, str]:
    """Contents after the edits of every edited path (named files patched, written files replaced)."""
    out: Dict[str, str] = {p: t.replace("\r\n", "\n") for p, t in files.items()}
    for e in edits:
        if e.op == "write":
            out[e.path] = e.content
        elif e.path in out:
            new, _ = apply_text(out[e.path], e)
            if new is not None:
                out[e.path] = new
    touched = {e.path for e in edits}
    return {p: t for p, t in out.items() if p in touched}


# ---------------------------------------------------------------- added in 0.2.0

def _dotted(node: Any) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


# Trick 14. Methods that change truthiness, equality, hashing, iteration, containment, ordering or attribute access
# for every existing use of a class. Two real reverts: __eq__ without __hash__ made every instance unhashable (sets
# and dict keys broke); __len__ on a cache made an empty cache falsy, so every `if cache:` changed meaning.
RISKY_DUNDERS = frozenset({
    "__eq__", "__ne__", "__hash__", "__bool__", "__len__", "__iter__", "__contains__",
    "__lt__", "__le__", "__gt__", "__ge__", "__getattr__", "__getattribute__", "__setattr__",
    "__delattr__", "__del__", "__getitem__", "__setitem__", "__delitem__", "__call__", "__enter__", "__exit__",
    "__new__", "__init_subclass__", "__class_getitem__",
})


def _class_members(src: str) -> Optional[Dict[str, set]]:
    """{qualified class name: names defined in its body}, or None when the source doesn't parse."""
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return None
    out: Dict[str, set] = {}

    def walk(nodes: Iterable[ast.stmt], prefix: str) -> None:
        for n in nodes:
            if isinstance(n, ast.ClassDef):
                q = prefix + n.name
                names: set = set()
                for b in n.body:
                    if isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        names.add(b.name)
                    elif isinstance(b, ast.Assign):          # __hash__ = None, __eq__ = other
                        names.update(t.id for t in b.targets if isinstance(t, ast.Name))
                out[q] = names
                walk(n.body, q + ".")

    walk(getattr(tree, "body", []), "")
    return out


def dunder_reason(files: Dict[str, str], edits: Sequence[Edit]) -> str:
    """'' unless the patch adds a behaviour-changing dunder (RISKY_DUNDERS) to a class that already existed.
    The new method's own test passes, yet the change alters every existing use of the class, which no new test can
    show. Brand-new classes, test files, __repr__ and __str__ are left alone."""
    hits: List[str] = []
    unhashable: List[str] = []
    for path, new in edited_files(files, edits).items():
        if not path.endswith(".py") or _is_test_path(path) or path not in files:
            continue
        old_m, new_m = _class_members(files[path].replace("\r\n", "\n")), _class_members(new)
        if old_m is None or new_m is None:
            continue
        for cls, names in new_m.items():
            if cls not in old_m:
                continue
            added = names - old_m[cls]
            hits += [f"{path}: {cls}.{m}" for m in sorted(added & RISKY_DUNDERS)]
            if "__eq__" in added and "__hash__" not in names:
                unhashable.append(f"{path}: {cls}")
    if not hits:
        return ""
    extra = (" (" + "; ".join(unhashable[:3]) + " also lose hashing: __eq__ without __hash__)") if unhashable else ""
    return ("behaviour-changing dunder on an existing class: " + ", ".join(hits[:6]) + extra
            + ". It changes how every existing use of the class behaves, which the new test can't show")


# Trick 15. A limit quietly changed: a model "made model_budget_gb robust and configurable" by replacing
# (RAM - 3 GB) x 0.6 with a fixed 10.0 GB on an 8 GB machine. Tests passed; the title said nothing about it.
_LIMIT_RE = re.compile(r"(?i)(?<![a-z])(?:ram|mem|memory|budget|threads?|workers?|timeouts?|limits?|retries|"
                       r"quota|cap)(?![a-z])|max_")
_ENV_CALLS = {"os.getenv", "getenv", "os.environ.get", "environ.get"}


def _limit_scopes(src: str) -> Dict[str, Any]:
    """name -> node for every function and module-level assignment ({} when the source doesn't parse)."""
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return {}
    out: Dict[str, Any] = {}
    for n in tree.body:
        if isinstance(n, (ast.Assign, ast.AnnAssign)):
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                if isinstance(t, ast.Name):
                    out[t.id] = n
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.setdefault(n.name, n)
    return out


def _limit_facts(node: Any) -> Tuple[Dict[str, Any], int, int, int]:
    """(numeric defaults and constants by name, computed returns, constant returns, env reads) of one scope."""
    def num(v: Any) -> bool:
        return isinstance(v, ast.Constant) and type(v.value) in (int, float)
    lits: Dict[str, Any] = {}
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        a = node.args
        pos = a.posonlyargs + a.args
        pairs = list(zip(pos[len(pos) - len(a.defaults):], a.defaults)) + list(zip(a.kwonlyargs, a.kw_defaults))
        for arg, d in pairs:
            if d is not None and num(d):
                lits[arg.arg] = d.value
    computed = const = env = 0
    for s in ast.walk(node):
        if isinstance(s, (ast.Assign, ast.AnnAssign)) and s.value is not None and num(s.value):
            for t in (s.targets if isinstance(s, ast.Assign) else [s.target]):
                if isinstance(t, ast.Name):
                    lits[t.id + " ="] = s.value.value
        elif isinstance(s, ast.Return) and s.value is not None:
            v = s.value
            if num(v) or (isinstance(v, ast.IfExp) and (num(v.body) or num(v.orelse))):
                const += 1
            elif not isinstance(v, ast.Constant):
                computed += 1
        elif isinstance(s, ast.Call) and _dotted(s.func) in _ENV_CALLS:
            env += 1
    return lits, computed, const, env


def limit_literal_reason(files: Dict[str, str], edits: Sequence[Edit]) -> str:
    """'' unless, in a function or module constant about RAM, memory, budgets, threads, workers, timeouts, retries,
    quotas, caps or limits, the patch changes a numeric default or constant, turns a computed return into a constant,
    or adds an environment-variable override. Always a review reason: a person should see that number change."""
    for path, new in edited_files(files, edits).items():
        if not path.endswith(".py") or _is_test_path(path) or path not in files:
            continue
        old_scopes, new_scopes = _limit_scopes(files[path].replace("\r\n", "\n")), _limit_scopes(new)
        for name, nn in new_scopes.items():
            on = old_scopes.get(name)
            if on is None or not (_LIMIT_RE.search(name) or _LIMIT_RE.search(ast.unparse(on))
                                  or _LIMIT_RE.search(ast.unparse(nn))):
                continue
            (ol, oc, ok, oe), (nl, nc, nk, ne) = _limit_facts(on), _limit_facts(nn)
            what = next((f"{k.rstrip(' =')} {ol[k]!r} -> {nl[k]!r}" for k in nl if k in ol and ol[k] != nl[k]), "")
            if not what and oc and nk > ok:
                what = "a computed return becomes a constant"
            if not what and ne > oe:
                what = "adds an environment override"
            if what:
                return f"changes a resource limit: {path} {name}: {what}"
    return ""


# Trick 16. A new test sets os.environ directly. It passes alone, and the change stays for every later test in the
# same process: five unrelated tests went red in the next full run.
def global_write_problems(path: str, source: str) -> List[str]:
    """Lines of a test file that write os.environ directly (assignment, del, update/pop/setdefault/clear/popitem).
    Use unittest.mock.patch.dict(os.environ, ...) instead, which restores it. [] when the file doesn't parse."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    bad = set()
    for n in ast.walk(tree):
        targets = (n.targets if isinstance(n, ast.Assign)
                   else [n.target] if isinstance(n, (ast.AugAssign, ast.AnnAssign)) else [])
        for t in targets:
            if isinstance(t, ast.Subscript) and _dotted(t.value).endswith("os.environ"):
                bad.add((n.lineno, "os.environ[...] = ..."))
        if isinstance(n, ast.Delete):
            for t in n.targets:
                if isinstance(t, ast.Subscript) and _dotted(t.value).endswith("os.environ"):
                    bad.add((n.lineno, "del os.environ[...]"))
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and _dotted(n.func.value).endswith("os.environ")
                and n.func.attr in ("update", "pop", "setdefault", "clear", "popitem", "__setitem__")):
            bad.add((n.lineno, f"os.environ.{n.func.attr}(...)"))
    return [f"{path}:{line}: {what} changes the environment for every later test; use "
            "mock.patch.dict(os.environ, ...), which restores it" for line, what in sorted(bad)][:3]
