# bids-mapper

Part of workflow v2: Inspector -> Mapper -> Planner -> Interactive review -> JSON Schema Validator -> Executor.

Scope: existing 3D anatomical MRI NIfTI files. Execution reorganizes an existing Pennsieve dataset; it does not create missing acquisition metadata or certify BIDS compliance.

Run with `INPUT_DIR` and an empty, disjoint `OUTPUT_DIR`. Input port: files. Output port: bundle.

