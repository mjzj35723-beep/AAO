# CGAC Method Source

This directory contains the implementation and runtime dependencies for Counterexample-Guided Affordance Compilation (CGAC), including its Counterexample-to-Rule Lifting (CRL) module.

## Main entry point

Run from the root of the combined release:

```powershell
python method/aao-staging/tools/run_cgac_paper56_pilot.py --eval-per-domain 30
```

The runner locates the sibling `benchmark/` directory automatically. To use another compatible benchmark, pass `--data-dir PATH`. Set `--eval-per-domain 0` to use the complete test partition.

## Implementation stages

1. Ground public provider evidence into the fixed eight-contract affordance representation.
2. Compile a public action surface and compare reference execution with an execution trace on that same surface.
3. Extract repairable counterexamples and replay constrained local repairs.
4. Group verified structural differences, replace instance-specific values with typed semantic variables, and synthesize conditional rewrites.
5. Require at least three supporting providers and validate candidate rules on six disjoint development clusters.
6. Check source-fact and semantic hash invariance, safety, non-regression, and positive first-compile improvement before promotion.
7. Freeze the promoted library before held-out test evaluation. Test-time repair and feedback are disabled.

## Scope and limitations

The bundled pilot uses a deterministic missing-required-argument fixture to exercise the method pipeline. It does not call the paper's auxiliary model or evaluated black-box agent models. It is a software mechanism check, not a benchmark result or a model-performance estimate. No run outputs or experiment tables are included in this source package.

See `METHOD_MANIFEST.json` for the protocol metadata and `../README.md` for the benchmark, environment, split, data, and licensing documentation.
