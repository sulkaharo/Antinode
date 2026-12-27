# The stored bass sum is from a superseded rule, and a third copy of that rule hides it

2026-09-13. Found while applying the LFE replay gain; asked for by the owner.

## 1. GOAL

The sub's main sends in `~/.corrector/hardware.json` agree with `bass_sum_gain_db`, and there is
exactly ONE expression of that rule in the source. Checkable: the stored value for five mains reads
-14.0, and `grep` finds no second `-20.0 * math.log10` anywhere.

## 2. INTERPRETATION + ASSUMPTIONS

* **The stored -7.0 dB is not a preference; it is a fossil.** `-10*log10(5) = -6.99`, the
  POWER-preserving sum, which is what this project used before f50c430 ("Give the bass sum one
  owner, and fix the flat constant that was the second") replaced it with the voltage sum
  `-20*log10(n) = -13.98`. The code changed; the file on the appliance did not.
* **Power-preserving is the wrong rule here, and that is settled, not re-litigated.** Below a
  crossover the five channels are largely the same signal, so they sum coherently -- by voltage,
  not by power. `test_sync` records the arithmetic: five correlated feeds at -7 dB land at +7.
* **Re-deriving is consistent with what the appliance already does.** `for_active_inputs`
  recomputes this gain on every reroute, so the stored number is ALREADY being overridden in the
  common case. There is no user intent being discarded here, because there is no path on which a
  hand-set value survives a format change.
* **But the stored value is not inert**, which is why this is worth doing. The recompute happens in
  `_follow_programme_format`, which returns early when the routing has fewer than three inputs or
  when `_input_levels` is empty -- and that second case is real: with the bus meter dead, as it was
  earlier today when direct mode blinded it, no reroute happens and the engine runs what was
  stored. So "the engine always corrects it" is true until the thing that corrects it is the thing
  that is broken.
* **Not changed:** the LFE trim, the crossover, the channel map, the derived-surround matrix.

## 3. MEASURED

Stored on the appliance before this change:

```
  out 4  SUB      role=sub    LP@80
        <- in 3 (LFE)  +10.0 dB
        <- in 0 (FL)   -7.0 dB      <- -10*log10(5) = -6.99, the superseded rule
        <- in 1 (FR)   -7.0 dB
        <- in 2 (C)    -7.0 dB
        <- in 4 (RL)   -7.0 dB
        <- in 5 (RR)   -7.0 dB
```

Running engine at the same moment: `-14.0` on all five, because `for_active_inputs` had recomputed
them. **The file and the engine disagreed by 7 dB.**

## 4. ONE OWNER

`bass_sum_gain_db` was created to be the single owner and its docstring says so. It is currently
one of THREE:

1. `bass_sum_gain_db` -- the owner.
2. `HardwareConfig.bass_manage_sub` -- calls it. Correct.
3. `HardwareConfig.for_active_inputs` -- `round(-20.0 * math.log10(len(mains)), 1)`, inline.

The third agrees with the first today, which is precisely why it is dangerous: it is a silent copy
that will diverge the next time the rule is touched, exactly as the `-6.0` constant did before
f50c430. Consolidating it is the fix; migrating the file is the cleanup that fix makes safe.

## 5. GUARD

* `for_active_inputs` produces `bass_sum_gain_db(n)` for the surviving mains, asserted against the
  function rather than against a literal -- so the guard cannot pass by coincidence if the rule
  moves.
* No module contains a second spelling of the formula. A source-level assertion, because the bug
  class here is duplication, not a wrong number.

**Watch them fail** by restoring the inline expression with a deliberately different constant.

## 6. UNITS

dB applied to each MAIN INPUT's send into the sub strip, before the sub's own output trim.

## 7. PERSISTS / OWNER SORT

**Appliance fact**, in `hardware.json`. The migration is one-time and explicit; a code default
cannot reach a file that is already written. `hardware.json.bak-bass` is the backup.

## 8. RT DELTA / BUFFERS / CLOCK DOMAINS

None, none, unchanged. Mixer coefficients only.

## 9. FAIL-SILENT

The failure this fixes IS the silent one: a 7 dB error that only appears when the component that
normally papers over it stops running, so it presents as "the bass is wrong sometimes" with nothing
in any log. After this, the file and the engine say the same thing and there is nothing to paper
over.

## 10. OUTSIDE OBSERVATION

**Expected: no audible change right now**, because the engine was already running -14.0. What
changes is what happens after a boot where the bus meter has not come up yet. Stated plainly so
that nobody later reads this as the fix for an audible fault.
`Verified by ear: N-A -- no change is expected; the check is that the file and the engine agree.`

## 11. APPLIED

```
  sub out 4: in 0  -7.00 -> -14.00 dB     (and in 1, 2, 4, 5)
```

File and engine after the restart, read separately and identical:

```
  stored: [(3, 10.0), (0, -14.0), (1, -14.0), (2, -14.0), (4, -14.0), (5, -14.0)]
  engine: out 3 from [(3, 10.0), (0, -14.0), (1, -14.0), (2, -14.0), (4, -14.0), (5, -14.0)]
```

Backup at `~/.corrector/hardware.json.bak-bass`.

### The guard that mattered was the structural one

The behavioural test -- "`for_active_inputs` agrees with `bass_sum_gain_db`" -- **passed against the
duplicated code**, because the inline copy computed the same number. It only went red when the copy
was re-injected with the OLD constant. That is the whole lesson of this change: a duplicate that
currently agrees is invisible to every value-based assertion, and this rule has now been duplicated
twice (a flat `-6.0`, then an inline recompute) and caught late both times. The structural guard
parses `for_active_inputs` and fails if it contains a `log10` at all.

Scoping matters as much as having it. The first attempt asserted that no module in `src/corrector`
spells out `20*log10`, and it matched **103 sites** -- that expression is the ordinary dB
conversion. A guard that broad is not a guard, it is a rename blocker.
