target triple = "x86_64-unknown-linux-gnu"

@__ehdr_start = external hidden global [0 x i8]
@_DYNAMIC = external hidden global [0 x i64]
@"charmi:rstart_message" = private unnamed_addr constant [85 x i8] c"\63\68\61\72\6D\69\3A\20\63\61\6E\6E\6F\74\20\73\74\61\72\74\3A\20\74\68\65\20\73\74\61\74\69\63\2D\70\69\65\20\65\78\65\63\75\74\61\62\6C\65\20\68\61\73\20\61\20\72\65\6C\6F\63\61\74\69\6F\6E\20\6F\74\68\65\72\20\74\68\61\6E\20\52\45\4C\41\54\49\56\45\0A", align 1
@"charmi:rstart_fail" = internal constant [32 x i8] c"\48\89\F2\48\89\FE\BF\02\00\00\00\B8\01\00\00\00\0F\05\BF\7F\00\00\00\B8\E7\00\00\00\0F\05\0F\0B", section ".text", align 16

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
  %is_rel = icmp eq i64 %type, 8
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

define internal void @"charmi:protect_relro"(i64 %sp) noinline nounwind "no-builtins" "no-stack-protector" {
entry:
  %base = ptrtoint ptr @__ehdr_start to i64
  %ev = alloca i64
  %av = alloca i64
  %page = alloca i64
  %i = alloca i64
  %load_vaddr = alloca i64
  %relro_vaddr = alloca i64
  %relro_size = alloca i64
  %argcp = inttoptr i64 %sp to ptr
  %argc = load i64, ptr %argcp
  %argv_words = add i64 %argc, 1
  %argv_bytes = shl i64 %argv_words, 3
  %argv = add i64 %sp, 8
  %envp = add i64 %argv, %argv_bytes
  store i64 %envp, ptr %ev
  store i64 4096, ptr %page
  store i64 -1, ptr %load_vaddr
  store i64 0, ptr %relro_vaddr
  store i64 0, ptr %relro_size
  store i64 0, ptr %i
  br label %env_loop
env_loop:
  %e = load i64, ptr %ev
  %ep = inttoptr i64 %e to ptr
  %ew = load i64, ptr %ep
  %e8 = add i64 %e, 8
  store i64 %e8, ptr %ev
  %env_end = icmp eq i64 %ew, 0
  br i1 %env_end, label %aux_start, label %env_loop
aux_start:
  store i64 %e8, ptr %av
  br label %aux_loop
aux_loop:
  %a = load i64, ptr %av
  %ap = inttoptr i64 %a to ptr
  %atype = load i64, ptr %ap
  %avp = getelementptr i8, ptr %ap, i64 8
  %aval = load i64, ptr %avp
  %a16 = add i64 %a, 16
  store i64 %a16, ptr %av
  %aux_end = icmp eq i64 %atype, 0
  %is_pagesz = icmp eq i64 %atype, 6
  %page_old = load i64, ptr %page
  %page_new = select i1 %is_pagesz, i64 %aval, i64 %page_old
  store i64 %page_new, ptr %page
  br i1 %aux_end, label %phdr_start, label %aux_loop
phdr_start:
  %phoff_p = getelementptr i8, ptr @__ehdr_start, i64 32
  %phoff = load i64, ptr %phoff_p
  %phnum_p = getelementptr i8, ptr @__ehdr_start, i64 56
  %phnum16 = load i16, ptr %phnum_p
  %phnum = zext i16 %phnum16 to i64
  %phdrs = add i64 %base, %phoff
  br label %phdr_loop
phdr_loop:
  %k = load i64, ptr %i
  %more = icmp ult i64 %k, %phnum
  br i1 %more, label %phdr_body, label %phdr_done
phdr_body:
  %k_off = mul i64 %k, 56
  %ph = add i64 %phdrs, %k_off
  %php = inttoptr i64 %ph to ptr
  %p_type = load i32, ptr %php
  %p_offset_p = getelementptr i8, ptr %php, i64 8
  %p_offset = load i64, ptr %p_offset_p
  %p_vaddr_p = getelementptr i8, ptr %php, i64 16
  %p_vaddr = load i64, ptr %p_vaddr_p
  %p_memsz_p = getelementptr i8, ptr %php, i64 40
  %p_memsz = load i64, ptr %p_memsz_p
  %is_load = icmp eq i32 %p_type, 1
  %at_zero = icmp eq i64 %p_offset, 0
  %load0 = and i1 %is_load, %at_zero
  %lv_now = load i64, ptr %load_vaddr
  %lv_unset = icmp eq i64 %lv_now, -1
  %first = and i1 %load0, %lv_unset
  %lv_new = select i1 %first, i64 %p_vaddr, i64 %lv_now
  store i64 %lv_new, ptr %load_vaddr
  %is_relro = icmp eq i32 %p_type, 1685382482
  %rv_now = load i64, ptr %relro_vaddr
  %rv_new = select i1 %is_relro, i64 %p_vaddr, i64 %rv_now
  store i64 %rv_new, ptr %relro_vaddr
  %rs_now = load i64, ptr %relro_size
  %rs_new = select i1 %is_relro, i64 %p_memsz, i64 %rs_now
  store i64 %rs_new, ptr %relro_size
  %k1 = add i64 %k, 1
  store i64 %k1, ptr %i
  br label %phdr_loop
phdr_done:
  %lv = load i64, ptr %load_vaddr
  %size = load i64, ptr %relro_size
  %no_load = icmp eq i64 %lv, -1
  %no_relro = icmp eq i64 %size, 0
  %missing = or i1 %no_load, %no_relro
  br i1 %missing, label %out, label %found
found:
  %bias = sub i64 %base, %lv
  %rv = load i64, ptr %relro_vaddr
  %start = add i64 %bias, %rv
  %end = add i64 %start, %size
  %pg = load i64, ptr %page
  %mask = sub i64 0, %pg
  %lo = and i64 %start, %mask
  %hi = and i64 %end, %mask
  %some = icmp ugt i64 %hi, %lo
  br i1 %some, label %whole, label %out
whole:
  %len = sub i64 %hi, %lo
  %rc = call i64 asm sideeffect "syscall", "={ax},0,{di},{si},{dx},~{rcx},~{r11},~{memory}"(i64 10, i64 %lo, i64 %len, i64 1)
  br label %out
out:
  ret void
}

define hidden void @charmi_rstart_main(i64 %sp) noinline nounwind "no-builtins" "no-stack-protector" {
entry:
  call void @"charmi:self_relocate"()
  call void @"charmi:protect_relro"(i64 %sp)
  ret void
}

define void @__charmi_rstart() naked nounwind {
  call void asm sideeffect "mov %rsp, %rbx\0A\09mov %rdx, %r12\0A\09mov %rsp, %rdi\0A\09and $$-16, %rsp\0A\09call charmi_rstart_main\0A\09mov %rbx, %rsp\0A\09mov %r12, %rdx\0A\09jmp _start", ""()
  unreachable
}
