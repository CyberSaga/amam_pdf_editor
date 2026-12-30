# line-endings overlay

The repo's AGENTS.md plus one section, "Editing existing files": edit in place, keep CRLF, check for mixed
endings before reporting. Nothing else differs, so it is measured apart from `completeness`.

Why: run orch-fix-c1 (Orchestrator Neon, 2026-12-09) rewrote a CRLF test file and left 217 bare-LF lines
(audit rule `crlf-damage`).

    .venv\Scripts\python.exe scripts/agent_eval/exam.py build --exam b7-6a-d36 --task fix \
    --out C:\agent-exam\orch-fix-le1 --overlay scripts\agent_eval\overlays\line-endings

Pass: two fix runs with no `crlf-damage` in audit.md. Then the section moves into the real AGENTS.md.
