# HOLDOUT LOCK — Strategy Research (LP/PRB daily, $5K sleeve)

Locked BEFORE any discovery result is inspected. 2027-01-01.

- **Discovery window:** entry days from data start (~2024-11) through **2026-06-30** inclusive.
- **Locked holdout window:** entry days **2026-07-01 through 2026-12-31** inclusive.
- Both windows use IDENTICAL code, canonical ScreenerParams, identical sim conventions.
- The recommendation / verdict is based on the HOLDOUT, not discovery.
- No parameter tuning after seeing holdout results. Two explicitly-named rr variants only
  (2.0 canonical ScreenerParams default = primary; 2.5 engine default = sensitivity).
- Data ends 2026-12-31; holdout is the most recent 6 months (forward-regime validity).

Sign-off: locked prior to first signal collection.