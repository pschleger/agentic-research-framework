import Mathlib

theorem PEqualNP.Outside.L_fixture_1 : (∀ n : ℕ, 0 + n = n) := by
  intro n
  exact Nat.add_zero n
