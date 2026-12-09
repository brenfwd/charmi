// ensureHeads (heads.js, appended to /_web/client.js) against a fake document: it adds the tags a page lacks, keeps
// their attributes, and loads nothing twice.  Run by tests/unit/test_web_heads_client.py (`bun test`).
import { expect, test } from "bun:test";

const ensureHeads = require("./heads.js") as (doc: any, html: string) => number;

class El {
  attrs: Record<string, string> = {};
  async = true;
  constructor(public tag: string) {}
  setAttribute(k: string, v: string) { this.attrs[k] = v; }
  getAttribute(k: string) { return k in this.attrs ? this.attrs[k] : null; }
}

function fakeDoc(existing: El[] = []) {
  const all = [...existing];
  const head = { appendChild: (e: El) => { all.push(e); } };
  return {
    all,
    head,
    createElement: (t: string) => new El(t),
    getElementsByTagName: (t: string) => all.filter((e) => e.tag === t),
  };
}

const script = (src: string) => { const e = new El("script"); e.setAttribute("src", src); return e; };
const HEAD = '<script src="/_errors/client.js" data-release="b&amp;1"></script>\n<link rel="x" href="/x.css">\n';

test("adds the tags the page lacks, with their attributes", () => {
  const d = fakeDoc();
  expect(ensureHeads(d, HEAD)).toBe(2);
  expect(d.all.map((e) => e.tag)).toEqual(["script", "link"]);
  expect(d.all[0].attrs).toEqual({ src: "/_errors/client.js", "data-release": "b&1" });
  expect(d.all[0].async).toBe(false);
  expect(d.all[1].attrs).toEqual({ rel: "x", href: "/x.css" });
});

test("is idempotent: a tag the page has, or an earlier run added, is not added again", () => {
  const d = fakeDoc([script("/_errors/client.js")]);
  expect(ensureHeads(d, HEAD)).toBe(1);
  expect(ensureHeads(d, HEAD)).toBe(0);
  expect(d.all.length).toBe(2);
});

test("an empty head and an inline script add nothing", () => {
  const d = fakeDoc();
  expect(ensureHeads(d, "")).toBe(0);
  expect(ensureHeads(d, "<script>1</script>")).toBe(0);
});
