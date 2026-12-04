import Mathlib

theorem PEqualNP.Outside.L_fixture_1 : (∀ n : ℕ, n + 0 = n) := fun n => Classical.choice ⟨Nat.add_zero n⟩
