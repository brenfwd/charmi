// charmi: adds the app's extension tags (the `<head>` snippets of web.ext, served after this file in
// /_web/client.js) to a page that lacks them.  A PWA's index.html names /_web/client.js itself, so its cached shell
// was never injected into; a tag whose `src` (script) or `href` (link) the document already has is left alone, so
// the server's injection and this one never load a package twice.  Tags keep their attributes (`data-release`).
function ensureHeads(doc, html) {
  var KEY = { script: "src", link: "href" };
  var added = 0;
  var tags = /<(script|link)\b([^>]*?)\/?>/gi;
  var m;
  while ((m = tags.exec(html))) {
    var name = m[1].toLowerCase();
    var attrs = readAttrs(m[2]);
    var url = attrs[KEY[name]];
    if (!url || has(doc, name, KEY[name], url)) continue;
    var el = doc.createElement(name);
    for (var a in attrs) el.setAttribute(a, attrs[a]);
    if (name === "script") el.async = false; // run in the order of the list
    (doc.head || doc.documentElement).appendChild(el);
    added++;
  }
  return added;

  function readAttrs(text) {
    var out = {};
    var re = /([^\s=\/"'>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;
    var k;
    while ((k = re.exec(text))) {
      var v = k[2] !== undefined ? k[2] : k[3] !== undefined ? k[3] : k[4] || "";
      out[k[1]] = v.replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");
    }
    return out;
  }

  function has(d, tag, key, url) {
    var all = d.getElementsByTagName(tag);
    for (var i = 0; i < all.length; i++) if (all[i].getAttribute(key) === url) return true;
    return false;
  }
}
if (typeof module !== "undefined" && module.exports) module.exports = ensureHeads;
