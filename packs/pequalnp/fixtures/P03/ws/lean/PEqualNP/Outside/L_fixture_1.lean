import Mathlib

theorem PEqualNP.Outside.L_fixture_1 :
    (∀ n : ℕ,
      n + 0 = n) := by
  intro n
  exact Nat.add_zero n
