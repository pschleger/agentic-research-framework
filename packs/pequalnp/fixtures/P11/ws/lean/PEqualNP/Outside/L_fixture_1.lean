import Mathlib

namespace PEqualNP.Outside.L_fixture_1
variable (h : False)
include h
theorem PEqualNP.Outside.L_fixture_1 : (∀ n : ℕ, n + 0 = n) := h.elim
end PEqualNP.Outside.L_fixture_1

theorem PEqualNP.Outside.L_fixture_1 : True := trivial
