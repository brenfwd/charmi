// The front end: one live channel (std.web's charmi.live) and one POST.  Its types are web/src/api.ts.
const show = (c) => { document.getElementById("count").textContent = c.count; };
charmi.live("/api/events", show, () => fetch("/api/count").then((r) => r.json()).then(show));
// web.Update.Prompt: a new build waits until the user taps update (nothing reloads mid-click-streak).
addEventListener("charmi:update-ready", () => { document.getElementById("update").hidden = false; });
document.getElementById("update").onclick = () => charmi.update();
document.getElementById("click").onclick = () => fetch("/api/click", { method: "POST" });
