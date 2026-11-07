target triple = "aarch64-unknown-linux-gnu"

@__ehdr_start = external hidden global [0 x i8]
@_DYNAMIC = external hidden global [0 x i64]
@"charmi:rstart_message" = private unnamed_addr constant [85 x i8] c"\63\68\61\72\6D\69\3A\20\63\61\6E\6E\6F\74\20\73\74\61\72\74\3A\20\74\68\65\20\73\74\61\74\69\63\2D\70\69\65\20\65\78\65\63\75\74\61\62\6C\65\20\68\61\73\20\61\20\72\65\6C\6F\63\61\74\69\6F\6E\20\6F\74\68\65\72\20\74\68\61\6E\20\52\45\4C\41\54\49\56\45\0A", align 1
@"charmi:rstart_fail" = internal constant [36 x i8] c"\E2\03\01\AA\E1\03\00\AA\40\00\80\D2\08\08\80\D2\01\00\00\D4\E0\0F\80\D2\C8\0B\80\D2\01\00\00\D4\00\00\20\D4", section ".text", align 16

declare void @_start()

define internal void @"charmi:self_relocate"() noinline nounwind "no-builtins" "no-stack-protector" {
entry:
  %base = ptrtoint ptr @__ehdr_start to i64
  %rela = alloca i64
  %relasz = alloca i64
  %relr = alloca i64
  %relrsz = alloca i64
  %dyn = alloca ptr
  %cur = alloca i64
  %where = alloca i64
  %bits = alloca i64
  %w = alloca i64
  store i64 0, ptr %rela
  store i64 0, ptr %relasz
  store i64 0, ptr %relr
  store i64 0, ptr %relrsz
  store ptr @_DYNAMIC, ptr %dyn
  br label %dyn_loop
dyn_loop:
  %p = load ptr, ptr %dyn
  %tag = load i64, ptr %p
  %dyn_end = icmp eq i64 %tag, 0
  br i1 %dyn_end, label %rela_start, label %dyn_body
dyn_body:
  %vp = getelementptr i64, ptr %p, i64 1
  %val = load i64, ptr %vp
  %t7 = icmp eq i64 %tag, 7
  %o7 = load i64, ptr %rela
  %n7 = select i1 %t7, i64 %val, i64 %o7
  store i64 %n7, ptr %rela
  %t8 = icmp eq i64 %tag, 8
  %o8 = load i64, ptr %relasz
  %n8 = select i1 %t8, i64 %val, i64 %o8
  store i64 %n8, ptr %relasz
  %t36 = icmp eq i64 %tag, 36
  %o36 = load i64, ptr %relr
  %n36 = select i1 %t36, i64 %val, i64 %o36
  store i64 %n36, ptr %relr
  %t35 = icmp eq i64 %tag, 35
  %o35 = load i64, ptr %relrsz
  %n35 = select i1 %t35, i64 %val, i64 %o35
  store i64 %n35, ptr %relrsz
  %np = getelementptr i64, ptr %p, i64 2
  store ptr %np, ptr %dyn
  br label %dyn_loop
rela_start:
  %ra = load i64, ptr %rela
  %rs = load i64, ptr %relasz
  %has_rela = icmp ne i64 %ra, 0
  %rs2 = select i1 %has_rela, i64 %rs, i64 0
  %rstart = add i64 %base, %ra
  %rend = add i64 %rstart, %rs2
  store i64 %rstart, ptr %cur
  br label %rela_loop
rela_loop:
  %c = load i64, ptr %cur
  %more = icmp ult i64 %c, %rend
  br i1 %more, label %rela_body, label %relr_start
rela_body:
  %cp = inttoptr i64 %c to ptr
  %off = load i64, ptr %cp
  %ip = getelementptr i8, ptr %cp, i64 8
  %info = load i64, ptr %ip
  %ap = getelementptr i8, ptr %cp, i64 16
  %addend = load i64, ptr %ap
  %type = and i64 %info, 4294967295
  %is_rel = icmp eq i64 %type, 1027
  br i1 %is_rel, label %rela_apply, label %rela_other
rela_apply:
  %target = add i64 %base, %off
  %tp = inttoptr i64 %target to ptr
  %value = add i64 %base, %addend
  store volatile i64 %value, ptr %tp
  br label %rela_next
rela_other:
  %is_none = icmp eq i64 %type, 0
  br i1 %is_none, label %rela_next, label %bad
rela_next:
  %c2 = add i64 %c, 24
  store i64 %c2, ptr %cur
  br label %rela_loop
relr_start:
  %la = load i64, ptr %relr
  %ls = load i64, ptr %relrsz
  %has_relr = icmp ne i64 %la, 0
  %ls2 = select i1 %has_relr, i64 %ls, i64 0
  %lstart = add i64 %base, %la
  %lend = add i64 %lstart, %ls2
  store i64 %lstart, ptr %cur
  store i64 0, ptr %where
  br label %relr_loop
relr_loop:
  %e = load i64, ptr %cur
  %emore = icmp ult i64 %e, %lend
  br i1 %emore, label %relr_body, label %done
relr_body:
  %ep = inttoptr i64 %e to ptr
  %entry_word = load i64, ptr %ep
  %odd = and i64 %entry_word, 1
  %is_addr = icmp eq i64 %odd, 0
  br i1 %is_addr, label %relr_addr, label %relr_bitmap
relr_addr:
  %at = add i64 %base, %entry_word
  %atp = inttoptr i64 %at to ptr
  %old = load i64, ptr %atp
  %new = add i64 %old, %base
  store volatile i64 %new, ptr %atp
  %after = add i64 %at, 8
  store i64 %after, ptr %where
  br label %relr_next
relr_bitmap:
  %b0 = lshr i64 %entry_word, 1
  store i64 %b0, ptr %bits
  %w0 = load i64, ptr %where
  store i64 %w0, ptr %w
  br label %bit_loop
bit_loop:
  %bv = load i64, ptr %bits
  %bany = icmp ne i64 %bv, 0
  br i1 %bany, label %bit_body, label %bit_done
bit_body:
  %bl = and i64 %bv, 1
  %bset = icmp ne i64 %bl, 0
  %wv = load i64, ptr %w
  br i1 %bset, label %bit_apply, label %bit_next
bit_apply:
  %wp = inttoptr i64 %wv to ptr
  %bo = load i64, ptr %wp
  %bn = add i64 %bo, %base
  store volatile i64 %bn, ptr %wp
  br label %bit_next
bit_next:
  %bv2 = lshr i64 %bv, 1
  store i64 %bv2, ptr %bits
  %wv2 = add i64 %wv, 8
  store i64 %wv2, ptr %w
  br label %bit_loop
bit_done:
  %wd = load i64, ptr %where
  %wd2 = add i64 %wd, 504
  store i64 %wd2, ptr %where
  br label %relr_next
relr_next:
  %e2 = add i64 %e, 8
  store i64 %e2, ptr %cur
  br label %relr_loop
bad:
  call void @"charmi:rstart_fail"(ptr @"charmi:rstart_message", i64 85)
  unreachable
done:
  ret void
}

define void @__charmi_rstart() nounwind {
entry:
  call void @"charmi:self_relocate"()
  musttail call void @_start()
  ret void
}
