"""Turn a `playwright codegen --target python` recording into ERP Autoflow steps.

  python tools/steps_from_codegen.py data/recordings/style_entry.py                       # prints the steps (JSON)
  python tools/steps_from_codegen.py rec.py --map "ACM-100001={po_number}" --map "Red={colour}"
  python tools/steps_from_codegen.py rec.py --into site/erp_adapter.json --section entry --wrap lines=4-12 --wrap sizes=7-8

--map VALUE=TEMPLATE  every typed text equal to VALUE (or a row/locator text equal to it) becomes TEMPLATE, e.g. the PO number you
                      typed while recording becomes {po_number}, a size label becomes {size_name}. Use the example PDF's values.
--base-url URL        a goto to this address (or below it) becomes {base_url}/... ; default: the first goto's origin.
--wrap NAME=A-B       wrap output steps A..B (1-based, as numbered in the printed listing) in a for_each over `lines` or `sizes`.
                      Wrap the inner loop first (sizes), then the outer one (lines): numbers refer to the ORIGINAL listing.
--into FILE --section S   write the steps into that adapter file as S (login | open_new | entry | readback.steps); the file is
                      backed up to FILE.bak first. Without --into nothing is written except the printed result.

Locators become Playwright selector strings (role=button[name="STYLE"], text="LIST", internal:label="User"i, ... >> ...), which the
adapter passes to page.locator(). Things the converter cannot translate are listed as WARNINGS and left out: read them.
Passwords: a fill into a password field is replaced by {env.ERP_PASSWORD}, and a fill whose locator mentions user/login/email by {env.ERP_USER}.
"""
import argparse
import ast
import json
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urlparse


def _q(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Conv:
    def __init__(self, maps, base_url=None):
        self.maps = maps
        self.base = base_url
        self.steps = []
        self.warnings = []
        self.src = []            # source line number of each step

    # ---------------------------------------------------------- values
    def val(self, s, sub=True):
        """Mapped text. Exact match first; inside locator texts (sub=True) a mapped value anywhere in the text is replaced too,
        so a row recorded as "ACM-100001 StyleAdd View" becomes "{po_number} StyleAdd View"."""
        if s in self.maps:
            return self.maps[s]
        if sub:
            for k in sorted(self.maps, key=len, reverse=True):
                if k and k in s:
                    s = s.replace(k, self.maps[k])
        return s

    # ---------------------------------------------------------- locator chain -> selector
    def selector(self, node):
        """node: an ast expression made of page.<locator-call>(...).<locator-call>(...)  ->  selector string."""
        parts = []
        while isinstance(node, ast.Call) or isinstance(node, ast.Attribute):
            if isinstance(node, ast.Attribute):          # .first / .last
                if node.attr in ("first", "last"):
                    parts.append("nth=0" if node.attr == "first" else "nth=-1")
                    node = node.value
                    continue
                break
            f = node.func
            if not isinstance(f, ast.Attribute):
                break
            args = [self._const(a) for a in node.args]
            kw = {k.arg: self._const(k.value) for k in node.keywords}
            parts.append(self._one(f.attr, args, kw))
            node = f.value
        if not (isinstance(node, ast.Name)):
            raise ValueError("unsupported locator")
        parts.reverse()
        if not parts or any(p is None for p in parts):
            raise ValueError("unsupported locator")
        return " >> ".join(parts)

    def _const(self, n):
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "compile":
            raise ValueError("regular-expression locators are not supported")
        raise ValueError("non-literal argument")

    def _one(self, name, a, kw):
        ex = kw.get("exact")
        i = "" if ex else "i"
        if name == "get_by_role":
            role = a[0]
            s = f"role={role}"
            if "name" in kw:
                s += f"[name={_q(self.val(kw['name']))}{'s' if ex else 'i'}]"
            if kw.get("checked") is not None:
                s += f"[checked={str(kw['checked']).lower()}]"
            return s
        if name == "get_by_text":
            return f"internal:text={_q(self.val(a[0]))}{'s' if ex else 'i'}"
        if name == "get_by_label":
            return f"internal:label={_q(self.val(a[0]))}{'s' if ex else 'i'}"
        if name == "get_by_placeholder":
            return f"internal:attr=[placeholder={_q(self.val(a[0]))}{'s' if ex else 'i'}]"
        if name == "get_by_test_id":
            return f"internal:testid=[data-testid={_q(a[0])}s]"
        if name == "get_by_title":
            return f"internal:attr=[title={_q(self.val(a[0]))}{'s' if ex else 'i'}]"
        if name == "get_by_alt_text":
            return f"internal:attr=[alt={_q(self.val(a[0]))}{'s' if ex else 'i'}]"
        if name == "locator":
            return str(a[0]) if a else None
        if name == "filter":
            if "has_text" in kw:
                return f"internal:has-text={_q(self.val(kw['has_text']))}i"
            if "has_not_text" in kw:
                return f"internal:has-not-text={_q(kw['has_not_text'])}i"
            return None
        if name == "nth":
            return f"nth={a[0]}"
        if name == "frame_locator":
            return f"{a[0]} >> internal:control=enter-frame"
        if name in ("first", "last"):
            return "nth=0" if name == "first" else "nth=-1"
        return None

    # ---------------------------------------------------------- statements
    def add(self, step, line):
        self.steps.append(step)
        self.src.append(line)

    def warn(self, line, text):
        self.warnings.append(f"line {line}: {text}")

    def feed(self, code):
        for no, raw in enumerate(code.splitlines(), 1):
            ln = raw.strip()
            if not ln or ln.startswith(("#", "import ", "from ", "def ", "with sync_playwright", "browser", "context", "page = ", "playwright", "run(")):
                continue
            if ln.startswith(("with page", "with ")):
                self.warn(no, f"`{ln}` (pop-up window / waiting block) is not supported: do this part by hand")
                continue
            if re.match(r"^(page\d*|popup\w*) = ", ln) or ln.startswith(("context.close", "browser.close")):
                continue
            if ln.startswith("page.pause"):
                continue
            try:
                tree = ast.parse(ln)
            except SyntaxError:
                self.warn(no, f"could not read `{ln}`")
                continue
            if not tree.body or not isinstance(tree.body[0], ast.Expr):
                continue
            call = tree.body[0].value
            try:
                self._stmt(call, no, ln)
            except (ValueError, IndexError, KeyError) as e:
                self.warn(no, f"`{ln}` not translated ({e})")

    def _stmt(self, call, no, ln):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            self.warn(no, f"`{ln}` not translated")
            return
        meth = call.func.attr
        target = call.func.value
        args = [self._const(a) if isinstance(a, ast.Constant) else a for a in call.args]
        kw = {k.arg: (k.value.value if isinstance(k.value, ast.Constant) else None) for k in call.keywords}
        if isinstance(target, ast.Name) and meth == "goto":
            url = args[0]
            if self.base is None:
                u = urlparse(url)
                self.base = f"{u.scheme}://{u.netloc}" if u.netloc else ""
            rel = url[len(self.base):] if self.base and url.startswith(self.base) else None
            self.add({"do": "goto", "url": "{base_url}" + rel if rel is not None else url}, no)
            return
        if isinstance(target, ast.Name) and meth == "wait_for_timeout":
            self.add({"do": "sleep", "ms": int(args[0])}, no)
            return
        if isinstance(target, ast.Name) and meth == "once" and args and args[0] == "dialog":
            body = ast.unparse(call.args[1]) if len(call.args) > 1 else ""
            self.add({"do": "dialog", "action": "dismiss" if "dismiss" in body else "accept"}, no)
            return
        if isinstance(target, ast.Name) and meth in ("wait_for_load_state", "wait_for_url", "set_default_timeout"):
            return
        if isinstance(target, ast.Name) and meth == "wait_for_selector":
            self.add({"do": "wait", "selector": args[0]}, no)
            return
        # expect(locator).to_...()
        if isinstance(target, ast.Call) and isinstance(target.func, ast.Name) and target.func.id == "expect":
            sel = self.selector(target.args[0])
            if meth == "to_be_visible":
                self.add({"do": "wait", "selector": sel}, no)
            elif meth in ("to_contain_text", "to_have_text") and args:
                self.add({"do": "expect_text", "selector": sel, "contains": self.val(args[0])}, no)
            else:
                self.warn(no, f"`{ln}` assertion not translated")
            return
        sel = self.selector(target)
        if meth in ("click", "dblclick"):
            if meth == "dblclick":
                self.warn(no, "double click recorded as a single click: check it")
            step = {"do": "click", "selector": sel}
            if re.search(r"save|submit|confirm|finish|\bpost\b", sel, re.I):
                step["commit"] = True
                self.warn(no, f"`{sel}` looks like the Save button: marked commit (practice mode stops here). Check it is the REAL Save, or fix with --commit N")
            self.add(step, no)
        elif meth in ("fill", "press_sequentially", "type"):
            v = self.val(args[0], sub=False)
            low = sel.lower()
            if "password" in low:
                v = "{env.ERP_PASSWORD}"
            elif re.search(r"user|login|e-?mail", low) and v == args[0]:
                v = "{env.ERP_USER}"
            step = {"do": "fill" if meth == "fill" else "type", "selector": sel, "value": v}
            if v == args[0] and re.search(r"\d", v) and "{env." not in v:
                self.warn(no, f"typed value {v!r} stays a fixed text; use --map {v}={{field}} if it comes from the PDF")
            self.add(step, no)
        elif meth == "press":
            key = args[0]
            if self.steps and self.steps[-1].get("selector") == sel and self.steps[-1]["do"] in ("fill", "type") and "then_press" not in self.steps[-1]:
                self.steps[-1]["then_press"] = key
            else:
                self.add({"do": "click", "selector": sel}, no)
                self.add({"do": "press", "key": key}, no)
        elif meth == "select_option":
            v = args[0] if args else kw.get("label")
            self.add({"do": "select", "selector": sel, "value": self.val(v, sub=False), "by": "label"}, no)
        elif meth in ("check", "set_checked"):
            self.add({"do": "check", "selector": sel}, no)
        elif meth == "uncheck":
            self.warn(no, "uncheck is not supported by the adapter")
        elif meth in ("hover", "focus", "blur", "scroll_into_view_if_needed"):
            return
        else:
            self.warn(no, f"`{ln}` not translated")

    def wrap(self, specs):
        """specs: list of (over, a, b) 1-based inclusive indices into self.steps (original numbering); inner ranges first."""
        spans = []
        for over, a, b in specs:
            if not (1 <= a <= b <= len(self.steps)):
                raise SystemExit(f"--wrap {over}={a}-{b} is outside 1..{len(self.steps)}")
            spans.append((over, a - 1, b - 1))
        # tag every step with its original number, wrap the smallest span first, then the spans around it
        items = [dict(s, _n=i) for i, s in enumerate(self.steps)]
        for over, a, b in sorted(spans, key=lambda t: t[2] - t[1]):
            def covered(it):
                if "_n" in it:
                    return a <= it["_n"] <= b
                return a <= it["_lo"] and it["_hi"] <= b
            pos = [i for i, it in enumerate(items) if covered(it)]
            if not pos:
                raise SystemExit(f"--wrap {over}: nothing to wrap")
            if pos != list(range(pos[0], pos[-1] + 1)):
                raise SystemExit(f"--wrap {over}={a + 1}-{b + 1} crosses another wrapped block")
            inner = items[pos[0]:pos[-1] + 1]
            lo = min(it.get("_n", it.get("_lo")) for it in inner)
            hi = max(it.get("_n", it.get("_hi")) for it in inner)
            items[pos[0]:pos[-1] + 1] = [{"do": "for_each", "over": over, "steps": inner, "_lo": lo, "_hi": hi}]

        def clean(x):
            if isinstance(x, dict):
                return {k: clean(v) for k, v in x.items() if k not in ("_n", "_lo", "_hi")}
            if isinstance(x, list):
                return [clean(v) for v in x]
            return x
        return clean(items)


def convert(code, maps=None, base_url=None):
    c = Conv(maps or {}, base_url)
    c.feed(code)
    return c


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording")
    ap.add_argument("--map", action="append", default=[], metavar="VALUE=TEMPLATE")
    ap.add_argument("--base-url")
    ap.add_argument("--wrap", action="append", default=[], metavar="lines|sizes=A-B")
    ap.add_argument("--commit", action="append", type=int, default=[], metavar="N", help="mark original step number N as the Save click")
    ap.add_argument("--into")
    ap.add_argument("--section", default="entry", choices=["login", "open_new", "entry", "readback.steps"])
    a = ap.parse_args(argv)
    maps = {}
    for m in a.map:
        k, _, v = m.partition("=")
        maps[k] = v
    code = Path(a.recording).read_text(encoding="utf-8")
    c = convert(code, maps, a.base_url)
    for n in a.commit:
        c.steps[n - 1]["commit"] = True
    if a.section != "entry":                       # only the entry form has a Save; a Login button must never stop practice runs or be treated as one
        for st in c.steps:
            st.pop("commit", None)
    elif not any(st.get("commit") for st in c.steps):
        c.warnings.append('NO step is marked as the Save click. Add --commit N (N = the step number of the Save click in the listing). '
                          "Without it the adapter is refused: practice mode would really save orders.")
    specs = []
    for w in a.wrap:
        over, _, rng = w.partition("=")
        lo, _, hi = rng.partition("-")
        specs.append((over, int(lo), int(hi)))
    out = c.wrap(specs) if specs else c.steps
    print("# steps (numbers = original listing, for --wrap):", file=sys.stderr)
    for i, st in enumerate(c.steps, 1):
        print(f"#{i:>3}  line {c.src[i - 1]:<4} {json.dumps(st, ensure_ascii=False)}", file=sys.stderr)
    for w in c.warnings:
        print("WARNING:", w, file=sys.stderr)
    if c.base:
        print(f"# base_url detected: {c.base}  (put it in the adapter as base_url; on site: \"{{env.ERP_URL}}\")", file=sys.stderr)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    if a.into:
        f = Path(a.into)
        cfg = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        if f.exists():
            shutil.copy(f, str(f) + ".bak")
        if a.section == "readback.steps":
            cfg.setdefault("readback", {})["steps"] = out
        else:
            cfg[a.section] = out
        f.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"written to {f} as {a.section} (backup: {f}.bak)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
