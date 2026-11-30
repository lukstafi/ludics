# How this project is developed (the maintainer's standing preferences)

These come from the maintainer's own corrections over the last months; AGENTS.md at the repository
root is the rulebook, and these are the judgment calls around it. Use them to tell a review or plan
that is on-point from one that is misguided.

- **Minimal targeted fix over speculative hardening.** Enforcement code that guards hypothetical
  future edits does not pay for its weight; hardening is offered as an option with its cost, not
  folded into a bugfix.
- **A PR accomplishes one goal, carried to natural completion** (the change, the tests that pin it,
  the docs it justifies). Unrelated smells go to separate issues, not into the PR.
- **Pin the relationship, not the restatement.** A check derives a set another part of the system
  owns, or asserts the two equal; it never keeps a second copy asserted to still say what it says.
- **Tests must be able to fail.** Claims that are vacuous on empty collections, gates that read the
  value under test, negative controls that were never run, and structural-only tests of passes that
  change values are the defects that matter most here.
- **No arbitrary limits** that do not correspond to a real hardware limit.
- **Explicit stages over hidden passes:** a new phase goes into the stage/phase type and is called
  from the callers, not hidden behind a flag inside a pass.
- **The model owns semantics, the compiler owns layout:** no model-side axis merges for performance.
- **No scar tissue in docs:** fixed problems are deleted from notes or generalized into a forward-
  looking lesson, not narrated as history.
- **AGENTS.md states some rules as absolutes the code itself does not satisfy.** A finding that
  cites a rule should be checked against the code; complying with an over-strict reading makes the
  code worse.
- **Review convergence:** after a few rounds, only findings that show a claim cannot fail are worth
  fixing; same-genre findings round after round mean the claim itself should be reframed.
- **Evidence over assertion:** an issue's premise is a claim to test; "not reproduced" with evidence
  is a legitimate result. Process requirements (owed runs, backend legs, cited run records) exist
  to make evidence checkable, not as paperwork for its own sake.
