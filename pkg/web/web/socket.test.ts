// The browser side of web.socket (`connect` in web.CLIENT_TS, checked in as charmi.ts) against a fake WebSocket:
// typed send and async iteration, sends kept until open, a reconnect after a dropped connection, and the end of the
// loop on a close the server meant.  Run by tests/unit/test_web_socket_client.py (`bun test`).
import { expect, test } from "bun:test";

class FakeSocket {
  static all: FakeSocket[] = [];
  readyState = 0;
  protocol = "";
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onclose: ((e: { code: number; reason: string }) => void) | null = null;
  constructor(public url: string, public protocols: string[]) { FakeSocket.all.push(this); }
  send(text: string) { this.sent.push(text); }
  close(code: number, reason: string) { this.drop(code, reason); }
  // the server's side
  accept() { this.readyState = 1; this.onopen?.(); }
  say(m: unknown) { this.onmessage?.({ data: JSON.stringify(m) }); }
  drop(code: number, reason = "") { this.readyState = 3; this.onclose?.({ code, reason }); }
}

const g = globalThis as any;
g.WebSocket = FakeSocket;
g.location = { href: "https://app.example/chat" };
// reconnect waits run at once: the test counts dials, it does not wait for them
g.setTimeout = (f: () => void) => { f(); return 0; };

const { connect } = await import("./charmi.ts");

interface Say { text: string }
interface Said { who: string; text: string }
interface Chat { send: Say; recv: Said }

test("a typed socket: sends kept until open, messages by async iteration, the end on a meant close", async () => {
  FakeSocket.all = [];
  const closes: { code: number; reason: string; reconnecting: boolean }[] = [];
  const s = connect<Chat>("/ws/lobby", { protocols: ["chat.v1"] });
  s.onclose = (c) => closes.push(c);
  expect(FakeSocket.all[0].url).toBe("wss://app.example/ws/lobby");
  expect(FakeSocket.all[0].protocols).toEqual(["chat.v1"]);
  s.send({ text: "early" });
  FakeSocket.all[0].accept();
  expect(FakeSocket.all[0].sent).toEqual(['{"text":"early"}']);
  FakeSocket.all[0].say({ who: "ann", text: "hi" });
  // a dropped connection (1006) is dialled again; what was sent meanwhile goes on the new one
  FakeSocket.all[0].drop(1006);
  s.send({ text: "while away" });
  expect(FakeSocket.all.length).toBe(2);
  FakeSocket.all[1].accept();
  expect(FakeSocket.all[1].sent).toEqual(['{"text":"while away"}']);
  FakeSocket.all[1].say({ who: "bob", text: "back" });
  FakeSocket.all[1].drop(4001, "room is full");
  const got: Said[] = [];
  for await (const m of s) got.push(m);
  expect(got).toEqual([{ who: "ann", text: "hi" }, { who: "bob", text: "back" }]);
  expect(closes).toEqual([
    { code: 1006, reason: "", reconnecting: true },
    { code: 4001, reason: "room is full", reconnecting: false },
  ]);
  expect(FakeSocket.all.length).toBe(2);
  expect(() => s.send({ text: "late" })).toThrow();
});

test("close() ends the loop and never reconnects", async () => {
  FakeSocket.all = [];
  const s = connect<Chat>("/ws/lobby");
  FakeSocket.all[0].accept();
  s.close();
  const got: Said[] = [];
  for await (const m of s) got.push(m);
  expect(got).toEqual([]);
  expect(FakeSocket.all.length).toBe(1);
});
