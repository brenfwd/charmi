// The TypeScript side of the std.wire.typescript differential test (tests/unit/test_wire_typescript.py, which
// generates codec.ts and vectors.txt from tests/wire_ts/codec.charmi next to this file, then runs `bun test`).
// Each sample decodes from std.wire's bytes to the value below and encodes back to the same bytes; the values and
// broken inputs in OUT go back to the Charmi decoder, which must agree byte for byte and error for error.
import { expect, test } from "bun:test";
import { readFileSync, writeFileSync } from "node:fs";
import { Frames, Listed, Msg, WireError } from "./codec.ts";

const hex = (b: Uint8Array): string => Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
const bytes = (h: string): Uint8Array => Uint8Array.from(h.match(/../g) ?? [], (x) => parseInt(x, 16));
const text = (s: string): Uint8Array => new TextEncoder().encode(s);

const vectors = new Map(
  readFileSync(new URL("./vectors.txt", import.meta.url), "utf8")
    .trim()
    .split("\n")
    .map((l) => l.split(" ") as [string, string]),
);
const point = (x: number, y: number) => ({ x, y });

// The values tests/wire_ts/codec.charmi encodes.
const SAMPLES: Record<string, Msg> = {
  numbers: {
    Numbers: {
      a: 255, b: -128, c: 0xbeef, d: -12345, e: 0xdeadbeef, f: -1,
      g: -(2n ** 63n), h: 2n ** 64n - 1n, k: -1234567890123n, m: 2n ** 63n - 1n, n: 0x0102030405060708n,
      small: 16383, size: 1000000, r: 1.5, s: -2.25, flag: true,
    },
  },
  texts: {
    Texts: {
      plain: "hello, wire", wide: "hé😀", scalars: "añ😀", blob: Uint8Array.of(0, 1, 0x7f),
      decimal: text("twelve bytes"), c: text("nul-ended"), raw: Uint8Array.of(1, 2, 3, 4), tail: text("the rest"),
    },
  },
  shapes: {
    Shapes: {
      mood: "Wild", mood_v: "Loud", level: "Low", maybe: 70000, none: null, point: point(-300, 9),
      boxed: point(5, 6), pair: [point(1, 2), point(3, 4)], counts: [0, 128, 0xffffffff],
      points: [point(-1, 0x01020304), point(32767, 0)],
    },
  },
};

test("std.wire's bytes decode to the values and the values encode to std.wire's bytes", () => {
  for (const [name, value] of Object.entries(SAMPLES)) {
    const want = vectors.get(name)!;
    expect(Msg.decodePacket(bytes(want))).toEqual(value);
    expect(hex(Msg.encodePacket(value))).toBe(want);
  }
});

test("a list std.wire only encodes reads back in TypeScript", () => {
  const listed = { xs: [-1, 0, 2147483647], ps: [point(-1, 0x01020304), point(32767, 0)] };
  expect(hex(Listed.encodePacket(listed))).toBe(vectors.get("listed")!);
  expect(Listed.decodePacket(bytes(vectors.get("listed")!))).toEqual(listed);
});

test("frames: the length in front, null while one is still arriving, refused under `min`", () => {
  const frame = Frames.frame(text("framed"));
  expect(hex(frame)).toBe(vectors.get("frame")!);
  expect(Frames.next(frame)).toEqual({ body: text("framed"), end: 8 });
  expect(Frames.next(frame.subarray(0, 5))).toBeNull();
  expect(() => Frames.next(Uint8Array.of(0, 0))).toThrow(WireError);
});

const refusal = (f: () => unknown): string => {
  try {
    f();
  } catch (e) {
    if (e instanceof WireError) return `${e.kind} ${e.field}`;
    throw e;
  }
  return "accepted";
};

test("encode refuses what std.wire refuses, naming the field", () => {
  const n = (SAMPLES.numbers as { Numbers: object }).Numbers;
  expect(refusal(() => Msg.encodePacket({ Numbers: { ...n, a: 256 } } as Msg))).toBe("OutOfRange Numbers.a");
  expect(refusal(() => Msg.encodePacket({ Numbers: { ...n, small: 16384 } } as Msg))).toBe("VarIntTooLong Numbers.small");
  const t = (SAMPLES.texts as { Texts: object }).Texts;
  expect(refusal(() => Msg.encodePacket({ Texts: { ...t, wide: "1234567" } } as Msg))).toBe("TooLong Texts.wide");
  expect(refusal(() => Msg.encodePacket({ Texts: { ...t, c: text("a\0b") } } as Msg))).toBe("Invalid Texts.c");
});

// What the Charmi decoder checks: values only TypeScript encoded (bytes back unchanged) and broken inputs
// (`error Kind field`, as the TypeScript decoder refuses them).
test("values and broken inputs for the Charmi side", () => {
  const n = (SAMPLES.numbers as { Numbers: Record<string, unknown> }).Numbers;
  const t = (SAMPLES.texts as { Texts: Record<string, unknown> }).Texts;
  const s = (SAMPLES.shapes as { Shapes: Record<string, unknown> }).Shapes;
  const values: Msg[] = [
    { Numbers: { ...n, a: 0, b: 0, f: 2147483647, g: 0n, h: 0n, k: 63n, m: -1n, small: 0, flag: false } } as Msg,
    { Texts: { ...t, plain: "", wide: "", scalars: "", blob: new Uint8Array(), c: new Uint8Array(), tail: new Uint8Array() } } as Msg,
    { Shapes: { ...s, maybe: null, none: point(7, 8), mood: "Calm", level: "High", points: [] } } as Msg,
  ];
  const cases: { hex: string; want: string }[] = values.map((v) => {
    const h = hex(Msg.encodePacket(v));
    expect(Msg.decodePacket(bytes(h))).toEqual(v);
    return { hex: h, want: h };
  });
  const numbers = vectors.get("numbers")!;
  const texts = vectors.get("texts")!;
  const shapes = vectors.get("shapes")!;
  const broken = [
    numbers.slice(0, -4), // cut inside `s`
    numbers.slice(0, -2) + "02", // a bool of 2
    numbers + "00", // a byte after the packet
    "09", // no packet has id 9
    "8100", // an overlong packet id
    shapes.slice(0, 2) + "05" + shapes.slice(4), // no Mood is 5
    texts.slice(0, 6) + "ff" + texts.slice(8), // not UTF-8
    texts.slice(0, 2) + "29" + texts.slice(4), // 41 bytes, over `max = 40`
  ];
  for (const h of broken) cases.push({ hex: h, want: `error ${refusal(() => Msg.decodePacket(bytes(h)))}` });
  writeFileSync(new URL("./out.json", import.meta.url), JSON.stringify(cases));
});
