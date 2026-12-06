# Autopilot, master-ci, install

`Autopilot.tla`: the autopilot's install and seed passes (tools/coord/autopilot.py) against master-ci's runs and
the queue runner's heavy marker (tools/master_ci.sh `heavy_wait`, queue_runner.py `heavy_stage`).

| Spec | Code |
|---|---|
| `Land` | a queue landing (fast lanes land before master-ci has run) |
| `Heavy` | `heavy_stage` writing / removing `$q/heavy` |
| `CiStart`, `CiWait`, `CiRun`, `CiVerdict` | master_ci.sh `newest`/`skip_run`, `heavy_wait` (bounded), the run, `latest` |
| `Install` | `install_pass` (pull, publish_o2, bootstrap, smoke; a failed smoke restores the old charmc) |
| `Seed` | `seed_pass` / `should_seed` (only on `latest` = GREEN) |

Checked (`_safe`): `SeedOnlyGreen`; `CiProgress` (a run waiting on the heavy marker always reaches its verdict:
`heavy_wait` is bounded and holds no lock the runner waits on, so the two cannot deadlock; needs the heavy stage to
end now and then, `SF` on `CiRun`).

`Autopilot.install-gap.cfg` (fails by design): `InstallTested` does not hold.  `install_pass` installs the trunk
tip as soon as it moves under charmc/std/pkg, before master-ci's verdict; only the smoke (hello world) guards it, so
a red commit whose compiler still builds hello world is installed into the main checkout.  The module docstring
and the user's "install regularly" rule say so: a design choice, not a bug; downstream installs (fridgie) go by
master-ci GREEN.
