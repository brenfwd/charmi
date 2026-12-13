; ModuleID = 'sample.bc'
source_filename = "writer_test"
target datalayout = "e-m:e-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128"
target triple = "x86_64-unknown-linux-llvm"

@counter = internal global i32 7, align 4
@msg = private unnamed_addr constant [3 x i8] c"hi\0A"
@table = dso_local constant { ptr, i64 } { ptr getelementptr (i8, ptr @msg, i64 1), i64 3 }

declare void @ext(ptr)

; Function Attrs: nounwind
define dso_local i32 @add(i32 %0, i32 %1) #0 {
  %3 = alloca i32, align 4
  %4 = add nsw i32 %0, %1
  store i32 %4, ptr %3, align 4
  %5 = load i32, ptr %3, align 4
  %6 = load atomic i32, ptr @counter monotonic, align 4
  %7 = add i32 %5, %6
  %8 = atomicrmw add ptr @counter, i32 %7 seq_cst, align 4
  %9 = zext i32 %7 to i64
  %10 = getelementptr inbounds i8, ptr %3, i64 2
  call void @ext(ptr %10)
  %11 = icmp ult i64 %9, 100
  br i1 %11, label %12, label %13

12:                                               ; preds = %13, %13, %2
  ret i32 %7

13:                                               ; preds = %2
  %14 = call i32 @add(i32 1, i32 2)
  switch i32 %14, label %12 [
    i32 3, label %12
  ]
}

attributes #0 = { nounwind "frame-pointer"="all" }
