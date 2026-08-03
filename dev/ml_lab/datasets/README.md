# Datasets (withheld)

The research datasets that live here in the private repository — raw pulls,
dense representations, target matrices, and label surfaces — are deliberately
not published. See "What is withheld" in the repository README. The code,
specs, and tests in `dev/ml_lab/` are published so the research control plane
itself is inspectable; registry files pointing at concrete private artifacts
are withheld for the same reason as the data.

A practical consequence: spec-tree validation (`scripts/validate_specs.py`,
`scripts/validate_ml_lab_catalog.py`) cross-checks materialized dataset
manifests and catalog registries, so those validators fail-closed in this
distribution. The 28 tests that exercise this boundary skip with the marker
`requires_private_ml_lab_data` rather than being deleted or weakened.
