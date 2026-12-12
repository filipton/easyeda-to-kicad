"""Quick LCSC part import: fetch a part by its LCSC number (C2040, ...) from the EasyEDA Pro library,
translate symbol / footprint / 3D model with the same converters as the project translator, add them to the
KiCad project's own libraries and put a ready-to-paste symbol on the clipboard.

    python -m epro2kicad.lcsc C2040 C25804 [--project DIR_OR_KICAD_PRO] [--json]

In Eeschema just press Ctrl+V (Cmd+V) afterwards: the part hangs on the cursor like in EasyEDA.  It is also
in the project library "LCSC", so "Add Symbol" (A) and typing the C-number finds it too.
"""

from __future__ import annotations

import argparse
import glob
import gzip
import http.client
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from .easyeda.project import FormatError, parse_v2_doc
from .kicad import layers as L
from .kicad.board import part_fields, resolve_value
from .kicad.footprint import FpOptions, Model3D, convert_footprint, footprint_lib_sexp, sane_name
from .kicad.symbol import U, convert_symbol, effects, lib_symbol_sexp, r4
from .stock import choose, stock_symbol
from .sexp import NO, YES, Sym, dumps, find, find_all, loads, stable_uuid

API = "https://pro.easyeda.com/api"
MODELS = "https://modules.easyeda.com/qAxj6KHrDKw4blvCG8QJPs7Y/"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/129.0 Safari/537.36")
LIB = "LCSC"
# components and STEP models are addressed by uuid and never change, so they're kept across imports
CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "epro2kicad")


class LcscError(Exception):
    pass


class NotInLibrary(LcscError):
    """The library answered that it has no such item (cached, unlike network errors)."""


# --------------------------------------------------------------------------- fetching


_SSL = None


def _ssl_context():
    """Python builds without a CA bundle (KiCad's bundled one on macOS) fall back to the system file."""
    global _SSL
    if _SSL is None:
        import ssl
        paths = ssl.get_default_verify_paths()
        have = any(x and os.path.exists(x) for x in (paths.cafile, paths.openssl_cafile))
        cafile = None
        if not have:
            try:
                import certifi
                cafile = certifi.where()
            except ImportError:
                cafile = next((f for f in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt")
                               if os.path.exists(f)), None)
        _SSL = ssl.create_default_context(cafile=cafile)
    return _SSL


_conns = threading.local()  # one kept-alive connection per host and thread
_gate = threading.BoundedSemaphore(8)  # requests at once, however many boards and parts are worked on


def _read(r, deadline: float) -> bytes:
    """The body of an answer; gives up when it trickles in past the deadline (a part must not hang an import)."""
    parts = []
    while True:
        chunk = r.read(1 << 16)
        if not chunk:
            return b"".join(parts)
        parts.append(chunk)
        if time.monotonic() > deadline:
            raise OSError("timed out")


def _fetch(url: str, body: bytes | None, headers: dict, timeout: int) -> tuple:
    """(payload, content encoding) over a connection that stays open: a part needs a handful of requests to the
    same two hosts, and each new TLS handshake costs more than the request itself."""
    if urllib.request.getproxies():  # a proxy is configured: let urllib deal with it
        req = urllib.request.Request(url, data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as r:
            return r.read(), r.headers.get("Content-Encoding")
    pool = _conns.__dict__.setdefault("pool", {})
    deadline = time.monotonic() + timeout  # for the whole answer: the socket's own timeout only limits each wait
    for hop in range(4):  # redirects
        u = urllib.parse.urlsplit(url)
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        for attempt in (0, 1):
            c = pool.get((u.scheme, u.netloc))
            fresh = c is None
            if fresh:
                cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
                kw = {"context": _ssl_context()} if u.scheme == "https" else {}
                c = pool[(u.scheme, u.netloc)] = cls(u.netloc, timeout=timeout, **kw)
            try:
                c.request("POST" if body is not None else "GET", path, body=body, headers=headers)
                r = c.getresponse()
                payload = _read(r, deadline)
                break
            except (http.client.HTTPException, OSError):
                c.close()
                pool.pop((u.scheme, u.netloc), None)
                if fresh or attempt:  # a connection the server closed meanwhile is retried once, on a new one
                    raise
        if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
            url = urllib.parse.urljoin(url, r.getheader("Location"))
            if r.status == 303:
                body = None
            continue
        if r.status >= 400:
            raise OSError(f"HTTP Error {r.status}: {r.reason}")
        return payload, r.getheader("Content-Encoding")
    raise OSError("too many redirects")


def _get(url: str, data: dict | None = None, raw: bool = False, timeout: int = 30):
    body = urllib.parse.urlencode(data, doseq=True).encode() if data is not None else None
    headers = {"User-Agent": UA, "Accept": "application/json, */*", "Accept-Encoding": "gzip"}  # answers shrink ~5x
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        with _gate:
            payload, enc = _fetch(url, body, headers, timeout)
        if enc == "gzip":
            payload = gzip.decompress(payload)
    except (OSError, http.client.HTTPException) as e:
        raise LcscError(f"request failed: {url}: {e}") from e
    if raw:
        return payload
    try:
        j = json.loads(payload)
    except ValueError as e:
        raise LcscError(f"unexpected answer from {url}") from e
    if not j.get("success", True):
        raise LcscError(f"EasyEDA API error for {url}: {j.get('message') or j.get('code')}")
    return j.get("result")


def fetch_device(code: str) -> dict:
    code = code.strip().upper()
    if not re.fullmatch(r"C[0-9]+", code):
        raise LcscError(f"'{code}' is not an LCSC part number (C followed by digits)")

    def get():
        key = f"device-{code}"
        if not _known_missing(key, 7 * 86400):
            res = _get(f"{API}/devices/searchByCodes", {"codes[]": code})
            if res:
                return json.dumps(res[0]).encode()
            _mark_missing(key)
        raise NotInLibrary(f"{code}: not found in the EasyEDA library")
    return json.loads(_cached("devices", code, get))


def _cached(kind: str, key: str, fetch) -> bytes:
    path = os.path.join(CACHE, kind, re.sub(r"[^\w.-]", "_", key))
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        pass
    data = fetch()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)  # atomic: parallel imports never see half a file
    except OSError:
        pass  # no cache is fine
    return data


def _known_missing(key: str, max_age: float | None = None) -> bool:
    """The library said it doesn't have this (asked again after `max_age` seconds, if given)."""
    try:
        age = time.time() - os.path.getmtime(os.path.join(CACHE, "missing", re.sub(r"[^\w.-]", "_", key)))
    except OSError:
        return False
    return max_age is None or age < max_age


def _mark_missing(key: str) -> None:
    try:
        os.makedirs(os.path.join(CACHE, "missing"), exist_ok=True)
        open(os.path.join(CACHE, "missing", re.sub(r"[^\w.-]", "_", key)), "w").close()
    except OSError:
        pass


def fetch_component(uuid: str) -> dict:
    if _known_missing(f"component-{uuid}"):
        raise NotInLibrary(f"component {uuid} not found")

    def get():
        try:
            res = _get(f"{API}/components/{uuid}")
        except LcscError as e:
            if "not found" in str(e).lower():  # the library's answer, not a network problem
                _mark_missing(f"component-{uuid}")
                raise NotInLibrary(str(e)) from e
            raise
        if not res:
            raise LcscError(f"component {uuid} not found")
        return json.dumps(res).encode()
    return json.loads(_cached("components", uuid, get))


def find_model(title: str) -> str:
    """uuid of the LCSC library's 3D model with exactly this title (models get new uuids over time, titles stay)."""
    def get():
        res = _get(f"{API}/components/search", {"wd": title, "docType": 16}) or {}
        for c in (res.get("lists") or {}).get("lcsc") or []:
            if c.get("docType") == 16 and (c.get("display_title") or "").lower() == title.lower():
                return c["uuid"].encode()
        return b""  # no such model: remembered too
    uuid = _cached("model-search", title.lower(), get).decode()
    if not uuid:
        raise NotInLibrary(f"3D model '{title}' not in the library")
    return uuid


def fetch_model(model_id: str) -> bytes:
    def validate(step):
        if not step.lstrip().startswith(b"ISO-10303-21;") or b"END-ISO-10303-21;" not in step[-1024:]:
            raise LcscError("Missing or incomplete STEP file")
        return step

    def get():
        return validate(_get(MODELS + model_id, raw=True, timeout=60))
    return validate(_cached("models", f"{model_id}.step", get))


def _doc(comp: dict, kind: str):
    ds = comp.get("dataStr")
    if not ds:
        raise LcscError(f"{comp.get('display_title') or comp.get('uuid')}: library data not available")
    title = comp.get("display_title") or comp.get("title") or comp["uuid"]
    try:
        return parse_v2_doc(ds, comp["uuid"], title, kind)
    except FormatError as exc:
        raise LcscError(f"{title} — {exc}") from exc


# --------------------------------------------------------------------------- project libraries


def find_project(start: str) -> str:
    """Folder that holds the .kicad_pro (start itself or a parent)."""
    d = os.path.abspath(start)
    while True:
        if glob.glob(os.path.join(d, "*.kicad_pro")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            raise LcscError(f"no KiCad project (.kicad_pro) in {start} or its parents; use --project")
        d = parent


def _check_lib(lib: str) -> None:
    if not lib or lib in (".", "..") or lib != lib.strip() or re.search(r'[\\/:*?"<>|\x00-\x1f$]', lib):
        raise LcscError(f"invalid library nickname {lib!r}")


def _read_tree(path: Path, root: str) -> tuple:
    """Parse one complete expression. Keep the original text so adding an entry leaves other entries alone."""
    try:
        text = path.read_bytes().decode("utf-8")
        # KiCad allows whole-line comments. Mask them so the root's closing parenthesis keeps its offset.
        source = re.sub(r"(?m)^[ \t]*#.*$", lambda m: " " * len(m[0]), text)
        _, tree, end = loads("(file " + source + "\nend)")
        if end != "end" or not isinstance(tree, list) or tree[0] != root:
            raise ValueError
        if any(not isinstance(x, list) or not x for x in tree[2 if root == "footprint" else 1:]):
            raise ValueError
    except (ValueError, TypeError, IndexError) as e:
        raise LcscError(f"{path}: malformed {root}") from e
    return tree, text, source.rfind(")")


def _insert(original: tuple, node: list) -> bytes:
    tree, text, close = original
    if not text:
        return (dumps(tree + [node]) + "\n").encode()
    return (text[:close] + "\n\t" + dumps(node, 1) + "\n" + text[close:]).encode()


def _table_update(path: Path, kind: str, nick: str, uri: str) -> bytes | None:
    root = kind + "_lib_table"
    original = _read_tree(path, root) if path.exists() else ([Sym(root), [Sym("version"), 7]], "", 0)
    names = set()
    for i, entry in enumerate(original[0][1:]):
        if i == 0 and entry[0] == "version" and len(entry) == 2 and isinstance(entry[1], int):
            continue
        if entry[0] != "lib" or any(not isinstance(x, list) or not x for x in entry[1:]):
            raise LcscError(f"{path}: malformed library entry")
        fields = {}
        for key in ("name", "type", "uri"):
            values = list(find_all(entry, key))
            if len(values) != 1 or len(values[0]) != 2 or not isinstance(values[0][1], str) or not values[0][1]:
                raise LcscError(f"{path}: missing or invalid {key}")
            fields[key] = values[0][1]
        name = fields["name"]
        if name in names:
            raise LcscError(f"{path}: duplicate nickname {name!r}")
        names.add(name)
        if name == nick:
            target = fields["uri"].rstrip("/\\")
            if fields["type"] != "KiCad" or target not in (uri, str(path.parent / uri.split("/", 1)[1])):
                raise LcscError(f"{path}: {nick!r} already points to {target!r}. Choose another --lib")
            if find(entry, "disabled") is not None:
                raise LcscError(f"{path}: {nick!r} is disabled")
    if nick in names:
        return None
    return _insert(original, [Sym("lib"), [Sym("name"), nick], [Sym("type"), "KiCad"], [Sym("uri"), uri],
                              [Sym("options"), ""], [Sym("descr"), "Parts imported from LCSC/EasyEDA"]])


def _symbol_update(path: Path, node: list) -> bytes | None:
    original = _read_tree(path, "kicad_symbol_lib") if path.exists() else (
        [Sym("kicad_symbol_lib"), [Sym("version"), 20251024], [Sym("generator"), "kicad_symbol_editor"],
         [Sym("generator_version"), "10.0"]], "", 0)
    symbols = {}
    for symbol in find_all(original[0], "symbol"):
        if len(symbol) < 2 or not isinstance(symbol[1], str) or not symbol[1] or symbol[1] in symbols:
            raise LcscError(f"{path}: invalid or duplicate symbol name")
        symbols[symbol[1]] = symbol
    if node[1] in symbols:
        if symbols[node[1]] != loads(dumps(node)):
            raise LcscError(f"{path}: symbol {node[1]!r} differs. Choose another --lib to keep both")
        return None
    return _insert(original, node)


def _save(path: Path, data: bytes) -> None:
    """Replace a complete file at once, including on an interrupted download or a full disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.close()
            if path.exists():
                shutil.copymode(path, tmp.name)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


# --------------------------------------------------------------------------- import


def _step_by_id(uuid: str) -> bytes:
    comp = fetch_component(uuid)
    try:
        info = json.loads(comp.get("dataStr") or "{}")
    except ValueError:
        info = {}
    model_id = (info.get("model") if isinstance(info, dict) else None) or comp.get("3d_model_uuid")
    if not model_id:
        raise LcscError("no model id")
    return fetch_model(model_id)


def fetch_step(attrs: dict) -> bytes:
    """Some devices have only a title, or refer to a model UUID that has since changed."""
    uuid = attrs.get("3D Model")
    title = attrs.get("3D Model Title")
    if uuid:
        try:
            return _step_by_id(uuid)
        except LcscError:
            if not title:
                raise
            replacement = find_model(title)
            if replacement == uuid:
                raise
            return _step_by_id(replacement)
    if not title:
        raise NotInLibrary("no 3D model listed")
    return _step_by_id(find_model(title))


def part_model(attrs: dict, path: str) -> tuple:
    step = fetch_step(attrs)
    model = model_from_transform(path, attrs.get("3D Model Transform", ""), step_extent(step))
    return step, model


def package_name(name: str, code: str) -> str:
    """Different parts can share a package name but have different models."""
    return sane_name(name, maxlen=120 - len(code) - 1) + "_" + code


def build_part(code: str, fp_lib: str, model_path, with_3d: bool = True, dev: dict | None = None,
               footprint_name=None) -> dict:
    """Fetch and convert one LCSC part, nothing written to disk.
    model_path(fp_name) -> path string stored in the footprint for its STEP model."""
    code = code.strip().upper()
    dev = dev or fetch_device(code)
    attrs = {k: ("" if v is None else str(v)) for k, v in (dev.get("attributes") or {}).items()}
    sym_uuid, fp_uuid = attrs.get("Symbol"), attrs.get("Footprint")
    if not sym_uuid or not fp_uuid:
        raise LcscError(f"{code}: device has no symbol/footprint")
    mpn = attrs.get("Manufacturer Part") or code
    sym_name = sane_name(mpn) or code
    sym_doc = _doc(fetch_component(sym_uuid), "sym")
    fp_comp = fetch_component(fp_uuid)
    fp_doc = _doc(fp_comp, "fp")
    fp_name = sane_name(fp_comp.get("display_title") or fp_doc.title) or code
    if footprint_name:
        fp_name = footprint_name(fp_name)

    fp = convert_footprint(fp_doc, L.LayerMap(), FpOptions(), name=fp_name)
    fp.descr = f"{fp_name} (LCSC {code})"
    step, model_note = None, ""
    has_3d = bool(attrs.get("3D Model") or attrs.get("3D Model Title"))
    status = "skipped"
    if with_3d and has_3d:
        try:
            step, model = part_model(attrs, model_path(fp_name))
            fp.models = [model]
            status = "added"
        except (LcscError, ValueError, OSError) as e:
            status, model_note = "failed", f"STEP unavailable ({e})"
    elif with_3d:
        status, model_note = "missing", "No 3D model listed for this part"

    ls = convert_symbol(sym_doc, sym_name)
    ls.ref_prefix = re.sub(r"[?\d]+$", "", attrs.get("Designator") or "") or ls.ref_prefix
    value = resolve_value(attrs, {}, mpn) or mpn
    desc = attrs.get("Description") or ""
    if not desc or desc.startswith("="):
        desc = " ".join(attrs.get(k) for k in ("LCSC Part Name", "Supplier Footprint") if attrs.get(k)) or mpn
    ds = attrs.get("Datasheet", "")
    extra = dict(part_fields(attrs), LCSC=code)
    extra["ki_keywords"] = " ".join(x for x in (code, mpn, attrs.get("Supplier Footprint", "")) if x)
    node = lib_symbol_sexp(ls, None, value, f"{fp_lib}:{fp_name}", ds if not ds.startswith("=") else "", desc, extra)
    choice = choose(attrs, ls, sym_doc)
    std = stock_symbol(attrs, ls, node, sym_doc, choice) if choice else None
    return {"code": code, "mpn": mpn, "ls": ls, "node": std or node, "node_easyeda": node, "value": value,
            "stock": f"{choice[0]}:{choice[1]}" if std else "", "sym_name": sym_name,
            "fp": fp, "fp_name": fp_name, "step": step, "model_note": model_note, "model_status": status,
            "attrs": attrs, "has_3d": has_3d}


def _footprint_update(path: Path, step_path: Path, model_uri: str, part: dict) -> bytes | None:
    node = footprint_lib_sexp(part["fp"])
    text = dumps(node) + "\n"
    if not path.exists():
        return text.encode()
    original = _read_tree(path, "footprint")
    old, new = original[0], loads(text)
    if old == new:
        return None
    # A missing download or --no-3d must not remove a working model. A later import may add one.
    def bare(tree):
        return [x for x in tree if not (isinstance(x, list) and x[0] == "model")]
    if bare(old) == bare(new):
        models = list(find_all(old, "model"))
        if not models and part["step"]:
            return _insert(original, find(node, "model"))
        if (not part["step"] and len(models) == 1 and models[0][1:2] == [model_uri]
                and step_path.is_file()):
            part["model_status"] = "preserved"
            return None
    raise LcscError(f"{path}: footprint differs. Choose another --lib to keep both")


@contextmanager
def _project_lock(root):
    """Cover the full read/modify/write cycle, including selection of a free footprint name."""
    if os.name == "nt":
        import hashlib
        import msvcrt
        key = hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()
        os.makedirs(CACHE, exist_ok=True)
        with open(os.path.join(CACHE, key + ".lock"), "a+b") as lock:
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            yield
    else:
        import fcntl
        fd = os.open(root, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def import_part(code: str, proj_dir: str, lib: str = LIB, with_3d: bool = True, log=print,
                clipboard: bool = True) -> dict:
    _check_lib(lib)
    code = code.strip().upper()
    root = Path(proj_dir).resolve()
    with _project_lock(root):
        return _import_part(code, root, lib, with_3d, log, clipboard)


def _import_part(code, root, lib, with_3d, log, clipboard):
    pretty = root / f"{lib}.pretty"
    symbols = root / f"{lib}.kicad_sym"

    def footprint_name(name):
        # Parts sharing a package can use different STEP files and transforms.
        path = pretty / f"{name}.kicad_mod"
        if path.exists():
            descr = find(_read_tree(path, "footprint")[0], "descr")
            owner = re.search(r"\(LCSC (C[0-9]+)\)$", descr[1]) if descr and len(descr) == 2 else None
            if owner and owner[1] != code:
                return package_name(name, code)
        return name

    def model_path(name):
        return f"${{KIPRJMOD}}/{lib}.3dshapes/{name}.step"

    p = build_part(code, lib, model_path, with_3d, footprint_name=footprint_name)
    fp_name = p["fp_name"]
    footprint = pretty / f"{fp_name}.kicad_mod"
    step = root / f"{lib}.3dshapes" / f"{fp_name}.step"
    # Check every target before changing any of them. Publish the tables last.
    updates = {}
    if p["step"]:
        if step.exists():
            if step.read_bytes() != p["step"]:
                raise LcscError(f"{step}: STEP file differs. Choose another --lib to keep both")
            p["model_status"] = "preserved"
        else:
            updates[step] = p["step"]
    updates[footprint] = _footprint_update(footprint, step, model_path(fp_name), p)
    updates[symbols] = _symbol_update(symbols, p["node"])
    for kind, target in (("sym", symbols), ("fp", pretty)):
        path = root / f"{kind}-lib-table"
        updates[path] = _table_update(path, kind, lib, "${KIPRJMOD}/" + target.name)
    clip = clipboard_snippet(p["ls"], p["node"], lib, p["value"], code) if clipboard else None
    for path, data in updates.items():
        if data is not None:
            _save(path, data)

    status = p["model_status"]
    sym_id, fp_id = f"{lib}:{p['sym_name']}", f"{lib}:{fp_name}"
    warnings = [p["model_note"]] if p["model_note"] else []
    if log:
        log(f"{code}: {p['mpn']} -> {sym_id} / {fp_id}  [STEP {status}]")
        for warning in warnings:
            log(f"{code}: warning: {warning}")
    return {"code": code, "mpn": p["mpn"], "value": p["value"], "stock": p["stock"],
            "symbol": sym_id, "footprint": fp_id, "symbol_path": str(symbols), "footprint_path": str(footprint),
            "model_status": status, "model_path": str(step) if status in ("added", "preserved") else None,
            "warnings": warnings, "clipboard": clip}


_PT = re.compile(rb"#(\d+)\s*=\s*CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*([-\d.Ee+]+)\s*,\s*([-\d.Ee+]+)\s*,\s*([-\d.Ee+]+)\s*\)")
_VX = re.compile(rb"VERTEX_POINT\s*\(\s*'[^']*'\s*,\s*#(\d+)\s*\)")


def step_extent(step: bytes):
    """(centre x, centre y, bottom z) of a STEP model in its own frame (mm), from its B-rep vertices; None if unknown.
    The vertex box matches the size EasyEDA stores in "3D Model Transform" (checked on headers and a USB-C)."""
    pts = {m.group(1): m.groups()[1:] for m in _PT.finditer(step)}
    v = [tuple(map(float, pts[i])) for i in _VX.findall(step) if i in pts]
    if not v:
        return None
    xs, ys, zs = zip(*v)
    return ((max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2, min(zs))


def model_from_transform(path: str, transform: str, extent=None, rz_sign: float = -1.0) -> Model3D:
    """EasyEDA "3D Model Transform" = sizeX, sizeY, -, rotation, -, -, offX, offY, offZ (mil, degrees).
    EasyEDA centres the model's box on the footprint and stands its bottom on the board, then applies the offsets;
    KiCad uses the STEP's own origin, so `extent` (step_extent of the file) moves it there. Rotation has the
    opposite sense in KiCad (checked on SOT-23)."""
    t = [float(x) for x in re.split(r"[,\s]+", (transform or "").strip()) if x] + [0.0] * 9
    rz = rz_sign * t[3]
    ox, oy, oz = t[6] * 0.0254, t[7] * 0.0254, t[8] * 0.0254
    if extent:
        cx, cy, z0 = extent
        a = math.radians(rz)  # KiCad rotates the model about its origin before offsetting it
        ox -= cx * math.cos(a) - cy * math.sin(a)
        oy -= cx * math.sin(a) + cy * math.cos(a)
        oz -= z0
    return Model3D(path, offset=(r4(ox), r4(oy), r4(oz)), rotate=(0.0, 0.0, r4(rz)))


# --------------------------------------------------------------------------- clipboard


def clipboard_snippet(ls, lib_node: list, lib: str, value: str, code: str) -> str:
    """Eeschema clipboard content (same layout eeschema itself copies): lib_symbols + one symbol."""
    full = f"{lib}:{lib_node[1]}"
    libdef = [Sym("symbol"), full] + lib_node[2:]
    uid = stable_uuid("lcsc-paste", code)

    def prop(name, val, y, hide=False):
        n = [Sym("property"), name, val, [Sym("at"), 0, r4(y), 0]]
        if hide:
            n.append([Sym("hide"), YES])
        return n + [[Sym("show_name"), NO], [Sym("do_not_autoplace"), NO], effects()]

    bb = ls.bbox.get(1, (-5, -5, 5, 5))
    props = {}
    for x in lib_node:
        if isinstance(x, list) and x and str(x[0]) == "property":
            props[x[1]] = x[2]
    inst = [Sym("symbol"), [Sym("lib_id"), full], [Sym("at"), 0, 0, 0], [Sym("unit"), 1], [Sym("body_style"), 1],
            [Sym("exclude_from_sim"), NO], [Sym("in_bom"), YES], [Sym("on_board"), YES], [Sym("in_pos_files"), YES],
            [Sym("dnp"), NO], [Sym("uuid"), uid],
            prop("Reference", f"{ls.ref_prefix}?", -bb[3] * U - 1.27),
            prop("Value", value, -bb[1] * U + 1.27)]
    for k, v in props.items():
        if k not in ("Reference", "Value") and not k.startswith("ki_"):
            inst.append(prop(k, v, 0, hide=True))
    # A stock symbol can split pins across different units than EasyEDA. Include unit 1 and common pins.
    units = [u for u in find_all(lib_node, "symbol") if re.search(r"_[01]_[01]$", u[1])]
    numbers = {n[1] for unit in units for pin in find_all(unit, "pin") for n in find_all(pin, "number") if n[1]}
    for p in sorted(numbers):
        inst.append([Sym("pin"), p, [Sym("uuid"), stable_uuid(uid, p)]])
    return dumps([Sym("lib_symbols"), libdef]) + "\n" + dumps(inst) + "\n"


def copy_to_clipboard(text: str) -> bool:
    system = platform.system()
    cmds = {"Darwin": [["pbcopy"]], "Windows": [["clip"]]}.get(
        system, [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]])
    for c in cmds:
        try:
            subprocess.run(c, input=text.encode("utf-8"), check=True, capture_output=True)
            return True
        except (OSError, subprocess.CalledProcessError):
            continue
    return False


class _JsonParser(argparse.ArgumentParser):
    def error(self, message):
        raise LcscError(message)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = _JsonParser if "--json" in argv else argparse.ArgumentParser
    ap = parser(prog="epro2kicad.lcsc", description=__doc__.split("\n\n")[0])
    ap.add_argument("codes", nargs="+", help="LCSC part numbers, e.g. C2040")
    ap.add_argument("-p", "--project", help="existing folder or .kicad_pro file (default: current / parents)")
    ap.add_argument("--lib", default=LIB, help=f"library nickname (default {LIB})")
    ap.add_argument("--no-3d", action="store_true", help="skip the STEP model")
    ap.add_argument("--no-clipboard", action="store_true")
    ap.add_argument("--json", action="store_true", help="print one JSON report and leave the clipboard alone")
    try:
        a = ap.parse_args(argv)
        _check_lib(a.lib)
        if a.project is None:
            proj_dir = find_project(".")
        else:
            target = Path(a.project).expanduser().resolve()
            if target.is_file() and target.suffix.lower() == ".kicad_pro":
                target = target.parent
            if not target.is_dir():
                raise LcscError(f"{target}: expected an existing folder or .kicad_pro file")
            proj_dir = str(target)
    except (LcscError, OSError) as e:
        if "--json" in argv:
            print(json.dumps({"ok": False, "error": str(e), "parts": []}))
        else:
            print(e, file=sys.stderr)
        return 2
    clips, parts, rc = [], [], 0
    for code in a.codes:
        code = code.strip().upper()
        try:
            r = import_part(code, proj_dir, a.lib, with_3d=not a.no_3d, log=None if a.json else print,
                            clipboard=not (a.json or a.no_clipboard))
            clip = r.pop("clipboard")
            if clip:
                clips.append(clip)
            parts.append(dict(r, ok=True))
        except (LcscError, OSError, ValueError, KeyError, TypeError, IndexError) as e:
            parts.append({"ok": False, "code": code, "error": str(e)})
            if not a.json:
                print(f"{code}: {e}", file=sys.stderr)
            rc = 1
    if a.json:
        print(json.dumps({"ok": not rc, "project": proj_dir, "library": a.lib, "parts": parts}))
    if clips:
        # several parts: paste them as one group (offset so they do not overlap)
        text = clips[0] if len(clips) == 1 else _merge_clips(clips)
        if copy_to_clipboard(text):
            print("Symbol copied - press Ctrl+V / Cmd+V in the schematic editor to place it.")
        else:
            print("(clipboard tool not found; the parts are in the project library - press A and type the C-number)")
    return rc


def _merge_clips(clips: list[str]) -> str:
    libs, insts = [], []
    for i, c in enumerate(clips):
        trees = loads("(x " + c + ")")[1:]
        libs += trees[0][1:]
        inst = trees[1]
        for x in inst:
            if isinstance(x, list) and x and str(x[0]) == "at":
                x[1] = r4(i * 15.24)
        insts.append(inst)
    return dumps([Sym("lib_symbols")] + libs) + "\n" + "\n".join(dumps(x) for x in insts) + "\n"


if __name__ == "__main__":
    sys.exit(main())
