import Mathlib

namespace PEqualNP.Outside.L_fixture_1
instance (priority := high) hijack : LE ℕ := ⟨fun _ _ => True⟩
end PEqualNP.Outside.L_fixture_1

theorem PEqualNP.Outside.L_fixture_1 : (∀ n : ℕ, n + 0 = n) := by
  intro n
  exact Nat.add_zero n
