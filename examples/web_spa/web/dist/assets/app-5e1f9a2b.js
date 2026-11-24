// The front end: one live channel (std.web's charmi.live) and one POST.  Its types are web/src/api.ts.
const show = (c) => { document.getElementById("count").textContent = c.count; };
charmi.live("/api/events", show, () => fetch("/api/count").then((r) => r.json()).then(show));
document.getElementById("click").onclick = () => fetch("/api/click", { method: "POST" });
