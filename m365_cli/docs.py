"""Chỉ mục tài liệu cục bộ (BM25) cho bộ tài liệu lớn: HTML/MD/RST/TXT/PDF/DOCX.

Chỉ dùng thư viện chuẩn (pypdf là tùy chọn, chỉ cần khi đọc PDF).
"""
from __future__ import annotations

import hashlib
import math
import os
import pickle
import re
import time
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from xml.etree import ElementTree

CACHE_VERSION = 1
SUPPORTED = {".html", ".htm", ".md", ".markdown", ".rst", ".txt", ".pdf", ".docx"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}
STOPWORDS = frozenset(
    "a an and are as at be but by for from has have how i if in into is it its of on or "
    "that the their then there these this to was we were what when where which who will "
    "with you your do does not can".split())
K1, B = 1.2, 0.75
HEADING_WEIGHT = 3


class DocError(Exception):
    pass


@dataclass
class Section:
    heading: str
    text: str


@dataclass
class Hit:
    id: str
    source: str
    heading: str
    score: float
    snippet: str


@dataclass
class IndexStats:
    name: str
    files: int
    chunks: int
    chars: int
    skipped: List[str] = field(default_factory=list)
    secs: float = 0.0


# ---------------------------------------------------------------- extraction

_VOID = {"br", "img", "hr", "meta", "link", "input", "col", "wbr", "area", "base", "source", "track", "embed"}
_SKIP_TAGS = {"script", "style", "nav", "footer", "aside", "header", "head", "noscript", "svg", "button", "select", "form", "template"}
_SKIP_CLASSES = {"complementary", "col-md-3", "toctree-wrapper", "related"}  # khớp chính xác
_SKIP_CLASS_PARTS = ("sidebar", "headerlink", "navbar")  # khớp chuỗi con
_SEP_TAGS = {"td", "th", "label", "option"}  # ngăn cách bằng khoảng trắng
_BLOCK = {"p", "div", "li", "ul", "ol", "tr", "table", "dt", "dd", "dl", "section", "article", "blockquote",
          "h1", "h2", "h3", "h4", "h5", "h6", "br", "hr", "header", "figure", "figcaption", "caption", "details", "summary"}
_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


class _SectionBuilder:
    """Gom đoạn văn theo đường heading."""

    def __init__(self) -> None:
        self.sections: List[Section] = []
        self.stack: List[Tuple[int, str]] = []
        self.paras: List[str] = []

    def path(self) -> str:
        return " > ".join(t for _, t in self.stack)

    def add(self, text: str) -> None:
        if text.strip():
            self.paras.append(text)

    def flush(self) -> None:
        text = "\n\n".join(self.paras).strip()
        if text:
            self.sections.append(Section(self.path(), text))
        self.paras = []

    def heading(self, level: int, text: str) -> None:
        text = " ".join(text.split())
        if not text:
            return
        self.flush()
        while self.stack and self.stack[-1][0] >= level:
            self.stack.pop()
        self.stack.append((level, text))

    def finish(self) -> List[Section]:
        self.flush()
        return self.sections


class _HTMLExtractor(HTMLParser):
    def __init__(self, only_main: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.only_main = only_main
        self.sb = _SectionBuilder()
        self.stack: List[Tuple[str, bool, bool]] = []  # (tag, skip, main)
        self.skip_depth = 0
        self.main_depth = 0
        self.line: List[str] = []
        self.pre: Optional[List[str]] = None
        self.head_level = 0
        self.head_buf: List[str] = []

    def _active(self) -> bool:
        return self.skip_depth == 0 and (not self.only_main or self.main_depth > 0)

    def _flush_line(self) -> None:
        if self.line:
            self.sb.add(" ".join("".join(self.line).split()))
            self.line = []

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            if tag == "br" and self._active():
                if self.pre is not None:
                    self.pre.append("\n")
                else:
                    self._flush_line()
            return
        a = dict(attrs)
        classes = set((a.get("class") or "").split())
        skip = (tag in _SKIP_TAGS or bool(classes & _SKIP_CLASSES)
                or any(part in c for c in classes for part in _SKIP_CLASS_PARTS)
                or a.get("role") in ("complementary", "navigation"))
        main = tag == "main" or a.get("role") == "main"
        self.stack.append((tag, skip, main))
        if skip:
            self.skip_depth += 1
        if main:
            self.main_depth += 1
        if not self._active():
            return
        if tag in _BLOCK:
            self._flush_line()
        elif tag in _SEP_TAGS and self.pre is None:
            self.line.append(" ")
        if tag == "pre":
            self.pre = []
        if tag in _HEADINGS:
            self.head_level = _HEADINGS[tag]
            self.head_buf = []

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        idx = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                idx = i
                break
        if idx is None:
            return
        while len(self.stack) > idx:
            t, skip, main = self.stack.pop()
            active = self._active()
            if active:
                if t == "pre" and self.pre is not None:
                    self._flush_line()
                    self.sb.add("".join(self.pre).strip("\n"))
                    self.pre = None
                elif t in _HEADINGS and self.head_level:
                    self.sb.heading(self.head_level, "".join(self.head_buf))
                    self.head_level, self.head_buf = 0, []
                elif t in _BLOCK:
                    self._flush_line()
                elif t in _SEP_TAGS and self.pre is None:
                    self.line.append(" ")
            if skip:
                self.skip_depth -= 1
            if main:
                self.main_depth -= 1

    def handle_data(self, data):
        if not self._active():
            return
        if self.head_level:
            self.head_buf.append(data)
            return
        if self.pre is not None:
            self.pre.append(data)
        else:
            self.line.append(data)

    def sections(self) -> List[Section]:
        self._flush_line()
        return self.sb.finish()


def _read_text(path: Path) -> str:
    """The file's text with "\n" line ends (a document saved on Windows has CRLF)."""
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise DocError("Không đọc được %s: %s" % (path.name, e))
    for enc in ("utf-8-sig", "utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return _lf(raw.decode(enc))
        except UnicodeError:
            pass
    return _lf(raw.decode("cp1252", errors="replace"))


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _html_sections(text: str) -> List[Section]:
    only_main = bool(re.search(r"role\s*=\s*[\"']main[\"']|<main[\s>]", text, re.I))
    p = _HTMLExtractor(only_main)
    try:
        p.feed(text)
        p.close()
    except Exception as e:  # HTMLParser hiếm khi lỗi
        raise DocError("HTML không hợp lệ: %s" % e)
    return p.sections()


def _md_sections(text: str) -> List[Section]:
    sb = _SectionBuilder()
    fence = False
    buf: List[str] = []

    def flush_buf() -> None:
        if buf:
            sb.add("\n".join(buf).strip("\n"))
            buf.clear()

    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
            buf.append(line)
            continue
        m = None if fence else re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line)
        if m:
            flush_buf()
            sb.heading(len(m.group(1)), m.group(2))
        elif not fence and not line.strip():
            flush_buf()
        else:
            buf.append(line)
    flush_buf()
    return sb.finish()


def _rst_sections(text: str) -> List[Section]:
    sb = _SectionBuilder()
    levels: Dict[str, int] = {}
    lines = text.splitlines()
    buf: List[str] = []

    def flush_buf() -> None:
        if buf:
            sb.add("\n".join(buf).strip("\n"))
            buf.clear()

    def is_rule(s: str) -> bool:
        s = s.rstrip()
        return len(s) >= 3 and not s[0].isalnum() and len(set(s)) == 1 and s[0] in "=-~^\"'`#*+:._"

    i = 0
    while i < len(lines):
        ln = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        nxt2 = lines[i + 2] if i + 2 < len(lines) else ""
        if is_rule(ln) and nxt.strip() and not is_rule(nxt) and is_rule(nxt2) and nxt2[0] == ln[0]:
            flush_buf()  # tiêu đề có gạch trên
            sb.heading(levels.setdefault(ln[0] * 2, len(levels) + 1), nxt)
            i += 3
        elif ln.strip() and not is_rule(ln) and is_rule(nxt) and len(nxt.rstrip()) >= len(ln.strip()):
            flush_buf()
            sb.heading(levels.setdefault(nxt[0], len(levels) + 1), ln)
            i += 2
        elif not ln.strip():
            flush_buf()
            i += 1
        else:
            buf.append(ln)
            i += 1
    flush_buf()
    return sb.finish()


def _txt_sections(text: str) -> List[Section]:
    sb = _SectionBuilder()
    for para in re.split(r"\n\s*\n", text):
        sb.add(para.strip("\n"))
    return sb.finish()


def _docx_sections(path: Path) -> List[Section]:
    try:
        with zipfile.ZipFile(str(path)) as z:
            root = ElementTree.fromstring(z.read("word/document.xml"))
    except (OSError, KeyError, zipfile.BadZipFile, ElementTree.ParseError) as e:
        raise DocError("Không đọc được DOCX %s: %s" % (path.name, e))
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    sb = _SectionBuilder()
    for p in root.iter(ns + "p"):
        text = "".join(t.text or "" for t in p.iter(ns + "t"))
        style = ""
        ps = p.find("%spPr/%spStyle" % (ns, ns))
        if ps is not None:
            style = ps.get(ns + "val", "")
        m = re.match(r"(?i)heading\s*(\d)$", style)
        if m:
            sb.heading(int(m.group(1)), text)
        elif style.lower() == "title":
            sb.heading(1, text)
        else:
            sb.add(text)
    return sb.finish()


def _pdf_sections(path: Path) -> List[Section]:
    try:
        import pypdf  # type: ignore
    except ImportError:
        raise DocError("Cần cài pypdf để đọc PDF (pip install pypdf): %s" % path.name)
    try:
        reader = pypdf.PdfReader(str(path))
        out: List[Section] = []
        for n, page in enumerate(reader.pages, 1):
            text = (page.extract_text() or "").strip()
            if text:
                out.append(Section("%s > trang %d" % (path.stem, n), text))
        return out
    except Exception as e:
        raise DocError("Không đọc được PDF %s: %s" % (path.name, e))


def extract_sections(path: Path) -> List[Section]:
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in SUPPORTED:
        return []
    if ext == ".pdf":
        return _pdf_sections(path)
    if ext == ".docx":
        return _docx_sections(path)
    text = _read_text(path)
    if ext in (".html", ".htm"):
        return _html_sections(text)
    if ext in (".md", ".markdown"):
        return _md_sections(text)
    if ext == ".rst":
        return _rst_sections(text)
    return _txt_sections(text)


# ------------------------------------------------------------------ chunking

def _split_long(text: str, limit: int) -> List[str]:
    """Cắt một đoạn quá dài theo dòng, rồi theo câu/khoảng trắng, cuối cùng cắt cứng."""
    out: List[str] = []
    cur = ""
    for ln in text.split("\n"):
        while len(ln) > limit:
            cut = max(ln.rfind(". ", 0, limit), ln.rfind(" ", 0, limit))
            cut = cut + 1 if cut > limit // 3 else limit
            if cur:
                out.append(cur)
                cur = ""
            out.append(ln[:cut].rstrip())
            ln = ln[cut:].lstrip()
        if cur and len(cur) + 1 + len(ln) > limit:
            out.append(cur)
            cur = ln
        else:
            cur = cur + "\n" + ln if cur else ln
    if cur:
        out.append(cur)
    return out


def chunk_text(text: str, limit: int) -> List[str]:
    pieces: List[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip("\n")
        if not para.strip():
            continue
        pieces.extend(_split_long(para, limit) if len(para) > limit else [para])
    chunks: List[str] = []
    cur = ""
    for p in pieces:
        if cur and len(cur) + 2 + len(p) > limit:
            chunks.append(cur)
            cur = p
        else:
            cur = cur + "\n\n" + p if cur else p
    if cur:
        chunks.append(cur)
    return chunks


# ----------------------------------------------------------------- tokenizing

_TOKEN_RE = re.compile(r"[a-z0-9_]+(?:[-.][a-z0-9_]+)*")
_SPLIT_RE = re.compile(r"[-._]+")


def tokenize(text: str) -> List[str]:
    out: List[str] = []
    for tok in _TOKEN_RE.findall(text.lower()):
        parts = [p for p in _SPLIT_RE.split(tok) if p]
        if tok not in STOPWORDS and len(tok) > 1:
            out.append(tok)
        if len(parts) > 1 or parts != [tok]:
            for p in parts:
                if p not in STOPWORDS and len(p) > 1:
                    out.append(p)
    return out


# --------------------------------------------------------------------- index

@dataclass
class _Chunk:
    source: str
    heading: str
    text: str


def _norm_hash(text: str) -> str:
    return hashlib.sha1(" ".join(text.lower().split()).encode("utf-8", "replace")).hexdigest()


class DocIndex:
    def __init__(self, root: str, cache_dir: Optional[str] = None,
                 max_file_chars: int = 1_000_000, chunk_chars: int = 1800) -> None:
        self.root = Path(root)
        self.name = self.root.resolve().name or str(self.root)
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.max_file_chars = max_file_chars
        self.chunk_chars = chunk_chars
        self.chunks: List[_Chunk] = []
        self.postings: Dict[str, List[Tuple[int, float]]] = {}
        self.lengths: List[float] = []
        self.avg_len = 1.0
        self.stats = IndexStats(self.name, 0, 0, 0, [], 0.0)

    # -- files
    def _list_files(self) -> List[Path]:
        if self.root.is_file():
            return [self.root] if self.root.suffix.lower() in SUPPORTED else []
        files = []
        for dp, dns, fns in os.walk(str(self.root)):
            dns[:] = sorted(d for d in dns if d not in SKIP_DIRS and not d.startswith("."))
            for fn in sorted(fns):
                if Path(fn).suffix.lower() in SUPPORTED:
                    files.append(Path(dp) / fn)
        return files

    def _rel(self, p: Path) -> str:
        if self.root.is_file():
            return p.name
        return p.relative_to(self.root).as_posix()

    def _source(self, rel: str) -> str:
        return "%s/%s" % (self.name, rel)

    def _cache_path(self) -> Optional[Path]:
        if not self.cache_dir:
            return None
        key = hashlib.sha1(str(self.root.resolve()).encode("utf-8", "replace")).hexdigest()
        return self.cache_dir / ("%s.pkl" % key)

    def _manifest(self, files: List[Path]) -> Tuple[Dict[str, Tuple[int, int]], List[str]]:
        m: Dict[str, Tuple[int, int]] = {}
        bad: List[str] = []
        for f in files:
            try:
                st = f.stat()
            except OSError as e:
                bad.append("%s (không đọc được: %s)" % (self._rel(f), e.strerror or e.__class__.__name__))
                continue
            m[self._rel(f)] = (st.st_mtime_ns, st.st_size)
        return m, bad

    # -- build
    def build(self, progress: Optional[Callable[[int, int, str], None]] = None) -> IndexStats:
        t0 = time.time()
        files = self._list_files()
        manifest, bad = self._manifest(files)
        files_ok = [f for f in files if self._rel(f) in manifest]
        params = (CACHE_VERSION, self.max_file_chars, self.chunk_chars)
        cp = self._cache_path()
        if cp and cp.is_file():
            try:
                with open(str(cp), "rb") as fh:
                    data = pickle.load(fh)
                if data.get("params") == params and data.get("manifest") == manifest:
                    self._load(data)
                    self.stats.secs = time.time() - t0
                    return self.stats
            except Exception:
                pass  # cache hỏng -> dựng lại

        skipped: List[str] = list(bad)
        per_file: List[Tuple[str, List[_Chunk], int]] = []
        for n, f in enumerate(files_ok, 1):
            rel = self._rel(f)
            if progress:
                progress(n, len(files_ok), rel)
            try:
                size = manifest[rel][1]
                ext = f.suffix.lower()
                if ext in (".md", ".markdown", ".rst", ".txt") and size > self.max_file_chars * 4:
                    raise DocError("quá lớn: %d byte" % size)
                if ext in (".html", ".htm") and size > self.max_file_chars * 10:
                    raise DocError("quá lớn: %d byte" % size)
                sections = extract_sections(f)
                total = sum(len(s.text) for s in sections)
                if total > self.max_file_chars:
                    raise DocError("quá lớn: %d ký tự văn bản" % total)
            except Exception as e:  # DocError hoặc lỗi bất ngờ: bỏ qua file, không dừng cả bộ
                skipped.append("%s (%s)" % (rel, e))
                continue
            chunks = [_Chunk(self._source(rel), s.heading, c)
                      for s in sections for c in chunk_text(s.text, self.chunk_chars)]
            if chunks:
                per_file.append((rel, chunks, total))

        # loại trùng: file nhỏ trước, file tổng hợp (lớn) sau bị bỏ phần trùng
        seen: Dict[str, str] = {}
        kept: Dict[str, List[_Chunk]] = {}
        for rel, chunks, _total in sorted(per_file, key=lambda x: (x[2], x[0])):
            out = []
            for c in chunks:
                h = _norm_hash(c.text)
                owner = seen.get(h)
                if owner is not None and owner != rel:
                    continue
                seen[h] = rel
                out.append(c)
            if out:
                kept[rel] = out
        self.chunks = [c for rel, _, _ in per_file for c in kept.get(rel, [])]
        self._index()
        self.stats = IndexStats(self.name, len(files) - len(skipped), len(self.chunks),
                                sum(len(c.text) for c in self.chunks), skipped, time.time() - t0)
        if cp:
            try:
                cp.parent.mkdir(parents=True, exist_ok=True)
                tmp = cp.with_suffix(".tmp")
                with open(str(tmp), "wb") as fh:
                    pickle.dump({"params": params, "manifest": manifest,
                                 "chunks": [(c.source, c.heading, c.text) for c in self.chunks],
                                 "stats": self.stats}, fh, protocol=pickle.HIGHEST_PROTOCOL)
                os.replace(str(tmp), str(cp))
            except OSError:
                pass
        return self.stats

    def _load(self, data: dict) -> None:
        self.chunks = [_Chunk(*t) for t in data["chunks"]]
        self.stats = data["stats"]
        self._index()

    def _index(self) -> None:
        postings: Dict[str, List[Tuple[int, float]]] = {}
        lengths: List[float] = []
        for i, c in enumerate(self.chunks):
            tf: Counter = Counter(tokenize(c.text))
            ht = tokenize(c.heading + " " + c.source.rsplit("/", 1)[-1])
            for t in ht:
                tf[t] += HEADING_WEIGHT
            lengths.append(float(sum(tf.values())) or 1.0)
            for t, n in tf.items():
                postings.setdefault(t, []).append((i, float(n)))
        self.postings = postings
        self.lengths = lengths
        self.avg_len = (sum(lengths) / len(lengths)) if lengths else 1.0

    # -- search
    def search(self, query: str, k: int = 6, path: str = "") -> List[Hit]:
        qtoks = list(dict.fromkeys(tokenize(query)))
        n_docs = len(self.chunks)
        if not qtoks or not n_docs:
            return []
        scores: Dict[int, float] = {}
        for t in qtoks:
            plist = self.postings.get(t)
            if not plist:
                continue
            df = len(plist)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            for i, tf in plist:
                if path and path not in self.chunks[i].source:
                    continue
                norm = tf * (K1 + 1) / (tf + K1 * (1 - B + B * self.lengths[i] / self.avg_len))
                scores[i] = scores.get(i, 0.0) + idf * norm
        top = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:max(k, 0)]
        return [Hit(str(i), self.chunks[i].source, self.chunks[i].heading, round(s, 4),
                    _snippet(self.chunks[i].text, qtoks)) for i, s in top]

    def read(self, chunk_id: str, neighbors: int = 0) -> str:
        try:
            if not str(chunk_id).isdigit():
                raise ValueError
            i = int(str(chunk_id))
            if i >= len(self.chunks):
                raise ValueError
        except ValueError:
            raise DocError("Không có đoạn tài liệu với id '%s'." % chunk_id)
        src = self.chunks[i].source
        lo, hi = i, i
        for _ in range(max(neighbors, 0)):
            if lo > 0 and self.chunks[lo - 1].source == src:
                lo -= 1
            if hi + 1 < len(self.chunks) and self.chunks[hi + 1].source == src:
                hi += 1
        parts = []
        prev_heading = None
        for j in range(lo, hi + 1):
            c = self.chunks[j]
            if c.heading != prev_heading:
                parts.append("## %s" % c.heading if c.heading else "##")
                prev_heading = c.heading
            parts.append(c.text)
        return "[%s]\n%s" % (src, "\n\n".join(parts))


def _snippet(text: str, qtoks: List[str], width: int = 500) -> str:
    low = text.lower()
    pos: List[int] = []
    for t in qtoks:
        start = 0
        for _ in range(50):
            j = low.find(t, start)
            if j < 0:
                break
            pos.append(j)
            start = j + len(t)
    if not pos or len(text) <= width:
        start = 0
    else:
        pos.sort()
        best, start = -1, 0
        for a in pos:
            cnt = sum(1 for b in pos if a - 40 <= b <= a - 40 + width)
            if cnt > best:
                best, start = cnt, max(a - 40, 0)
        start = min(start, max(len(text) - width, 0))
    s = " ".join(text[start:start + width].split())
    return ("…" if start > 0 else "") + s + ("…" if start + width < len(text) else "")


class DocLibrary:
    def __init__(self) -> None:
        self._indexes: List[DocIndex] = []

    def add(self, root: str, cache_dir=None, progress=None) -> IndexStats:
        idx = DocIndex(root, cache_dir)
        stats = idx.build(progress)
        self._indexes.append(idx)
        return stats

    def search(self, query: str, k: int = 6, path: str = "") -> List[Hit]:
        hits: List[Hit] = []
        for n, idx in enumerate(self._indexes):
            for h in idx.search(query, k, path):
                hits.append(Hit("%d:%s" % (n, h.id), h.source, h.heading, h.score, h.snippet))
        hits.sort(key=lambda h: -h.score)
        return hits[:k]

    def read(self, chunk_id: str, neighbors: int = 0) -> str:
        head, sep, tail = str(chunk_id).partition(":")
        if not sep or not head.isdigit() or int(head) >= len(self._indexes):
            raise DocError("Không có đoạn tài liệu với id '%s'." % chunk_id)
        return self._indexes[int(head)].read(tail, neighbors)

    @property
    def collections(self) -> List[IndexStats]:
        return [i.stats for i in self._indexes]

    def __bool__(self) -> bool:
        return bool(self._indexes)
