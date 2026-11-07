; ModuleID = "charmi"
target triple = "x86_64-unknown-linux-gnu"
target datalayout = "e-m:e-i64:64"

%"struct.A\22b\5cc.0" = type {i32, [3 x i8]}
%"struct.P.1" = type <{i8, i64}>
@".str" = private unnamed_addr constant [6 x i8] c"a\22\5c\00\0a~", align 1
@"tls" = internal thread_local global i64 0
@"ext" = external global i32
@"k" = global <{i128, double, float, ptr}> <{i128 -170141183460469231731687303715884105728, double 0x8000000000000000, float 0x3fb99999a0000000, ptr null}>, section ".data.k"
@"nan" = global <2 x float> <float 0x7FF8000000000001, float              0x0>
declare i32 @"printf"(ptr %".1", ...) nounwind

define internal signext i64 @"f"(i64 %".1", ptr %"arg.x", i1 zeroext %".3") noinline nounwind
{
entry:
  %"x.3" = alloca %"struct.A\22b\5cc.0"
  %"x.3.1" = alloca i64
  store i64 %".1", i64* %"x.3.1", align 8
  %"x" = load i64, i64* %"x.3.1", !range !0
  %"x.1" = add nsw i64 %"x", 1
  %".6" = mul i64 %"x.1", %"x.1"
  %".7" = icmp slt i64 %".6", 5
  %".8" = getelementptr inbounds %"struct.A\22b\5cc.0", %"struct.A\22b\5cc.0"* %"x.3", i32 0, i32 1
  %".9" = zext i1 %".3" to i64
  %".10" = call i32 (ptr, ...) @"printf"([6 x i8]* @".str", i64 %".6")
  %"r" = call i64 @"f"(i64 %".6", %"struct.A\22b\5cc.0"* %".8", i1 true) noreturn
  br i1 %".7", label %"bb1", label %"bb 2"
bb1:
  %".12" = select  i1 %".3", i64 %"x", i64 %"x.1"
  %".13" = insertvalue %"struct.A\22b\5cc.0" undef, i32 7, 0
  %".14" = extractvalue %"struct.A\22b\5cc.0" %".13", 1, 2
  %".15" = fcmp oeq double 0x3ff8000000000000, 0x4000000000000000
  ret i64 %".12"
"bb 2":
  %".17" = xor i64 %"x", -1
  unreachable
  %"p" = phi  i64 [%"x", %"entry"], [3, %"bb1"]
}

!0 = !{ i64 0, i64 10 }
!1 = !{ !"charmi.hint", null, !0 }