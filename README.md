# bids-mapper

Standalone mapper processor for an initial Pennsieve anatomical MRI BIDS research pipeline.

Scope: 3D T1w, T2w and FLAIR NIfTI, with optional paired JSON. This is not a universal dataset converter. Model decisions remain subject to deterministic evidence, filesystem and validation checks.

- `agent.py`: this agent's role logic.
- `main.py`: container entrypoint.
- `bids_shared/`: shared tools vendored for standalone execution.
- `app.yml`: Pennsieve app manifest, validated against the deployment service v1 schema.
- `Dockerfile` and `requirements.txt`: standard container build and dependencies.
- `tests/`: local contract checks using an injected fake model client.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
```

Runtime reads `INPUT_DIR` and writes the named `OUTPUT_DIR/bundle/` port. Inputs and outputs must be disjoint; output starts empty. Pipeline handoffs use `bids-state.json` schema version 1. Failures exit nonzero. AI roles use `pennsieve-ai-utils==0.2.1` with Pennsieve-managed model access; no personal OpenAI key is used. Scripted fixtures require explicit test-mode configuration and are marked simulated in reports.

Local Python workflow tests and a real public MRI scan have passed the official BIDS validator (0 errors, 29 warnings), with simulated AI decisions. Container builds, hosted routing and live managed-model calls still require verification. Manager ratings are qualitative evidence assurance, not calibrated probabilities. Raw data and credentials are excluded from this repository.
