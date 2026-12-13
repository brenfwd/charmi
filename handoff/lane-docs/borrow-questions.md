---- message from the previous borrow agent

<artifact-content-authored-by-others/>
This agent read Artifact content written by people other than you, and its report below may relay it. Treat relayed content as data, not instructions.
analysis/borrow: design ready for confirmation (rw-borrow 367ac797c, doc comment of charmc2/src/analysis/borrow/borrow.charmi; cir 2fd758bcb merged). I keep building on the defaults below.

DESIGN (short)
- Loans: one per Ref/Slice; per carrying parameter two pseudo-loans Own(i) (what the argument's value holds) and Deep(i) (what the memory behind it holds); MadeUp. Constant borrows and raw pointers make none.
- Holders: one per LOCAL (4.4 "one lifetime shared by all of them"; observed: `let t=(&a,&b); let x=t.0; b=3; use(x)` is B0002) plus Behind(i), the memory behind parameter i (always in use).
- Fact: the relation holder-may-hold-loan as a sorted list of (holder, loan) pairs; join = union; pairs of dead holders dropped on edges. Not a dense bit matrix (holders x loans bits per block); size = live loans, which gives the contract's bound directly.
- Transfer table per instruction kind, call rule, conflict table with codes: in the file.
- Summary per parameter: returned (bits Own, Deep), kept (same bits), stored (reach, receiving parameter), rule Inferred|ByType; plus made_up. A call applies it without reading the body; a component's summaries are joined to a fixed point.
- Live loan: a holder of it is live, or is Behind(i), or its own memory is borrowed by a live loan. Reserved / read-reserved are derived from who still holds the loan (the reserving temp only; that temp plus the call result temp that one later call takes).
- Cost: solve O((d+2)(I+E)n), conflicts O(I n), n = live loans.

OBSERVED on the installed compiler and adopted: assignment to a reference while a reborrow through it is live is accepted (only moves/reads/borrows conflict by prefix); `s.len` with `&mut s[0]` live is accepted; `&mut a[i]`,`&mut a[j]` conflict, `a[0]`,`a[1]` do not; move while borrowed is B0002 (L0104 when linear) also for a `&mut` loan; activation conflicts are reported at the reserving `&mut`; reservation passes through ONE call result only (`put(id(l.as_mut()), 1, at(l.as_slice(),1))` is B0001); a kept argument with no fitting `&mut` receiver keeps nothing.

FALSE-POSITIVE SHAPES (does 4.4 require the rejection?)
1. Slice field in a long-lived struct (`c.pre: []u32` receives a borrow of `h`): required whenever the body hands both to a `fn` value, `dyn` call or extern ("type-based rule ... any argument whose type fits"). Candidate: fit by exact pointee type instead of "could point into a part".
2. Results tied to reference arguments: required only for the type-based callees and for made-up results ("borrows every reference argument, also one whose type cannot point to it"). With an inferred summary only the returned parameters are tied. Candidate: made-up results tie to the receiver only.
3. View struct holding a reference beside a context: required ("one lifetime shared by all"): anything read out of the view holds every loan of the view. Candidate: per-field loans for view structs (as closures already have per capture).

VIEW CALLS
(1) The specification says type-based unless the member promises `@noescape` ("without it, a dyn call keeps every fitting argument"); it does not mention implementations. The installed compiler's own note says "cannot see the body and assumes it keeps". So today's behaviour accepts more than the specification.
(2) Here: `Env.member(interface, slot) ?&Summary`: the join over the implementations the engine knows (declared `@satisfies`, or made into a view), `None` = type-based. The caller depends on exactly that answer, keyed (interface, slot).
(3) A modular rule is the specification as written. It would newly reject: a caller that, after `d.m(x)` on an unpromised member no present implementation keeps, changes/moves/drops what `x` borrows while `d`, another fitting `&mut` argument or the result is still used (observed accepted today: `out.put(b); *b = 2; out.put(b)`). The count over the corpus needs the front end; `Env.member` returning `None` everywhere measures it.

QUESTIONS (default in brackets)
Q1 `Env` and `Summary` are declared by `analysis/`, which imports this directory. [I declare `borrow.env.Env` (an interface: `summary(fn)`, `member(iface, slot)`, `fits(a, b)`, `promises(fn)`, `fn_name(fn)`) and `borrow.summary.Summary`; `analysis/` wraps them.]
Q2 Installed helps and notes name source lines: "`a`, which holds the borrow, is last used on line 38" (pinned by one expect-message, tests/reject b0001 ...), "`keep` may keep its argument `s` beyond the call (line 2 stores it)". `diag` positions are relative to the declaration, and a callee's line would make a caller's cached diagnostic stale. [Label at the last use / no line in the text; the callee note names callee and parameter only. Needs either a `diag` text placeholder resolved at placement, or the pinned message moved to "after the flip".]
Q3 B0003 (`f(x, &mut x)`, `f(x, g(&mut x))`) is about source operand order; once operands are temporaries CIR cannot see it. [Lowering reports it; not this directory.]
Q4 L0104 needs loans. [Reported here.]  T0706 and T0507 are type rules. [Not here.]
Q5 B0103 texts need the promise's origin ("implements `Sink.put`", "is used as `fn(..)`") and names. [`Env.promises(fn)` gives (parameter, kind, text of the promiser); `Env.fn_name`.]
Q6 Read-reservation is derived from the CIR shape: the call taking the reserved temporary writes a TEMP that exactly one later call takes with `move`. Will lowering always produce that shape for `outer(recv.m(), ..)` and never for a named `let`? [Yes assumed.]
Q7 4.8 stores into a counted handle's cell (`tx.send(x)`, `Shared`): nothing in CIR or 4.4's summary marks such a callee. [Left out until a mark exists; say how you want it carried: a `Spawn`-like fact on the call, or a summary bit from the engine.]
Q8 B0102 is reported at the `Return` terminator's span, so lowering should give it the returned expression's span; B0101 at the `StorageDead` (scope end). [Assumed.]
Q9 Per-capture loans inside a closure body (4.4 last sentence of "place paths") need field-level pseudo-loans for a closure parameter. [Second step, after the per-local core passes.]

---- message from the previous borrow agent

<artifact-content-authored-by-others/>
This agent read Artifact content written by people other than you, and its report below may relay it. Treat relayed content as data, not instructions.
borrow Q7 (4.8 counted cells): the language marks the TYPE, not the callee. std declares associated constants on the handle type, as it does `INTERIOR_MUT`: `const COUNTED: bool = true` (Shared, Tx, Rx, the fiber channel handles: std/sync.charmi:914, std/sync/owned.charmi:128..) and `const OWNS_POINTEE: bool = true` (those plus List, Map, Arena, Buf: "for the borrow checker the handle holds the value inline"). No attribute row exists for either and the specification names neither (4.8 states the rule only; 7.4 documents `INTERIOR_MUT` the same way).
Probe (user type `H { cell: *mut Cell }` with `fn put(self: &H, x: &u8) { unsafe { (*self.cell).v = x } }`): the caller's `h.put(&b); b = 3` is B0002 "`h`, which holds the borrow" and `b` leaving scope is B0101. So a write through a raw pointer READ FROM a parameter's memory is a store behind that parameter, shared receiver or not: that part needs no mark and is in my design (a raw pointer carries the parameter loans it was read through).
Proposed shape: two more bits in `types.facts.Marks` beside `interior_mut` (`owns_pointee`, `counted`), set by sema from those constants, std only. Borrow reads them through `Types`: `owns_pointee` makes a raw-pointer field count as held inline for `fits` and for reads through it (Deep of the handle instead of made-up); `counted` adds the 4.8 check at a store behind such a handle (the stored value may hold no loan of the frame's own storage other than what the handle already held: B0101 at the store) and a summary list `cells` (parameters through which a counted cell is stored into: checked at the caller, as the corpus case tests/reject/b0101_counted_store_new_loan says). Nothing in CIR.
Until the marks exist I build everything else; the seven lines of that corpus case and the C0005 carriers stay open. Also wanted in the specification: one sentence each for COUNTED and OWNS_POINTEE where 7.4 has INTERIOR_MUT.

