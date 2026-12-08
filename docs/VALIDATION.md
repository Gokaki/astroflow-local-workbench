# Local validation

Validation date: 2026-12-07. Platform: macOS arm64. Numerical checks used Python 3.14.4 with NumPy 2.4.4, Astropy 8.0.2, SciPy 1.17.1, Pillow 12.2.0, astropy-healpix 2.0.1 and Requests 2.33.1. Standard-library checks also ran under Python 3.15. The existing local environment was reused read-only; packages were not installed or downloaded.

## Core checks

```sh
python3 -B -m unittest discover -s tests -p test_core.py -v
```

Result: 6 passed. Covers unit-evidence classification, recipe identity/revision and normalization, intent hashing, configurable paths, Python source parsing and the disabled historical service entry points.

## Numerical and compiled-kernel checks

```sh
python3 -B scripts/build_sampler.py
python3 -B -m unittest discover -s tests -v
```

Result: 14 passed, no skips after the local C build. The C compiler accepted the retained sampler with warnings treated as errors, fast-math disabled and floating-point contraction disabled. Checks include affine orientation/invertibility, conservative translated bounds and pole rejection, JSON schema serialization, signed synthetic FITS statistics and unchanged source digest, sampler endian handling, negative values, partial support masks, malformed masks and nonfinite donors. Without the optional build, sampler cases are reported as skipped.

The FITS input is a generated 2-by-3 float32 array with values from -0.25 to 1.5. Sampler tests use 16-by-16 synthetic arrays. Test artifacts are kept in ignored `.local/`; no original photographs are involved. Numerical assertions apply to these cases, not full-field astronomical accuracy.

## Import checks

```sh
python3 -B scripts/audit_imports.py
```

Result: 110 modules imported, zero failures, repository file hashes unchanged. The audit blocks subprocess creation and socket connect/bind calls during project-module import. Scientific dependencies are loaded first. This checks import behavior; historical processing functions are not executed by the audit.

The preparation removed the original import-time `runs` creation and moved server operation-manager initialization out of module import. The initial audit caught the latter's process inspection; the final audit passed after that change.

## Offline page checks

Open `historical_ui/index.html` directly from disk. The local browser check used headless Google Chrome, a separate profile, background networking disabled and no remote-debugging port. It captured a 1440-by-1100 screenshot and the rendered DOM.

Result: offline-ready marker present, zero active historical application scripts, offline notice visible, processing controls disabled. The screenshot was visually inspected for layout and readable text. The page policy prohibits connections and external resources. Screenshot, DOM and browser logs are held in the owner's separate preparation records.

## Recipe command

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json
```

Result: normalized schema-v2 recipe and a SHA-256 scientific-intent hash printed. The synthetic recipe has no image selections; it demonstrates structure and normalization. Source admission and native execution are separate steps.

## Not rerun in this preparation

Siril calibration/integration, PixInsight registration/finishing, GraXpert model inference, SPCC catalog access, XISF pixel decoding through its external pinned backend, archive extraction and live server/API behavior remain outside these checks. Original processing logs and adopted images are kept in their original project. The subsequent focused source re-review is recorded in [SOURCE_REVIEW.md](SOURCE_REVIEW.md).

## Local-catalog source change, 2026-12-08

Executed the following bounded checks in the existing Python 3.14 environment:

```sh
python3 -B -m unittest discover -s tests -p test_local_catalogs.py -v
python3 -B -m unittest discover -s tests -p test_numerics.py -v
python3 -B scripts/audit_imports.py
```

Result: 8 local-catalog cases passed, 4 numerical cases passed, and 110 modules imported with zero failures and unchanged repository hashes during the import audit. Catalog tests cover missing directories/chunks, legacy caller options that cannot enable acquisition, format/digest rejection, source-preserving fresh copies, periodic HEALPix coverage, changed/missing local reference catalogs, incompatible headers and rendered local-text solver selection with preserved interpolation modes. Chunk-copy resource guards and the renderer's installed-source dependencies are mocked in those synthetic cases. No catalog data, native host, remote query or original image was used. The separate numerical FITS test creates an ignored local synthetic artifact.

The HEALPix safety radius, cone selection, FITS WCS cone conversion, chunk naming and coverage-readiness function bodies were compared before and after the edit using the same AST parser and were unchanged. The ImageSolver LocalText choice was checked against installed version 6.3.1 source; a native solve was not executed. The subsequent local-WCS wrapper checks are recorded below.

## Local WCS wrapper closure, 2026-12-08

The SPCC wrapper, sequence-registration adapter, mosaic projection and L-anchor preparation now accept already-local WCS/registration material. Acquisition commands were removed. Recipe defaults, descriptors, plan descriptions and the postprocess packet accept `verified_local` only. The recipe forwards the explicit local registration-sequence field.

```sh
python -B -m unittest discover -s tests -p 'test_local*.py' -v
python -B -m unittest discover -s tests -p test_core.py -v
python -B scripts/audit_imports.py
```

Result: 15 local-input/route checks passed; 6 core checks passed; 110 module imports passed with zero failures and unchanged repository hashes during the import check. New route checks use synthetic FITS headers/pixels and captured native commands. They verify missing WCS stops before a native/catalog call, a valid local WCS reaches the existing SPCC coefficient/receipt route with only a local catalog command, local calibrated sequence inputs reach only remapping, missing mosaic registration stops before admission/native activity, local SIP L-anchor reads invoke no native program, and schema plus application ASTs contain no acquisition commands. The SPCC and remap execution/logs are test doubles; this is not a native numerical requalification. The earlier 4 numerical cases also passed during this source task.

The final whole-candidate text/source scan checks command strings, HTTP-client calls, acquisition helpers, data URLs and legacy acquisition policy names. Remaining URL text is software attribution/documentation, the XISF namespace or loopback service references; download wording is local artifact export, incomplete-file rejection, unavailable model reporting or a compatibility option tested as unable to enable acquisition. Retired interface connectivity state is not a data-server entrance. No data retrieval command, endpoint or implementation remains in the reviewed application source. Native applications were not launched.
