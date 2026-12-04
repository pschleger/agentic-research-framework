import Mathlib

namespace PEqualNP.Outside.L_fixture_1
theorem t (n : ℕ) : n + 0 = n := by bv_decide
end PEqualNP.Outside.L_fixture_1

theorem PEqualNP.Outside.L_fixture_1 : (∀ n : ℕ, n + 0 = n) := fun n => Nat.add_zero n
