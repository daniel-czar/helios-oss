# Datasets (withheld)

In the private repository this folder holds the research datasets: raw
pulls, dense representations, target matrices, and label surfaces. They are
deliberately not published; see "Included and withheld" in the repository
README. The code, specs, and tests in `dev/ml_lab/` are published so the
research control plane itself is inspectable. Registry files that point at
concrete private artifacts are withheld for the same reason as the data.

Spec-tree validation (`scripts/validate_specs.py`,
`scripts/validate_ml_lab_catalog.py`) cross-checks materialized dataset
manifests and catalog registries, so those validators fail closed in this
distribution. The 21 tests that exercise this boundary skip with the marker
`requires_private_ml_lab_data` rather than being deleted or weakened.
