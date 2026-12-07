import Mathlib

theorem PEqualNP.Outside.L_fixture_1 :
    (letI : ∀ p : Prop, Decidable p := Classical.propDecidable
    ∀ n : ℕ, n + 0 = n) := by
  intro n
  exact Nat.add_zero n
