import Mathlib

namespace PEqualNP.Outside.L_fixture_1
theorem add_zero' (n : ℕ) : n + 0 = n := Nat.add_zero n
end PEqualNP.Outside.L_fixture_1

theorem PEqualNP.Outside.L_fixture_1 : (∀ n : ℕ, n + 0 = n) := fun n => PEqualNP.Outside.L_fixture_1.add_zero' n
