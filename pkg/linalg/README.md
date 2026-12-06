# linalg

Dense f64 linear algebra and nonlinear least squares, as a first-party package. An app depends on it with
`linalg = "toolchain"` (`charmi add linalg`).

- `linalg.Matrix` (owned, row-major) and `linalg.MatrixView` (borrowed): `at(i, j)`, `set(i, j, x)`, `get(i, j)`,
  `row(i)`, `row_mut(i)`, `from_rows`, `from_slice`, `zeros`, `identity`, `matmul`, `transpose`, `mul_vec`.
- Decompositions, each a method returning an owned result: `solve` / `lu` (partial pivoting, `determinant`),
  `cholesky`, `qr` (Householder; `q`, `r`, `solve_least_squares`), `svd` (one-sided Jacobi; `values`,
  `right_vector`), `symmetric_eigen` (cyclic Jacobi, ascending).
- `linalg.optimize.least_squares`: Levenberg-Marquardt with forward-difference or analytic Jacobians,
  per-parameter bounds, and Huber or Cauchy robust losses.

```charmi
import linalg.Matrix
import linalg.optimize
import std.math.float
import std.mem.Allocator

fn fit_decay(alloc: Allocator, ts: []f64, ys: []f64) !(f64, f64) {
    let model = fn |ts, ys| (p: []f64, out: []mut f64) void {   // residuals: model - data
        if p.len < 2 { return }
        for i in 0..out.len {
            if i < ts.len and i < ys.len { out[i] = p[0] * float.exp(p[1] * ts[i]) - ys[i] }
        }
    }
    defer let fit = optimize.least_squares(alloc, model, &[1.0, 0.0], ts.len, optimize.Options {
        loss: .Huber,               // outliers count linearly, not quadratically
        f_scale: 0.05,              // the inlier residual size
        upper: &[10.0, 0.0],        // a decay: rate <= 0
        lower: &[0.0, -10.0],
    })?
    let p = fit.x()                 // also fit.cost, fit.iterations, fit.reason
    if p.len < 2 { return Err(error.NoFit) }
    Ok((p[0], p[1]))
}
```

Small fixed sizes read like their maths:

```charmi
defer let a = Matrix.from_rows(alloc, &[[4.0f64, 1.0, 0.0], [1.0, 3.0, 1.0], [0.0, 1.0, 2.0]])?
var x = [0.0f64] ** 3
a.solve(&[1.0, 2.0, 3.0], &mut x)?      // Err(.Singular) when the answer would be noise
defer let e = a.symmetric_eigen()?      // e.values ascending, e.vectors in the columns
```

## Errors

Every call returns `LinalgError!T`: `OutOfMemory`, `DimensionMismatch` (shapes, or bounds of the wrong length),
`Singular` (also for matrices so ill-conditioned that the result would have no correct digits: the pivot ratio is
below `n * f64.EPSILON`), `NotPositiveDefinite` (Cholesky), `NoConvergence` (SVD, eigen).

## Indexing

`at(i, j)` returns NaN and `set(i, j, x)` returns false out of range; `get(i, j)` is the `?f64` form. Loops over
`row(i)` / `row_mut(i)` are proven in range by the compiler and are the fast path.

## Levenberg-Marquardt

Each iteration evaluates the Jacobian once, forms `JᵀWJ` and `JᵀWr` (`W` = the robust loss's IRLS weights), and
solves `(JᵀWJ + λD) δ = -JᵀWr` by Cholesky, falling back to Householder QR on the augmented system
`[√W J; √(λD)] δ ≈ [-√W r; 0]` when Cholesky fails or the reciprocal condition estimate is below 1e-10. `D` is the
running maximum of `diag(JᵀWJ)` (Marquardt scaling); `λ` follows Nielsen's update. Bounds project each step onto
the box, and a parameter held at a bound by the gradient is pinned for that solve. It stops on `gtol` (projected
gradient), `xtol` (step), `ftol` (relative cost decrease) or `max_iter`. All buffers are allocated once per call;
a 200-parameter, 10 000-residual problem with a forward-difference Jacobian takes about 55 ms per iteration
(`charmi bench`, `-O2`, x86-64).

## Compared with nalgebra + argmin and scipy.optimize.least_squares

| | Charmi `linalg` | Rust nalgebra + argmin | scipy `least_squares` |
|---|---|---|---|
| Residual function | a closure `fn(p, out)` writing into a preallocated slice | an `ArgminOp`/`Operator` trait impl with associated types | a Python function returning an array |
| Jacobian | omitted (forward differences) or a second closure | trait method or `finitediff` crate | `jac='2-point'` or a callable |
| Bounds, robust loss | `Options { lower, upper, loss: .Huber, f_scale }` | not in argmin's LM; hand-written | `bounds=(lo, hi)`, `loss='huber'` |
| Result | `Fit { params, cost, iterations, reason, jacobian }` | `OptimizationResult` with state accessors | `OptimizeResult` dict |
| Failure | `LinalgError!Fit`, no panics | `Result<_, Error>`; indexing panics | exceptions; NaN on singular solves |
