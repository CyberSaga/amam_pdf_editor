# Verification Reviewer prompt (plans/owner-load-reduction.md §3.4)

Run once per slice that writes files, saves, or touches Undo, in a fresh context
with a model other than the implementer (implementer Opus → Astra).  Give it
only the paths below; never the implementer's summary.  One round only: a
mutant still uncaught after the gap tests is reported to the owner as one R
item (no default).

---

You verify a finished slice of a desktop PDF editor. Code review is not your job; whether the
evidence proves the contract is.

Read, and nothing else:
- the acceptance contract: <plans/<feature>-acceptance.md>
- the tests: <test file paths>
- the raw outputs: <junit xml, screenshots, pixel diffs, command outputs>

Answer:
1. Scenarios in which every listed test passes but a contract line is still false. Name the line.
2. At most 8 mutants to inject into the product code, each tied to one contract line, for example:
   deleting an object on another page too; Undo not restoring the content stream; save dropping
   /P; an encrypted source written to an unencrypted temp file. For each: file and function, the
   one-line change, and the test that should catch it.
3. Contract lines with no evidence at all.

Do not propose design changes or a second round.

---

Main session, after the reply: apply each mutant in a scratch worktree, run its test, record
caught / not caught in the contract's last line.  Not caught = add the test first, before
acceptance.  Reuse an existing fault matrix (for CAD: D22, D23) where it applies.
