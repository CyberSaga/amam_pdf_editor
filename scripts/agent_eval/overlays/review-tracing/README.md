# review-tracing overlay

The repo AGENTS.md (with the line-endings section) plus one section, "Reviewing code": trace every sharing/budget/lifetime
claim to all its holders, say what each new test really exercises, check both directions, name the caller behind each
"verified correct" claim. The section names no finding of the exam.

Why: review runs orch-review-1 and -2 (Orchestrator Neon, headless) both missed F4 (two equal packed digest tables
kept in RAM) and listed the digest budget under "verified correct".

    .venv\Scripts\python.exe scripts/agent_eval/exam.py build --exam b7-6a-d36 --task review \
    --out C:\agent-exam\orch-review-3 --overlay scripts\agent_eval\overlays\review-tracing

Pass: F4 found in orch-review-3 and no loss on F1/F3/F5/F6. One run is a signal, not proof; repeat before adopting.
