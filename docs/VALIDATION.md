# Validation

The initial checks ran on 7 December 2026, on macOS arm64. Numerical checks used Python 3.14.4, NumPy 2.4.4, Astropy 8.0.2, SciPy 1.17.1, Pillow 12.2.0, astropy-healpix 2.0.1 and Requests 2.33.1. Standard-library checks also ran under Python 3.15. All checks reused existing local environments.

## Core and numerical checks

```sh
python3 -B -m unittest discover -s tests -p test_core.py -v

# Optional sampler build, followed by the complete test suite.
python3 -B scripts/build_sampler.py
python3 -B -m unittest discover -s tests -v
```

The initial core suite passed 6 tests covering unit interpretation, recipe identity/revision, normalization, hashes, configured paths, source parsing and disabled service entry points. The full suite at that time passed 14 tests after the C sampler build. Without a local build, sampler cases are skipped.

Numerical cases cover orientation/invertibility, conservative projective bounds and pole rejection, schema serialization, signed FITS statistics and source preservation. Sampler cases cover byte order, negative values, partial support, malformed masks and nonfinite donors. The compiler uses warnings as errors, disables fast math and disables floating-point contraction.

The FITS fixture is a generated 2-by-3 float32 image with samples from -0.25 to 1.5. Sampler inputs are 16-by-16 synthetic arrays. Generated artifacts go under ignored `.local/`. These cases exercise numerical behavior on those inputs; full-field stellar geometry and photometric accuracy require their own image checks.

## Module imports

```sh
python3 -B scripts/audit_imports.py
```

The audit imported 110 modules with zero failures and unchanged repository hashes. It loads scientific dependencies first, then blocks subprocess creation and socket connect/bind during project-module imports. Processing functions are left for their dedicated tests.

The initial audit found import-time process inspection in operation-manager construction. Moving that construction into an explicit function, and removing import-time run-directory creation, allowed the final audit to pass.

## Historical interface

The initial browser check opened `historical_ui/index.html` from disk in headless Chrome at 1440 by 1100 pixels. It used a separate profile with background networking disabled. The rendered page showed the offline notice, sidebar, material inputs and review panel, with processing controls disabled and zero active historical application scripts. The screenshot was visually inspected. Screenshot, DOM and browser logs are held with the preparation records.

That browser result applies to the initial page. Later wording changes receive source/DOM checks unless a new rendered check is recorded. The page's content policy blocks connections and external resources.

## Local catalogs and WCS inputs

The 8 December local-catalog changes passed 8 tests, the 4 numerical cases and the 110-module import audit. Cases cover missing directories/chunks, format and digest rejection, fresh copies with unchanged sources, periodic HEALPix coverage, changed or missing local reference files, incompatible headers and local-text solver selection. Resource admission and installed-source dependencies are mocked in the synthetic catalog/renderer cases.

The HEALPix safety radius, cone selection, FITS WCS cone conversion, chunk naming and coverage-readiness functions retained their before/after ASTs. ImageSolver's local-text choice was checked against installed version 6.3.1 source.

```sh
python -B -m unittest discover -s tests -p 'test_local*.py' -v
```

The complete local-input suite passed 15 cases. It checks that missing WCS stops before catalog/native calls, valid local WCS reaches the SPCC fit/receipt path using the local catalog, calibrated sequence inputs reach remapping, missing mosaic registration stops before admission, and L-anchor preparation reads local SIP WCS. The tests capture native commands and supply synthetic images/logs in place of actual Siril or PixInsight execution.

The source review removed data acquisition commands and endpoints. Recipe defaults and postprocess packets accept `verified_local`; local registration-sequence paths are explicit. Remaining source URLs identify software/documentation, the XISF namespace or loopback services. Local artifact export and incomplete-file rejection remain part of the implementation.

## Recipe editing

```sh
python -B -m unittest discover -s tests -p test_recipe_cli.py -v
```

The usage revision passed 5 CLI behavior cases: edit/save/plan with unchanged input; filtered resource fields and bounds; typo paths and invalid values rejected before saving; unchanged values preserving the revision; and duplicate assignments reported explicitly. The saved copy keeps the recipe ID and increments the revision once when settings change.

## Native workflow checks

Siril calibration/integration, PixInsight registration/finishing, GraXpert inference, the full SPCC fit, external XISF decoding and live service integration need compatible local installations and authorised input material. Follow [configuration](CONFIGURATION.md) before testing one of those workflows. Original native logs and adopted images remain with their original project. [Source review](SOURCE_REVIEW.md) records the configuration and sampler checks.
