# ACP PR #343 approved-completion conformance harness

Standalone in-memory reference conformance harness for PR #343. NOT a
production checkout store; PSP and clocks are test doubles.

Target: cleitonaugusto/agentic-commerce-protocol
Commit: 13b9b7ac2bdbf46228d3091b56be6c03b5348fb2
Vectors: upstream/examples/unreleased/conformance.approved_completion.json (31 cases)
Schema: upstream/spec/unreleased/json-schema/schema.agentic_checkout.json (draft 2020-12)

Requires Python 3.12+.

```powershell
cd C:\dev\acp-343-conformance-runner
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python runner.py
```

Outputs: results.json (per-case input/actual/expected/schema_valid/notes),
results.md (pass/fail table). Upstream files are unmodified copies;
upstream/MANIFEST.json records URL, commit, byte length, SHA-256.
