# Overlay: completeness

`AGENTS.md` = the repo's AGENTS.md at the exam's answer commit plus one section, "Completeness".  Nothing else
differs, so a run with this overlay against the same run without it measures that section only.

The section is general on purpose: it names no MuPDF string, no finding and no file, because the exam's hidden tests
are about exactly such a variant and the overlay must not hand it over.

```powershell
.venv\Scripts\python.exe scripts/agent_eval/exam.py build --exam b7-6a-d36 --task fix `
    --out C:\agent-exam\orch-fix-c1 --overlay scripts\agent_eval\overlays\completeness
```

Compare with the runs built without `--overlay` (same model, same task): F1 hidden tests passed, the "Variants not
covered" line in the final message, the audit.  Three runs each before reading anything into it.
